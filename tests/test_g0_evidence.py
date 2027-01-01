"""G0 characterization for G1 identity and later G3 screening milestones.

These tests pin what legacy E002 did, not what E003 should decide.
"""
import unittest

from discovery.calibration import extract_pay, extract_requirements, pay_status
from discovery.experiment import shortlist


def legacy_role(posting_id, employer_id=None, score=90, pay="unverified"):
    return {"agency": "Example Co", "job_id": posting_id, "tracker_match": {"employer_id": employer_id},
            "hard_conflicts": [], "ranking": {"components": {"functional": 20}, "score": score},
            "pay_floor_status": pay}


class LegacyG0Evidence(unittest.TestCase):
    def test_mixed_tracker_and_name_identity_can_select_two_primaries(self):
        a = legacy_role("matched", "employer-1")
        b = legacy_role("unmatched")
        self.assertEqual([row["job_id"] for row in shortlist([a, b], 20)], ["matched", "unmatched"])

    def test_mixed_modality_masks_mandatory_experience_and_or_stays_a_span(self):
        mixed = extract_requirements({"jobDescription":
            "<p>Minimum 5 years of Python experience and AWS certification preferred.</p>"})["evidence"]
        self.assertEqual([(row["modality"], row["kinds"]) for row in mixed], [("preferred", ["experience"])])
        alternative = extract_requirements({"jobDescription":
            "<p>At least 5 years of experience in HVAC or 3 years with a relevant degree.</p>"})["evidence"]
        self.assertEqual(len(alternative), 1)
        self.assertEqual(alternative[0]["modality"], "mandatory")
        self.assertIn(" or ", alternative[0]["span"])

    def test_suffix_base_label_can_be_assigned_to_commission(self):
        items = extract_pay({}, {}, [("", "Compensation: USD 80,000 base salary per year plus USD 20,000 commission.",
                                       "fixture")])
        self.assertEqual([(item["low"], item["kind"]) for item in items],
                         [(80000, "advertised_salary"), (20000, "base_salary"), (None, "commission")])
        self.assertEqual(pay_status(items, "plausible", 70000), "below")
        mixed = extract_pay({}, {}, [("", "Base salary: USD 80,000 per year to CAD 150,000 per year.", "fixture")])
        self.assertEqual(pay_status(mixed, "plausible", 70000), "meets")

    def test_first_ranked_primary_does_not_compare_same_employer_evidence(self):
        a = legacy_role("ranked-first", "employer-1") | {
            "requirements": {"evidence": [{"modality": "mandatory", "span": "5 years required"}]}}
        b = legacy_role("lower-ranked", "employer-1", score=80, pay="meets")
        inventory = [a, b]
        self.assertEqual([row["job_id"] for row in shortlist(inventory, 20)], ["ranked-first"])
        self.assertEqual(len(inventory), 2)
