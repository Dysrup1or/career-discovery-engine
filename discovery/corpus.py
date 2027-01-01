"""Freeze a candidate-independent corpus from explicit, archived provider feeds."""
import hashlib
import json
import os
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from discovery.sector import BOARDS, NORMALIZATION_VERSION, normalize_jobicy, normalize_lever

MAX_SPEC_BYTES = 64 * 1024
MAX_SNAPSHOT_BYTES = 32 * 1024 * 1024
SOURCE_FIELDS = {
    "jobicy": ("id", "url", "companyName", "companySlug", "jobSlug", "jobTitle", "jobDescription",
               "jobExcerpt", "jobGeo", "country", "jobIndustry", "jobType", "jobTypeSlugs", "jobLevel",
               "jobLevelSlugs", "pubDate", "expiryDate", "salaryMin", "salaryMax", "salaryCurrency", "salaryPeriod"),
    "lever": ("id", "text", "hostedUrl", "applyUrl", "description", "descriptionPlain", "descriptionBody",
              "descriptionBodyPlain", "additional", "additionalPlain", "opening", "openingPlain",
              "salaryDescription", "salaryDescriptionPlain", "workplaceType", "country", "createdAt"),
}
TOKEN = re.compile(r"[a-zA-Z0-9_-]{1,100}")
LEVER_REGION = {"jobs.lever.co": "global", "jobs.eu.lever.co": "eu"}


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON property")
    return result


def _invalid_constant(_):
    raise ValueError("nonfinite JSON number")


def _read(path, limit):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("input file exceeds export byte limit")
    return json.loads(data.decode("utf-8-sig"), object_pairs_hook=_object, parse_constant=_invalid_constant), _sha(data)


def _timestamp(value):
    if not isinstance(value, str):
        raise ValueError("expected a timezone-aware ISO timestamp")
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("expected a timezone-aware ISO timestamp")
    return stamp.astimezone(timezone.utc)


def _validate_spec(spec):
    if not isinstance(spec, dict) or spec.keys() != {
        "schema_version", "network_mode", "scope", "as_of", "max_age_hours", "max_postings", "feeds"
    }:
        raise ValueError("invalid DiscoverySpec fields")
    if spec["schema_version"] != "e003-discovery-spec-v1" or spec["network_mode"] != "offline":
        raise ValueError("unsupported DiscoverySpec or network mode")
    if not isinstance(spec["scope"], str) or not 1 <= len(spec["scope"].strip()) <= 256:
        raise ValueError("scope must describe the declared collection")
    for key, ceiling in (("max_age_hours", 87600), ("max_postings", 100000)):
        if type(spec[key]) is not int or not 1 <= spec[key] <= ceiling:
            raise ValueError(f"invalid {key}")
    if not isinstance(spec["feeds"], list) or not 1 <= len(spec["feeds"]) <= 1 + len(BOARDS):
        raise ValueError("expected a nonempty feed inventory")
    keys = set()
    for feed in spec["feeds"]:
        if not isinstance(feed, dict) or feed.keys() != {"provider", "board", "snapshot", "permission"}:
            raise ValueError("invalid source declaration")
        provider, board = feed["provider"], feed["board"]
        if not ((provider == "jobicy" and board is None)
                or (provider == "lever" and isinstance(board, str) and board in BOARDS)):
            raise ValueError("unsupported provider or board")
        if feed["permission"] != "public_read_only" or not isinstance(feed["snapshot"], str) or not feed["snapshot"].strip():
            raise ValueError("expected a permitted, explicit local snapshot")
        key = provider, board
        if key in keys:
            raise ValueError("duplicate declared feed")
        keys.add(key)
    return _timestamp(spec["as_of"])


def _feed(snapshot, provider, board):
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("feeds"), list):
        raise ValueError("invalid snapshot envelope")
    if any(not isinstance(entry, dict) for entry in snapshot["feeds"]):
        raise ValueError("invalid snapshot feed")
    matches = [entry for entry in snapshot["feeds"]
               if (entry.get("source"), entry.get("board")) == (provider, board)]
    if not matches:
        return None
    if len(matches) != 1 or not isinstance(matches[0].get("pages"), list) or not matches[0]["pages"]:
        raise ValueError("expected exactly one matching feed with at least one captured page")
    return matches[0]["pages"]


def _field(value):
    if value is None or type(value) in (str, int, float, bool):
        return value
    if isinstance(value, list) and all(item is None or type(item) in (str, int, float, bool) for item in value):
        return value
    raise ValueError("unexpected provider field shape")


