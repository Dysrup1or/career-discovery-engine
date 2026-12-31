"""Deliver a previously screened E002 inventory as a private portable review."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import re
import shutil
from urllib.parse import urlsplit
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from discovery.experiment import _card, _dump, _json, _rows, key

ROOT = Path(__file__).resolve().parent.parent
CHECKPOINT = "badcd9d94092b65da3d98a7ecd5bb2a31920dcf8"
PACKAGE = "Qualification_Package.json"
DASHBOARD = "Review.html"
MANIFEST = "Manifest.json"
ZIP = "Review_Package.zip"
BUILDER = "Builder_Ready.json"
FIELDS = (
    "source", "job_id", "source_url", "attribution", "agency", "title", "location", "workplace",
    "employment_type", "published_at", "first_seen", "last_seen", "availability", "geography",
    "requirements", "compensation", "pay_floor_status", "hard_conflicts", "outcome", "ranking",
    "e002_rank", "review_checks",
)
CONTACT = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I)


def _https(value):
    if not isinstance(value, str) or re.search(r"[\x00-\x20\\]", value):
        return False
    parsed = urlsplit(value)
    return parsed.scheme == "https" and bool(parsed.hostname) and parsed.username is None


def _ident(row):
    return {name: row[name] for name in ("source", "job_id")}


def _digest(data):
    return sha256(data).hexdigest()


def _fingerprint(path):
    data = path.read_bytes()
    return {"bytes": len(data), "sha256": _digest(data)}


def _omit_contact(value):
    if isinstance(value, str):
        return CONTACT.sub("[contact omitted]", value)
    if isinstance(value, dict):
        return {name: _omit_contact(item) for name, item in value.items()}
    if isinstance(value, list):
        return [_omit_contact(item) for item in value]
    return value


def _project(row):
    data = {name: row.get(name) if name in {"source", "job_id", "source_url"}
            else _omit_contact(row.get(name)) for name in FIELDS}
    data["tracker_match"] = {"status": (row.get("tracker_match") or {}).get("status", "not_checked")}
    return data


def _read_inventory(source):
    review_path = source / "review.jsonl"
    primary_path = source / "opportunities.jsonl"
    inputs = {p.name: _fingerprint(p) for p in (review_path, primary_path, source / "summary.json")}
    review, shortlist = _rows(review_path), _rows(primary_path)
    summary = _json(source / "summary.json")
    if not review or (len(review), len(shortlist)) != (summary["postings"], summary["shortlist"]):
        raise ValueError("review counts do not match the archived summary")
    lookup = {}
    for rank, row in enumerate(review, 1):
        if (not isinstance(row, dict) or row.get("experiment") != "E002" or row.get("e002_rank") != rank
                or not all(isinstance(row.get(k), str) and re.fullmatch(r"[a-zA-Z0-9_-]+", row[k])
                           for k in ("source", "job_id")) or not _https(row.get("source_url"))):
            raise ValueError("invalid archived E002 record identity, rank or vacancy URL")
        token = key(row)
        if token in lookup:
            raise ValueError("duplicate review identifier")
        lookup[token] = row
    seen = set()
    previous = 0
    for row in shortlist:
        token = key(row)
        if (token in seen or lookup.get(token) != row or row["e002_rank"] <= previous
                or row["hard_conflicts"]):
            raise ValueError("shortlist must contain unique, unchanged review rows in rank order")
        seen.add(token)
        previous = row["e002_rank"]
    if any(_fingerprint(source / name) != fingerprint for name, fingerprint in inputs.items()):
        raise ValueError("archived inputs changed during reading")
    return review, shortlist, inputs


def _ready(decisions, review_sha, review):
    if decisions is None:
        return []
    payload = _json(decisions)
    if not isinstance(payload, dict) or payload.get("review_sha256") != review_sha:
        raise ValueError("qualification decisions do not match the archived review digest")
    if not isinstance(payload.get("decisions"), list):
        raise ValueError("qualification decisions must be a list")
    indexed = {key(row): row for row in review}
    seen = set()
    ready = []
    for item in payload["decisions"]:
        identifier = key(item)
        if identifier not in indexed or identifier in seen:
            raise ValueError("unknown or repeated qualification decision identifier")
        seen.add(identifier)
        if item.get("independently_qualified") is not True:
            continue
        row = indexed[identifier]
        verified_at = datetime.fromisoformat(item["verified_at"])
        if (item.get("history_reconciled") is not True
                or item.get("history_disposition") != "clear_for_preparation"
                or row["hard_conflicts"] or verified_at.utcoffset() is None
                or not _https(item.get("evidence_url"))
                or row["tracker_match"]["status"] in {
                    "prior_submitted_role", "prior_prepared_role", "prior_rejected_role",
                    "prior_employer_activity", "ambiguous_employer",
                }):
            raise ValueError("qualified record still has a conflict, unresolved history or missing evidence")
        ready.append(row | {"manual_qualification": {field: item[field] for field in (
            "verified_at", "evidence_url", "history_disposition",
        )}})
    return ready


def _dashboard(review, shortlist, run_id):
    def label(row):
        return escape(f'{row["agency"]} — {row["title"]}')

    def link(row):
        return f'<a href="#{"-".join(key(row))}">{label(row)}</a>'

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Career Discovery Review</title>
<style>
body {{ font: 16px/1.5 system-ui,sans-serif; color: #182631; background: #f5f8f9;
        max-width: 70rem; margin: 2rem auto; padding: 0 1rem; }}
a {{ color: #07587a; }} section {{ margin-block: 2rem; }}
article {{ border: 1px solid #ced9df; background: white; border-radius: .6rem;
           padding: 1rem 1.25rem; margin-block: 1rem; }}
article:target {{ outline: 3px solid #327e9b; }}
pre {{ white-space: pre-wrap; overflow-wrap: anywhere; }}
summary {{ cursor: pointer; }}
</style></head><body><header id="top">
<h1>Career Discovery Review</h1>
<p>{len(review)} saved postings · {len(shortlist)} exploratory leads · Offline E002</p>
<p>Run {escape(run_id)}. No provider refresh or change to archived screening.
Check availability, eligibility, pay, and history before use. This is not a qualified-lead list.</p>
<nav aria-label="Review sections"><a href="#shortlist">Shortlist</a> · <a href="#review">Full review</a></nav>
</header><main>
<section id="shortlist"><h2>Exploratory shortlist</h2><ol>{''.join(f'<li>{link(row)}</li>' for row in shortlist)}</ol></section>
<section id="review"><h2>Full review queue</h2><p><a href="#top">Back to top</a></p>
{''.join(_card(row) for row in review)}</section>
</main></body></html>"""


