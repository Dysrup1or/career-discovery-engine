"""Offline, evidence-bearing preliminary screening of persisted NYC postings."""
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode

from discovery.private_inputs import reconcile_role

DEFAULT = Path("config/policy.json")
OVERRIDE = Path("private/policy.json")
LISTS = {"preferred", "excluded_employers", "industry_review", "excluded_occupations",
         "verified_transit_locations", "allowed_employment_types"}
FLAGS = {"personal_vehicle_available", "auto_reject_enabled", "semantic_enabled"}
REQUIRED = {"version", "home", "annual_base_floor_usd", "evidence", *FLAGS,
            "preferred", "excluded_employers", "industry_review"}
KNOWN = REQUIRED | LISTS
STOP = set(("a an and at by for from in into of on or the to through using with work manage run existing "
            "field quality analyze performance service operations commercial readiness expand coordinate").split())
PAY = re.compile(r"\bUSD annual base salary\s*:\s*\$([\d,]+)\s*(?:to|[-–])\s*\$([\d,]+)", re.I)
MIXED_PAY = re.compile(r"\b(OTE|equity|commission|total compensation|bonus|hourly|CAD|EUR|GBP)\b", re.I)
DEGREE = r"\b(?:bachelor|master)(?:['’]s)?\b|\b(?:associate|baccalaureate|college|university|doctoral|law) degree\b"
CREDENTIAL = r"\b(?:licen[sc]e|certification|certified|credential|bar admission|registration)\b"
VEHICLE = r"\b(?:own|personal|private) (?:car|vehicle|automobile)\b|\baccess to (?:a |an )?(?:car|vehicle|automobile)\b"
SPECIALIST = re.compile(r"\b(?:software (?:engineering|development)|applications development|"
                        r"systems development|network administration|enterprise architecture|"
                        r"solutions architecture|network architecture|IT infrastructure|civil engineering|"
                        r"professional engineer|registered architect|registered nurse|"
                        r"admission to the bar|bar admission|clinical (?:practice|experience))\b", re.I)


def load_policy(path=None):
    path = path or (OVERRIDE if OVERRIDE.exists() else DEFAULT)
    with path.open(encoding="utf-8-sig") as stream:
        policy = json.load(stream)
    if not isinstance(policy, dict) or not REQUIRED <= policy.keys() or policy.keys() - KNOWN:
        raise ValueError("missing or unknown screening policy fields")
    for key in LISTS & policy.keys():
        value = policy[key]
        if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
            raise ValueError(f"invalid list: {key}")
    for key in FLAGS:
        if type(policy[key]) is not bool:
            raise ValueError(f"invalid boolean: {key}")
    for key in ("version", "home"):
        if not isinstance(policy[key], str) or not policy[key].strip():
            raise ValueError(f"invalid string: {key}")
    floor = policy["annual_base_floor_usd"]
    if floor is not None and (type(floor) not in (int, float) or not 0 < floor <= 10**8):
        raise ValueError("invalid annual USD base floor")
    evidence = policy["evidence"]
    if not isinstance(evidence, dict) or set(evidence) != {"E1", "E2", "E3", "E4", "E5"} or not all(
        isinstance(value, str) and value.strip() for value in evidence.values()
    ):
        raise ValueError("policy needs capability text for E1–E5")
    if policy["auto_reject_enabled"] or policy["semantic_enabled"]:
        raise ValueError("automatic rejection and semantic ranking are not supported in this milestone")
    return policy


def _words(text):
    return Counter(word.removesuffix("s") if len(word) > 4 and not word.endswith("ss") else word
                   for word in re.findall(r"[a-z]{3,}", text.lower()) if word not in STOP)


def rank(record, evidence):
    title = _words(record["title"])
    duties = _words(record.get("description") or "")
    components = {}
    for key, text in sorted(evidence.items()):
        terms = _words(text)
        components[key] = {
            "title": 3 * len(terms.keys() & title.keys()),
            "responsibilities": sum(min(duties[t], 2) for t in terms),
        }
    return {"mode": "lexical_only", "components": components,
            "score": sum(sum(part.values()) for part in components.values()),
            "evidence_ids": sorted((key for key, part in components.items() if sum(part.values())),
                                   key=lambda key: (-sum(components[key].values()), key))}


def _contains_exact(value, options):
    return value.strip().casefold() in {item.strip().casefold() for item in options}


def _sector_geography(record):
    location = record.get("location") or ""
    local = re.search(r"\b(?:New York City|New York,?\s+NY|NYC|Brooklyn|Manhattan|Queens|Bronx|Staten Island)\b|,\s*NY\b",
                      location, re.I)
    nationwide = re.search(r"\b(?:USA|United States|Anywhere)\b", location, re.I)
    return bool(local or (record.get("workplace") == "remote" and nationwide))


