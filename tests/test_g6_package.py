import tempfile
import unittest
from pathlib import Path

from discovery.corpus import _encoded, _sha
from scripts.package_g6 import build_live_corpus, handoff_row, page


class G6PackageTest(unittest.TestCase):
    def test_bounded_nyc_adapter_keeps_original_hash_and_does_not_invent_apply_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            row = {"job_id": "123", "posting_type": "External", "agency": "TEST AGENCY",
                   "business_title": "Coordinator", "job_description": "Coordinate vendors",
                   "minimum_qual_requirements": "Experience & a license", "work_location": "Queens"}
            raw = _encoded({"observed": "2027-01-01T10:00:00+00:00", "rows": [row, row]})
            (root / "nyc-snapshot.json").write_bytes(raw)
            receipts = {"jobicy": {"state": "failed"}, "lever": {"state": "failed"}, "nyc": {"state": "captured"}}
            corpus = build_live_corpus(root, receipts)
            self.assertEqual(corpus["coverage_state"], "partial")
            self.assertEqual(len(corpus["postings"]), 1)
            job = corpus["postings"][0]
            self.assertEqual(job["posting_id"], "nyc:123")
            self.assertEqual(job["content_hash"], _sha(_encoded(row)))
            self.assertEqual([obs["row"] for obs in job["observations"]], [1, 2])
            self.assertEqual(job["observations"][0]["snapshot_sha256"], _sha(raw))
            self.assertIsNone(job["application_url"])
            self.assertEqual(corpus["coverage"][-1]["duplicates"], 1)
            self.assertIn("Experience &amp; a license", job["source_fields"]["lists"][0]["content"])

    def test_package_handoff_does_not_claim_live_or_confirmed_qualification(self):
        post = {"employer_name": "<script>test</script>", "title": "<img>Coordinator", "provider": "nyc",
                "source_url": "https://data.cityofnewyork.us/resource/example", "application_url": None,
                "source_fields": {"descriptionPlain": "Coordinate", "jobGeo": "Queens"}, "content_hash": "test", "observations": []}
        assessment = {"posting_id": "nyc:123", "employer_id": "nyc:agency:test", "compensation": [], "review_rank": 1,
                      "professional_match": {"score": 0}, "confirmed_evidence_refs": [], "requirements": [],
                      "checks": {}, "decision": "conditional", "screening_state": "needs_review",
                      "reasons": ["history_unresolved"], "blocking_questions": ["Check <availability>"]}
        handoff = handoff_row(assessment, post, {"application_reconciliation": "unresolved_not_confirmed_new"})
        self.assertFalse(handoff["independently_qualified"])
        self.assertIsNone(handoff["vacancy_url"])
        rendered = page([handoff], [handoff], {"unique_vacancies": 1})
        self.assertNotIn("<script>", rendered)
        self.assertNotIn("<img>", rendered)
        self.assertIn("Check &lt;availability&gt;", rendered)
