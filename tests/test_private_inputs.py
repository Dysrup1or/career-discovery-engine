import unittest
import io
from zipfile import ZipFile

from discovery.private_inputs import _sheet, reconcile_role
from discovery.nyc import normalize
from discovery.screening import assess as _assess, load_policy
from pathlib import Path

from functools import partial

# Exercise explicitly historical compensation semantics.
assess = partial(_assess, compensation_neutral=False)


class PrivateInputsTest(unittest.TestCase):
    def test_tracker_formula_cache_is_ignored(self):
        content = io.BytesIO()
        with ZipFile(content, "w") as archive:
            archive.writestr("sheet.xml", """<worksheet><sheetData>
              <row r="1"><c r="A1" t="inlineStr"><is><t>Employer key</t></is></c></row>
              <row r="2"><c r="A2" t="str"><f>UNTRUSTED()</f><v>forged-id</v></c></row>
              <row r="3"><c r="A3" t="inlineStr"><is><t>E001</t></is></c></row>
              </sheetData></worksheet>""")
        with ZipFile(content) as archive:
            rows = _sheet(archive, "sheet.xml", [])
        self.assertEqual(rows, {"2": {"Employer key": ""}, "3": {"Employer key": "E001"}})

    def test_rejection_is_requisition_specific(self):
        tracker = {"employers": [{"key": "E1", "name": "Example", "aliases": []}],
                   "roles": [{"id": "R1", "employer_key": "E1", "requisition": "1", "state": "rejected"}]}
        self.assertEqual(reconcile_role(tracker, "Example", "1")["status"], "prior_rejected_role")
        self.assertEqual(reconcile_role(tracker, "Example", "2")["status"], "employer_matched")

    def test_nyc_keeps_structured_job_fields(self):
        rows = normalize([{"job_id": "1", "posting_type": "External", "business_title": "Test",
                           "agency": "Example", "career_level": "Manager",
                           "full_time_part_time_indicator": "F", "minimum_qual_requirements": "Test"}], 1)
        self.assertEqual(rows["1"]["employment_type"], "full-time")
        self.assertEqual(rows["1"]["career_level"], "Manager")

    def test_specialist_gate_and_proposed_pay_are_distinct_from_eligibility(self):
        policy = load_policy(Path("config/policy.json"))
        policy["annual_base_floor_usd"] = 65000
        common = {"agency": "Example", "title": "Coordinator", "job_id": "1",
                  "source": "nyc_open_data", "employment_type": "full-time",
                  "salary_from": "50000", "salary_to": "60000", "salary_frequency": "Annual",
                  "description": "Inventory, customer training and equipment deployment."}
        specialist = assess(common | {"requirements": "Three years of experience in software development."}, policy)
        general = assess(common | {"requirements": "Three years of experience in customer service."}, policy)
        codes = {r["code"] for r in specialist["reasons"]}
        self.assertTrue({"specialist_experience_review", "proposed_annual_below_floor"} <= codes)
        self.assertNotIn("employment_type_unverified", codes)
        self.assertEqual(specialist["outcome"], "review")
        self.assertLess(specialist["ranking"]["score"], general["ranking"]["score"])

    def test_two_degree_routes_do_not_imply_no_degree_route(self):
        policy = load_policy(Path("config/policy.json"))
        result = assess({"job_id": "1", "title": "Technician", "agency": "Example",
                         "requirements": "1. A bachelor's degree; or 2. An associate degree and experience."}, policy)
        codes = {reason["code"] for reason in result["reasons"]}
        self.assertIn("degree_routes_review", codes)
        self.assertNotIn("degree_equivalent_review", codes)

    def test_student_requirement_is_not_just_title_based(self):
        policy = load_policy(Path("config/policy.json"))
        row = {"job_id": "1", "title": "Intern", "agency": "Example"}
        good = assess(row | {"requirements": "The intern must be a student matriculated in a college."}, policy)
        self.assertIn("student_eligibility_review", {r["code"] for r in good["reasons"]})
        self.assertNotIn("student_eligibility_review", {r["code"] for r in assess(row, policy)["reasons"]})