def assess(record, policy, *, compensation_neutral=True):
    reasons = []

    def add(code, field, span=None, *, level="review"):
        reasons.append({"code": code, "field": field, "span": span[:300] if span else None, "level": level})

    description = record.get("description") or ""
    requirements = record.get("requirements") or ""
    original_description = description
    if compensation_neutral:
        from discovery.vacancy_evidence import professional_blocks_only

        description = " ".join(part for _, _, part in professional_blocks_only([("description", "", description)]))
        requirements = " ".join(part for _, _, part in professional_blocks_only([("requirements", "", requirements)]))
    location = record.get("location") or ""
    if _contains_exact(record["agency"], policy["excluded_employers"]):
        add("employer_excluded", "agency", record["agency"], level="conflict")
    if _contains_exact(record["title"], policy.get("excluded_occupations", [])):
        add("occupation_excluded", "title", record["title"], level="conflict")
    eligibility = record.get("posting_type") or ("External" if record.get("source") == "nyc_open_data" else "")
    if eligibility.casefold() == "internal":
        add("internal_only", "posting_type", eligibility, level="conflict")
    elif eligibility.casefold() != "external":
        add("eligibility_unknown", "posting_type")
    else:
        add("external_posting", "posting_type", eligibility, level="evidence")
    denied = re.search(r"\b(?:NY|New York)\s+(?:residents?\s+)?(?:are\s+)?(?:excluded|ineligible|not eligible)\b", description, re.I)
    remote_ny = re.search(r"\bremote\b[^.\n;]{0,80}\b(?:open to|available to) (?:NY|New York) residents\b", description, re.I)
    mixed_location = bool(re.search(r"[;|/\n]|\b(?:outside|international|multiple locations)\b", location, re.I))
    if denied:
        add("ny_remote_excluded", "description", denied.group(), level="conflict")
    elif remote_ny and not mixed_location:
        add("remote_ny_explicit", "description", remote_ny.group(), level="evidence")
    elif not mixed_location and location and _contains_exact(location, policy.get("verified_transit_locations", [])):
        add("transit_verified_by_policy", "location", location, level="evidence")
    else:
        add("mixed_location_review" if mixed_location else "transit_unverified", "location", location)

    explicit_types = re.findall(r"\b(?:full[- ]time|part[- ]time)\b(?=\s+(?:position|role|job|appointment)\b)", description, re.I)
    types = {item.lower().replace(" ", "-") for item in explicit_types}
    structured = record.get("employment_type")
    if structured in ("full-time", "part-time"):
        types.add(structured)
    if len(types) != 1:
        add("employment_type_unverified", "description")
    else:
        kind = next(iter(types))
        allowed = policy.get("allowed_employment_types", [])
        add("employment_type_conflict" if allowed and not _contains_exact(kind, allowed) else "employment_type_reported",
            "employment_type" if structured else "description", structured or explicit_types[0],
            level="conflict" if allowed and not _contains_exact(kind, allowed) else "evidence")

    if not requirements.strip():
        add("requirements_missing", "requirements")
    else:
        add("minimum_qualifications_review", "requirements", requirements)
    for field, text in (("requirements", requirements), ("description", description)):
        alternative = re.search(
            r"(?:;\s*or\s+\d+[.)]|\beducation and/or experience\b[^.]{0,70}\bequivalent\b)",
            text, re.I,
        )
        for span in re.split(r"[\n;]+|(?<=[.!?])\s+", text):
            if not span.strip():
                continue
            negated = re.search(r"\b(?:no|not)\b[^.;]{0,70}\b(?:required|necessary)\b", span, re.I)
            preferred = re.search(r"\b(?:preferred|desirable|a plus)\b", span, re.I)
            required = field == "requirements" or re.search(r"\b(?:must|required|mandatory|minimum)\b", span, re.I)
            if required and not (preferred or negated) and (specialism := SPECIALIST.search(span)):
                add("specialist_experience_review", field, span[:210] + " [match: " + specialism.group() + "]")
            if required and not (preferred or negated) and re.search(
                r"\b(?:must be (?:a )?(?:student|enrolled|matriculated)|student matriculated)\b", span, re.I
            ):
                add("student_eligibility_review", field, span)
            if re.search(DEGREE, span, re.I):
                if re.search(r"\b(?:equivalent|substitut\w*)\b", span, re.I) or (
                    alternative and re.search(r"\b(?:high school|education and/or experience)\b", text, re.I)
                ):
                    add("degree_equivalent_review", field,
                        f"{span[:220]} [alternative marker: {alternative.group()}]" if alternative else span)
                elif alternative:
                    add("degree_routes_review", field, span)
                elif negated or preferred or not required:
                    add("degree_context_review", field, span)
                else:
                    add("degree_required", field, span)
            if re.search(CREDENTIAL, span, re.I):
                obtainable = re.search(r"\b(?:within|obtain|eligible for)\b", span, re.I)
                code = ("credential_obtainable_review" if obtainable else
                        "credential_required" if required and not (preferred or negated) else "credential_context_review")
                add(code, field, span)
            if re.search(VEHICLE, span, re.I) and required and not (negated or preferred):
                add("vehicle_required", field, span,
                    level="review" if policy["personal_vehicle_available"] else "conflict")
            elif re.search(r"\b(?:driving|drive|travel)\b", span, re.I) and required and not (negated or preferred):
                add("travel_or_driving_review", field, span)

    raw = {key: record.get(key) for key in ("salary_from", "salary_to", "salary_frequency")}
    if not compensation_neutral:
        pays = list(PAY.finditer(description))
        floor = policy["annual_base_floor_usd"]
        stated = " / ".join(str(value) for value in raw.values() if value)
        if len(pays) == 1 and not mixed_location and not MIXED_PAY.search(description):
            match = pays[0]
            low, high = (int(value.replace(",", "")) for value in match.groups())
            if not 0 < low <= high:
                add("pay_not_comparable", "description", match.group())
            elif floor is not None and high < floor:
                add("pay_below_floor", "description", match.group(), level="conflict")
            elif floor is not None and low < floor:
                add("pay_overlaps_floor", "description", match.group())
            else:
                add("pay_floor_unset" if floor is None else "pay_range_meets_floor", "description", match.group(), level="evidence")
        else:
            add("pay_not_comparable" if stated or pays else "pay_unknown", "salary_fields", stated)
            currency = record.get("salary_currency")
            annual_usd = currency == "USD" or (not currency and record.get("source") == "nyc_open_data")
            if floor is not None and raw["salary_frequency"] == "Annual" and annual_usd and not mixed_location:
                try:
                    low, high = (Decimal(raw[key] or "") for key in ("salary_from", "salary_to"))
                    if low.is_finite() and high.is_finite() and 0 < low <= high:
                        code = ("proposed_annual_below_floor" if high < floor else
                                "proposed_annual_overlaps_floor" if low < floor else
                                "proposed_annual_at_or_above_floor")
                        clearly_below = (record.get("source") in ("jobicy", "lever") and
                                         record.get("salary_currency") == "USD" and high < floor)
                        add("advertised_annual_below_floor" if clearly_below else code, "salary_fields", stated,
                            level="conflict" if clearly_below else "review")
                except InvalidOperation:
                    pass
    reasons = list({(r["code"], r["field"], r["span"]): r for r in reasons}.values())
    levels = {reason["level"] for reason in reasons}
    outcome = "conflict" if "conflict" in levels else "review" if "review" in levels else "explorable"
    ranking = rank(record | {"description": description}, policy["evidence"])
    codes = {reason["code"] for reason in reasons}
    penalties = {"specialist_experience_review": 8, "student_eligibility_review": 6,
                 "proposed_annual_below_floor": 4}
    ranking["review_penalties"] = {code: value for code, value in penalties.items() if code in codes}
    ranking["score"] -= sum(ranking["review_penalties"].values())
    job_id = record["job_id"]
    source_record_url = None
    if record.get("source") == "nyc_open_data" and re.fullmatch(r"[0-9]{1,24}", job_id):
        source_record_url = "https://data.cityofnewyork.us/resource/kpav-sd4t.json?" + urlencode(
            {"job_id": job_id, "posting_type": "External", "$limit": 1})
    reported_compensation = {}
    if compensation_neutral:
        from discovery.vacancy_evidence import compensation

        reported_compensation["compensation"] = compensation([("description", "", original_description)], {})
    return {
        **reported_compensation,
        **{key: record.get(key) for key in ("job_id", "source", "source_url", "agency", "title",
                                           "location", "employment_type", "career_level", "first_seen", "last_seen")},
        "outcome": outcome, "reasons": reasons, "salary_reported": raw,
        "source_record_url": source_record_url, "attribution": record.get("attribution"),
        "ownership_url": record.get("ownership_url"), "workplace": record.get("workplace"),
        "published_at": record.get("published_at"),
        "salary_currency": record.get("salary_currency"),
        "policy_version": policy["version"], "reconciliation": "unreconciled",
        "ranking": ranking,
    }


