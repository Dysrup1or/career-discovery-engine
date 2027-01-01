import copy
import json
import tempfile
import unittest
from pathlib import Path

from functools import partial
from discovery.assessment import assess_corpus as _assess_corpus
from discovery.candidate import build_snapshot
from discovery.evidence_audit import EvidenceAuditError, audit_run
from tests.test_assessment import candidate, corpus_bytes, fact, posting
from tests.test_candidate import submission
from verify_contract import check, digest
from tests.test_verify_contract import fixture

# Historical G3/G4 compensation regressions stay pinned to their explicit mode.
assess_corpus = partial(_assess_corpus, historical_compensation=True)


class EvidenceAuditTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.corpus = corpus_bytes(self.root,
            posting(1, "AWS certification required.", "Work location: US-WA",
                    "Base salary: USD 80,000 per year.", "On-Target Earnings (OTE): Up to USD 140,000 annually (includes base + commission)."),
            posting(2, "AWS certification required.", "Work location: US-WA"))
        profile, policy, history = candidate()
        profile["evidence"] = [fact("proof", "Credential: AWS certification = held"),
                               fact("unrelated", "Credential: active nursing license = held")]
        history["events"] = [submission(vacancy="jobicy:2")]
        self.bundle = build_snapshot(self.corpus, profile, policy, history)
        self.run_data = assess_corpus(self.corpus, self.bundle)
        self.expected = digest(json.loads(self.corpus))

    def audit(self, data=None, bundle=None, corpus=None):
        return audit_run(corpus or self.corpus, bundle or self.bundle, data or self.run_data, self.expected)

    def test_independent_reference_and_binding_validation(self):
        self.assertEqual(self.audit()["postings"], 2)
        for change in ("unsupported-excerpt", "wrong-candidate-id", "wrong-policy", "wrong-history", "wrong-identity",
                       "changed-pay-amount", "relabel-ote-as-base", "wrong-candidate-term", "changed-corpus"):
            altered = copy.deepcopy(self.run_data)
            row = altered["decisions"][0]
            corpus_bytes = None
            if change == "unsupported-excerpt":
                row["requirements"][0]["evidence"][0]["excerpt"] = "Invented license requirement"
            elif change == "wrong-candidate-id":
                row["confirmed_evidence_refs"] = ["unrelated"]
            elif change == "wrong-policy":
                row["checks"]["compensation"]["policy"]["value"]["floor"] = 1
            elif change == "wrong-history":
                row["checks"]["history"]["vacancy_event_refs"] = ["app-001"]
            elif change == "wrong-identity":
                row["employer_id"] = "jobicy:company:other"
            elif change == "changed-pay-amount":
                row["compensation"][0]["high"] = "900000"
            elif change == "relabel-ote-as-base":
                row["compensation"][1]["basis"] = "base"
            elif change == "wrong-candidate-term":
                row["requirements"][0]["paths"][0]["conditions"][0]["term"] = "active nursing license"
            else:
                corpus_bytes = self.corpus.replace(b"Coordinator", b"Different")
            with self.subTest(change=change), self.assertRaises(EvidenceAuditError):
                self.audit(altered, corpus=corpus_bytes)

    def test_offline_record_cannot_be_released_with_fabricated_receipts(self):
        altered = copy.deepcopy(self.run_data)
        row = altered["decisions"][0]
        row["decision"] = "qualified"
        row["blocking_questions"] = []
        row["release_checks"] = dict.fromkeys(row["release_checks"], "verified")
        row["verification_refs"] = dict.fromkeys(row["release_checks"], "plausible-looking-receipt")
        with self.assertRaisesRegex(EvidenceAuditError, "offline release"):
            self.audit(altered)

    def test_standalone_rejects_offline_qualified_even_with_all_receipt_fields(self):
        corpus, runs = fixture()
        runs[0]["mode"] = "offline_screening"
        with self.assertRaisesRegex(ValueError, "offline screening cannot attest"):
            check(corpus, runs)

    def test_confirmed_but_contradictory_claim_cannot_clear(self):
        profile, policy, history = candidate()
        profile["evidence"] = [fact("proof", "Credential: AWS certification = held"),
                               fact("contrary", "Credential: AWS certification = not held")]
        bundle = build_snapshot(self.corpus, profile, policy, history)
        result = assess_corpus(self.corpus, bundle)
        self.assertEqual(result["decisions"][0]["requirements"][0]["verdict"], "unknown")
        self.assertNotEqual(result["decisions"][0]["screening_state"], "cleared")
        self.audit(result, bundle=bundle)

    def test_compensation_recovery_without_filling_missing_applicability(self):
        corpus = corpus_bytes(self.root,
            posting(1, "Annual Base Salary", "$100,000–$120,000 USD"),
            posting(2, "The base salary range for this full-time position is $120,000–$150,000 annually, with an on-target earnings (OTE) range of $240,000–$300,000."),
            posting(3, "Base Salary Range: $70,000 – $80,000 USD annually",
                    "On-Target Earnings (OTE): Up to $140,000 USD annually (includes base + commission)."),
            posting(4, "For Colorado-based roles: Minimum annual base salary of $185,000."),
            posting(5, "Base Pay Range", "$100,000–$127,500 USD"))
        profile, policy, history = candidate()
        bundle = build_snapshot(corpus, profile, policy, history)
        run = assess_corpus(corpus, bundle)
        checks = [row["checks"]["compensation"]["verdict"] for row in run["decisions"]]
        self.assertEqual(checks, ["met", "unknown", "met", "unknown", "unknown"])
        self.assertEqual([pay["basis"] for pay in run["decisions"][1]["compensation"] if pay["status"] == "stated"],
                         ["base", "ote"])
        self.assertTrue(run["decisions"][0]["compensation"][0]["label_evidence"])
        self.assertEqual(audit_run(corpus, bundle, run, digest(json.loads(corpus)))["postings"], 5)
