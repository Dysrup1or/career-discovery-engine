"""Evidence extraction and experimental calibration, separate from E001."""
import re
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone

from discovery.greenhouse import _Text

WEIGHTS = {
    "functional": 25, "professional": 20, "seniority": 15, "industry_customer": 15,
    "mandatory": 10, "geography": 5, "compensation": 5, "freshness_quality": 5,
}

QUALIFY = re.compile(
    r"qualifications?|requirements?|what you.{0,8}(?:bring|need|have)|you must have|"
    r"about you|what we.{0,10}looking for|what makes you|your (?:skills|experience)|"
    r"minimum qualifications|who you are|nice to have|preferred|what sets you apart", re.I)
OPTIONAL = re.compile(r"preferred|nice.to.have|a plus|desirable|bonus points|ideally|not required", re.I)
MANDATORY = re.compile(r"\b(?:must|mandatory|required|minimum|at least)\b", re.I)
EXPERIENCE = re.compile(r"\b(?:\d+\s*(?:[–—-]\s*\d+)?\+?\s*(?:years?|yrs?)|"
                        r"(?:demonstrated|proven|prior|hands-on) experience|experience (?:in|with|selling|closing))\b", re.I)
KINDS = {
    "degree": r"\b(?:bachelor(?:['’]s)?|master['’]s|MBA|Ph\.?D\.?|(?:college|university|doctoral|associate|law) degree)\b",
    "credential": r"\b(?:valid .{0,25}licen[cs]e|driver['’]s? licen[cs]e|professional licen[cs]e|"
                  r"(?:active|current|required|hold) .{0,26}(?:certification|credential|licen[cs]e)|"
                  r"(?:CPA|PMP|CISSP|RN) (?:certification|licen[cs]e|required)|"
                  r"bar admission|registered (?:nurse|architect)|professional engineer)\b",
    "vehicle": r"\b(?:(?:own|personal|private) (?:car|vehicle|automobile)|access to (?:a )?(?:car|vehicle))\b",
    "travel": r"\b(?:travel (?:up to|at least|\d|frequently|regularly|required|overnight|to client)|"
              r"willingness to travel|ability to travel|travel requirement|driv(?:e|ing) (?:to|between) (?:client|customer|sites?))\b",
}


class Blocks(_Text):
    """Preserve paragraph/list boundaries and heading cues, never execute HTML."""
    def handle_starttag(self, tag, attrs):
        if tag in ("p", "br", "li", "div", "section", "h1", "h2", "h3", "h4", "h5", "h6"):
            self.parts.append("\n")
        super().handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        super().handle_endtag(tag)
        if tag in ("p", "li", "div", "section", "h1", "h2", "h3", "h4", "h5", "h6"):
            self.parts.append("\n")


def _lines(value, *, html=False):
    if not isinstance(value, str):
        return []
    if html:
        parser = Blocks()
        parser.feed(value)
        parser.close()
        value = "".join(parser.parts)
    return [" ".join(line.split()) for line in value.splitlines() if line.strip()]


def source_blocks(raw):
    """Precedence avoids double counting Lever HTML/plain mirrors."""
    if "jobDescription" in raw:
        return [("", line, "jobDescription") for line in _lines(raw["jobDescription"], html=True)]
    result = []
    for plain, html in (("descriptionPlain", "description"), ("descriptionBodyPlain", "descriptionBody"),
                        ("openingPlain", "opening"), ("additionalPlain", "additional"),
                        ("salaryDescriptionPlain", "salaryDescription")):
        for line in _lines(raw.get(plain)) or _lines(raw.get(html), html=True):
            result.append(("Compensation" if plain.startswith("salary") else "", line, plain if raw.get(plain) else html))
    for section in raw.get("lists") or []:
        heading = " ".join(_lines(section.get("text"), html=True))
        result.extend((heading, line, "lists") for line in _lines(section.get("content"), html=True))
    return list(dict.fromkeys(result))