def export_screen(database, output, policy, *, context=None, sector=False):
    if output.exists():
        raise ValueError("screen output already exists; choose a new directory")
    uri = database.resolve().as_uri() + "?mode=ro"
    if context is not None:
        policy = policy | {"evidence": context["bank"]["evidence"],
                           "version": policy["version"] + "+career-bank-1"}
    with closing(sqlite3.connect(uri, uri=True)) as db:
        if sector:
            originals = db.execute("SELECT record, first_seen, last_seen, employer_key FROM sector_jobs").fetchall()
        else:
            originals = db.execute("SELECT record, first_seen, last_seen, NULL FROM nyc_vacancies").fetchall()
    records = []
    for raw, first, last, employer in originals:
        row = assess(json.loads(raw) | {"first_seen": first, "last_seen": last}, policy)
        if sector:
            row["source_employer_id"] = employer
            row["availability"] = "observed_in_feed_not_independently_verified"
        records.append(row)
    if not records:
        raise ValueError("no persisted NYC vacancies to screen")
    records.sort(key=lambda row: (-row["ranking"]["score"], row["source"] or "", row["job_id"]))
    groups = {"explorable": [], "review": [], "conflict": []}
    for row in records:
        if context is not None:
            match = reconcile_role(context["tracker"], row["agency"], row["job_id"], row["source_url"])
            row["tracker_match"] = match
            row["reconciliation"] = "checked_against_local_tracker_exact_keys"
        groups[row["outcome"]].append(row)
    # One preliminary exploration lead per agency; all alternatives remain visible.
    index_by_agency = {}
    alternatives = []
    suppressed_primary = 0
    for row in records:
        if row["outcome"] == "conflict":
            continue
        match = row.get("tracker_match", {})
        if match.get("status") in ("prior_submitted_role", "prior_prepared_role", "prior_rejected_role",
                                   "prior_employer_activity", "ambiguous_employer"):
            suppressed_primary += 1
            if row["outcome"] == "explorable":
                alternatives.append(row)
            continue
        if sector:
            if not _sector_geography(row) or row["ranking"]["score"] <= 0:
                if row["outcome"] == "explorable":
                    alternatives.append(row)
                continue
        agency = match.get("employer_id") or row["agency"].strip().casefold()
        if agency in index_by_agency and row["outcome"] == "explorable":
            alternatives.append(row)
        index_by_agency.setdefault(agency, row)
    index = list(index_by_agency.values())
    if sector:
        alternatives.extend(row for row in index[15:] if row["outcome"] == "explorable")
        index = index[:15]
    summary = {"processed": len(records), "ranked_index": len(index),
               "outcomes": {key: len(rows) for key, rows in groups.items()},
               "reason_counts": dict(Counter(code for row in records for code in
                                             {reason["code"] for reason in row["reasons"]})),
               "policy_version": policy["version"],
               "reconciliation": "checked_against_local_tracker_exact_keys" if context is not None else "unreconciled",
               "annual_base_floor_usd": None,
               "suppressed_from_primary": suppressed_primary,
               "tracker_counts": dict(Counter(row.get("tracker_match", {}).get("status", "not_checked") for row in records)),
               "ranking_mode": "lexical_only"}
    if sector:
        employers = {}
        for row in records:
            match = row.get("tracker_match", {})
            key = match.get("employer_id") or row["source_employer_id"]
            identity = ("known" if match.get("employer_id") else "new_verified_board"
                        if row.get("ownership_url") and match.get("status") == "no_exact_tracker_match"
                        else "unresolved")
            employers[key] = identity
        summary["employer_identity_counts"] = dict(Counter(employers.values()))
        summary["vacancies_by_source"] = dict(Counter(row["source"] for row in records))
        summary["prior_activity_employers"] = len({row["tracker_match"]["employer_id"] or row["source_employer_id"]
                                                   for row in records if row.get("tracker_match", {}).get("status")
                                                   in ("prior_employer_activity", "prior_submitted_role", "prior_prepared_role")})
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".screen-", dir=output.parent) as temporary:
        staging = Path(temporary) / "bundle"
        staging.mkdir()
        for name, rows in {"opportunities": index, "review": sorted(groups["review"] + alternatives,
                           key=lambda row: (-row["ranking"]["score"], row["job_id"])),
                           "conflicts": groups["conflict"]}.items():
            with (staging / f"{name}.jsonl").open("w", encoding="utf-8", newline="\n") as stream:
                for row in rows:
                    stream.write(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n")
        (staging / "summary.json").write_text(json.dumps(summary, sort_keys=True, indent=2) + "\n",
                                              encoding="utf-8")
        staging.rename(output)
    return summary
