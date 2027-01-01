"""G2: validate and freeze independent local candidate inputs, without assessing vacancies."""
import json
import re
from collections import defaultdict
from datetime import date
from pathlib import Path

from discovery.corpus import _encoded, _object, _invalid_constant, _sha, write_frozen_bytes

PROFILE = "e003-candidate-profile-v1"
POLICY = "e003-search-policy-v1"
HISTORY = "e003-candidate-history-v1"
INPUT_LIMIT = 24 * 1024 * 1024
CORPUS_LIMIT = 256 * 1024 * 1024
LIST_RULES = {
    "locations", "residence", "transit", "travel", "employment_types", "schedule",
    "role_families", "sectors", "employer_exclusions",
}
RULES = LIST_RULES | {"work_authorization", "vehicle", "compensation", "employer_deduplication"}


class InvalidInput(ValueError):
    """An error safe to report without including profile data or input paths."""


def _require(condition, label):
    if not condition:
        raise InvalidInput(f"invalid {label}")


def _shape(value, fields, label):
    _require(isinstance(value, dict) and value.keys() == fields, label)


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and not any(ord(char) < 32 and char not in "\n\t" for char in value)


def _id(value):
    return _text(value) and len(value) <= 256 and not any(char.isspace() for char in value)


def _choice(value, options):
    return isinstance(value, str) and value in options


def _text_list(value):
    return isinstance(value, list) and all(_text(item) for item in value)


def _date(value):
    if value is None:
        return
    try:
        _require(isinstance(value, str) and value == date.fromisoformat(value).isoformat(), "date (expected YYYY-MM-DD)")
    except (TypeError, ValueError):
        raise InvalidInput("invalid date (expected YYYY-MM-DD)") from None


def _provenance(value):
    fields = {"source", "locator"}
    if isinstance(value, dict) and "external_ids" in value:
        fields.add("external_ids")
        refs = value["external_ids"]
        _require(isinstance(refs, dict) and all(_text(k) and _text(v) for k, v in refs.items()), "provenance references")
    _shape(value, fields, "provenance")
    _require(_text(value["source"]) and _text(value["locator"]), "provenance")


def _records(rows, fields, key, label):
    _require(isinstance(rows, list), label)
    seen = set()
    for row in rows:
        _shape(row, fields | {key}, label)
        _require(_id(row[key]), key)
        if row[key] in seen:
            raise InvalidInput(f"duplicate {key}")
        seen.add(row[key])
        _provenance(row["provenance"])
        yield row


def _profile(profile):
    _shape(profile, {"schema_version", "profile_id", "evidence", "limitations"}, "candidate profile")
    _require(profile["schema_version"] == PROFILE and _id(profile["profile_id"]), "profile schema_version or profile_id")
    _require(profile["limitations"] is None or _text_list(profile["limitations"]), "profile limitations")
    fields = {"claim_key", "claim", "status", "provenance", "capabilities", "observed_on", "limitations"}
    for row in _records(profile["evidence"], fields, "evidence_id", "evidence"):
        _require(_id(row["claim_key"]), "claim_key")
        _require(_choice(row["status"], ("confirmed", "unconfirmed", "disputed")), "confirmation status")
        _require(_text(row["claim"]) or (row["claim"] is None and row["status"] == "unconfirmed"), "claim")
        _require(_text_list(row["capabilities"]), "capabilities")
        _require(row["limitations"] is None or _text_list(row["limitations"]), "claim limitations")
        _date(row["observed_on"])


def _compensation(value):
    _shape(value, {"floor", "currency", "basis", "period", "allow_overlap", "allow_hourly_conversion"}, "compensation")
    _require(type(value["floor"]) is int and value["floor"] >= 0, "compensation floor")
    _require(isinstance(value["currency"], str) and re.fullmatch(r"[A-Z]{3}", value["currency"]), "compensation currency")
    _require(_choice(value["basis"], ("base", "total", "ote")), "compensation basis")
    _require(_choice(value["period"], ("annual", "hourly", "daily", "monthly")), "compensation period")
    for key in ("allow_overlap", "allow_hourly_conversion"):
        _require(value[key] is None or type(value[key]) is bool, f"compensation {key}")


def _authorization(value):
    _require(isinstance(value, list) and value, "work_authorization")
    regions = set()
    for rule in value:
        _shape(rule, {"region", "status"}, "work_authorization region")
        _require(_text(rule["region"]) and _choice(rule["status"], ("authorized", "not_authorized", "unknown")),
                 "work_authorization region or status")
        _require(rule["region"].strip().casefold() not in regions, "duplicate work_authorization region")
        regions.add(rule["region"].strip().casefold())


