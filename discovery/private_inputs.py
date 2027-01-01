"""Local, read-only intake for the specified Tracker and Career Bank formats."""
import hashlib
import io
import json
import re
import zipfile
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree


SHEETS = ("Employers", "Roles", "Confirmed submissions")
CAPABILITIES = {
    "E1": ("account management", "customer", "sales", "pricing", "quotes", "purchase orders"),
    "E2": ("equipment", "inventory", "service tickets", "training", "deployment"),
    "E3": ("prospecting", "outbound", "salesforce", "territory", "campaigns"),
    "E4": ("operations", "subcontractors", "venue", "facilities", "event", "inspection"),
    "E5": ("excel", "margins", "reporting", "analysis", "product usage"),
}


def _xml(archive, name):
    if archive.getinfo(name).file_size > 24_000_000:
        raise ValueError("tracker XML member exceeds size limit")
    body = archive.read(name)
    if b"\x00" in body or re.search(br"<!\s*(?:DOCTYPE|ENTITY)", body, re.I):
        raise ValueError("unexpected XML encoding or document declaration")
    return ElementTree.fromstring(body)


def _strings(element):
    return "".join(node.text or "" for node in element.iterfind(".//{*}t"))


def _sheet(archive, member, strings, *, required_columns=None):
    rows = {}
    for row in _xml(archive, member).findall(".//{*}row"):
        number = row.get("r")
        if required_columns is not None and (not re.fullmatch(r"[1-9][0-9]*", number or "") or number in rows):
            raise ValueError("invalid or duplicate Tracker row")
        values = {}
        for cell in row.findall("{*}c"):
            if cell.find("{*}f") is not None or cell.get("t") == "e":
                continue
            column = re.sub(r"[0-9]+$", "", cell.get("r", ""))
            if required_columns is not None and (not re.fullmatch(r"[A-Z]+", column) or column in values):
                raise ValueError("invalid or duplicate Tracker cell")
            value = cell.findtext("{*}v", "")
            if cell.get("t") == "s":
                value = strings[int(value)]
            elif cell.get("t") == "inlineStr":
                value = _strings(cell)
            values[column] = value.strip()
        rows[number] = values
    header = rows.pop("1", {})
    if required_columns is not None and not required_columns <= set(header.values()):
        raise ValueError("missing required Tracker columns")
    if len(set(header.values())) != len(header):
        raise ValueError("duplicate Tracker column headers")
    return {number: {label: row.get(col, "") for col, label in header.items()}
            for number, row in rows.items()}


def _load_sheets(content, *, required_columns=None):
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        if required_columns is not None and len(set(archive.namelist())) != len(archive.namelist()):
            raise ValueError("duplicate Tracker archive member")
        book = _xml(archive, "xl/workbook.xml")
        relations = {node.get("Id"): node.get("Target", "") for node in
                     _xml(archive, "xl/_rels/workbook.xml.rels")
                     if node.get("TargetMode") != "External"}
        entries = {}
        for node in book.findall(".//{*}sheet"):
            if node.get("name") not in SHEETS:
                continue
            reference = next((value for key, value in node.attrib.items() if key.endswith("}id")), None)
            target = relations.get(reference, "")
            path = PurePosixPath(target.lstrip("/") if target.startswith("/") else "xl/" + target)
            if not re.fullmatch(r"xl/worksheets/sheet[0-9]+\.xml", str(path)):
                raise ValueError("unexpected Tracker sheet path")
            if required_columns is not None and (node.get("name") in entries or str(path) in entries.values()):
                raise ValueError("duplicate Tracker sheet")
            entries[node.get("name")] = str(path)
        if set(entries) != set(SHEETS):
            raise ValueError("missing required Tracker sheet")
        strings = [_strings(item) for item in _xml(archive, "xl/sharedStrings.xml")] if (
            "xl/sharedStrings.xml" in archive.namelist()) else []
        return {name: _sheet(archive, member, strings, required_columns=required_columns[name] if required_columns else None)
                for name, member in entries.items()}


def _key(value):
    return " ".join(value.casefold().split())


def _role_state(row):
    decision = _key(row["Decision"])
    if decision == "reject" or decision == "excluded":
        return "rejected"
    if decision.startswith("submitted"):
        return "submitted"
    kit = _key(row.get("Preparation / application kit", ""))
    if row.get("Stage") == "Build" or re.search(r"\b(?:prepared|drafted|tailored)\b", kit):
        if not re.search(r"\b(?:not|never|pending|to be)\s+(?:yet\s+)?(?:prepared|drafted|tailored)\b", kit):
            return "prepared"
    return "known"