def _pick(record, names):
    if not isinstance(record, dict):
        raise ValueError("expected a provider field object")
    return {name: _field(record[name]) for name in names if name in record}


def _source_fields(raw, provider):
    fields = _pick(raw, SOURCE_FIELDS[provider])
    if provider == "lever":
        for key, names in (
            ("categories", ("commitment", "department", "location", "allLocations", "team")),
            ("salaryRange", ("min", "max", "currency", "interval")),
        ):
            if raw.get(key) is not None:
                fields[key] = _pick(raw[key], names)
        if raw.get("lists") is not None:
            if not isinstance(raw["lists"], list):
                raise ValueError("expected a provider section list")
            fields["lists"] = [_pick(section, ("text", "content")) for section in raw["lists"]]
    return fields


def _posting(provider, board, row, raw):
    if type(raw["id"]) not in (int, str):
        raise ValueError("invalid provider posting ID type")
    url = row["source_url"]
    region = LEVER_REGION[urlsplit(url).netloc.lower()] if provider == "lever" else None
    board_id = f"lever:{region}:{board}" if region else "jobicy"
    posting_id = f"{board_id}:{row['job_id']}"
    hint = row.get("identity_hint")
    if provider == "lever":
        employer_id = board_id
        basis = "verified_board_catalog" if region == "global" else "provider_board"
    elif isinstance(hint, str) and TOKEN.fullmatch(hint):
        employer_id, basis = f"jobicy:company:{hint}", "provider_company_slug"
    else:
        employer_id, basis = f"unresolved:{posting_id}", "unresolved"
    # Only a distinct, matching Lever application route is exposed as such.
    # Other source values are preserved as inert source data, not followed.
    application = raw.get("applyUrl") if provider == "lever" else None
    candidate_path = urlsplit(url).path.rstrip("/") + "/apply"
    if not isinstance(application, str) or re.search(r"[\x00-\x20\\]", application):
        application = None
    if application:
        try:
            parsed = urlsplit(application)
            if (parsed.scheme != "https" or parsed.netloc.lower() != urlsplit(url).netloc.lower()
                    or parsed.path.rstrip("/") != candidate_path):
                application = None
        except ValueError:
            application = None
    return {
        "posting_id": posting_id, "employer_id": employer_id, "title": row["title"],
        "employer_name": row["agency"], "employer_identity": {"basis": basis, "ownership_url": row.get("ownership_url") if basis == "verified_board_catalog" else None},
        "provider": provider, "provider_posting_id": row["job_id"], "board_id": board_id,
        "source_url": url, "application_url": application, "listing_state": "archived_unverified",
        "content_hash": _sha(_encoded(raw)), "source_fields": _source_fields(raw, provider), "observations": [],
    }


def _page_rows(page, provider, board):
    try:
        if provider == "jobicy":
            rows = normalize_jobicy(page)
            if type(page["jobCount"]) is not int or type(page["hasMore"]) is not bool:
                raise ValueError("invalid pagination types")
            cursor = page.get("nextCursor")
            if cursor is not None and (not isinstance(cursor, str) or not cursor.strip() or not rows):
                raise ValueError("invalid continuation cursor")
            return rows, page["jobs"], cursor
        return normalize_lever(page, board), page, None
    except (KeyError, TypeError, AttributeError):
        raise ValueError("malformed provider page") from None


def _collect(pages, ledger, postings, remaining):
    provider, board = ledger["provider"], ledger["board"]
    ids, cursors, lever_pages = set(), set(), set()
    for index, page in enumerate(pages):
        rows, raw_rows, cursor = _page_rows(page, provider, board)
        ledger["received"] += len(rows)
        if ledger["received"] > remaining:
            raise ValueError("observations exceed max_postings; no truncation performed")
        if provider == "jobicy":
            if cursor in cursors or (cursor is None and index < len(pages) - 1):
                raise ValueError("inconsistent Jobicy pagination")
            cursors.add(cursor)
        else:
            if len(rows) > 50 or (len(rows) < 50 and index < len(pages) - 1):
                raise ValueError("inconsistent Lever pagination")
            signature = tuple(sorted((row["source_url"], row["job_id"]) for row in rows))
            if signature in lever_pages:
                raise ValueError("repeated Lever page")
            lever_pages.add(signature)
        for offset, (row, raw) in enumerate(zip(rows, raw_rows, strict=True)):
            try:
                posting = _posting(provider, board, row, raw)
            except (TypeError, AttributeError):
                raise ValueError("malformed provider posting") from None
            posting_id = posting["posting_id"]
            existing = postings.setdefault(posting_id, posting)
            if existing["content_hash"] != posting["content_hash"]:
                raise ValueError("conflicting payloads for the same provider posting ID")
            existing["observations"].append({"snapshot_sha256": ledger["snapshot_sha256"],
                                             "observed_at": ledger["observed_at"], "page": index + 1,
                                             "row": offset + 1})
            ids.add(posting_id)
    bounded = bool(cursor) if provider == "jobicy" else len(rows) == 50
    ledger.update(pages=len(pages), unique=len(ids), duplicates=ledger["received"] - len(ids),
                  status="bounded" if bounded else "complete" if ids else "empty")