def _belongs(document, schema, profile_id):
    _require(document["schema_version"] == schema, "schema_version")
    _require(document["profile_id"] == profile_id, "profile_id mismatch")


def _policy(policy, profile_id):
    _shape(policy, {"schema_version", "profile_id", "constraints"}, "search policy")
    _belongs(policy, POLICY, profile_id)
    _shape(policy["constraints"], RULES, "policy constraints")
    for key, rule in policy["constraints"].items():
        _shape(rule, {"mode", "value"}, key)
        mode, value = rule["mode"], rule["value"]
        _require(_choice(mode, ("hard", "preference", "unknown", "none")), key)
        if mode in ("unknown", "none"):
            _require(value is None, key)
        elif key in LIST_RULES:
            _require(_text_list(value) and bool(value), key)
            if key == "employer_exclusions":
                _require(all(_id(item) for item in value), key)
        elif key == "work_authorization":
            _authorization(value)
        elif key == "vehicle":
            _require(type(value) is bool, key)
        elif key == "employer_deduplication":
            _require(_choice(value, ("one_primary", "retain_all")), key)
        else:
            _compensation(value)


def _history(history, profile_id):
    _shape(history, {"schema_version", "profile_id", "coverage", "events", "employer_controls"}, "application history")
    _belongs(history, HISTORY, profile_id)
    _require(_choice(history["coverage"], ("unknown", "partial", "complete")), "history coverage")
    fields = {"employer_id", "employer_label", "status", "date", "provenance"}
    for row in _records(history["events"], fields | {"posting_id"}, "event_id", "history event"):
        _require(row["employer_id"] is None or _id(row["employer_id"]), "history employer_id")
        _require(row["employer_label"] is None or _text(row["employer_label"]), "history employer label")
        _require(row["posting_id"] is None or _id(row["posting_id"]), "history posting_id")
        _require(_choice(row["status"], ("submitted", "prepared", "rejected", "known", "withdrawn", "unknown")),
                 "history event status")
        _date(row["date"])
    for row in _records(history["employer_controls"], fields, "control_id", "employer control"):
        _require(_id(row["employer_id"]), "control employer_id")
        _require(row["employer_label"] is None or _text(row["employer_label"]), "control employer label")
        _require(_choice(row["status"], ("suppress", "do_not_suppress", "unknown")), "employer control status")
        _date(row["date"])


def _decode(raw, label):
    try:
        return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_object, parse_constant=_invalid_constant)
    except (ValueError, RecursionError):
        raise InvalidInput(f"invalid {label} JSON") from None


def _corpus(raw):
    corpus = _decode(raw, "corpus")
    _require(isinstance(corpus, dict) and corpus.get("schema_version") == "e003-corpus-v1"
             and corpus.get("discovery_spec_version") == "e003-discovery-spec-v1"
             and isinstance(corpus.get("coverage"), list) and bool(corpus["coverage"])
             and isinstance(corpus.get("postings"), list), "G1 corpus")
    _require(raw == _encoded(corpus), "G1 corpus canonical bytes")
    ids = {}
    for row in corpus["postings"]:
        _require(isinstance(row, dict) and _id(row.get("posting_id")) and _id(row.get("employer_id")), "corpus identity")
        _require(row["posting_id"] not in ids, "duplicate corpus posting_id")
        ids[row["posting_id"]] = row["employer_id"]
    return ids


def _historical_conflicts(groups, key, kind):
    flags = []
    for identity, rows in sorted(groups.items()):
        statuses = defaultdict(set)
        for row in rows:
            if row["status"] != "unknown":
                statuses[row["date"]].add(row["status"])
        all_statuses = set().union(*statuses.values())
        undated_statuses = statuses[None]
        incompatible = {
            row[key] for row in rows if row["status"] != "unknown" and len(
                all_statuses if row["date"] is None else statuses[row["date"]] | undated_statuses
            ) > 1
        }
        if incompatible:
            flags.append({"kind": kind, "target": identity, "record_ids": sorted(incompatible)})
    return flags