def extract_requirements(raw, blocks=None):
    blocks = source_blocks(raw) if blocks is None else blocks
    state = ""
    evidence = {}
    for heading, line, field in blocks:
        # A bare heading sets context until a subsequent section boundary.
        if not heading and len(line) < 82 and QUALIFY.search(line) and not EXPERIENCE.search(line):
            state = line.rstrip(":")
            continue
        if not heading and len(line) < 75 and re.match(
            r"^(?:benefits|perks|compensation|salary|what we offer|what you.{0,8}do|"
            r"responsibilities|about (?:us|the role)|life at|location|equal opportunity|additional information)\b", line, re.I
        ) and not EXPERIENCE.search(line):
            state = ""
        section = heading or state
        for span in re.split(r"(?<=[.!?;])\s+", line):
            kinds = [kind for kind, pattern in KINDS.items() if re.search(pattern, span, re.I)]
            if "credential" in kinds and re.search(r"reimburs|trademark|deal registration|software licen[cs]", span, re.I):
                kinds.remove("credential")
            if EXPERIENCE.search(span):
                kinds.append("experience")
            if not (QUALIFY.search(section) or kinds or MANDATORY.search(span)):
                continue
            if OPTIONAL.search(span) or OPTIONAL.search(section):
                modality = "preferred" if not re.search(r"\bnot required\b", span, re.I) else "not_required"
            elif re.search(r"\b(?:no|not)\b[^.;]{0,45}\b(?:required|necessary)\b", span, re.I):
                modality = "not_required"
            elif re.search(r"\b(?:equivalent|in lieu of|may substitute)\b", span, re.I):
                modality = "alternative"
            elif MANDATORY.search(span) or QUALIFY.search(section):
                modality = "mandatory"
            else:
                modality = "unspecified"
            entry = {"field": field, "section": section, "span": span, "modality": modality, "kinds": kinds,
                     "confidence": "explicit" if MANDATORY.search(span) or OPTIONAL.search(span)
                     else "section_inferred" if QUALIFY.search(section) else "contextual"}
            prev = evidence.get(span)
            if prev is None or (prev["confidence"] == "contextual" and entry["confidence"] != "contextual"):
                evidence[span] = entry
    candidates = list(evidence.values())
    return {"status": "extracted" if candidates else "unresolved" if blocks else "source_missing",
            "evidence": candidates}


AMOUNT = r"(?:US\$|CA\$|AU\$|\$|USD\s+|CAD\s+|EUR\s+|GBP\s+|€|£)\s*"
NUMBER = r"(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*([kKmM])?"
MONEY = re.compile(AMOUNT + NUMBER + r"(?:\s*(?:[-–—−]|\bto\b)\s*(?:" + AMOUNT + r")?" + NUMBER + r")?", re.I)
PAY_TYPES = re.compile(
    r"(?P<ote>\bon[- ]target earnings\b(?:\s*\(OTE\))?|\b(?:annual\s+)?OTE(?:\s+salary)?\b)|"
    r"(?P<total_cash>\btotal(?: targeted)? cash(?: compensation)?\b)|"
    r"(?P<base_salary>\bbase (?:salary|pay)(?:\s+(?:pay )?range)?\b)|"
    r"(?P<proposed_annual_salary>\b(?:proposed|anticipated|expected) annual salary\b)|"
    r"(?P<commission>\bcommissions?\b)|(?P<variable_bonus>\b(?:variable(?: pay)?|bonuses?)\b)|"
    r"(?P<equity>\b(?:equity|stock (?:options?|grants?)|RSUs?)\b)|"
    r"(?P<advertised_salary>\b(?:annual salary|salary(?: range)?|pay range|compensation(?: range)?)\b)", re.I)
PAY_CONTEXT = re.compile(r"compensation|salary|pay range|wage|\bpay is\b|\bOTE\b|on.target earnings|"
                         r"per hour|per day|\bcommission earning\b|\btotal(?: targeted)? cash\b", re.I)


def _number(value, scale):
    return float(value.replace(",", "")) * {"k": 1000, "m": 1000000}.get((scale or "").lower(), 1)


def _currency(span, local_us):
    for code, pattern in (("CAD", r"\bCAD\b|CA\$"), ("AUD", r"\bAUD\b|AU\$"),
                          ("GBP", r"\bGBP\b|£"), ("EUR", r"\bEUR\b|€"), ("USD", r"\bUSD\b|US\$")):
        if re.search(pattern, span, re.I):
            return code, True
    return ("USD" if local_us and "$" in span else None), False