def _ambiguities(postings):
    names, identities, urls = defaultdict(set), defaultdict(set), defaultdict(set)
    for row in postings:
        name = " ".join(row["employer_name"].split()).casefold()
        names[name].add(row["employer_id"])
        identities[row["employer_id"]].add(name)
        urls[row["source_url"]].add(row["posting_id"])
    employers = [
        {"reason": "same_name_distinct_source_identities", "normalized_names": [name], "employer_ids": sorted(ids)}
        for name, ids in sorted(names.items()) if len(ids) > 1
    ]
    employers.extend(
        {"reason": "multiple_names_for_source_identity", "normalized_names": sorted(names), "employer_ids": [key]}
        for key, names in sorted(identities.items()) if len(names) > 1
    )
    duplicates = [
        {"reason": "same_listing_url_distinct_provider_ids", "source_url": url, "posting_ids": sorted(ids)}
        for url, ids in sorted(urls.items()) if len(ids) > 1
    ]
    return employers, duplicates


def build_corpus(spec, base_dir):
    """Build a versioned artifact without reading a candidate, ranking, or network source."""
    as_of = _validate_spec(spec)
    max_age = timedelta(hours=spec["max_age_hours"])
    remaining = spec["max_postings"]
    snapshots, postings, coverage = {}, {}, []
    for declaration in sorted(spec["feeds"], key=lambda feed: (feed["provider"], feed["board"] or "")):
        provider, board = declaration["provider"], declaration["board"]
        path = (base_dir / declaration["snapshot"]).resolve()
        if path not in snapshots:
            snapshots[path] = _read(path, MAX_SNAPSHOT_BYTES)
        snapshot, sha = snapshots[path]
        pages = _feed(snapshot, provider, board)
        observed = _timestamp(snapshot.get("observed"))
        if observed > as_of:
            raise ValueError("snapshot observation is later than as_of")
        ledger = {"provider": provider, "board": board, "permission": declaration["permission"],
                  "snapshot_sha256": sha, "pages": 0, "received": 0, "unique": 0, "duplicates": 0,
                  "status": "missing", "observed_at": None, "freshness": "unknown"}
        if pages is not None:
            ledger.update(observed_at=observed.isoformat(), freshness="stale" if as_of - observed > max_age else "fresh")
            _collect(pages, ledger, postings, remaining)
            remaining -= ledger["received"]
        coverage.append(ledger)

    rows = [postings[key] for key in sorted(postings)]
    employer_ambiguities, vacancy_duplicate_candidates = _ambiguities(rows)
    complete = all(row["status"] in ("complete", "empty") and row["freshness"] == "fresh" for row in coverage)
    return {"schema_version": "e003-corpus-v1", "discovery_spec_version": spec["schema_version"],
            "provider_normalization_version": NORMALIZATION_VERSION, "network_mode": "offline",
            "as_of": as_of.isoformat(), "scope": spec["scope"], "max_age_hours": spec["max_age_hours"],
            "max_postings": spec["max_postings"], "coverage_state": "complete" if complete else "partial",
            "coverage": coverage, "employer_ambiguities": employer_ambiguities,
            "vacancy_duplicate_candidates": vacancy_duplicate_candidates, "postings": rows}


def write_frozen_bytes(output: Path, data: bytes):
    output.parent.mkdir(parents=True, exist_ok=True)
    # Publish only a complete file; the target is never replaced, including on concurrent runs.
    staged = None
    try:
        with NamedTemporaryFile(dir=output.parent, delete=False) as stream:
            staged = Path(stream.name)
            stream.write(data)
        os.link(staged, output)
    finally:
        if staged is not None:
            staged.unlink()


def export_corpus(spec_path: Path, output: Path):
    spec, _ = _read(spec_path, MAX_SPEC_BYTES)
    corpus = build_corpus(spec, spec_path.parent)
    data = _encoded(corpus)
    write_frozen_bytes(output, data)
    return {"corpus_sha256": _sha(data), "postings": len(corpus["postings"]), "coverage_state": corpus["coverage_state"]}
