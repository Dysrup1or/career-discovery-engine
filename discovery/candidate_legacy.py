"""Optional, deliberately lossy legacy adapters; never infer modern evidence or identities."""
import re
from urllib.parse import quote
from xml.etree import ElementTree
from zipfile import BadZipFile

from discovery.candidate import HISTORY, PROFILE, InvalidInput
from discovery.private_inputs import _load_sheets

BANK_SECTIONS = ("Employment and education", "Confirmations across roles")
TRACKER_COLUMNS = {
    "Employers": {"Employer key", "Employer or division"},
    "Roles": {"Record ID", "Employer", "Employer key", "Requisition ID", "Decision"},
    "Confirmed submissions": {"Employer", "Requisition", "Canonical Roles row"},
}


def bank_profile(raw, profile_id):
    lines = raw.decode("utf-8-sig").splitlines()
    heading = None
    evidence = []
    for number, line in enumerate(lines, 1):
        if re.match(r"^#{1,2}\s", line):
            heading = line.lstrip("#").strip() if line.startswith("## ") else None
            continue
        if heading not in BANK_SECTIONS or not line.strip():
            continue
        evidence.append({"evidence_id": f"legacy-bank-line-{number}", "claim_key": f"legacy-bank-line-{number}",
                         "claim": line.strip(), "status": "unconfirmed",
                         "provenance": {"source": "legacy-career-bank-md", "locator": f"{heading}, line {number}"},
                         "capabilities": [], "observed_on": None,
                         "limitations": ["Literal legacy excerpt; no capability or credential verified"]})
    if not evidence:
        raise InvalidInput("legacy Career Bank has no supported experience sections")
    return {"schema_version": PROFILE, "profile_id": profile_id, "evidence": evidence, "limitations": [
        "Only literal experience and confirmation section excerpts imported; other sections remain in the source"
    ]}


def _event(sheet, number, row, state, role):
    employer_key = (row.get("Employer key") or None) if role else None
    external_ids = {
        key: row[column] for key, column in (
            ("tracker_employer_key", "Employer key"), ("tracker_role_id", "Record ID"),
            ("legacy_requisition", "Requisition ID" if role else "Requisition"),
            ("canonical_roles_row", "Canonical Roles row"),
        ) if row.get(column)
    }
    return {"event_id": f"tracker-{'role' if role else 'submission'}-{number}",
            "employer_id": f"legacy-tracker:{quote(employer_key, safe='')}" if employer_key else None,
            "employer_label": row.get("Employer") or None, "posting_id": None, "date": None, "status": state,
            "provenance": {"source": "legacy-tracker-xlsx", "locator": f"{sheet}, row {number}",
                           "external_ids": external_ids}}


def tracker_history(raw, profile_id):
    try:
        sheets = _load_sheets(raw, required_columns=TRACKER_COLUMNS)
    except (BadZipFile, ElementTree.ParseError, ValueError, KeyError, IndexError, TypeError, OSError):
        raise InvalidInput("invalid legacy Tracker workbook") from None
    events = []
    for number, row in sheets["Roles"].items():
        if not any(row.get(key) for key in TRACKER_COLUMNS["Roles"]):
            continue
        token = row["Decision"].strip().casefold()
        state = {
            "submitted": "submitted", "prepared": "prepared", "reject": "rejected",
            "rejected": "rejected", "withdrawn": "withdrawn",
        }.get(token, "unknown")
        events.append(_event("Roles", number, row, state, role=True))
    for number, row in sheets["Confirmed submissions"].items():
        if any(row.get(key) for key in TRACKER_COLUMNS["Confirmed submissions"]):
            events.append(_event("Confirmed submissions", number, row, "submitted", role=False))
    return {"schema_version": HISTORY, "profile_id": profile_id, "coverage": "partial",
            "events": events, "employer_controls": []}
