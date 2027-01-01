import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from discovery.screening import assess as _assess, export_screen, load_policy

from functools import partial

# Exercise explicitly historical compensation semantics.
assess = partial(_assess, compensation_neutral=False)


class ScreeningTest(unittest.TestCase):
    def setUp(self):
        self.policy = load_policy(Path("config/policy.json"))
        self.row = {"job_id": "1", "agency": "Example", "source": "nyc_open_data",
                    "title": "Operations coordinator", "location": "New York, NY",
                    "requirements": "Bachelor’s degree or equivalent experience. No car required.",
                    "description": "Coordinate inventory and service tickets. Travel required."}

    def codes(self, **changes):
        return {reason["code"] for reason in assess(self.row | changes, self.policy)["reasons"]}

    def test_uncertainty_and_negation(self):
        codes = self.codes()
        self.assertTrue({"degree_equivalent_review", "transit_unverified", "pay_unknown"} <= codes)
        self.assertNotIn("vehicle_required", codes)
        self.assertNotIn("credential_required", self.codes(requirements="Driver license preferred."))
        self.assertIn("credential_required", self.codes(requirements="A driver’s license is required."))
        self.assertIn("ny_remote_excluded", self.codes(description="Remote; NY excluded."))

    def test_pay_and_exact_exclusions(self):
        self.policy["excluded_employers"] = ["Example Excluded"]
        self.policy["annual_base_floor_usd"] = 80000
        self.assertIn("pay_not_comparable", self.codes(salary_from="40", salary_to="50", salary_frequency="Hourly"))
        self.assertIn("pay_not_comparable", self.codes(salary_from="40000", salary_to="70000", salary_frequency="Annual", description="Total compensation includes equity."))
        self.assertIn("pay_below_floor", self.codes(description="USD annual base salary: $40,000 to $70,000."))
        self.assertIn("pay_overlaps_floor", self.codes(description="USD annual base salary: $70,000 to $90,000."))
        self.assertIn("employer_excluded", self.codes(agency="Example Excluded"))
        self.assertNotIn("employer_excluded", self.codes(agency="Example Excluded Services"))

    def test_numbered_civil_service_alternatives_are_not_mandatory_degrees(self):
        requirements = ("1. A baccalaureate degree and two years of experience; or "
                        "2. A high school diploma and six years of experience. "
                        "3. Education and/or experience equivalent to 1 or 2 above.")
        self.assertIn("degree_equivalent_review", self.codes(requirements=requirements))
        self.assertNotIn("degree_required", self.codes(requirements=requirements))

    def test_relevance_uses_responsibilities_without_changing_eligibility(self):
        strong = assess(self.row | {"title": "Specialist", "description": "Manage inventory and service tickets."}, self.policy)
        weak = assess(self.row | {"title": "Specialist", "description": "Translate legal documents."}, self.policy)
        self.assertGreater(strong["ranking"]["score"], weak["ranking"]["score"])
        self.assertEqual(strong["outcome"], weak["outcome"])

    def test_policy_rejects_unknown_keys(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "policy.json")
            path.write_text(json.dumps(self.policy | {"guess_degrees": True}), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_policy(path)

    def test_offline_export_is_repeatable_and_does_not_leak_profile(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            db = root / "sample.sqlite"
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("CREATE TABLE nyc_vacancies(job_id, record, first_seen, last_seen)")
                conn.execute("INSERT INTO nyc_vacancies VALUES (?, ?, ?, ?)",
                             ("1", json.dumps(self.row), "first", "last"))
            first = export_screen(db, root / "first", self.policy)
            second = export_screen(db, root / "second", self.policy)
            self.assertEqual(first, second)
            self.assertEqual(first["processed"], 1)
            review = (root / "first/review.jsonl").read_text(encoding="utf-8")
            self.assertEqual(review, (root / "second/review.jsonl").read_text(encoding="utf-8"))
            self.assertNotIn(self.policy["evidence"]["E2"], review)
            self.assertIn("unreconciled", review)
