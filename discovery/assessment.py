"""G3 offline assessment: one auditable screening decision per frozen vacancy."""
import json
from collections import Counter, defaultdict
from pathlib import Path

from discovery.assessment_rules import (assess_geography, assess_operational, assess_pay,
                                        assess_requirements, evidence_facts)
from discovery.candidate import CORPUS_LIMIT, _decode, _read_bytes, _require, build_snapshot
from discovery.corpus import _encoded, _sha, write_frozen_bytes
from discovery.professional_match import bind_relationships, professional_match
from discovery.vacancy_evidence import blocks, cite, compensation, normalized, operational, professional_blocks_only, requirements

ASSESSMENT_VERSION = "offline-rules-v3"
BUNDLE_LIMIT = 64 * 1024 * 1024


def _validated(corpus_bytes, bundle):
    _require(isinstance(bundle, dict) and bundle.get("schema_version") == "e003-candidate-inputs-v1", "G2 bundle")
    digest = _sha(corpus_bytes)
    _require(bundle.get("corpus_sha256") == digest, "G1 corpus digest mismatch")
    _require(all(isinstance(bundle.get(key), dict) for key in ("profile", "policy", "history")), "G2 input documents")
    expected = build_snapshot(corpus_bytes, bundle["profile"], bundle["policy"], bundle["history"])
    _require(bundle.get("versions") == expected["versions"], "G2 input version mismatch")
    _require(bundle.get("review_flags") == expected["review_flags"], "G2 review flags mismatch")
    if "source_sha256" in bundle:
        receipts = bundle["source_sha256"]
        _require(isinstance(receipts, dict) and receipts.get("corpus") == digest, "G2 corpus source digest mismatch")
    return _decode(corpus_bytes, "corpus"), expected


def _check(verdict, evidence=(), **fields):
    return {"verdict": verdict, "evidence": list(evidence), **fields}


def _latest_controls(rows):
    if rows and all(row["date"] is not None for row in rows):
        newest = max(row["date"] for row in rows)
        return [row for row in rows if row["date"] == newest]
    return rows


def _history(row, history, events, controls, flags, employer_flags):
    events = events.get(row["posting_id"], [])
    controls = controls.get(row["employer_id"], [])
    vacancy_refs = sorted(event["event_id"] for event in events)
    employer_refs = sorted(control["control_id"] for control in controls)
    exact = all(event["employer_id"] in (None, row["employer_id"]) for event in events)
    statuses = {control["status"] for control in _latest_controls(controls)}
    if statuses == {"suppress"}:
        status, reason = "suppressed", "explicit_employer_control"
    elif exact and "vacancy_history_conflict" not in flags and any(event["status"] == "submitted" for event in events):
        status, reason = "suppressed", "prior_submitted_vacancy"
    elif len(statuses) > 1 or "unknown" in statuses or flags or not exact:
        status, reason = "unknown", "history_conflict_or_unknown"
    elif any(event["status"] in ("prepared", "rejected", "withdrawn", "unknown") for event in events):
        status, reason = "unknown", "prior_vacancy_history_requires_review"
    elif (history["coverage"] != "complete" or employer_flags
          or row.get("employer_identity", {}).get("basis") in (None, "unresolved")):
        status, reason = "unknown", "unreconciled_history"
    else:
        status, reason = "met", "no_block_in_supplied_complete_history"
    return _check(status, [cite("posting_id", row["posting_id"]), cite("employer_id", row["employer_id"])],
                  reason=reason, coverage=history["coverage"], vacancy_event_refs=vacancy_refs,
                  employer_control_refs=employer_refs, employer_identity_flags=sorted(employer_flags))


def _posting_trace(posting):
    return {"posting_id": posting["posting_id"], "employer_id": posting["employer_id"],
            "source_url": posting.get("source_url"), "content_hash": posting.get("content_hash"),
            "application_url": posting.get("application_url"), "listing_state": posting.get("listing_state"),
            "primary": False, "confirmed_evidence_refs": [], "requirements": [], "compensation": [],
            "release_checks": {"listing": "unverified", "application_route": "unverified",
                               "mandatory": "unverified", "geography": "unverified",
                               "compensation": "unverified", "history": "unverified"},
            "blocking_questions": ["Verify current vacancy status independently.", "Verify the application route independently."]}