def _review_flags(profile, history, postings):
    flags = []
    claims, labels, events, controls = (defaultdict(list) for _ in range(4))
    for row in profile["evidence"]:
        claims[row["claim_key"]].append(row)
    for key, rows in sorted(claims.items()):
        statements = {row["claim"] for row in rows if row["claim"] is not None}
        statuses = {row["status"] for row in rows}
        if len(statements) > 1 or {"confirmed", "disputed"} <= statuses:
            flags.append({"kind": "evidence_conflict", "target": key, "record_ids": sorted(row["evidence_id"] for row in rows)})
    for row in history["events"] + history["employer_controls"]:
        if row["employer_id"] and row["employer_label"]:
            labels[" ".join(row["employer_label"].casefold().split())].append(row["employer_id"])
    for label, ids in sorted(labels.items()):
        if len(set(ids)) > 1:
            flags.append({"kind": "ambiguous_employer_label", "target": label, "employer_ids": sorted(set(ids))})
    legacy_refs = defaultdict(list)
    for row in history["events"]:
        refs = row["provenance"].get("external_ids", {})
        legacy_row = refs.get("canonical_roles_row")
        if row["provenance"]["source"] == "legacy-tracker-xlsx":
            if row["event_id"].startswith("tracker-role-"):
                legacy_row = row["event_id"].removeprefix("tracker-role-")
            if legacy_row:
                legacy_refs[legacy_row].append(row["event_id"])
        posting_id = row["posting_id"]
        if posting_id is None:
            continue
        events[posting_id].append(row)
        if posting_id not in postings:
            flags.append({"kind": "posting_not_in_corpus", "target": posting_id, "record_ids": [row["event_id"]]})
        elif row["employer_id"] is not None and row["employer_id"] != postings[posting_id]:
            flags.append({"kind": "posting_employer_mismatch", "target": posting_id, "record_ids": [row["event_id"]]})
    for legacy_row, ids in sorted(legacy_refs.items()):
        if len(ids) > 1:
            flags.append({"kind": "legacy_history_reference_overlap", "target": legacy_row, "record_ids": sorted(ids)})
    for row in history["employer_controls"]:
        controls[row["employer_id"]].append(row)
    flags.extend(_historical_conflicts(events, "event_id", "vacancy_history_conflict"))
    flags.extend(_historical_conflicts(controls, "control_id", "employer_control_conflict"))
    return flags


def build_snapshot(corpus_bytes, profile, policy, history):
    """Keep the corpus as an external immutable input; never return vacancy decisions."""
    postings = _corpus(corpus_bytes)
    _profile(profile)
    profile_id = profile["profile_id"]
    _policy(policy, profile_id)
    if history is None:
        history = {"schema_version": HISTORY, "profile_id": profile_id, "coverage": "unknown",
                   "events": [], "employer_controls": []}
    _history(history, profile_id)
    inputs = {"profile": profile, "policy": policy, "history": history}
    return {"schema_version": "e003-candidate-inputs-v1", "corpus_sha256": _sha(corpus_bytes),
            "versions": {key: _sha(_encoded(value)) for key, value in inputs.items()},
            **inputs, "review_flags": _review_flags(profile, history, postings)}


def _read_bytes(path, limit, label):
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    _require(len(raw) <= limit, f"{label} byte limit")
    return raw


def export_snapshot(corpus, candidate, policy, history, output, *, input_format="json", history_format="json"):
    private = Path.cwd() / "private"
    target = output.resolve()
    _require(target.is_relative_to(private) and target != private, "output location (use private/)")
    paths = {"corpus": corpus, "profile": candidate, "policy": policy}
    if history is not None:
        paths["history"] = history
    else:
        _require(history_format == "json", "history format without a history file")
    _require(input_format in ("json", "legacy-md") and history_format in ("json", "legacy-xlsx"), "input format")
    sources = {key: _read_bytes(path, CORPUS_LIMIT if key == "corpus" else INPUT_LIMIT, key) for key, path in paths.items()}
    policy_doc = _decode(sources["policy"], "policy")
    if input_format != "json" or history_format != "json":
        from discovery.candidate_legacy import bank_profile, tracker_history

        _require(isinstance(policy_doc, dict) and _id(policy_doc.get("profile_id")), "policy profile_id")
    profile = (_decode(sources["profile"], "profile") if input_format == "json"
               else bank_profile(sources["profile"], policy_doc["profile_id"]))
    history_doc = None
    if history is not None:
        history_doc = (_decode(sources["history"], "history") if history_format == "json"
                       else tracker_history(sources["history"], policy_doc["profile_id"]))
        _require(isinstance(history_doc, dict), "application history")
    snapshot = build_snapshot(sources["corpus"], profile, policy_doc, history_doc)
    # Detect accidental edits during intake; nothing is published until every source is rechecked.
    for key, path in paths.items():
        limit = CORPUS_LIMIT if key == "corpus" else INPUT_LIMIT
        _require(sources[key] == _read_bytes(path, limit, key), f"{key} changed during intake")
    snapshot["source_sha256"] = {key: _sha(sources[key]) if key in sources else None
                                 for key in ("corpus", "profile", "policy", "history")}
    snapshot["input_formats"] = {"profile": input_format, "policy": "json", "history": history_format if history else None}
    write_frozen_bytes(target, _encoded(snapshot))
    return {"versions": snapshot["versions"], "corpus_sha256": snapshot["corpus_sha256"],
            "review_flags": len(snapshot["review_flags"])}