def _write_bundle(staging, run_id, source, screen_checkpoint, code_checkpoint, decisions):
    review, shortlist, fingerprints = _read_inventory(source)
    records = [_project(row) for row in review]
    ready = _ready(decisions, fingerprints["review.jsonl"]["sha256"], records)
    payload = {"schema_version": 1, "run_id": run_id, "experiment": "E002",
               "shortlist_is_exploratory": True, "shortlist": [_ident(row) for row in shortlist], "records": records}
    _dump(staging / PACKAGE, payload)
    (staging / DASHBOARD).write_text(_dashboard(records, [_project(row) for row in shortlist], run_id), encoding="utf-8")
    members = [PACKAGE, DASHBOARD]
    if ready:
        _dump(staging / BUILDER, {"schema_version": 1, "run_id": run_id, "records": ready})
        members.append(BUILDER)
    dates = {}
    for provider in sorted({row["source"] for row in records}):
        selected = [row for row in records if row["source"] == provider]
        dates[provider] = {}
        for field in ("published_at", "first_seen", "last_seen"):
            observed = sorted({row[field] for row in selected if row[field]})
            dates[provider][field] = {"earliest": observed[0], "latest": observed[-1]} if observed else None
    manifest = {
        "schema_version": 1, "run_id": run_id, "experiment": "E002", "provenance": "offline_repackage_of_live_snapshot",
        "provider_refresh": False, "screening_checkpoint": screen_checkpoint, "delivery_checkpoint": code_checkpoint,
        "source_dates": dates, "inputs": fingerprints,
        "counts": {"records": len(records), "exploratory_shortlist": len(shortlist), "independently_qualified": len(ready)},
        "files": {name: _fingerprint(staging / name) for name in members},
    }
    _dump(staging / MANIFEST, manifest)
    with ZipFile(staging / ZIP, "x", compression=ZIP_DEFLATED) as archive:
        for name in [*members, MANIFEST]:
            archive.write(staging / name, name)
    # The archived manifest cannot hash its containing archive. Only the outer manifest adds that digest.
    manifest["files"][ZIP] = _fingerprint(staging / ZIP)
    _dump(staging / MANIFEST, manifest)
    with ZipFile(staging / ZIP) as archive:
        inner = json.loads(archive.read(MANIFEST))
        expected = {name: manifest["files"][name] for name in members}
        if (archive.testzip() is not None or set(archive.namelist()) != {*members, MANIFEST}
                or inner["files"] != expected or json.loads(archive.read(PACKAGE)) != payload
                or any(_digest(archive.read(name)) != expected[name]["sha256"] for name in members)):
            raise ValueError("portable ZIP did not validate")


