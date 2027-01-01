"""Offline E003 manifest checks; no model, network, or private inputs."""
import argparse
import hashlib
import json
import sys
from pathlib import Path

STATES = {"qualified", "conditional", "exploratory", "ineligible", "suppressed", "unassessed"}
RELEASE_CHECKS = ("listing", "application_route", "mandatory", "geography", "compensation", "history")
FORBIDDEN_CORPUS_KEYS = {
    "candidate_id", "profile_id", "career_bank", "candidate_profile", "candidate_evidence",
    "search_policy", "salary_floor", "application_history", "candidate_score", "candidate_decision",
}

def digest(corpus):
    return hashlib.sha256(json.dumps(corpus, sort_keys=True, ensure_ascii=False,
                                      separators=(",", ":"), allow_nan=False).encode()).hexdigest()

def keys(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from keys(item)

def indexed(rows, key):
    index = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get(key), str) or not row[key].strip():
            raise ValueError(f"missing or invalid {key}")
        if row[key] in index:
            raise ValueError(f"duplicate {key}: {row[key]}")
        index[row[key]] = row
    return index

def check(corpus, runs, expect_different=False):
    if corpus.get("schema_version") != "e003-corpus-v1":
        raise ValueError("unsupported corpus schema")
    forbidden = FORBIDDEN_CORPUS_KEYS.intersection(keys(corpus))
    if forbidden:
        raise ValueError(f"profile fields in discovery corpus: {sorted(forbidden)}")
    if not isinstance(corpus.get("postings"), list) or not corpus["postings"]:
        raise ValueError("expected nonempty posting corpus")
    postings = indexed(corpus["postings"], "posting_id")
    for p in postings.values():
        if not all(isinstance(p.get(k), str) and p[k].strip() for k in
                   ("employer_id", "source_url", "content_hash")):
            raise ValueError(f"incomplete posting provenance: {p['posting_id']}")
    expected = digest(corpus)
    profiles, signatures = set(), set()
    counts = []
    if len(runs) < 3:
        raise ValueError("provide at least three distinct profile runs")
    for run in runs:
        if run.get("schema_version") != "e003-assessment-v1":
            raise ValueError("unsupported assessment schema")
        profile = run.get("profile_id")
        if not isinstance(profile, str) or not profile.strip() or profile in profiles:
            raise ValueError("missing or duplicate profile ID")
        profiles.add(profile)
        for k in ("profile_version", "policy_version", "history_version"):
            if not isinstance(run.get(k), str) or not run[k].strip():
                raise ValueError(f"missing {k}: {profile}")
        if run.get("corpus_sha256") != expected:
            raise ValueError(f"corpus changed or mismatched: {profile}")
        evidence = run.get("confirmed_evidence_ids")
        if not isinstance(evidence, list) or not all(isinstance(e, str) and e.strip() for e in evidence):
            raise ValueError(f"invalid confirmed evidence IDs: {profile}")
        if len(set(evidence)) != len(evidence):
            raise ValueError(f"duplicate confirmed evidence IDs: {profile}")
        decisions = indexed(run.get("decisions", []), "posting_id")
        if decisions.keys() != postings.keys():
            raise ValueError(f"missing or extra posting decisions: {profile}")
        primary_employers = set()
        profile_counts = {state: 0 for state in sorted(STATES)}
        for pid, row in decisions.items():
            state = row.get("decision")
            if state not in STATES:
                raise ValueError(f"invalid decision: {profile}/{pid}")
            if row.get("employer_id") != postings[pid]["employer_id"]:
                raise ValueError(f"employer identity mismatch: {profile}/{pid}")
            if not isinstance(row.get("reasons"), list) or not row["reasons"] or not all(
                isinstance(reason, str) and reason.strip() for reason in row["reasons"]
            ):
                raise ValueError(f"missing decision rationale: {profile}/{pid}")
            refs = row.get("confirmed_evidence_refs", [])
            if not isinstance(refs, list) or not all(isinstance(e, str) and e in evidence for e in refs):
                raise ValueError(f"unsupported evidence reference: {profile}/{pid}")
            if type(row.get("primary")) is not bool:
                raise ValueError(f"missing primary flag: {profile}/{pid}")
            if row["primary"]:
                employer = row["employer_id"]
                if employer in primary_employers:
                    raise ValueError(f"multiple primaries for employer: {profile}/{employer}")
                primary_employers.add(employer)
                if state in {"suppressed", "ineligible", "unassessed"}:
                    raise ValueError(f"blocked record selected as primary: {profile}/{pid}")
            if run.get("mode") == "offline_screening" and (
                state == "qualified" or row.get("verification_refs")
                or any(status == "verified" for status in (row.get("release_checks") or {}).values())
            ):
                raise ValueError("offline screening cannot attest independent release")
            if state == "qualified":
                checks = row.get("release_checks")
                if not isinstance(checks, dict) or any(checks.get(k) != "verified" for k in RELEASE_CHECKS):
                    raise ValueError(f"unsupported release: {profile}/{pid}")
                proof = row.get("verification_refs")
                if not isinstance(proof, dict) or any(
                    not isinstance(proof.get(k), str) or not proof[k].strip() for k in RELEASE_CHECKS
                ):
                    raise ValueError(f"missing release evidence references: {profile}/{pid}")
                if row.get("blocking_questions") != []:
                    raise ValueError(f"qualified with unresolved blockers: {profile}/{pid}")
            profile_counts[state] += 1
        signatures.add(tuple((pid, decisions[pid]["decision"]) for pid in sorted(postings)))
        counts.append({"profile_id": profile, "counts": profile_counts})
    if expect_different and len(signatures) != len(profiles):
        raise ValueError("synthetic profile-swap fixture expected distinct decision signatures")
    return {"result": "manifest_contract_pass", "corpus_sha256": expected,
            "postings": len(postings), "profiles": counts,
            "limitations": "Structural consistency only; evidence truth, ingestion independence, "
                           "ranking quality and live status need separate verification."}

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--runs", type=Path, nargs="+", required=True)
    parser.add_argument("--expect-different-decisions", action="store_true")
    args = parser.parse_args()
    try:
        corpus = json.loads(args.corpus.read_text(encoding="utf-8-sig"))
        runs = [json.loads(p.read_text(encoding="utf-8-sig")) for p in args.runs]
        print(json.dumps(check(corpus, runs, args.expect_different_decisions), indent=2))
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as error:
        print(f"FAIL: {error}", file=sys.stderr)
        return 2
    return 0

if __name__ == "__main__":
    sys.exit(main())