def _evaluate(posting, constraints, candidate_facts, history, *, historical_compensation):
    trace = _posting_trace(posting)
    fields = posting.get("source_fields")
    if not isinstance(fields, dict):
        fields = {}
    source_blocks = blocks(fields)
    if not source_blocks:
        return trace | {"decision": "unassessed", "screening_state": "unassessed", "checks": {"history": history},
                        "reasons": ["vacancy_source_fields_missing"],
                        "blocking_questions": trace["blocking_questions"] + ["Recover the archived source fields."]}

    professional_blocks = source_blocks if historical_compensation else list(professional_blocks_only(source_blocks))
    reqs = assess_requirements(requirements(professional_blocks), candidate_facts)
    components = compensation(source_blocks, fields)
    ops, hints = operational(professional_blocks, fields)
    mandatory = [req for req in reqs if req["modality"] == "mandatory"]
    unresolved = [req for req in reqs if req["modality"] == "unresolved" or
                  req["modality"] == "mandatory" and req["verdict"] == "unknown"]
    mandatory_evidence = [ref for req in reqs if req["modality"] != "preferred" for ref in req["evidence"]]
    mandatory_status = ("unmet" if any(req["verdict"] == "unmet" for req in mandatory)
                        else "unknown" if unresolved or not mandatory else "met")
    employer_policy = constraints["employer_exclusions"]
    excluded = employer_policy["mode"] in ("hard", "preference") and posting["employer_id"] in employer_policy["value"]
    checks = {
        "mandatory": _check(mandatory_status, mandatory_evidence),
        "geography": assess_geography(ops, hints, constraints),

        "history": history,
        "employer_exclusions": _check("unmet" if excluded else "not_applicable",
                                      [cite("employer_id", posting["employer_id"])], policy=employer_policy),
        **assess_operational(ops, constraints),
    }
    if historical_compensation:
        checks["compensation"] = assess_pay(components, constraints["compensation"])

    def applied(check):
        rule = check.get("policy")
        return not isinstance(rule, dict) or rule.get("mode") != "preference"

    hard = sorted(name for name, check in checks.items() if check["verdict"] == "unmet" and applied(check))
    unknown = sorted(name for name, check in checks.items() if
                     check["verdict"] in ("unknown", "negotiation_needed") and applied(check))
    trace["blocking_questions"] += [
        f"Resolve {name.replace('_', ' ')} against the cited source and candidate inputs." for name in unknown
    ]
    trace["blocking_questions"] += [
        f"Confirm the modality or evidence for requirement {req['requirement_id']}." for req in unresolved
    ]
    if history["verdict"] == "suppressed" or "employer_exclusions" in hard:
        decision, state = "suppressed", "suppressed"
        reasons = [history["reason"] if history["verdict"] == "suppressed" else "explicit_policy_employer_exclusion"]
    elif hard:
        decision, state, reasons = "ineligible", "excluded", [f"{name}_unmet" for name in hard]
    elif unknown:
        decision, state, reasons = "conditional", "needs_review", [f"{name}_unresolved" for name in unknown]
    else:
        decision, state, reasons = "conditional", "cleared", ["offline_screening_cleared_live_verification_required"]

    used = {ref for req in reqs for path in req["paths"] for ref in path["confirmed_evidence_refs"]}
    return trace | {"decision": decision, "screening_state": state, "reasons": reasons, "checks": checks,
                    "requirements": reqs, "compensation": components, "confirmed_evidence_refs": sorted(used),
                    "preference_gaps": sorted(name for name, check in checks.items()
                                              if not applied(check) and check["verdict"] != "met"),
                    "unresolved_check_count": len(unknown)}


def _alternatives(rows, mode, eligible_employers, *, rank_professionally):
    groups = defaultdict(list)
    for row in rows:
        groups[row["employer_id"]].append(row)
    retained = sorted(
        (row for row in rows if row["decision"] == "conditional"),
        key=lambda row: (row["screening_state"] != "cleared", row["unresolved_check_count"],
                         -row["professional_match"]["score"] if rank_professionally else 0,
                         -sum(req["modality"] == "preferred" and req["verdict"] == "met"
                              for req in row["requirements"]),
                         len(row["preference_gaps"]), row["posting_id"]),
    )
    selected = set()
    for index, row in enumerate(retained, 1):
        row["review_rank"] = index
        employer = row["employer_id"]
        if mode == "one_primary" and employer in eligible_employers and employer not in selected:
            row["primary"] = True
            selected.add(employer)
    for row in rows:
        row.setdefault("review_rank", None)
        row["alternative_group"] = row["employer_id"]
    return {employer: [row["posting_id"] for row in alternatives] for employer, alternatives in groups.items()}


