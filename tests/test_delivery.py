import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from discovery.delivery import deliver


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.source = self.root / "archive"
        self.source.mkdir()
        self.exports = self.root / "exports"
        self.row = {
            "source": "lever", "job_id": "x-1", "source_url": "https://example.com/jobs/x-1",
            "agency": "Fixture & Co.", "title": "<script>bad()</script>",
            "ranking": {"score": 9, "components": {}, "evidence_ids": []}, "e002_rank": 1,
            "requirements": {"status": "extracted", "evidence": [{"span": "Contact recruiter@example.com."}]}, "compensation": [],
            "geography": {"status": "unverified"}, "pay_floor_status": "unverified",
            "tracker_match": {"status": "no_exact_tracker_match", "employer_id": "PRIVATE-ID"},
            "hard_conflicts": [], "first_seen": "2026-01-01T00:00:00Z",
            "last_seen": "2026-01-02T00:00:00Z", "private_profile": "PRIVATE-PROFILE",
            "experiment": "E002", "review_checks": [],
        }
        self.write_source()
        (self.source / "summary.json").write_text('{"postings":1,"shortlist":1}', encoding="utf-8")

    def write_source(self):
        for name in ("review.jsonl", "opportunities.jsonl"):
            (self.source / name).write_text(json.dumps(self.row) + "\n", encoding="utf-8")

    def package(self, **kwargs):
        return deliver(self.source, self.exports, "1" * 40, "2" * 40, **kwargs)

    def test_portable_export_omits_private_fields_and_never_promotes_rank(self):
        run = self.package()
        latest = self.exports / "latest"
        self.assertFalse((latest / "Builder_Ready.json").exists())
        self.assertTrue((run / "Manifest.json").is_file())
        with ZipFile(latest / "Review_Package.zip") as archive:
            self.assertEqual(set(archive.namelist()), {"Review.html", "Qualification_Package.json", "Manifest.json"})
            payload = json.loads(archive.read("Qualification_Package.json"))
            self.assertEqual(payload["shortlist"], [{"source": "lever", "job_id": "x-1"}])
            self.assertNotIn("PRIVATE", json.dumps(payload))
            self.assertNotIn("recruiter@example.com", json.dumps(payload))
            self.assertIn(b"&lt;script&gt;", archive.read("Review.html"))
            self.assertNotIn(b"<script>", archive.read("Review.html"))

    def test_bad_input_and_failed_promotion_leave_latest_intact(self):
        before = self.package()
        manifest = (before / "Manifest.json").read_bytes()
        (self.source / "opportunities.jsonl").write_text(json.dumps(self.row | {"job_id": "mismatch"}))
        with self.assertRaises(ValueError):
            self.package()
        self.write_source()
        rename = Path.rename

        def fail_latest(path, dest):
            if path.name == "pending" and dest.name == "latest":
                raise OSError("simulated promotion failure")
            return rename(path, dest)

        with patch.object(Path, "rename", fail_latest), self.assertRaises(OSError):
            self.package()
        self.assertEqual((self.exports / "latest" / "Manifest.json").read_bytes(), manifest)
        self.assertEqual((before / "Manifest.json").read_bytes(), manifest)

    def test_explicit_decision_must_be_reconciled_and_bound_to_current_evidence(self):
        from hashlib import sha256

        decision = self.root / "decisions.json"
        payload = {
            "review_sha256": sha256((self.source / "review.jsonl").read_bytes()).hexdigest(),
            "decisions": [{"source": "lever", "job_id": "x-1", "independently_qualified": True,
                           "history_reconciled": True, "history_disposition": "clear_for_preparation",
                           "verified_at": "2026-01-05T00:00:00Z", "evidence_url": "https://example.com/jobs/x-1"}],
        }
        decision.write_text(json.dumps(payload))
        self.package(decisions=decision)
        ready = json.loads((self.exports / "latest" / "Builder_Ready.json").read_bytes())
        self.assertEqual(len(ready["records"]), 1)
        payload["review_sha256"] = "0" * 64
        decision.write_text(json.dumps(payload))
        with self.assertRaises(ValueError):
            self.package(decisions=decision)

    def test_unmanaged_latest_is_not_replaced(self):
        latest = self.exports / "latest"
        latest.mkdir(parents=True)
        (latest / "handwritten.txt").write_text("keep")
        with self.assertRaises(ValueError):
            self.package()
        self.assertEqual((latest / "handwritten.txt").read_text(), "keep")

class DiagnosticPrivacyTests(unittest.TestCase):
    def test_diagnostic_ids_read_only_from_optional_private_input(self):
        from discovery.experiment import load_diagnostics

        with TemporaryDirectory() as temp:
            path = Path(temp) / "diagnostics.json"
            self.assertEqual(load_diagnostics(path), set())
            path.write_text('[{"source":"lever","job_id":"fixture"}]', encoding="utf-8")
            self.assertEqual(load_diagnostics(path), {("lever", "fixture")})