def extract_pay(raw, record, blocks):
    evidence = []
    local_us = raw.get("country") == "US" or raw.get("jobGeo") in ("USA", "United States") or bool(
        re.search(r"\bUSA\b|\bUnited States\b", record.get("location") or "", re.I))
    last_heading = ""
    for heading, line, field in blocks:
        context = heading or last_heading
        last_heading = ""
        if not MONEY.search(line) and PAY_CONTEXT.search(line):
            if re.search(r"\b(?:below|listed here)\b", line, re.I) or (
                len(line) < 150 and (line.endswith(":") or len(line.split()) <= 7 or "(" in line)
                and not re.search(r"commission earning", line, re.I)
            ):
                last_heading = line
        for span in re.split(r"(?<=[.!?;])\s+", line):
            if not PAY_CONTEXT.search(context + " " + span):
                continue
            if re.search(r"\b(?:stipend|reimbursement)\b", span, re.I) and not PAY_CONTEXT.search(span):
                continue
            previous = 0
            labels = list(PAY_TYPES.finditer(span))
            amounts = list(MONEY.finditer(span))
            for index, match in enumerate(amounts):
                following = amounts[index + 1].start() if index + 1 < len(amounts) else len(span)
                prefix = span[previous:match.start()]
                suffix = span[match.end():following]
                previous = match.end()
                suffix_label = PAY_TYPES.match(suffix.lstrip(" ):-"))
                prefix_labels = list(PAY_TYPES.finditer(prefix))
                label = prefix_labels[-1] if prefix_labels else suffix_label or PAY_TYPES.search(context)
                kind = label.lastgroup if label else "advertised_salary"
                if suffix_label and suffix_label.lastgroup == "ote":
                    kind = "ote"
                fragment = prefix[-175:] + match.group() + suffix[:70]
                currency, explicit_currency = _currency(prefix[-8:] + match.group() + suffix[:12], local_us)
                cadence = re.search(r"(?:per |/\s*|an? )?(hour(?:ly)?|day|daily|year(?:ly)?|annual(?:ly)?)\b",
                                    suffix[:40].strip(), re.I)
                cadence = cadence[1].lower() if cadence else ""
                if cadence.startswith("hour") or re.search(r"\bhourly\b", prefix, re.I):
                    kind, period = "hourly_rate", "hourly"
                elif cadence in ("day", "daily") or re.search(r"\bdaily\b", prefix, re.I):
                    kind, period = "daily_rate", "daily"
                else:
                    annual = cadence.startswith(("year", "annual")) or re.search(
                        r"\b(?:annual\w*|per year)\b", prefix + " " + context, re.I)
                    period = "annual" if annual else None
                left, lscale, right, rscale = match.groups()
                low = _number(left, lscale or rscale)
                high = _number(right, rscale or lscale) if right else low
                if not 0 < low <= high < 10**8:
                    continue
                period_basis = "stated" if period else "unknown"
                if period is None and low >= 10000 and kind in ("base_salary", "advertised_salary", "ote"):
                    period = "annual"
                    period_basis = "inferred"
                if re.search(r"\b(?:up to|maximum of)\s*$", prefix, re.I):
                    low = None
                evidence.append({"kind": kind, "low": low, "high": high, "period": period,
                                 "period_basis": period_basis, "currency": currency,
                                 "confidence": "explicit" if label and explicit_currency and (cadence or 'annual' in prefix.lower())
                                 else "contextual", "field": field, "span": fragment.strip(),
                                 "location_qualified": bool(re.search(r"\btier\s*\d|\bfor candidates (?:in|located)|"
                                    r"\b(?:NYC|New York|California|Seattle|Bay Area|San Francisco)\b", context + " " + fragment, re.I)),
                                 "basis": "source_text"})
            for label in labels:
                kind = label.lastgroup
                if kind in ("commission", "variable_bonus", "equity") and not any(
                    item["kind"] == kind and item["field"] == field for item in evidence
                ) and not re.search(r"\b(?:no|without)\s+(?:a\s+)?" + re.escape(label[0]), span, re.I):
                    evidence.append({"kind": kind, "low": None, "high": None, "period": None,
                                     "period_basis": "unknown", "currency": None,
                                     "confidence": "component_mentioned", "field": field, "span": span,
                                     "location_qualified": False, "basis": "source_text"})

    try:
        low, high = [Decimal(str(record.get(key))) for key in ("salary_from", "salary_to")]
        if low.is_finite() and high.is_finite() and 0 < low <= high < 10**8:
            matches = [item for item in evidence if (item["low"], item["high"]) == (float(low), float(high))]
            kinds = {item["kind"] for item in matches} - {"advertised_salary"}
            period = {"annual": "annual", "hourly": "hourly", "daily": "daily",
                      "per-day-wage": "daily"}.get(str(record.get("salary_frequency")).lower())
            kind = next(iter(kinds)) if len(kinds) == 1 else {
                "hourly": "hourly_rate", "daily": "daily_rate"}.get(period, "advertised_salary")
            evidence.append({"kind": kind, "low": float(low), "high": float(high), "period": period,
                             "period_basis": "provider" if period else "unknown",
                             "currency": record.get("salary_currency"), "confidence": "corroborated" if len(kinds) == 1
                             else "provider_reported_untyped", "field": "salaryRange" if record.get("source") == "lever"
                             else "salaryMin/salaryMax",
                             "span": f"{record.get('salary_currency')} {low}–{high} {record.get('salary_frequency')}",
                             "location_qualified": any(item["location_qualified"] for item in matches),
                             "basis": "provider_structured"})
    except InvalidOperation:
        pass
    return list({(item["kind"], item["field"], item["span"]): item for item in evidence}.values())


