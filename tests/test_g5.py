import json
from pathlib import Path
import tempfile
import unittest

from discovery.assessment import assess_corpus
from discovery.candidate import build_snapshot
from discovery.screening import assess, load_policy
from tests.test_assessment import candidate, corpus_bytes, fact, posting


VARIANTS = [
    *(f"Base salary: USD {amount:,} per year." for amount in (40000,55000,64900,65000,65100,85000,150000)),
    "", "Base salary: USD 30 per hour.", "Commission: USD 100,000 per year.",
    "Base salary: USD 60,000 to USD 75,000 per year.",
]


class G5Test(unittest.TestCase):
    def test_pay_does_not_change_decisions_rank_or_matching(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rows = [posting(n, "AWS certification required.", "Work location: US-WA", text, slug="one")
                    | {"salaryMin": n * 10000 if text else None, "salaryCurrency": "USD" if text else None}
                    for n, text in enumerate(VARIANTS, 1)]
            data = corpus_bytes(root, *rows)
            profile, policy, history = candidate()
            profile["evidence"] = [fact("aws", "Credential: AWS certification = held")]
            bundle = build_snapshot(data, profile, policy, history)
            run = assess_corpus(data, bundle)
            self.assertEqual(len(run["decisions"]), len(VARIANTS))
            records = sorted(run["decisions"], key=lambda row: row["posting_id"])
            self.assertEqual([row["review_rank"] for row in records], list(range(1,len(records)+1)))
            self.assertEqual(len({(r["decision"], r["screening_state"], tuple(r["reasons"]),
                                   r["professional_match"]["score"]) for r in records}), 1)
            self.assertTrue(all("compensation" not in row["checks"] for row in records))
            self.assertTrue(any(c.get("period") == "hourly" for r in records for c in r["compensation"]))
            self.assertTrue(any(c.get("basis") == "commission" for r in records for c in r["compensation"]))
            self.assertTrue(any(not r["compensation"] for r in records))
            policy["constraints"]["compensation"] = {"mode":"unknown", "value":None}
            no_rule = assess_corpus(data, build_snapshot(data, profile, policy, history))
            self.assertEqual(records, sorted(no_rule["decisions"], key=lambda row: row["posting_id"]))

    def test_legacy_active_screen_pay_text_is_descriptive_only(self):
        policy = load_policy() | {"annual_base_floor_usd":65000}
        decisions = []
        for variant in VARIANTS:
            row = assess({"job_id":"1","title":"Coordinator","source":"jobicy","agency":"Example",
                          "description":"Coordinate procurement. " + variant}, policy, compensation_neutral=True)
            decisions.append((row["outcome"], row["ranking"], row["reasons"]))
        self.assertEqual(decisions, [decisions[0]] * len(VARIANTS))

    def test_compensation_heading_does_not_hide_adjacent_mandatory_text(self):
        with tempfile.TemporaryDirectory() as directory:
            data = corpus_bytes(Path(directory), posting(1, "Compensation", "USD 30 per hour.",
                "Compensation analyst experience required.", "Work location: US-WA"))
            profile, policy, history = candidate()
            profile["evidence"] = [fact("no-analyst", "Experience: compensation analyst = 0 years")]
            (row,) = assess_corpus(data, build_snapshot(data, profile, policy, history))["decisions"]
            self.assertEqual(row["decision"], "ineligible")
            self.assertEqual(row["requirements"][0]["verdict"], "unmet")
            self.assertEqual(row["checks"]["geography"]["verdict"], "met")

    def test_rank_portability_and_no_profile_identifier_signal(self):
        with tempfile.TemporaryDirectory() as directory:
            data = corpus_bytes(Path(directory), posting(1, "AWS certification required.", "Customer onboarding experience preferred."),
                                posting(2, "AWS certification required.", "Industrial maintenance experience preferred."))
            orders = []
            for person, discipline in (("technical", "industrial maintenance"), ("commercial", "customer onboarding"),
                                       ("identifier-only-change", "customer onboarding")):
                profile, policy, history = candidate(person)
                profile["evidence"] = [fact("verified-experience", f"Experience: {discipline} = 3 years")]
                run = assess_corpus(data, build_snapshot(data, profile, policy, history))
                by_rank = sorted(run["decisions"], key=lambda row: row["review_rank"])
                orders.append([r["posting_id"] for r in by_rank])
                self.assertEqual(by_rank[0]["professional_match"]["classification"], "direct_partial")
                self.assertEqual(by_rank[0]["requirements"][0]["verdict"], "unknown")
            self.assertNotEqual(orders[0], orders[1])
            self.assertEqual(orders[1], orders[2])

    def test_reviewed_transfer_is_grounded_and_does_not_waive_mandatory(self):
        with tempfile.TemporaryDirectory() as directory:
            data = corpus_bytes(Path(directory),
                posting(1, "AWS certification required.", "Customer onboarding experience preferred."),
                posting(2, "AWS certification required.", "Vendor management experience preferred."))
            profile, policy, history = candidate()
            profile["evidence"] = [fact("training", "Trained users on equipment and wrote deployment guides.")]
            bundle = build_snapshot(data, profile, policy, history)
            initial = assess_corpus(data, bundle)
            row = initial["decisions"][0]
            group = next(req for req in row["requirements"] if req["modality"] == "preferred")
            mapping = {"schema_version":"e003-reviewed-relationships-v1", "corpus_sha256":bundle["corpus_sha256"],
                       "profile_version":bundle["versions"]["profile"], "relationships":[{
                           "posting_id":row["posting_id"],"requirement_id":group["requirement_id"],
                           "vacancy_excerpt":group["evidence"][0]["excerpt"],"evidence_id":"training",
                           "candidate_excerpt":"Trained users on equipment","relation":"transferable",
                           "rationale":"Direct user instruction transfers to onboarding, without AWS certification."
                       }]}
            final = assess_corpus(data,bundle,relationships=mapping)
            matched = final["decisions"][0]
            self.assertEqual(matched["professional_match"]["classification"],"transferable")
            self.assertEqual(matched["requirements"][0]["verdict"],"unknown")
            self.assertNotEqual(matched["screening_state"],"cleared")
            self.assertEqual(final["decisions"][1]["professional_match"]["classification"],"insufficient_evidence")
            mapping["relationships"][0]["candidate_excerpt"]="Invented achievement"
            with self.assertRaises(ValueError):
                assess_corpus(data,bundle,relationships=mapping)
