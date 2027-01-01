"""Independent local audit of offline E003 evidence references, not a release service."""
import argparse
from collections import Counter
from decimal import Decimal
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys


class EvidenceAuditError(ValueError):
    """A failed reference or invariant, safe to describe without evidence text."""


def _require(ok, reason):
    if not ok:
        raise EvidenceAuditError(reason)


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def _digest(raw):
    return sha256(raw).hexdigest()


def _flat(text):
    return " ".join(text.split())


def _key(text):
    return _flat(text).casefold()


class _ArchivedText(HTMLParser):
    """Independent plain-text recovery for citation checks."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = None
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden = tag
        elif tag in {"br", "p", "li", "div", "h1", "h2", "h3", "h4", "section"}:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if self.hidden == tag:
            self.hidden = None
        elif tag in {"br", "p", "li", "div", "h1", "h2", "h3", "h4", "section"}:
            self.parts.append(" ")

    def handle_data(self, data):
        if self.hidden is None:
            self.parts.append(data)


def _cited_value(posting, field):
    if field in {"posting_id", "employer_id"}:
        return posting[field]
    fields = posting["source_fields"]
    if field == "salary*":
        return {key: fields[key] for key in ("salaryMin", "salaryMax", "salaryCurrency", "salaryPeriod")
                if fields.get(key) is not None}
    if section := re.fullmatch(r"lists\[(\d+)\]\.content", field):
        return fields["lists"][int(section[1])]["content"]
    return fields[field]


def _citations(value):
    if isinstance(value, dict):
        if set(value) == {"field", "excerpt"}:
            yield value
        else:
            for entry in value.values():
                yield from _citations(entry)
    elif isinstance(value, list):
        for entry in value:
            yield from _citations(entry)


def _validate_sources(row, posting):
    for citation in _citations(row):
        try:
            raw = _cited_value(posting, citation["field"])
        except (KeyError, TypeError, IndexError, ValueError):
            raise EvidenceAuditError("citation references an unavailable source field") from None
        excerpt = citation["excerpt"]
        if isinstance(raw, str) and isinstance(excerpt, str):
            archived = _ArchivedText()
            archived.feed(raw)
            archived.close()
            _require(bool(_flat(excerpt)) and _flat(excerpt) in (_flat(raw) if "<" not in raw else _flat("".join(archived.parts))),
                     "excerpt absent from cited archive field")
        else:
            _require(raw == excerpt, "structured excerpt differs from archive")


def _index(rows, id_key):
    index = {row[id_key]: row for row in rows}
    _require(len(index) == len(rows), "duplicate record identity")
    return index


def _fact_usable(item, profile, peers):
    claim = _key(item.get("claim") or "")
    group = [other for other in peers if other["claim_key"] == item["claim_key"]]
    return (item["status"] == "confirmed" and item["limitations"] == [] and not profile["limitations"]
            and all(other["status"] != "disputed" and _key(other.get("claim") or "") in ("", claim)
                    for other in group))


def _fact_result(atom, item):
    prefix, colon, claim = (item.get("claim") or "").partition(":")
    term, equality, value = claim.partition("=")
    if not colon or not equality or _key(prefix) != atom["kind"] or _key(term) != atom["term"]:
        return None
    if atom["kind"] == "credential" and _key(value) in {"held", "not held"}:
        return "met" if _key(value) == "held" else "unmet"
    if atom["kind"] == "experience" and (years := re.fullmatch(r"(\d{1,2}) years?", _key(value))):
        return "met" if int(years[1]) >= (atom["minimum_years"] or 1) else "unmet"
    return None


def _requirements(row, profile):
    evidence = _index(profile["evidence"], "evidence_id")
    all_refs, seen = set(), set()
    for group in row["requirements"]:
        _require(group["requirement_id"] not in seen, "duplicate requirement identity")
        seen.add(group["requirement_id"])
        path_statuses = []
        for path in group["paths"]:
            refs, statuses = set(), []
            for atom in path["conditions"]:
                supporting = set(atom["confirmed_evidence_refs"])
                related = set(atom["candidate_evidence_refs"])
                _require(supporting <= related <= evidence.keys(), "unsupported candidate reference")
                if supporting:
                    term = atom["term"]
                    minimum = atom.get("minimum_years")
                    excerpt = _key(" ".join(source["excerpt"] for source in group["evidence"]))
                    # The compact degree branch explicitly inherits the earlier named domain.
                    normalized_term = term.removesuffix(" degree")
                    inherited = term.startswith("relevant degree in ") and "relevant degree" in excerpt and term[19:] in excerpt
                    _require(inherited or normalized_term in excerpt, "candidate claim term absent from requirement excerpt")
                    if minimum is not None:
                        _require(re.search(rf"\b{minimum}\+?\s+years?\b", excerpt), "minimum years absent from excerpt")
                for ref in supporting:
                    _require(_fact_usable(evidence[ref], profile, evidence.values()), "unconfirmed or conflicting candidate reference")
                    expected = _fact_result(atom, evidence[ref])
                    _require(expected is not None and expected == atom["verdict"], "candidate evidence does not support the interpreted condition")
                if atom["verdict"] != "unknown":
                    _require(bool(supporting), "determinate requirement has no supporting claim")
                    opposing = {_fact_result(atom, entry) for entry in evidence.values()
                                if entry["status"] in {"confirmed", "disputed"}}
                    _require(not ({"met", "unmet"} <= opposing), "opposing candidate claims cannot clear a condition")
                refs.update(supporting)
                statuses.append(atom["verdict"])
            _require(statuses and set(path["confirmed_evidence_refs"]) == refs, "path reference rollup mismatch")
            expected = "unmet" if "unmet" in statuses else "unknown" if "unknown" in statuses else "met"
            _require(path["verdict"] == expected, "AND-path verdict mismatch")
            path_statuses.append(expected)
            all_refs.update(refs)
        expected = ("unknown" if group["modality"] == "unresolved" else "met" if "met" in path_statuses
                    else "unknown" if "unknown" in path_statuses else "unmet")
        _require(path_statuses and group["verdict"] == expected, "OR-group verdict mismatch")
    _require(set(row["confirmed_evidence_refs"]) == all_refs, "assessment reference rollup mismatch")


def _professional_match(row, profile):
    match = row.get("professional_match")
    if match is None:
        return
    groups = _index(row["requirements"], "requirement_id")
    evidence = _index(profile["evidence"], "evidence_id")
    score = 0
    for entry in _index(match["matches"], "requirement_id").values():
        group = groups[entry["requirement_id"]]
        relation = entry["relation"]
        if relation == "direct":
            refs = {ref for path in group["paths"] if path["verdict"] == "met" for ref in path["confirmed_evidence_refs"]}
            _require(group["verdict"] == "met" and bool(refs) and set(entry["evidence_ids"]) == refs,
                     "unsupported direct professional match")
            score += 3
            continue
        kinds, refs = set(), set()
        for link in entry["reviewed_links"]:
            source = evidence[link["evidence_id"]]
            _require(link["posting_id"] == row["posting_id"] and link["requirement_id"] == group["requirement_id"]
                     and link["vacancy_excerpt"] in {citation["excerpt"] for citation in group["evidence"]}
                     and bool(link["candidate_excerpt"]) and link["candidate_excerpt"] in (source["claim"] or "")
                     and _fact_usable(source, profile, evidence.values())
                     and link["relation"] in ("transferable", "adjacent") and bool(link["rationale"].strip()),
                     "unsupported reviewed professional relationship")
            refs.add(link["evidence_id"])
            kinds.add(link["relation"])
        _require(bool(refs) and group["verdict"] != "unmet" and refs == set(entry["evidence_ids"])
                 and relation == ("transferable" if "transferable" in kinds else "adjacent"),
                 "reviewed professional score is not grounded")
        score += 2 if relation == "transferable" else 1
    _require(match["score"] == score, "professional score rollup mismatch")

def _pay_label(text):
    text = _key(text)
    direct = re.match(r"(?:annual |yearly )?(?:on[- ]target earnings|ote)\b", text)
    if direct:
        return "ote"
    labels = ((r"\bbase (?:salary|pay|compensation)\b", "base"), (r"\bcommission", "commission"),
              (r"\b(?:bonuses|bonus)\b", "bonus"), (r"\btotal(?: cash)? compensation\b|\btotal cash\b", "total"),
              (r"\bequity\b", "equity"))
    matches = [(match.start(), basis) for pattern, basis in labels if (match := re.search(pattern, text))]
    return min(matches)[1] if matches else None


def _money_excerpts(text):
    # Read only the first numeric amount and an immediately attached range endpoint.
    amount = r"(?P<value>\d[\d,]*(?:\.\d{1,2})?)(?P<k>[kK])?"
    first = re.search(r"(?:(?:[A-Z]{3}\s*)?(?:US\$|CA\$|AU\$|\$|€|£)|[A-Z]{3}\s+)\s*" + amount, text, re.I)
    if first is None:
        return None
    rest = re.match(r"\s*(?:to|[-–—])\s*(?:(?:[A-Z]{3}\s*)?(?:US\$|CA\$|AU\$|\$|€|£)|[A-Z]{3}\s+)?\s*" + amount,
                    text[first.end():], re.I)
    scale = bool(first["k"] or (rest and rest["k"]))
    low = Decimal(first["value"].replace(",", "")) * (1000 if scale else 1)
    high = Decimal(rest["value"].replace(",", "")) * (1000 if scale else 1) if rest else low
    return low, high


def _pay(row):
    check = row["checks"].get("compensation")
    rule = check["policy"] if check is not None else {"value": None}
    supported = set()
    ambiguous = False
    for component in row["compensation"]:
        if component["status"] == "provider_untyped":
            _require(component["basis"] == "unknown", "untyped provider pay was promoted")
            continue
        text = component["evidence"]["excerpt"]
        label = component.get("label_evidence", {}).get("excerpt", "")
        basis = _pay_label(label or text)
        if component["status"] == "stated" or re.match(r"^(?:annual |yearly )?(?:on[- ]target earnings|ote)\b", text, re.I):
            _require(basis == component["basis"], "incorrect compensation attribution")
        if component["status"] == "stated":
            _require(component.get("scope_evidence") is None and not re.search(
                r"\bfor [a-z -]{2,40}-based roles\b|^US (?:annual )?base\b",
                label or text, re.I), "scoped compensation treated as universal")
            values = Decimal(component["low"]), Decimal(component["high"])
            _require(_money_excerpts(text) == values, "compensation amount differs from cited text")
            currency = component["currency"]
            if currency:
                symbols = {"USD": "US$", "CAD": "CA$", "AUD": "AU$", "GBP": "£", "EUR": "€"}
                _require(re.search(rf"\b{re.escape(currency)}\b", text, re.I) or symbols.get(currency, "\0") in text,
                         "compensation currency not explicitly cited")
            period = component["period"]
            clues = {"annual": r"\bannual(?:ly)?\b|\bper year\b|\ba year\b|/yr\b",
                     "hourly": r"\bhourly\b|\bper hour\b|/hr\b", "daily": r"\bdaily\b|\bper day\b",
                     "monthly": r"\bmonthly\b|\bper month\b"}
            if period:
                _require(re.search(clues[period], text + " " + label, re.I), "compensation period not explicitly cited")
        if not isinstance(rule["value"], dict):
            continue
        target = rule["value"]
        if component["basis"] == target["basis"] and component["status"] == "stated":
            if (component["currency"], component["period"]) == (target["currency"], target["period"]):
                supported.add(values)
            else:
                ambiguous = True
        elif (component["status"] == "unresolved" and component["basis"] in (target["basis"], "unknown")
              and component.get("monetary")):
            ambiguous = True
    if check is not None and check["verdict"] in {"met", "unmet", "negotiation_needed"}:
        _require(len(supported) == 1 and not ambiguous, "pay verdict lacks a uniquely supported applicable range")
        (low, high), = supported
        floor = rule["value"]["floor"]
        expected = "met" if low >= floor else "unmet" if high < floor else "negotiation_needed"
        _require(expected == check["verdict"] and (expected != "negotiation_needed" or rule["value"]["allow_overlap"] is True),
                 "pay verdict contradicts declared threshold")


def _history(row, history):
    check = row["checks"].get("history")
    if check is None:
        return
    events = [event for event in history["events"] if event["posting_id"] == row["posting_id"]]
    controls = [control for control in history["employer_controls"] if control["employer_id"] == row["employer_id"]]
    _require(set(check["vacancy_event_refs"]) == {event["event_id"] for event in events}
             and set(check["employer_control_refs"]) == {control["control_id"] for control in controls}
             and check["coverage"] == history["coverage"], "history reference has the wrong identity or scope")
    if check["reason"] == "prior_submitted_vacancy":
        _require(any(event["status"] == "submitted" for event in events)
                 and all(event["employer_id"] in (None, row["employer_id"]) for event in events),
                 "submission suppression lacks exact evidence")
    if check["reason"] == "explicit_employer_control":
        if controls and all(control["date"] is not None for control in controls):
            limit = max(control["date"] for control in controls)
            controls = [control for control in controls if control["date"] == limit]
        _require({control["status"] for control in controls} == {"suppress"}, "employer suppression lacks exact evidence")
    if check["verdict"] == "met":
        _require(history["coverage"] == "complete", "unreconciled history marked clear")


def _geographic_guard(row, policy):
    check = row["checks"].get("geography")
    if not check or check["verdict"] != "met":
        return
    claims = {}
    for item in check["evidence"]:
        if isinstance(item["excerpt"], str):
            label, sep, value = item["excerpt"].partition(":")
            if sep:
                claims.setdefault(_key(label), []).append(value)
    def regions(values):
        return {region.strip().upper() for value in values for region in value.split(",") if
                re.fullmatch(r"[A-Z]{2}(?:-[A-Z0-9]{1,3})?", region.strip().upper())}
    def within(region, enclosing):
        return region == enclosing or region.startswith(enclosing + "-")
    residence = policy["residence"]
    denied = regions(claims.get("remote excluded regions", []))
    if residence["mode"] == "hard":
        _require(not any(within(region, excluded) for region in regions(residence["value"]) for excluded in denied),
                 "explicit remote exclusion contradicts geographic clearance")
    locations = policy["locations"]
    sites = regions(claims.get("work location", []))
    desired = regions(locations["value"]) if locations["mode"] == "hard" else set()
    if sites and desired:
        _require(any(within(site, place) for site in sites for place in desired),
                 "explicit onsite regions contradict geographic clearance")


def _policies(row, policy):
    for name, check in row["checks"].items():
        if name == "geography":
            expected = {key: policy[key] for key in ("locations", "residence", "work_authorization")}
        elif name == "territory":
            expected = policy["travel"]
        elif name in policy:
            expected = policy[name]
        else:
            continue
        _require(expected == check.get("policy"), "policy reference differs from frozen candidate policy")


def _audit(corpus_bytes, bundle, run, pinned_corpus_sha256):
    corpus = json.loads(corpus_bytes)
    _require(corpus_bytes == _canonical(corpus), "noncanonical corpus")
    sha = _digest(corpus_bytes)
    _require(sha == pinned_corpus_sha256 == bundle["corpus_sha256"] == run["corpus_sha256"], "corpus digest differs from trusted pin")
    _require(run["schema_version"] == "e003-assessment-v1" and run["mode"] == "offline_screening", "unexpected assessment mode")
    profile = bundle["profile"]
    _require(run["profile_id"] == profile["profile_id"], "profile identity mismatch")
    for input_name in ("profile", "policy", "history"):
        _require(_digest(_canonical(bundle[input_name])) == bundle["versions"][input_name] == run[input_name + "_version"],
                 "candidate input digest mismatch")
    _require(set(run["confirmed_evidence_ids"]) == {r["evidence_id"] for r in profile["evidence"] if r["status"] == "confirmed"},
             "confirmed evidence inventory mismatch")
    postings = _index(corpus["postings"], "posting_id")
    decisions = _index(run["decisions"], "posting_id")
    _require(postings.keys() == decisions.keys(), "posting coverage mismatch")
    checks = {"listing", "application_route", "mandatory", "geography", "compensation", "history"}
    groups, primaries, counts = {}, set(), Counter()
    for key, row in decisions.items():
        posting = postings[key]
        _require(all(row.get(field) == posting.get(field) for field in
                     ("employer_id", "source_url", "content_hash", "application_url", "listing_state")), "posting identity mismatch")
        employer_id = posting["employer_id"]
        groups.setdefault(employer_id, []).append(key)
        _require(row["alternative_group"] == employer_id, "alternative employer mismatch")
        _require(row["decision"] != "qualified" and not row.get("verification_refs")
                 and row["release_checks"] == dict.fromkeys(checks, "unverified"), "offline release attestation is forbidden")
        if row["primary"]:
            _require(row["decision"] == "conditional" and employer_id not in primaries, "invalid primary assignment")
            primaries.add(employer_id)
        _validate_sources(row, posting)
        _requirements(row, profile)
        _professional_match(row, profile)
        _pay(row)
        _history(row, bundle["history"])
        _policies(row, bundle["policy"]["constraints"])
        _geographic_guard(row, bundle["policy"]["constraints"])
        if row["screening_state"] == "cleared":
            _require(row["decision"] == "conditional" and row["checks"]["mandatory"]["verdict"] == "met"
                     and any(req["modality"] == "mandatory" for req in row["requirements"])
                     and all(req["verdict"] == "met" for req in row["requirements"] if req["modality"] != "preferred")
                     and all(check["verdict"] in ("met", "not_applicable")
                             or check.get("policy", {}).get("mode") == "preference" for check in row["checks"].values()),
                     "offline clearance contradicts evidence or hard checks")
        counts[row["decision"]] += 1
    _require(groups == run["employer_alternatives"] and dict(counts) == run["decision_counts"], "assessment rollup mismatch")
    return {"postings": len(postings), "corpus_sha256": sha, "offline_release_attestations": 0}


def audit_run(corpus_bytes, bundle, run, pinned_corpus_sha256):
    """Use an independently obtained corpus pin; this does not establish source truth."""
    try:
        return _audit(corpus_bytes, bundle, run, pinned_corpus_sha256)
    except EvidenceAuditError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError, RecursionError):
        raise EvidenceAuditError("malformed evidence artifact") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--assessment", type=Path, required=True)
    parser.add_argument("--expected-corpus-sha256", required=True)
    parser.add_argument("--expected-assessment-sha256", help="optional separately retained exact export hash")
    args = parser.parse_args(argv)
    try:
        raw = args.assessment.read_bytes()
        if args.expected_assessment_sha256 is not None:
            _require(_digest(raw) == args.expected_assessment_sha256, "assessment file differs from trusted pin")
        result = audit_run(args.corpus.read_bytes(), json.loads(args.profile.read_bytes()),
                           json.loads(raw), args.expected_corpus_sha256)
    except (ValueError, OSError) as error:
        message = str(error) if isinstance(error, EvidenceAuditError) else "could not read evidence artifacts"
        print(message, file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