def geography(record, blocks):
    location = record.get("location") or ""
    explicit = None
    for _, span, field in blocks:
        excluded = re.search(r"\b(?:NY|New York)(?: residents?)?\s+(?:are\s+)?(?:excluded|ineligible|not eligible)", span, re.I)
        required = re.search(r"\bmust be (?:located|based|reside) in (?:one of the following states\s*:\s*)?"
                             r"([^.!?\n]+)", span, re.I)
        if excluded:
            return {"status": "conflict", "span": span, "field": field}
        if required:
            places = required[1].strip()
            if re.search(r"\b(?:New York|NY|United States|USA)\b", places, re.I):
                explicit = {"status": "plausible", "span": span, "field": field}
                continue
            # A catch-all region or a named territory is not a residence decision.
            if re.search(r"one of the following states", required[0], re.I) and "," in places:
                return {"status": "conflict", "span": span, "field": field}
            return {"status": "unverified", "span": span, "field": field}
        if (re.match(r"^location\s*:", span, re.I) or re.search(r"\bin-market role\b", span, re.I)) and not re.search(
            r"\b(?:NYC|New York|NY|USA|United States|anywhere)\b", span, re.I):
            explicit = {"status": "unverified", "span": span, "field": field}
    if explicit:
        return explicit
    if re.search(r"\b(?:New York(?: City)?|NYC|Brooklyn|Manhattan|Queens|Bronx)\b|,\s*NY\b", location, re.I):
        return {"status": "plausible", "span": location, "field": "location"}
    if record.get("workplace") == "remote" and re.search(r"\b(?:USA|United States|Anywhere)\b", location, re.I):
        return {"status": "plausible", "span": location, "field": "location"}
    return {"status": "unverified", "span": location, "field": "location"}


def pay_status(items, geo, floor):
    if floor is None or geo != "plausible":
        return "unverified"
    ranges = {(item["low"], item["high"]) for item in items if
              (item["kind"], item["period"], item["currency"]) == ("base_salary", "annual", "USD")
              and item["period_basis"] != "inferred" and item["low"] is not None and not item["location_qualified"]}
    if len(ranges) != 1 or any(
        item["kind"] == "base_salary" and (item["location_qualified"] or (
            item["high"] is not None and (item["low"], item["high"]) not in ranges
        )) for item in items
    ):
        return "unverified"
    low, high = next(iter(ranges))
    return "below" if high < floor else "overlap" if low < floor else "meets"


# Phrase families map to evidence IDs, not to employers, titles or desired rank.
CAPABILITIES = {
    "E1": r"account (?:growth|expansion|retention|management|plans?)|(?:manage|own|grow|expand) (?:a |your )?(?:portfolio|existing accounts)|"
          r"upsell|cross.sell|contract renewals?|customer (?:renewals?|retention)|"
          r"pricing proposals?|purchase orders?|customer success plans?",
    "E2": r"customer onboarding|onboard (?:new )?(?:customers|clients)|customer training|product adoption|"
          r"customer enablement|inventory (?:management|tracking)|implementation plans?|customer escalations?",
    "E3": r"outbound prospecting|prospect(?:ing)? (?:into|for|new)|qualify (?:inbound |outbound |sales )?leads|"
          r"book (?:sales )?meetings|cold call|(?:inbound|outbound) leads|generate (?:qualified |sales )?pipeline",
    "E4": r"manage (?:on.site |outside )?(?:vendors|subcontractors)|vendor coordination|quality checks|"
          r"operational readiness|venue operations",
    "E5": r"product usage data|(?:analy[sz]e|monitor|track) (?:account|customer|usage|margin)|"
          r"usage (?:trends|metrics|analysis)|account performance|margin analysis",
}
GAPS = {
    "people_management": r"\b(?:direct leadership experience|hire,? (?:coach|train|develop)|coach and develop|lead (?:and develop |and manage )?"
                         r"(?:a |the |our )?team of|direct reports|manage (?:and coach )?(?:a |the )?team of)\b",
    "independent_closing": r"\b(?:full.cycle|independently clos\w+|clos(?:e|ing) (?:new |complex |enterprise )?"
                           r"(?:deals|sales)|quota.carrying|own the (?:full|entire) sales cycle)\b",
    "functional_specialization": r"\b(?:solutions architect\w*|salesforce (?:architecture|architect|admin\w*)|"
                                 r"CPQ|software (?:engineer\w*|development)|ABM (?:strateg\w*|campaigns?)|"
                                 r"paid (?:media|social) (?:strateg\w*|campaigns?)|clinical practice|corporate accounting|"
                                 r"construction project management|mechanical construction|"
                                 r"account.based marketing (?:strateg\w*|campaigns?)|design coordination)\b",
    "industry_experience": r"\b(?:experience|expertise|background|knowledge)\b.{0,190}\b(?:mortgage|lending|clinical|"
                           r"healthcare|federal (?:government|sales)|oil and gas|cybersecurity|accounting|digital advertising|"
                           r"digital agency|fintech|media agency)\b",
    "enterprise_segment": r"\b(?:enterprise (?:accounts|customers|sales|clients)|fortune 500|"
                          r"multi.stakeholder|strategic accounts)\b",
}
SMB = re.compile(r"\b(?:SMB|small businesses?|small and mid.sized|mid.market|commercial accounts)\b", re.I)


