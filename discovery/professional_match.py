"""Grounded professional relevance; reviewed analogies never satisfy gates."""
from collections import defaultdict

from discovery.candidate import _require

SCHEMA = "e003-reviewed-relationships-v1"
FIELDS = {"posting_id", "requirement_id", "vacancy_excerpt", "evidence_id", "candidate_excerpt", "relation", "rationale"}


def bind_relationships(document, bundle, decisions):
    if document is None:
        return {}
    _require(isinstance(document, dict) and document.keys() == {
        "schema_version", "corpus_sha256", "profile_version", "relationships"
    }, "reviewed relationships shape")
    _require(document["schema_version"] == SCHEMA and document["corpus_sha256"] == bundle["corpus_sha256"]
             and document["profile_version"] == bundle["versions"]["profile"], "reviewed relationships version binding")
    _require(isinstance(document["relationships"], list), "reviewed relationships list")
    evidence = {row["evidence_id"]: row for row in bundle["profile"]["evidence"]}
    disputed = {ref for flag in bundle["review_flags"] if flag["kind"] == "evidence_conflict" for ref in flag["record_ids"]}
    requirements = {(row["posting_id"], group["requirement_id"]): group for row in decisions for group in row["requirements"]}
    links, seen = defaultdict(list), set()
    for link in document["relationships"]:
        _require(isinstance(link, dict) and link.keys() == FIELDS and all(
            isinstance(value, str) and value.strip() for value in link.values()
        ), "reviewed relationship entry")
        key = link["posting_id"], link["requirement_id"]
        source = requirements.get(key)
        claim = evidence.get(link["evidence_id"])
        _require(source is not None and any(link["vacancy_excerpt"] == ref["excerpt"] for ref in source["evidence"]),
                 "reviewed relationship vacancy excerpt")
        _require(claim is not None and claim["status"] == "confirmed" and claim["limitations"] == []
                 and not bundle["profile"]["limitations"] and link["evidence_id"] not in disputed
                 and claim["claim"] is not None and link["candidate_excerpt"] in claim["claim"],
                 "reviewed relationship candidate excerpt")
        identity = (*key, link["evidence_id"])
        _require(link["relation"] in ("transferable", "adjacent") and identity not in seen, "reviewed relationship type or duplicate")
        seen.add(identity)
        links[key].append(link)
    return links


def professional_match(row, relationships):
    matches = []
    score = 0
    for group in row["requirements"]:
        requirement_id = group["requirement_id"]
        reviewed = relationships.get((row["posting_id"], requirement_id), [])
        if group["verdict"] == "met" and group["modality"] in ("mandatory", "preferred"):
            refs = {ref for path in group["paths"] if path["verdict"] == "met" for ref in path["confirmed_evidence_refs"]}
            if refs:
                matches.append({"requirement_id": requirement_id, "relation": "direct", "evidence_ids": sorted(refs)})
                score += 3
        elif reviewed and group["verdict"] != "unmet":
            # Record every validated mapping, but count the strongest relation only once per requirement.
            relation = "transferable" if any(link["relation"] == "transferable" for link in reviewed) else "adjacent"
            matches.append({"requirement_id": requirement_id, "relation": relation,
                            "evidence_ids": sorted({link["evidence_id"] for link in reviewed}), "reviewed_links": reviewed})
            score += 2 if relation == "transferable" else 1
    kinds = {match["relation"] for match in matches}
    mandatory = [group for group in row["requirements"] if group["modality"] == "mandatory"]
    if row["decision"] == "ineligible":
        classification = "confirmed_conflict"
    elif "direct" in kinds:
        classification = ("strong" if mandatory and all(group["verdict"] == "met" for group in mandatory)
                          and not any(group["modality"] == "unresolved" for group in row["requirements"]) else "direct_partial")
    elif "transferable" in kinds:
        classification = "transferable"
    elif "adjacent" in kinds:
        classification = "adjacent"
    else:
        classification = "insufficient_evidence"
    return {"classification": classification, "score": score, "matches": matches}
