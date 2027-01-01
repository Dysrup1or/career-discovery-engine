"""Candidate-independent G3 extraction from intact, archived vacancy fields."""
import re
from decimal import Decimal

from discovery.greenhouse import _Text


class _Blocks(_Text):
    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        if not self.hidden and tag in {"p", "br", "li", "div", "h1", "h2", "h3", "h4", "section"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        super().handle_endtag(tag)
        if not self.hidden and tag in {"p", "li", "div", "h1", "h2", "h3", "h4", "section"}:
            self.parts.append("\n")


def _lines(text, html=False):
    if not isinstance(text, str):
        return []
    if html:
        parser = _Blocks()
        parser.feed(text)
        parser.close()
        text = "".join(parser.parts)
    return [" ".join(line.split()) for line in text.splitlines() if line.strip()]


def blocks(fields):
    result = []
    for plain, html in (("jobDescription", "jobDescription"), ("descriptionPlain", "description"),
                        ("descriptionBodyPlain", "descriptionBody"), ("openingPlain", "opening"),
                        ("additionalPlain", "additional"), ("salaryDescriptionPlain", "salaryDescription")):
        lines = [] if plain == html else _lines(fields.get(plain))
        field = plain if lines else html
        section = "pay" if plain.startswith("salary") else ""
        for line in lines or _lines(fields.get(html), html=True):
            heading = _heading(line)
            if heading is not None:
                section = heading
            else:
                result.append((field, section, line))
    for index, item in enumerate(fields.get("lists", [])):
        if isinstance(item, dict):
            heading = " ".join(_lines(item.get("text"), html=True))
            section = _heading(heading) or ""
            result.extend((f"lists[{index}].content", section, line)
                          for line in _lines(item.get("content"), html=True))
    return list(dict.fromkeys(result))


def normalized(text):
    return " ".join(text.casefold().split())


def cite(field, excerpt):
    return {"field": field, "excerpt": excerpt}


def _heading(text):
    label = normalized(text).rstrip(":")
    if re.fullmatch(r"(?:(?:minimum|required|basic) )?(?:qualifications|requirements)|what (?:you |we )need", label):
        return "required"
    if re.fullmatch(r"preferred (?:qualifications|requirements)|nice.to.have|desirable qualifications|bonus points", label):
        return "preferred"
    if re.fullmatch(r"pay|compensation|salary(?: range)?", label):
        return "pay"
    if re.fullmatch(r"responsibilities|duties|benefits|what you.ll do|what we offer|about us|location", label):
        return ""
    return None


MANDATORY = re.compile(r"\b(?:required|mandatory|minimum|at least|must)\b", re.I)
OPTIONAL = re.compile(r"\b(?:preferred|optional|desirable|a plus|nice to have|not required)\b", re.I)
CUE = re.compile(r"\b(?:experience|qualifications?|requirements?|licenses?|credentials?|certifications?|degree)\b", re.I)
OPERATIONAL = re.compile(r"^(?:work location|remote (?:eligible|excluded) regions|residence required|work authorization required|territory|travel|transit|employment type|schedule|sector|role family)\s*:|^(?:personal|own) (?:vehicle|car)", re.I)
YEARS = re.compile(r"(\d{1,2})\+?\s+years?\s+(?:of\s+)?(?:(?:experience (?:in|with) (.+))|(.+?) experience)", re.I)


def _atom(text):
    # Wording outside these compositional forms stays unknown; it is not a negative match.
    value = re.sub(r"^(?:minimum(?: of)?|at least|must have|required:)\s+", "", text, flags=re.I)
    value = re.sub(r"\s+(?:(?:is )?(?:required|mandatory|preferred|optional)|is a plus)$", "", value, flags=re.I)
    value = value.strip(" .,:")
    if match := YEARS.fullmatch(value):
        return {"kind": "experience", "term": normalized(match[2] or match[3]), "minimum_years": int(match[1])}
    if normalized(value) == "equivalent experience":
        return {"kind": "unparsed", "term": value}
    if re.fullmatch(r"[a-z][\w /+#.-]{0,90} experience", value, re.I):
        return {"kind": "experience", "term": normalized(value[:-11]), "minimum_years": None}
    if re.fullmatch(r"[\w'’ /+#.-]{1,95} (?:degree|certification|licen[cs]e|credential)(?: in [\w /+#.-]+)?", value, re.I):
        return {"kind": "credential", "term": normalized(value)}
    return {"kind": "unparsed", "term": value}


def _paths(text):
    value = re.sub(r"^(?:must have|required:|minimum qualifications:)\s+", "", text, flags=re.I).strip(" .")
    value = re.sub(r"\s+(?:is )?(?:required|mandatory|preferred|optional)$", "", value, flags=re.I)
    if re.search(r"\b(?:if|unless|except|not|and/or)\b", value, re.I):
        return [[{"kind": "unparsed", "term": value}]]
    alternatives = re.split(r"(?:,\s*or\s+|\s+or\s+)", value, flags=re.I)
    first = _atom(alternatives[0])
    # Explicit compact alternative: same named experience domain, fewer years with a relevant degree.
    if len(alternatives) == 2 and first["kind"] == "experience" and first["minimum_years"] is not None:
        fallback = re.fullmatch(r"(\d{1,2}) years? with a relevant degree", alternatives[1], re.I)
        if fallback:
            return [[first], [{"kind": "experience", "term": first["term"], "minimum_years": int(fallback[1])},
                              {"kind": "credential", "term": "relevant degree in " + first["term"]}]]
    return [[_atom(part) for part in re.split(r"\s+and\s+", option, flags=re.I)] for option in alternatives]


def requirements(source_blocks):
    results = []
    seen = set()
    continuation = re.compile(r"^(?:or\b|equivalent .{0,80}\b(?:accepted|considered)\b|.{0,80}\bmay substitute\b)", re.I)
    for field, section, line in source_blocks:
        if section == "pay":
            continue
        for statement in re.split(r"(?<=[.;!?])\s+(?=[A-Z])|;\s*", line):
            if results and continuation.search(statement) and results[-1]["modality"] == "mandatory":
                previous = results[-1]
                previous["paths"].append([{"kind": "unparsed", "term": statement}])
                previous["evidence"].append(cite(field, statement))
                continue
            if OPERATIONAL.search(statement):
                continue
            # Do not let a trailing preferred qualifier hide an explicitly mandatory earlier clause.
            clauses = [statement]
            if MANDATORY.search(statement) and OPTIONAL.search(statement):
                left, sep, right = re.sub(r",?\s+and\s+", "\0", statement, count=1, flags=re.I).partition("\0")
                if sep and MANDATORY.search(left) and OPTIONAL.search(right):
                    clauses = [left, right]
            for clause in clauses:
                if not (section in ("required", "preferred") or MANDATORY.search(clause)
                        or OPTIONAL.search(clause) or CUE.search(clause)):
                    continue
                if re.search(r"\b(?:not required|no .{1,60} required)\b", clause, re.I):
                    mode, paths = "preferred", [[{"kind": "unparsed", "term": clause}]]
                elif (MANDATORY.search(clause) and OPTIONAL.search(clause)) or re.search(r"\b(?:if|unless|except)\b", clause, re.I):
                    mode, paths = "unresolved", [[{"kind": "unparsed", "term": clause}]]
                else:
                    mode = ("mandatory" if MANDATORY.search(clause) else "preferred" if OPTIONAL.search(clause)
                            or section == "preferred" else "mandatory" if section == "required" else "unresolved")
                    paths = _paths(clause)
                identity = (mode, normalized(clause))
                if identity not in seen:
                    results.append({"requirement_id": f"r{len(results) + 1}", "modality": mode,
                                    "evidence": [cite(field, clause)], "paths": paths})
                    seen.add(identity)
    return results


LABEL = (r"guaranteed base (?:salary|pay)|base (?:salary|pay|compensation)(?: range)?|on[- ]target earnings(?: \(ote\))?(?: range)?|ote(?: range)?|"
         r"total(?: cash)? compensation|total cash|commissions?|(?:performance |variable )?bonuses?|bonus|equity")
LABEL_RE = re.compile(rf"\b(?:{LABEL})\b", re.I)
MONEY_HINT = re.compile(r"[$€£]|\b(?:USD|CAD|GBP|EUR|AUD|NZD|JPY|CHF|INR)\s*\d", re.I)
CURRENCY_TOKEN = r"(?:[A-Z]{3}\s*\$?|US\$|CA\$|AU\$|\$|€|£)"
AMOUNT = rf"(?P<currency>{CURRENCY_TOKEN})\s*(?P<low>\d{{1,9}}(?:,\d{{3}})*(?:\.\d{{1,2}})?)(?P<scale>[kK])?"
RANGE = rf"(?:\s*(?:-|–|—|to)\s*(?:(?P<currency2>{CURRENCY_TOKEN})\s*)?(?P<high>\d{{1,9}}(?:,\d{{3}})*(?:\.\d{{1,2}})?)(?P<scale2>[kK])?)?"
PERIOD = r"(?P<period>per (?:year|hour|day|month)|a year|annual(?:ly)?|hourly|daily|monthly|/(?:yr|hr))"
TAIL = rf"(?:\s+(?P<currency3>[A-Z]{{3}}))?(?:\s*{PERIOD})?"
PAY_PATTERNS = [
    re.compile(rf"(?:(?P<cadence>annual|hourly|daily|monthly)\s+)?(?P<label>{LABEL})\s*(?:[:=]|of)?\s*{AMOUNT}{RANGE}{TAIL}", re.I),
    re.compile(rf"{AMOUNT}{RANGE}\s*(?P<label>{LABEL}){TAIL}", re.I),
]
PERIODS = {"per year": "annual", "/yr": "annual", "annual": "annual", "annually": "annual",
           "per hour": "hourly", "/hr": "hourly", "hourly": "hourly", "per day": "daily",
           "daily": "daily", "per month": "monthly", "monthly": "monthly", "a year": "annual"}


def _basis(label):
    label = normalized(label)
    if "base" in label:
        return "base"
    if label.startswith(("ote", "on-target", "on target")):
        return "ote"
    if label.startswith("total"):
        return "total"
    if label.startswith("commission"):
        return "commission"
    if "bonus" in label:
        return "bonus"
    return "equity"


def _currency(token):
    written = re.sub(r"\s+", "", token.upper())
    aliases = {"US$": "USD", "CA$": "CAD", "AU$": "AUD", "$": None, "€": "EUR", "£": "GBP"}
    return aliases[written] if written in aliases else written.rstrip("$")


def _money(number, scale):
    return Decimal(number.replace(",", "")) * (1000 if scale else 1)


BASE_HEADING = re.compile(
    r"(?:(?:the )?(?P<region>US)\s+)?(?:(?P<cadence>annual)\s+)?base (?:salary(?: pay)?|pay)(?: range)?"
    r"(?: for this role is below)?[.:]?", re.I)
NAKED_RANGE = re.compile(rf"{AMOUNT}{RANGE}{TAIL}", re.I)
NARRATIVE = re.compile(
    r"(?:(?:Base Salary Only|Base Salary \+ Performance-Based Bonus):\s*)?"
    r"(?P<base>The (?:expected )?(?:annual )?base (?:salary|pay) range for this "
    r"(?:(?:full-time )?position|role) is (?:anticipated to be )?.+)", re.I)
SEPARATE = re.compile(r"(?<=[.!?])\s+(?=[A-Z])|;\s*|\s+plus\s+|"
                      r",\s+with (?:an?\s+)?(?=(?:on[- ]target|OTE|eligibility for))", re.I)
SCOPE = re.compile(r"^(?:for candidates (?:in|located)|for (?:this location|the .{1,40} region)|"
                   r"for [a-z -]{2,40}-based roles|(?:regional|geographic|location[- ]specific) (?:pay |salary )?band|tier \d)", re.I)


def _clause_amount(part):
    match = next((match for pattern in PAY_PATTERNS if (match := pattern.fullmatch(part))), None)
    if match:
        return match.groupdict()
    if narrative := NARRATIVE.fullmatch(part):
        body = narrative["base"]
        range_text = re.split(r"\s+based on\b|\s+\+\s+|,\s+with\b", body, maxsplit=1, flags=re.I)[0]
        amount = re.search(r"\bis (?:anticipated to be )?(.+)$", range_text, re.I)
        if amount and (match := NAKED_RANGE.fullmatch(amount[1])):
            return match.groupdict() | {"label": "base salary", "cadence": "annual" if re.match(
                r"The (?:expected )?annual base", body, re.I) else None}
    # Keep the OTE cap as OTE rather than letting incidental "base" or "commission"
    # in a parenthetical turn it into an unattributed monetary assertion.
    if match := re.match(r"^(on[- ]target earnings(?: \(OTE\))?|OTE)\s*(?::|range of\b)", part, re.I):
        return {"label": match[1]}
    return None


def _component(pay, field, part, heading, scope):
    citation = cite(field, part)
    basis = _basis(pay["label"])
    if "low" not in pay:
        return {"basis": basis, "status": "unresolved", "evidence": citation, "monetary": bool(MONEY_HINT.search(part))}
    low = _money(pay["low"], pay["scale"] or pay["scale2"])
    high = _money(pay["high"], pay["scale2"] or pay["scale"]) if pay["high"] else low
    currencies = {_currency(pay[key]) for key in ("currency", "currency2", "currency3") if pay.get(key)} - {None}
    periods = {PERIODS[normalized(pay[key])] for key in ("period", "cadence") if pay.get(key)}
    known = scope is None and 0 <= low <= high and len(currencies) <= 1 and len(periods) <= 1
    result = {"basis": basis, "status": "stated" if known else "unresolved",
              "currency": next(iter(currencies)) if len(currencies) == 1 else None,
              "period": next(iter(periods)) if len(periods) == 1 else None,
              "low": format(low, "f"), "high": format(high, "f"), "evidence": citation,
              "scope_evidence": scope, "monetary": True}
    if heading:
        result["label_evidence"] = heading
    return result


def compensation(source_blocks, fields):
    result, heading, band_context = [], None, None
    for field, section, line in source_blocks:
        if SCOPE.search(line):
            band_context = cite(field, line)
        if match := BASE_HEADING.fullmatch(line):
            heading = (field, line, match["cadence"], match["region"])
            continue
        if heading and heading[0] == field and (amount := NAKED_RANGE.fullmatch(line.strip(" ."))):
            label = cite(field, heading[1])
            result.append(_component(amount.groupdict() | {"label": "base salary", "cadence": heading[2]},
                                     field, line.strip(" ."), label, (label if heading[3] else band_context)))
            heading = None
            continue
        heading = None
        if not (section == "pay" or LABEL_RE.search(line) or re.search(r"\b(?:salary|compensation|wage|pay range)\b", line, re.I)):
            continue
        for clause in SEPARATE.split(line):
            part = re.sub(r"^(?:compensation|pay)\s*:\s*", "", clause, flags=re.I).strip(" .")
            if pay := _clause_amount(part):
                result.append(_component(pay, field, part, None, band_context))
            else:
                money = bool(MONEY_HINT.search(part))
                labels = sorted({_basis(label[0]) for label in LABEL_RE.finditer(part)})
                if money or labels:
                    result.append({"basis": labels[0] if len(labels) == 1 else "unknown", "status": "unresolved",
                                   "evidence": cite(field, part), "monetary": money})
    if isinstance(fields.get("salaryRange"), dict) and fields["salaryRange"]:
        result.append({"basis": "unknown", "status": "provider_untyped", "evidence": cite("salaryRange", fields["salaryRange"])})
    jobicy = {key: fields[key] for key in ("salaryMin", "salaryMax", "salaryCurrency", "salaryPeriod")
              if fields.get(key) is not None}
    if jobicy:
        result.append({"basis": "unknown", "status": "provider_untyped", "evidence": cite("salary*", jobicy)})
    return result


LABELS = {
    "work location": "location", "remote eligible regions": "remote_allowed", "remote excluded regions": "remote_excluded",
    "residence required": "residence", "work authorization required": "authorization", "territory": "territory",
    "travel": "travel", "transit": "transit", "employment type": "employment_types", "schedule": "schedule",
    "sector": "sectors", "role family": "role_families",
}


def operational(source_blocks, fields):
    result = {}
    for field, _, line in source_blocks:
        for statement in re.split(r"(?<=[.!?])\s+(?=[A-Z])|;\s*", line):
            text = statement.strip().rstrip(".")
            label, sep, value = text.partition(":")
            key = LABELS.get(normalized(label)) if sep else None
            if key and value.strip():
                result.setdefault(key, []).append({"value": value.strip(), "evidence": cite(field, text)})
            elif match := re.fullmatch(r"(?:personal|own) (?:vehicle|car) (?:is )?(?P<no>not )?required", text, re.I):
                result.setdefault("vehicle", []).append({"value": not match["no"], "evidence": cite(field, text)})
            elif re.search(r"\b(?:remote|territory|commute|reside|travel|vehicle|relocat|work authorization)\w*\b", text, re.I):
                result.setdefault("unparsed", []).append({"value": text, "evidence": cite(field, text)})
    hints = [cite(key, fields[key]) for key in ("jobGeo", "country", "categories", "workplaceType") if fields.get(key)]
    return result, hints


def professional_blocks_only(source_blocks):
    """Remove identifiable pay clauses, not professional requirements about compensation work."""
    pay_subject = re.compile(
        r"^(?:the\s+)?(?:(?:guaranteed|annual|hourly|starting|expected|regional|US|minimum|proposed)\s+)*"
        r"(?:base (?:salary|pay|compensation)|salary|compensation|pay range|commission(?:[- ]based compensation)?|"
        r"on[- ]target earnings|ote|total cash|bonus pay|equity grant|hourly rate|wages?)\b", re.I)
    pay_predicate = re.compile(
        r"^(?:[:=]|(?:range\b|includes?\b|is\b|of\b|up to\b|will\b|varies\b|depends\b|negotiable\b|undisclosed\b|only\b))",
        re.I)
    for field, section, line in source_blocks:
        for part in re.split(r"(?<=[.!?])\s+(?=[A-Za-z])|;\s*|\s+(?:[|·]\s+)", line):
            text = part.strip()
            intro = pay_subject.match(text)
            tail = text[intro.end():].strip() if intro else ""
            if (not text or BASE_HEADING.fullmatch(text) or NAKED_RANGE.fullmatch(text.strip(" ."))
                    or intro and (not tail or re.match(r"^(?:[$€£]|[A-Z]{3}\s*\d|\d)", tail) or pay_predicate.search(tail))):
                continue
            # A pay heading can precede professional clauses in flattened provider text.
            yield field, "" if section == "pay" else section, text