def score(record, blocks, requirements, geo, pay, weights):
    mandatory = [x["span"] for x in requirements["evidence"] if x["modality"] == "mandatory"]
    mandatory_set = set(mandatory)
    duties = [span for heading, span, _ in blocks if not QUALIFY.search(heading) and span not in mandatory_set]
    duties = [part for span in duties for part in re.split(r"(?<=[.!?;])\s+", span)]
    matches = {key: [(span, match[0].lower()) for span in duties
                     for match in re.finditer(r"\b(?:" + pattern + r")\b", span, re.I)]
               for key, pattern in CAPABILITIES.items()}
    matches = {key: value for key, value in matches.items() if value}
    gaps = {key: next((span for span in (mandatory if key == "industry_experience" else mandatory + duties)
                       if re.search(pattern, span, re.I)), None) for key, pattern in GAPS.items()}
    gaps = {key: span for key, span in gaps.items() if span}
    credential_spans = [x["span"] for x in requirements["evidence"]
                        if x["modality"] == "mandatory" and set(x["kinds"]) & {"degree", "credential"}]
    phrases = len({phrase for hits in matches.values() for _, phrase in hits})
    ages = None
    if record.get("published_at") and record.get("last_seen"):
        try:
            published = datetime.fromisoformat(record["published_at"])
            seen = datetime.fromisoformat(record["last_seen"])
            ages = (seen - published.replace(tzinfo=published.tzinfo or timezone.utc)).total_seconds() / 86400
        except (ValueError, TypeError):
            pass
    senior_gaps = sum(key in gaps for key in ("people_management", "independent_closing"))
    specialist = "functional_specialization" in gaps
    smb_span = next((span for span in mandatory + duties if SMB.search(span)), None)
    ratios = {
        "functional": min(0.95, (0.33 if phrases else 0) + 0.13 * phrases) * (0.45 if specialist else 1),
        "professional": min(0.95, len(matches) * 0.24 + min(phrases, 5) * 0.09),
        "seniority": (0.72 - 0.28 * senior_gaps) if (phrases or senior_gaps) else 0.35,
        "industry_customer": 0.12 if "industry_experience" in gaps else 0.75 if smb_span
        else 0.30 if "enterprise_segment" in gaps else 0.45,
        "mandatory": 0.22 if credential_spans else 0.35 if "industry_experience" in gaps or specialist
        else 0.65 if mandatory and phrases else 0.35,
        "geography": {"plausible": 0.65, "unverified": 0.25, "conflict": 0}[geo],
        "compensation": {"meets": 1, "overlap": 0.45, "below": 0, "unverified": 0.30}[pay],
        "freshness_quality": (0.35 if ages is not None and 0 <= ages <= 7 else 0.12)
        + (0.35 if mandatory else 0.10) + (0.25 if pay != "unverified" else 0.08),
    }
    components = {key: round(weights[key] * ratio, 2) for key, ratio in ratios.items()}
    return {"mode": "E002_evidence_rules", "score": round(sum(components.values()), 2), "components": components,
            "evidence_ids": sorted(matches), "capability_spans": {k: list(dict.fromkeys(span for span, _ in v))[:3]
                                                                  for k, v in matches.items()},
            "review_gaps": gaps, "credential_spans": credential_spans, "smb_span": smb_span}