def assess_corpus(corpus_bytes, bundle, *, relationships=None, rank_professionally=True, historical_compensation=False):
    corpus, frozen = _validated(corpus_bytes, bundle)
    policy = frozen["policy"]["constraints"]
    profile, history = frozen["profile"], frozen["history"]
    facts = evidence_facts(profile, frozen["review_flags"])
    events, controls, posting_flags, employer_flags = (defaultdict(list) for _ in range(4))
    for event in history["events"]:
        events[event["posting_id"]].append(event)
    for control in history["employer_controls"]:
        controls[control["employer_id"]].append(control)
    for flag in frozen["review_flags"]:
        if flag["kind"] in ("posting_employer_mismatch", "vacancy_history_conflict"):
            posting_flags[flag["target"]].append(flag["kind"])
        elif flag["kind"] == "ambiguous_employer_label":
            for employer in flag["employer_ids"]:
                employer_flags[employer].append(flag["kind"])
    for flag in corpus.get("employer_ambiguities", []):
        for employer in flag["employer_ids"]:
            employer_flags[employer].append(flag["reason"])
    unresolved_labels = {normalized(row["employer_label"]) for row in history["events"]
                         if row["posting_id"] is None and row["employer_label"]}
    decisions = []
    for posting in corpus["postings"]:
        flags = list(employer_flags[posting["employer_id"]])
        if normalized(posting.get("employer_name") or "") in unresolved_labels:
            flags.append("unlinked_history_label_requires_review")
        decision = _history(posting, history, events, controls, posting_flags[posting["posting_id"]],
                            flags)
        decisions.append(_evaluate(posting, policy, facts, decision, historical_compensation=historical_compensation))
    links = bind_relationships(relationships, frozen, decisions)
    if not historical_compensation:
        for row in decisions:
            row["professional_match"] = professional_match(row, links)
    dedup = policy["employer_deduplication"]
    alternatives = _alternatives(decisions, dedup["value"], {
        posting["employer_id"] for posting in corpus["postings"]
        if posting.get("employer_identity", {}).get("basis") not in (None, "unresolved")
    }, rank_professionally=rank_professionally and not historical_compensation)
    versions = frozen["versions"]
    listing_counts = Counter(row["decision"] for row in decisions)
    screening_counts = Counter(row["screening_state"] for row in decisions)
    result = {"schema_version": "e003-assessment-v1", "assessment_version": "offline-rules-v2" if historical_compensation else ASSESSMENT_VERSION,
            "mode": "offline_screening", "profile_id": profile["profile_id"],
            "profile_version": versions["profile"], "policy_version": versions["policy"],
            "history_version": versions["history"], "corpus_sha256": frozen["corpus_sha256"],
            "confirmed_evidence_ids": sorted(row["evidence_id"] for row in profile["evidence"] if row["status"] == "confirmed"),
            "decision_counts": dict(listing_counts), "screening_counts": dict(screening_counts),
            "employer_deduplication": dedup, "employer_alternatives": alternatives, "decisions": decisions}
    if not historical_compensation:
        result["matching_configuration"] = {"compensation": "descriptive_only", "professional_order": rank_professionally,
                                            "reviewed_relationships_sha256": _sha(_encoded(relationships)) if relationships is not None else None}
    return result


def export_assessment(corpus_path, profile_path, output, *, relationships_path=None):
    private = Path.cwd() / "private"
    target = output.resolve()
    _require(target.is_relative_to(private) and target != private, "output location (use private/)")
    corpus = _read_bytes(corpus_path, CORPUS_LIMIT, "corpus")
    bundle = _read_bytes(profile_path, BUNDLE_LIMIT, "candidate snapshot")
    relationships = (_read_bytes(relationships_path, BUNDLE_LIMIT, "reviewed relationships")
                     if relationships_path is not None else None)
    assessment = assess_corpus(corpus, _decode(bundle, "candidate snapshot"),
                               relationships=_decode(relationships, "reviewed relationships") if relationships is not None else None)
    if relationships_path is not None:
        _require(relationships == _read_bytes(relationships_path, BUNDLE_LIMIT, "reviewed relationships"),
                 "reviewed relationships changed during assessment")
    _require(corpus == _read_bytes(corpus_path, CORPUS_LIMIT, "corpus")
             and bundle == _read_bytes(profile_path, BUNDLE_LIMIT, "candidate snapshot"), "input changed during assessment")
    write_frozen_bytes(target, _encoded(assessment))
    return {key: assessment[key] for key in ("corpus_sha256", "decision_counts", "screening_counts")}