def _check_previous(latest, runs):
    if latest.resolve() != latest or not (latest / MANIFEST).is_file():
        raise ValueError("latest is not a managed delivery")
    manifest = _json(latest / MANIFEST)
    run_id = manifest.get("run_id", "")
    if not re.fullmatch(r"\d{8}T\d{6}-[0-9a-f]{12}", run_id):
        raise ValueError("latest has an invalid run identifier")
    archived = runs / run_id
    expected = {PACKAGE, DASHBOARD, MANIFEST, ZIP}
    if (latest / BUILDER).exists():
        expected.add(BUILDER)
    if (archived.resolve() != archived or not archived.is_dir()
            or {p.name for p in latest.iterdir()} != expected
            or any((latest / name).resolve() != latest / name or not (archived / name).is_file()
                   or _fingerprint(latest / name) != _fingerprint(archived / name) for name in expected)):
        raise ValueError("latest differs from its archived run; preserve manual changes before repackaging")


def deliver(source, exports, screen_checkpoint, code_checkpoint, *, decisions=None):
    for checkpoint in (screen_checkpoint, code_checkpoint):
        if not re.fullmatch(r"[0-9a-f]{40}", checkpoint):
            raise ValueError("checkpoints must be full Git commit hashes")
    exports = exports.resolve()
    run_id = f'{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid4().hex[:12]}'
    runs = exports / "runs"
    latest = exports / "latest"
    previous = exports / ".latest-previous"
    lock = exports / ".delivery-lock"
    if runs.resolve() != runs:
        raise ValueError("runs must be a local directory under exports")
    runs.mkdir(parents=True, exist_ok=True)
    try:
        lock.mkdir()
    except FileExistsError as exc:
        raise ValueError("another delivery is running or needs recovery") from exc
    try:
        if previous.exists():
            raise ValueError("previous delivery needs recovery; see docs/RECOVERY.md")
        if latest.exists():
            _check_previous(latest, runs)
        # Windows preserves ACLs on rename. Inherit the export folder's permissions,
        # rather than publishing a directory created by mkdtemp with owner-only access.
        temp = exports / f".delivery-{run_id}"
        temp.mkdir()
        try:
            staging = temp / "run"
            staging.mkdir()
            _write_bundle(staging, run_id, source, screen_checkpoint, code_checkpoint, decisions)
            pending = temp / "pending"
            shutil.copytree(staging, pending)
            final = runs / run_id
            if final.exists():
                raise FileExistsError(final)
            staging.rename(final)
            if latest.exists():
                latest.rename(previous)
            try:
                pending.rename(latest)
            except OSError:
                if previous.exists():
                    previous.rename(latest)
                raise
            if previous.exists() and previous.resolve() == previous:
                # The same validated run is already preserved under runs/.
                shutil.rmtree(previous, ignore_errors=True)
        finally:
            if temp.resolve() == temp:
                shutil.rmtree(temp, ignore_errors=True)
        return final
    finally:
        lock.rmdir()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=ROOT / "exports/E002-verified")
    parser.add_argument("--exports", type=Path, default=ROOT / "exports")
    parser.add_argument("--screen-checkpoint", default=CHECKPOINT)
    parser.add_argument("--code-checkpoint", required=True)
    parser.add_argument("--decisions", type=Path, help="explicit private/inbox/Qualification_Decisions.json input")
    args = parser.parse_args()
    try:
        run = deliver(args.source, args.exports, args.screen_checkpoint, args.code_checkpoint, decisions=args.decisions)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(2, f"Delivery failed: {exc}\n")
    directory = (args.exports / "latest").resolve()
    print(f"Run: {run.name}\nExport directory: {directory}")
    for label, name in (("Dashboard", DASHBOARD), ("Qualification package", PACKAGE), ("ZIP", ZIP)):
        print(f"{label}: {directory / name}")
    print("Open: Invoke-Item -LiteralPath '" + str(directory).replace("'", "''") + "'")


if __name__ == "__main__":
    main()
