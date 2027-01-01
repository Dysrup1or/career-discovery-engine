"""Deterministic G3 evaluations over extracted facts and validated, local inputs."""
import re
from decimal import Decimal

from discovery.vacancy_evidence import normalized


def verdict_all(verdicts):
    return "unmet" if "unmet" in verdicts else "unknown" if "unknown" in verdicts else "met"


def evidence_facts(profile, review_flags):
    contested = {key for flag in review_flags if flag["kind"] == "evidence_conflict" for key in flag["record_ids"]}
    facts = {}
    for row in profile["evidence"]:
        claim = row["claim"] or ""
        if match := re.fullmatch(r"Experience:\s*([^=\n]+)=\s*(\d{1,2}) years?", claim, re.I):
            kind, value = "experience", int(match[2])
        elif match := re.fullmatch(r"Credential:\s*([^=\n]+)=\s*(held|not held)", claim, re.I):
            kind, value = "credential", match[2].casefold() == "held"
        else:
            continue
        usable = (row["status"] == "confirmed" and row["limitations"] == []
                  and profile["limitations"] in (None, []) and row["evidence_id"] not in contested)
        facts.setdefault((kind, normalized(match[1])), []).append({
            "evidence_id": row["evidence_id"], "value": value, "usable": usable, "status": row["status"],
            "contested": row["evidence_id"] in contested,
        })
    return facts


def _condition(atom, facts):
    related = facts.get((atom["kind"], atom["term"]), [])
    usable = [row for row in related if row["usable"]]
    distinct = {row["value"] for row in usable}
    disputed = (len({row["value"] for row in related}) > 1
                or any(row["contested"] or row["status"] == "disputed" for row in related))
    result = "unknown"
    if len(distinct) == 1 and not disputed:
        value = next(iter(distinct))
        if atom["kind"] == "experience":
            result = "met" if value >= (atom["minimum_years"] or 1) else "unmet"
        else:
            result = "met" if value else "unmet"
    return {**atom, "verdict": result, "candidate_evidence_refs": sorted(row["evidence_id"] for row in related),
            "confirmed_evidence_refs": sorted(row["evidence_id"] for row in usable) if result != "unknown" else []}


def assess_requirements(groups, facts):
    results = []
    for group in groups:
        paths = []
        for path in group["paths"]:
            atoms = [_condition(atom, facts) for atom in path]
            paths.append({"conditions": atoms, "verdict": verdict_all([atom["verdict"] for atom in atoms]),
                          "confirmed_evidence_refs": sorted({ref for atom in atoms for ref in atom["confirmed_evidence_refs"]})})
        variants = {path["verdict"] for path in paths}
        status = "met" if "met" in variants else "unknown" if "unknown" in variants else "unmet"
        if group["modality"] == "unresolved":
            status = "unknown"
        results.append(group | {"paths": paths, "verdict": status})
    return results


def _result(verdict, evidence=(), **fields):
    return {"verdict": verdict, "evidence": list(evidence), **fields}


def assess_pay(components, rule):
    evidence = [row["evidence"] for row in components]
    evidence.extend(row[key] for row in components for key in ("scope_evidence", "label_evidence") if row.get(key))
    if rule["mode"] == "none":
        return _result("not_applicable", evidence, policy=rule)
    if rule["mode"] == "unknown":
        return _result("unknown", evidence, policy=rule)
    floor = rule["value"]
    relevant = [pay for pay in components if pay["status"] == "stated" and pay["basis"] == floor["basis"]
                or pay["status"] == "unresolved" and pay.get("monetary")
                and pay["basis"] in (floor["basis"], "unknown")]
    compatible = [pay for pay in relevant if pay["status"] == "stated"
                  and pay["period"] == floor["period"] and pay["currency"] == floor["currency"]]
    ranges = {(Decimal(pay["low"]), Decimal(pay["high"])) for pay in compatible}
    outcome = "unknown"
    if len(ranges) == 1 and len(compatible) == len(relevant):
        low, high = next(iter(ranges))
        threshold = floor["floor"]
        if low >= threshold:
            outcome = "met"
        elif high < threshold:
            outcome = "unmet"
        elif floor["allow_overlap"] is True:
            outcome = "negotiation_needed"
    return _result(outcome, evidence, policy=rule)


REGION = re.compile(r"[A-Z]{2}(?:-[A-Z0-9]{1,3})?")


def _regions(value):
    values = [part.strip().upper() for part in value.split(",")]
    return values if all(REGION.fullmatch(part) for part in values) else []


def _contained(specific, broad):
    return specific == broad or specific.startswith(broad + "-")


def _region_overlap(a, b):
    return _contained(a, b) or _contained(b, a)


def _declared_regions(entries):
    sets = [_regions(item["value"]) for item in entries]
    return sets[0] if sets and sets[0] and all(set(item) == set(sets[0]) for item in sets) else []


def _relation(candidates, allowed):
    if not candidates or not allowed or not all(_regions(item) == [item] for item in candidates):
        return "unknown"
    if all(any(_contained(item, region) for region in allowed) for item in candidates):
        return "met"
    if not any(_region_overlap(item, region) for item in candidates for region in allowed):
        return "unmet"
    return "unknown"


def _region_policy(rule):
    if rule["mode"] not in ("hard", "preference"):
        return []
    return [str(item).upper() for item in rule["value"]]


