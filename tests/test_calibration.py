import unittest

from discovery.calibration import extract_requirements, extract_pay, geography, pay_status, score, WEIGHTS


class CalibrationTests(unittest.TestCase):
    def test_contextual_classification(self):
        checks = [
            ("Master this product and demonstrate product mastery.", "degree", None),
            ("Manage trademark licensing and software licenses.", "credential", None),
            ("Certification reimbursement is available.", "credential", None),
            ("Drive revenue and drive lead conversion.", "vehicle", None),
            ("Manage deal registration.", "credential", None),
            ("Bachelor’s degree preferred.", "degree", "preferred"),
            ("Bachelor’s degree or equivalent experience.", "degree", "alternative"),
            ("A master's degree is required.", "degree", "mandatory"),
            ("A valid driver's license is required.", "credential", "mandatory"),
            ("Must use your personal vehicle.", "vehicle", "mandatory"),
        ]
        for span, kind, expected in checks:
            with self.subTest(span=span):
                result = extract_requirements({}, [("Qualifications", span, "fixture")])
                self.assertEqual(next((x["modality"] for x in result["evidence"] if kind in x["kinds"]), None), expected)

    def test_description_sections_and_missingness(self):
        result = extract_requirements({"jobDescription": "<h3>What You Bring</h3><ul><li>3+ years of experience in account management</li></ul>"})
        self.assertEqual(result["status"], "extracted")
        self.assertEqual(result["evidence"][0]["modality"], "mandatory")
        self.assertEqual(extract_requirements({})["status"], "source_missing")
        self.assertEqual(extract_requirements({"jobDescription": "An opportunity to grow."})["status"], "unresolved")

    def test_geography_requires_explicit_evidence(self):
        self.assertNotEqual(geography({"title": "Account Executive Northeast", "workplace": "remote"}, [])["status"], "conflict")
        self.assertEqual(geography({"workplace": "remote", "location": "USA"}, [
            ("", "All candidates must be located in one of the following states: Maine, New Hampshire, Vermont.", "description"),
        ])["status"], "conflict")

    def test_compensation_examples(self):
        examples = [
            ("The base salary for this position is $50,000–$55,000.", "base_salary", 50000, 55000),
            ("The base salary for this position is $65k - $75k.", "base_salary", 65000, 75000),
            ("Base Salary Range: $70,000 – $80,000 USD annually plus commission.", "base_salary", 70000, 80000),
            ("Annual OTE Salary $152,000—$190,000 USD", "ote", 152000, 190000),
            ("Proposed annual salary: USD 100,000–130,000.", "proposed_annual_salary", 100000, 130000),
            ("Pay is $30 to $40 per hour.", "hourly_rate", 30, 40),
            ("Pay is $300 to $400 per day.", "daily_rate", 300, 400),
            ("Variable bonus: $5,000–$10,000.", "variable_bonus", 5000, 10000),
        ]
        for span, kind, low, high in examples:
            with self.subTest(span=span):
                items = extract_pay({"country": "US"}, {}, [("Compensation", span, "fixture")])
                self.assertIn((kind, low, high), [(i["kind"], i["low"], i["high"]) for i in items])

    def test_floor_does_not_use_ote_hourly_or_unknown_currency(self):
        for span, expected in [
            ("Annual OTE Salary $152,000—$190,000 USD", "unverified"),
            ("Base salary: $50,000–$55,000 USD annually plus equity and bonus.", "below"),
            ("Base salary: CAD $50,000–$55,000 annually.", "unverified"),
            ("Base salary: $50,000–$55,000.", "unverified"),
            ("Base salary: $50,000–$55,000 USD annually.", "unverified"),
        ]:
            with self.subTest(span=span):
                items = extract_pay({}, {}, [("", span, "fixture")])
                applicable = "unverified" if span.endswith("USD annually.") else "plausible"
                self.assertEqual(pay_status(items, applicable, 65000), expected)

    def test_structured_range_reconciles_to_explicit_ote(self):
        row = dict(salary_from="152000", salary_to="190000", salary_frequency="Annual", salary_currency="USD")
        items = extract_pay({}, row, [("", "Annual OTE Salary $152,000—$190,000 USD", "description")])
        self.assertEqual({p["kind"] for p in items}, {"ote"})

    def test_experience_not_title_or_generic_words(self):
        def ranked(title, duty):
            return score({"title": title}, [("Responsibilities", duty, "fixture")],
                         {"evidence": []}, "plausible", "unverified", WEIGHTS)
        generic = ranked("Senior Director", "Drive commercial results and manage operations.")
        aligned = ranked("Senior Director", "Qualify inbound leads and book sales meetings.")
        ordinary = ranked("Associate", "Qualify inbound leads and book sales meetings.")
        self.assertGreater(aligned["score"], generic["score"])
        self.assertEqual(aligned["score"], ordinary["score"])

    def test_location_tiers_and_non_salary_amounts(self):
        rows = [
            ("", "OTE (New York, Washington D.C., Seattle)", "description"),
            ("", "$220,000–$250,000 USD", "description"),
            ("", "Tier 1 Base Salary (New York, Washington D.C., Seattle)", "description"),
            ("", "$120,000–$150,000 USD", "description"),
            ("", "$500 home office stipend", "description"),
            ("", "This is a commission earning role.", "description"),
        ]
        items = extract_pay({"country": "US"}, {}, rows)
        self.assertEqual({(x["kind"], x["low"]) for x in items},
                         {("ote", 220000), ("base_salary", 120000), ("commission", None)})
        self.assertEqual(pay_status(items, "plausible", 65000), "unverified")
        foreign = extract_pay({"country": "US"}, {}, [
            ("", "Base salary: CAD $50,000–$55,000 annually.", "description")])
        self.assertEqual(foreign[0]["currency"], "CAD")

    def test_shortlist_keeps_one_primary_and_all_review_rows(self):
        from discovery.experiment import shortlist

        def candidate(name, key, *, conflicts=(), status="not_checked", geography="plausible"):
            return {"agency": name, "job_id": key, "tracker_match": {"status": status},
                    "geography": {"status": geography}, "hard_conflicts": conflicts,
                    "ranking": {"components": {"functional": 10}}}
        rows = [candidate("A", "1"), candidate("A", "2"), candidate("B", "3", conflicts=["pay"]),
                candidate("C", "4", status="prior_employer_activity"),
                candidate("D", "5", geography="unverified")]
        self.assertEqual([r["job_id"] for r in shortlist(rows, 20)], ["1", "5"])
        self.assertEqual(len(rows), 5)

    def test_market_requirement_and_specialist_work(self):
        self.assertEqual(geography({"workplace": "remote", "location": "USA"}, [
            ("", "Note: this is an in-market role where you will be expected to spend time in your assigned territory.",
             "jobDescription")])["status"], "unverified")
        blocks = [
            ("Qualifications", "5+ years of experience in construction project management.", "fixture"),
            ("Responsibilities", "Manage vendors and coordinate operational readiness.", "fixture"),
        ]
        q = extract_requirements({}, blocks)
        result = score({}, blocks, q, "plausible", "unverified", WEIGHTS)
        self.assertIn("functional_specialization", result["review_gaps"])

    def test_long_pay_heading_and_total_cash(self):
        blocks = [
            ("", "Tier 2 Base Salary (Austin, Washington D.C. Philadelphia, San Diego, Chicago, Atlanta)", "description"),
            ("", "$144,000—$180,000 USD", "description"),
            ("", "Total Targeted Cash includes base salary, commission, and bonus. See range below.", "description"),
            ("", "$115,000—$185,000 USD", "description"),
        ]
        items = extract_pay({}, {}, blocks)
        self.assertIn(("base_salary", 144000), {(p["kind"], p["low"]) for p in items})
        self.assertIn(("total_cash", 115000), {(p["kind"], p["low"]) for p in items})

    def test_implied_annual_cadence_is_not_a_hard_floor_decision(self):
        items = extract_pay({"country": "US"}, {}, [
            ("", "Base salary: $50,000–$55,000.", "description")])
        self.assertEqual(items[0]["kind"], "base_salary")
        self.assertEqual(pay_status(items, "plausible", 65000), "unverified")