def read_tracker(content):
    sheets = _load_sheets(content)
    expected = {
        "Employers": {"Employer key", "Employer or division"},
        "Roles": {"Record ID", "Employer", "Employer key", "Requisition ID", "Decision"},
        "Confirmed submissions": {"Employer", "Requisition", "Canonical Roles row"},
    }
    for name, columns in expected.items():
        if not columns <= next(iter(sheets[name].values()), {}).keys():
            raise ValueError(f"unexpected Tracker schema: {name}")
    employers = []
    for row in sheets["Employers"].values():
        if row["Employer key"] and row["Employer or division"]:
            employers.append({"key": row["Employer key"], "name": row["Employer or division"],
                              "domain": row.get("Domain"), "ats_candidate": row.get("ATS account"),
                              "careers_url": row.get("Careers URL"), "aliases": [],
                              "unresolved_alias_parent_note": row.get("Aliases and parent")})
    by_key = {row["key"]: row for row in employers}
    if len(by_key) != len(employers):
        raise ValueError("duplicate permanent Tracker employer ID")
    by_name = {}
    for row in employers:
        by_name.setdefault(_key(row["name"]), []).append(row["key"])
    roles, canonical = [], {}
    for number, row in sheets["Roles"].items():
        if not row["Record ID"]:
            continue
        matches = by_name.get(_key(row["Employer"]), [])
        key = row["Employer key"] or (matches[0] if len(matches) == 1 else "")
        role = {"id": row["Record ID"], "employer_key": key, "employer_name": row["Employer"],
                "requisition": row["Requisition ID"], "state": _role_state(row)}
        role["lever_urls"] = sorted({match.group().lower() for field in ("Source", "Evidence URL", "Form URL")
                                    for match in re.finditer(r"https://jobs(?:\.eu)?\.lever\.co/[a-z0-9_-]+/"
                                                             r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\b",
                                                             row.get(field, ""), re.I)})
        canonical[number] = role
        roles.append(role)
    if len({row["id"] for row in roles}) != len(roles):
        raise ValueError("duplicate permanent Tracker role ID")
    confirmed, linked = 0, 0
    for row in sheets["Confirmed submissions"].values():
        if not row["Employer"]:
            continue
        confirmed += 1
        target = canonical.get(row["Canonical Roles row"])
        req = row["Requisition"]
        if target and _key(target["employer_name"]) == _key(row["Employer"]) and (
            not req or not target["requisition"] or req == target["requisition"]
        ):
            target["state"] = "submitted"
            linked += 1
        elif req:
            matches = by_name.get(_key(row["Employer"]), [])
            roles.append({"id": None, "employer_key": matches[0] if len(matches) == 1 else "",
                          "employer_name": row["Employer"], "requisition": req, "state": "submitted"})
    return {"employers": employers, "roles": roles, "confirmed": confirmed, "linked": linked}


def read_bank(content):
    markdown = content.decode("utf-8-sig")
    sections = re.split(r"(?m)^## ", markdown)
    active = next((part for part in sections if part.startswith("Active evidence register")), "")
    if not active:
        raise ValueError("Career Bank active evidence register missing")
    verified = " ".join(part for part in sections if part.startswith(
        ("Employment and education", "Confirmations across roles")))
    if not verified:
        raise ValueError("Career Bank experience sections missing")
    evidence = {}
    for key, terms in CAPABILITIES.items():
        supported = [term for term in terms if re.search(r"\b" + re.escape(term) + r"\b", verified, re.I)]
        if not supported:
            raise ValueError(f"no supported Career Bank terms for {key}")
        evidence[key] = " ".join(supported)
    return {"evidence": evidence, "register_unresolved_ids": sorted(set(re.findall(r"\bQ\d+\b", active))),
            "evidence_basis": "Career Bank experience and confirmations; IDs E1–E5 are local category IDs",
            "unresolved_claims_used": False}


def import_inputs(tracker_path, bank_path, output):
    paths = (tracker_path, bank_path)
    content = tuple(path.read_bytes() for path in paths)
    digests = tuple(hashlib.sha256(value).digest() for value in content)
    tracker, bank = read_tracker(content[0]), read_bank(content[1])
    if tuple(hashlib.sha256(path.read_bytes()).digest() for path in paths) != digests:
        raise ValueError("an input changed during read-only intake")
    if not output.resolve().is_relative_to(Path("private").resolve()):
        raise ValueError("private context output must be under private/")
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as stream:
        json.dump({"tracker": tracker, "bank": bank}, stream, ensure_ascii=False)
    return {"employers": len(tracker["employers"]), "permanent_roles": sum(bool(r["id"]) for r in tracker["roles"]),
            "ats_candidates": sum(bool(r["ats_candidate"]) for r in tracker["employers"]),
            "confirmed": tracker["confirmed"], "confirmed_linked": tracker["linked"],
            "prepared": sum(r["state"] == "prepared" for r in tracker["roles"]),
            "rejected": sum(r["state"] == "rejected" for r in tracker["roles"]),
            "capabilities": len(bank["evidence"]), "source_hashes_unchanged": True}


def reconcile_role(tracker, name, job_id, source_url=None):
    normalized = _key(name)
    matches = [employer for employer in tracker["employers"]
               if normalized in {_key(employer["name"]), *map(_key, employer["aliases"])}]
    if len(matches) > 1:
        return {"status": "ambiguous_employer", "employer_id": None, "opportunity_ids": []}
    employer_id = matches[0]["key"] if matches else None
    roles = [role for role in tracker["roles"] if (
        (employer_id and role["employer_key"] == employer_id) or
        (not role["employer_key"] and _key(role.get("employer_name", "")) == normalized))]
    exact = [role for role in roles if role["requisition"] == job_id]
    if source_url and re.fullmatch(r"https://jobs(?:\.eu)?\.lever\.co/[^/?]+/[a-fA-F0-9-]+/?", source_url):
        canonical = source_url.rstrip("/").lower()
        exact.extend(role for role in tracker["roles"] if canonical in role.get("lever_urls", []))
    states = {role["state"] for role in exact}
    status = "employer_matched" if employer_id else "no_exact_tracker_match"
    for state, label in (("submitted", "prior_submitted_role"), ("prepared", "prior_prepared_role"),
                         ("rejected", "prior_rejected_role"), ("known", "known_role")):
        if state in states:
            status = label
            break
    if status in ("known_role", "employer_matched", "no_exact_tracker_match") and any(
        role["state"] in ("submitted", "prepared") for role in roles
    ):
        status = "prior_employer_activity"
    return {"status": status, "employer_id": employer_id,
            "opportunity_ids": sorted({role["id"] for role in exact if role["id"]})}