def _location(rule, entries):
    if rule["mode"] == "none":
        return "met"
    # Each posting location is an alternative. A broad posting token overlapping a narrower
    # applicant region is not proof that a particular onsite office is actually there.
    options, desired = _declared_regions(entries), _region_policy(rule)
    if not desired or not all(_regions(item) == [item] for item in desired):
        return "unknown"
    if any(_contained(site, region) for site in options for region in desired):
        return "met"
    return "unmet" if options and not any(_region_overlap(site, region) for site in options for region in desired) else "unknown"


def _authorization(entries, rule):
    if not entries:
        return "not_applicable"
    regions = _declared_regions(entries)
    declarations = rule["value"] if rule["mode"] in ("hard", "preference") else []
    outcomes = []
    for region in regions:
        exact = [row["status"] for row in declarations if row["region"].upper() == region]
        broader = [row["status"] for row in declarations if _contained(region, row["region"].upper())]
        candidates = set(exact or broader)
        outcomes.append("met" if candidates == {"authorized"} else "unmet" if candidates == {"not_authorized"} else "unknown")
    return verdict_all(outcomes) if outcomes else "unknown"


def assess_geography(facts, hints, policy):
    wants = policy["locations"]
    residence = policy["residence"]
    where = facts.get("location", [])
    allowed = facts.get("remote_allowed", [])
    excluded = facts.get("remote_excluded", [])
    required = facts.get("residence", [])
    area_policy = _region_policy(residence) if residence["mode"] == "hard" else []
    onsite = _location(wants, where) if where else "not_applicable"
    remote = _relation(area_policy, _declared_regions(allowed)) if allowed else "unknown" if excluded else "not_applicable"
    residence_status = _relation(area_policy, _declared_regions(required)) if required else "not_applicable"
    exclusions = _relation(area_policy, _declared_regions(excluded)) if excluded else "not_applicable"
    if allowed and wants["mode"] == "hard":
        remote = verdict_all([remote, _relation(area_policy, _region_policy(wants))])
    if excluded:
        remote = verdict_all([remote, {"met": "unmet", "unmet": "met", "unknown": "unknown"}[exclusions]])
    auth_facts = facts.get("authorization", [])
    auth = _authorization(auth_facts, policy["work_authorization"])
    # When both modalities appear, do not assume they are interchangeable (could be hybrid).
    site = "unknown" if onsite != "not_applicable" and remote != "not_applicable" else (
        remote if remote != "not_applicable" else onsite if onsite != "not_applicable" else "unknown")
    hard_results = [value for value, mode in (
        (site, "hard" if remote != "not_applicable" else wants["mode"]),
        (residence_status, "hard"), (auth, "hard")) if mode != "preference" and value != "not_applicable"]
    hard = verdict_all(hard_results) if hard_results else "not_applicable"
    if facts.get("unparsed") and hard != "unmet":
        hard = "unknown"
    return _result(hard, [row["evidence"] for row in where + allowed + excluded + required + auth_facts
                          + facts.get("unparsed", [])] + hints,
                   policy={name: policy[name] for name in ("locations", "residence", "work_authorization")},
                   location=onsite, remote=remote, residence=residence_status, authorization=auth)


def _terms(entries):
    return {normalized(entry["value"]) for entry in entries}


def _travel_limit(value):
    if value in ("none", "no travel"):
        return 0
    match = re.fullmatch(r"(?:up to )?(\d{1,3})%", value)
    return int(match[1]) if match and int(match[1]) <= 100 else None


def assess_operational(facts, policy):
    results = {}
    for name in ("travel", "territory", "transit", "vehicle", "employment_types", "schedule", "sectors", "role_families"):
        entries = facts.get(name, [])
        rule = policy["travel" if name == "territory" else name]
        changed = rule["mode"] in ("hard", "preference")
        if name in ("territory", "travel") and changed:
            terms = [normalized(value) for value in rule["value"]]
            terms = [value.removeprefix("territory:").strip() for value in terms if
                     value.startswith("territory:") == (name == "territory")]
            changed = bool(terms)
        if not entries and not changed:
            status = "not_applicable"
        elif not changed:
            status = "unknown" if name in ("travel", "territory", "vehicle") and entries else "not_applicable"
        elif name == "vehicle":
            values = {entry["value"] for entry in entries}
            status = ("met" if values == {False} or values == {True} and rule["value"]
                      else "unmet" if values == {True} else "unknown")
        elif name == "territory":
            status = _relation(_declared_regions(entries), [term.upper() for term in terms])
        elif name == "travel":
            requested = {_travel_limit(term) for term in _terms(entries)}
            available = {_travel_limit(term) for term in terms}
            status = "unknown"
            if len(requested) == len(available) == 1 and None not in requested | available:
                status = "met" if next(iter(requested)) <= next(iter(available)) else "unmet"
        else:
            observed = _terms(entries)
            allowed = {normalized(value) for value in rule["value"]}
            # No inference from different prose; only documented exact tags can prove alignment.
            status = "met" if observed and observed <= allowed else "unknown"
            employment = {"full-time", "part-time", "contract", "temporary", "internship"}
            if name == "employment_types" and len(observed) == 1 and observed <= employment and allowed <= employment:
                status = "met" if observed <= allowed else "unmet"
        results[name] = _result(status, [entry["evidence"] for entry in entries], policy=rule)
    return results
