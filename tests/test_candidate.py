import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from discovery.candidate import build_snapshot
from discovery.corpus import build_corpus
from tests.test_corpus import jobicy, jobicy_feed
from io import BytesIO
from xml.sax.saxutils import escape
from zipfile import ZipFile


def tracker_bytes():
    sheets = {
        "Employers": [["Employer key", "Employer or division"], ["e-1", "Example"]],
        "Roles": [["Record ID", "Employer", "Employer key", "Requisition ID", "Decision"],
                  ["legacy-role", "Example", "e-1", "1", "rejected"]],
        "Confirmed submissions": [["Employer", "Requisition", "Canonical Roles row"], ["Example", "1", "2"]],
    }
    stream = BytesIO()
    with ZipFile(stream, "w") as book:
        members = list(enumerate(sheets, 1))
        refs = "".join(f'<sheet name="{name}" r:id="r{i}"/>' for i, name in members)
        book.writestr("xl/workbook.xml", f'<workbook xmlns:r="urn:relationships"><sheets>{refs}</sheets></workbook>')
        rels = "".join(f'<Relationship Id="r{i}" Target="worksheets/sheet{i}.xml"/>' for i, _ in members)
        book.writestr("xl/_rels/workbook.xml.rels", f"<Relationships>{rels}</Relationships>")
        for i, name in members:
            rows = []
            for number, values in enumerate(sheets[name], 1):
                cells = "".join(f'<c r="{chr(65 + column)}{number}" t="inlineStr"><is><t>{escape(value)}</t></is></c>'
                                for column, value in enumerate(values))
                rows.append(f'<row r="{number}">{cells}</row>')
            book.writestr(f"xl/worksheets/sheet{i}.xml", "<worksheet><sheetData>" + "".join(rows) + "</sheetData></worksheet>")
    return stream.getvalue()


ROOT = Path(__file__).resolve().parents[1]


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def source(locator="synthetic record"):
    return {"source": "fixture", "locator": locator}


def inputs(person="technical", profession="software", floor=90000):
    claim = {"evidence_id": "proof/software-α", "claim_key": "professional/experience",
             "claim": profession + " work", "status": "confirmed", "provenance": source(),
             "capabilities": [profession], "observed_on": None, "limitations": ["No years established"]}
    profile = {"schema_version": "e003-candidate-profile-v1", "profile_id": person,
               "evidence": [claim], "limitations": None}
    constraints = {name: {"mode": "unknown", "value": None} for name in
                   ("locations", "residence", "work_authorization", "transit", "travel", "vehicle", "employment_types",
                    "schedule", "compensation", "role_families", "sectors", "employer_exclusions", "employer_deduplication")}
    constraints["locations"] = {"mode": "hard", "value": ["US-WA"]}
    constraints["compensation"] = {"mode": "preference", "value": {
        "floor": floor, "currency": "USD", "basis": "base", "period": "annual",
        "allow_overlap": False, "allow_hourly_conversion": None}}
    policy = {"schema_version": "e003-search-policy-v1", "profile_id": person, "constraints": constraints}
    history = {"schema_version": "e003-candidate-history-v1", "profile_id": person, "coverage": "partial",
               "events": [], "employer_controls": []}
    return profile, policy, history


def submission(event_id="app-001", employer="jobicy:company:alpha", vacancy="jobicy:1", state="submitted"):
    return {"event_id": event_id, "employer_id": employer, "employer_label": "Example",
            "posting_id": vacancy, "status": state, "date": None, "provenance": source(event_id)}


def control(control_id="employer-001", employer="jobicy:company:alpha", status="suppress"):
    return {"control_id": control_id, "employer_id": employer, "employer_label": "Example",
            "status": status, "date": None, "provenance": source(control_id)}


class CandidateTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        data = {"observed": "2026-12-31T23:00:00Z", "feeds": [
            jobicy_feed(jobicy(1, "Example", "alpha"), jobicy(2, "Example", "beta"))]}
        (self.root / "source.json").write_bytes(encoded(data))
        spec = {"schema_version": "e003-discovery-spec-v1", "network_mode": "offline",
                "scope": "Synthetic archive", "as_of": "2027-01-01T00:00:00Z",
                "max_postings": 2, "max_age_hours": 12,
                "feeds": [{"provider": "jobicy", "board": None, "snapshot": "source.json",
                           "permission": "public_read_only"}]}
        self.corpus = encoded(build_corpus(spec, self.root))
        self.profile, self.policy, self.history = inputs()

    def build(self):
        return build_snapshot(self.corpus, self.profile, self.policy, self.history)

    def test_inputs_version_independently_on_same_frozen_bytes(self):
        baseline = self.build()
        for name in ("profile", "policy", "history"):
            self.profile, self.policy, self.history = inputs()
            if name == "profile":
                self.profile["limitations"] = ["Credential renewal unknown"]
            elif name == "policy":
                self.policy["constraints"]["compensation"]["value"]["floor"] = 110000
            else:
                self.history["events"] = [submission()]
            changed = self.build()
            self.assertEqual({key for key in baseline["versions"] if baseline["versions"][key] != changed["versions"][key]},
                             {name})
            self.assertEqual(changed["corpus_sha256"], hashlib.sha256(self.corpus).hexdigest())
            self.assertEqual(changed, self.build())

    def test_distinct_professions_unknowns_and_policy_modes(self):
        for person, profession, region, floor in (
            ("commercial", "account management", "US-NY", 70000),
            ("technical", "software engineering", "CA-BC", 120000),
            ("licensed", "industrial electrical", "GB-ENG", 45000),
        ):
            self.profile, self.policy, self.history = inputs(person, profession, floor)
            self.profile["evidence"][0]["evidence_id"] = "arbitrary/" + person
            self.policy["constraints"]["locations"]["value"] = [region]
            self.policy["constraints"]["employer_exclusions"] = {"mode": "none", "value": None}
            self.history = None
            prepared = self.build()
            self.assertEqual(prepared["profile"]["evidence"][0]["capabilities"], [profession])
            self.assertEqual(prepared["policy"]["constraints"]["locations"], {"mode": "hard", "value": [region]})
            self.assertEqual(prepared["policy"]["constraints"]["compensation"]["mode"], "preference")
            self.assertEqual(prepared["policy"]["constraints"]["vehicle"]["mode"], "unknown")
            self.assertEqual(prepared["policy"]["constraints"]["employer_exclusions"]["mode"], "none")
            self.assertEqual(prepared["history"]["coverage"], "unknown")

    def test_conflicts_preserved_and_no_name_based_merge(self):
        claim = self.profile["evidence"][0]
        self.profile["evidence"].append(claim | {"evidence_id": "second", "claim": "different scope", "status": "disputed"})
        self.history["events"] = [submission(), submission("app-002", state="rejected"),
                                  submission("app-003", employer="jobicy:company:beta", vacancy="jobicy:2"),
                                  submission("app-004", employer="jobicy:company:beta", vacancy="jobicy:1"),
                                  submission("app-005", employer=None, vacancy=None)]
        self.history["employer_controls"] = [control(), control("second", status="do_not_suppress")]
        prepared = self.build()
        self.assertEqual(len(prepared["profile"]["evidence"]), 2)
        self.assertEqual(len(prepared["history"]["events"]), 5)
        self.assertEqual(len(prepared["history"]["employer_controls"]), 2)
        self.assertEqual({issue["kind"] for issue in prepared["review_flags"]},
                         {"evidence_conflict", "vacancy_history_conflict", "employer_control_conflict",
                          "ambiguous_employer_label", "posting_employer_mismatch"})
        self.assertNotIn("decisions", prepared)

    def test_missing_history_is_not_explicit_empty_history(self):
        self.history = None
        missing = self.build()
        self.profile, self.policy, self.history = inputs()
        self.history["coverage"] = "complete"
        empty = self.build()
        self.assertNotEqual(missing["versions"]["history"], empty["versions"]["history"])
        self.assertEqual(empty["history"]["events"], [])
        self.assertEqual(missing["history"]["coverage"], "unknown")

    def test_malformed_cross_profile_and_duplicate_ids_fail(self):
        self.history["profile_id"] = "another"
        with self.assertRaisesRegex(ValueError, "profile_id"):
            self.build()
        self.history["profile_id"] = self.profile["profile_id"]
        self.profile["evidence"] *= 2
        with self.assertRaisesRegex(ValueError, "duplicate evidence_id"):
            self.build()
        self.profile["evidence"].pop()
        self.policy["constraints"]["compensation"]["value"]["floor"] = True
        with self.assertRaisesRegex(ValueError, "compensation"):
            self.build()
        self.policy["constraints"]["compensation"] = {"mode": "unknown", "value": 100000}
        with self.assertRaisesRegex(ValueError, "compensation"):
            self.build()

    def cli(self, *extra):
        return subprocess.run([sys.executable, "-B", "-m", "discovery", "profile", "--corpus", "corpus.json",
                               "--input", "candidate.json", "--policy", "policy.json", *extra], cwd=self.root,
                              env=os.environ | {"PYTHONPATH": str(ROOT)}, capture_output=True, text=True)

    def write_inputs(self):
        files = {"corpus.json": self.corpus, "candidate.json": encoded(self.profile),
                 "policy.json": encoded(self.policy), "history.json": encoded(self.history)}
        for name, raw in files.items():
            (self.root / name).write_bytes(raw)
        return files

    def test_cli_never_overwrites_or_logs_evidence_and_identifies_raw_changes(self):
        files = self.write_inputs()
        first = self.cli("--history", "history.json", "--out", "private/first.json")
        self.assertEqual(first.returncode, 0, first.stderr)
        original = json.loads((self.root / "private/first.json").read_bytes())
        self.assertNotIn("software work", first.stdout + first.stderr)
        self.assertEqual(self.cli("--history", "history.json", "--out", "private/first.json").returncode, 1)
        self.assertEqual(self.cli("--out", "candidate.json").returncode, 2)
        self.assertEqual({name: (self.root / name).read_bytes() for name in files}, files)
        (self.root / "candidate.json").write_bytes(files["candidate.json"] + b"\n")
        second = self.cli("--history", "history.json", "--out", "private/second.json")
        self.assertEqual(second.returncode, 0, second.stderr)
        later = json.loads((self.root / "private/second.json").read_bytes())
        self.assertEqual(original["versions"], later["versions"])
        self.assertNotEqual(original["source_sha256"]["profile"], later["source_sha256"]["profile"])
        self.assertEqual(original["source_sha256"]["corpus"], later["source_sha256"]["corpus"])

    def test_legacy_md_and_xlsx_are_explicit_and_read_only(self):
        self.write_inputs()
        markdown = b"## Employment and education\n- Installed switchgear.\n## Active evidence register\nQ9 Pending\n"
        (self.root / "legacy.md").write_bytes(markdown)
        xlsx = tracker_bytes()
        (self.root / "legacy.xlsx").write_bytes(xlsx)
        run = self.cli("--input", "legacy.md", "--input-format", "legacy-md",
                       "--history", "legacy.xlsx", "--history-format", "legacy-xlsx", "--out", "private/legacy.json")
        self.assertEqual(run.returncode, 0, run.stderr)
        snapshot = json.loads((self.root / "private/legacy.json").read_bytes())
        evidence = snapshot["profile"]["evidence"]
        self.assertEqual([(row["claim"], row["status"]) for row in evidence], [("- Installed switchgear.", "unconfirmed")])
        self.assertEqual(evidence[0]["capabilities"], [])
        history = snapshot["history"]
        self.assertEqual(history["coverage"], "partial")
        self.assertIn("submitted", {row["status"] for row in history["events"]})
        self.assertTrue(all(row["posting_id"] is None for row in history["events"]))
        self.assertEqual(history["employer_controls"], [])
        self.assertIn("legacy_history_reference_overlap", {flag["kind"] for flag in snapshot["review_flags"]})
        self.assertEqual((self.root / "legacy.md").read_bytes(), markdown)
        self.assertEqual((self.root / "legacy.xlsx").read_bytes(), xlsx)

    def test_missing_or_outside_corpus_history_is_not_a_decision(self):
        self.history["events"] = [submission(vacancy="jobicy:999")]
        prepared = self.build()
        self.assertEqual(prepared["review_flags"][0]["kind"], "posting_not_in_corpus")
        self.assertEqual(prepared["history"]["events"][0]["posting_id"], "jobicy:999")
        with self.assertRaisesRegex(ValueError, "corpus"):
            build_snapshot(b'{"schema_version":"e003-corpus-v1","postings":[]}', self.profile, self.policy, self.history)
