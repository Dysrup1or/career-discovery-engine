import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from functools import partial
from discovery.assessment import assess_corpus as _assess_corpus
from discovery.candidate import InvalidInput, build_snapshot
from discovery.corpus import build_corpus
from tests.test_candidate import control, encoded, inputs, source, submission
from tests.test_corpus import jobicy, jobicy_feed
from verify_contract import check

# Historical G3/G4 compensation regressions stay pinned to their explicit mode.
assess_corpus = partial(_assess_corpus, historical_compensation=True)

ROOT = Path(__file__).resolve().parents[1]


def posting(number, *lines, slug="alpha"):
    return jobicy(number, "Example", slug) | {"jobDescription": "".join(f"<p>{line}</p>" for line in lines)}


def corpus_bytes(root, *rows):
    snapshot = {"observed": "2026-12-31T23:00:00Z", "feeds": [jobicy_feed(*rows)]}
    (root / "source.json").write_bytes(encoded(snapshot))
    spec = {"schema_version": "e003-discovery-spec-v1", "network_mode": "offline", "scope": "Synthetic",
            "as_of": "2027-01-01T00:00:00Z", "max_postings": 30, "max_age_hours": 24,
            "feeds": [{"provider": "jobicy", "board": None, "snapshot": "source.json",
                       "permission": "public_read_only"}]}
    return encoded(build_corpus(spec, root))


def fact(key, claim, status="confirmed", limitations=()):
    return {"evidence_id": key, "claim_key": key, "claim": claim, "status": status, "provenance": source(key),
            "capabilities": [], "observed_on": None, "limitations": list(limitations)}


def candidate(subject="synthetic", region="US-WA", floor=70000):
    profile, policy, history = inputs(subject, subject, floor)
    profile["evidence"] = []
    history["coverage"] = "complete"
    rules = policy["constraints"]
    rules["locations"]["value"] = [region]
    rules["residence"] = {"mode": "hard", "value": [region]}
    rules["work_authorization"] = {"mode": "hard", "value": [{"region": region, "status": "authorized"}]}
    rules["compensation"]["mode"] = "hard"
    rules["employer_deduplication"] = {"mode": "hard", "value": "one_primary"}
    return profile, policy, history


class AssessmentTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.profile, self.policy, self.history = candidate()

    def run_rows(self, *rows):
        data = corpus_bytes(self.root, *rows)
        frozen = build_snapshot(data, self.profile, self.policy, self.history)
        return assess_corpus(data, frozen)["decisions"]

    def test_mandatory_clause_does_not_become_preferred_and_or_has_alternatives(self):
        self.profile["evidence"] = [fact("python-proof", "Experience: Python = 2 years"),
                                    fact("hvac", "Experience: HVAC = 3 years"),
                                    fact("degree", "Credential: relevant degree in HVAC = held")]
        x, y = self.run_rows(
            posting(1, "Minimum 5 years of Python experience and AWS certification preferred."),
            posting(2, "At least 5 years of experience in HVAC or 3 years with a relevant degree."),
        )
        self.assertEqual(x["decision"], "ineligible")
        self.assertEqual([req["modality"] for req in x["requirements"]], ["mandatory", "preferred"])
        req = y["requirements"][0]
        self.assertEqual(req["verdict"], "met")
        self.assertEqual([path["verdict"] for path in req["paths"]], ["unmet", "met"])
        self.assertEqual(req["paths"][1]["confirmed_evidence_refs"], ["degree", "hvac"])
        self.assertIn("relevant degree", req["evidence"][0]["excerpt"])

    def test_missing_disputed_and_insufficient_evidence_are_distinct(self):
        vacancy = posting(1, "Active nursing license required.")
        (missing,) = self.run_rows(vacancy)
        self.assertEqual(missing["requirements"][0]["verdict"], "unknown")
        held = fact("license", "Credential: active nursing license = held")
        disputed = held | {"evidence_id": "dispute", "status": "disputed"}
        self.profile["evidence"] = [held, disputed]
        (conflict,) = self.run_rows(vacancy)
        self.assertEqual(conflict["requirements"][0]["verdict"], "unknown")
        self.assertEqual(conflict["confirmed_evidence_refs"], [])
        self.profile["evidence"] = [fact("license", "Credential: active nursing license = not held")]
        (unmet,) = self.run_rows(vacancy)
        self.assertEqual(unmet["decision"], "ineligible")
        self.assertEqual(unmet["confirmed_evidence_refs"], ["license"])
        self.profile["evidence"] = [fact("license", "Credential: active nursing license = held", limitations=["Renewal pending"])]
        (limited,) = self.run_rows(vacancy)
        self.assertEqual(limited["requirements"][0]["verdict"], "unknown")

    def test_base_pay_suffix_and_nonbase_components_never_substitute(self):
        rows = self.run_rows(
            posting(1, "Compensation: USD 80,000 base salary per year plus USD 20,000 commission."),
            posting(2, "Base salary: USD 80,000 per year to CAD 150,000 per year."),
            posting(3, "OTE: USD 140,000 per year plus USD 10,000 bonus."),
            posting(4, "Base salary: USD 60,000 to USD 75,000 per year."),
            posting(5, "Base salary: USD 55,000 to USD 65,000 per year."),
        )
        self.assertEqual([row["checks"]["compensation"]["verdict"] for row in rows],
                         ["met", "unknown", "unknown", "unknown", "unmet"])
        self.assertEqual([c["basis"] for c in rows[0]["compensation"] if c["status"] != "provider_untyped"], ["base", "commission"])
        self.assertEqual([c["basis"] for c in rows[2]["compensation"] if c["status"] != "provider_untyped"], ["ote", "bonus"])
        self.policy["constraints"]["compensation"]["value"]["allow_overlap"] = True
        (overlap,) = self.run_rows(posting(4, "Base salary: USD 60,000 to USD 75,000 per year."))
        self.assertEqual(overlap["checks"]["compensation"]["verdict"], "negotiation_needed")
        self.assertNotEqual(overlap["screening_state"], "cleared")

    def test_region_territory_travel_and_vehicle_are_separate_checks(self):
        self.policy["constraints"]["vehicle"] = {"mode": "hard", "value": False}
        self.policy["constraints"]["travel"] = {"mode": "hard", "value": ["up to 10%", "territory: US-WA"]}
        self.policy["constraints"]["transit"] = {"mode": "hard", "value": ["public transit"]}
        blocked, allowed = self.run_rows(
            posting(1, "Remote eligible regions: US", "Remote excluded regions: US-WA", "Territory: US-CA",
                    "Travel: up to 25%", "Personal vehicle required."),
            posting(2, "Remote eligible regions: US", "Work authorization required: US-WA", "Territory: US-WA",
                    "Travel: up to 5%", "Personal vehicle not required.", "Transit: public transit"),
        )
        self.assertEqual([blocked["checks"][name]["verdict"] for name in ("geography", "territory", "travel", "vehicle")],
                         ["unmet"] * 4)
        self.assertEqual([allowed["checks"][name]["verdict"] for name in ("geography", "territory", "travel", "vehicle", "transit")],
                         ["met"] * 5)
        self.assertTrue(blocked["checks"]["geography"]["evidence"])

    def test_history_scope_and_stronger_same_employer_alternative(self):
        self.profile["evidence"] = [fact("aws", "Credential: AWS certification = held")]
        self.history["events"] = [submission()]
        self.history["employer_controls"] = [control(employer="jobicy:company:beta") | {"employer_label": "Beta Example"}]
        base = ("AWS certification required.", "Work location: US-WA", "Base salary: USD 90,000 per year")
        rows = self.run_rows(posting(1, *base), posting(2, "AWS certification required."),
                             posting(3, *base), posting(4, *base, slug="beta") | {"companyName": "Beta Example"})
        self.assertEqual([x["decision"] for x in rows], ["suppressed", "conditional", "conditional", "suppressed"])
        self.assertFalse(rows[1]["primary"])
        self.assertEqual(rows[2]["screening_state"], "cleared")
        self.assertTrue(rows[2]["primary"])
        self.assertEqual(rows[0]["checks"]["history"]["vacancy_event_refs"], ["app-001"])
        self.assertEqual(rows[3]["checks"]["history"]["employer_control_refs"], ["employer-001"])
        self.assertNotIn("qualified", [x["decision"] for x in rows])
        self.assertEqual(rows[2]["release_checks"]["listing"], "unverified")

    def test_conflicting_or_incomplete_history_cannot_be_cleared_or_suppress(self):
        self.history["coverage"] = "partial"
        self.history["events"] = [submission(), submission("duplicate", state="rejected")]
        self.history["employer_controls"] = [control(), control("second", status="do_not_suppress")]
        (row,) = self.run_rows(posting(1, "Work location: US-WA"))
        self.assertEqual(row["checks"]["history"]["verdict"], "unknown")
        self.assertEqual(row["decision"], "conditional")

    def test_three_professions_share_extraction_and_verify_real_assessment_exports(self):
        data = corpus_bytes(self.root, posting(1, "Account management experience required.", "Work location: US-NY"),
                            posting(2, "Python experience required.", "Work location: US-WA"),
                            posting(3, "Industrial electrician license required.", "Work location: GB-ENG"))
        runs, paths = [], []
        (self.root / "corpus.json").write_bytes(data)
        for label, region, claim in (("commercial", "US-NY", "Experience: account management = 4 years"),
                                     ("technical", "US-WA", "Experience: Python = 5 years"),
                                     ("licensed", "GB-ENG", "Credential: industrial electrician license = held")):
            profile, policy, history = candidate(label, region)
            profile["evidence"] = [fact(label + "-proof", claim)]
            frozen = build_snapshot(data, profile, policy, history)
            (self.root / "bundle.json").write_bytes(encoded(frozen))
            out = self.root / "private" / f"{label}.json"
            response = subprocess.run([sys.executable, "-B", "-m", "discovery", "qualify",
                                       "--corpus", "corpus.json", "--profile", "bundle.json", "--out", str(out)],
                                      cwd=self.root, env=os.environ | {"PYTHONPATH": str(ROOT)}, capture_output=True, text=True)
            self.assertEqual(response.returncode, 0, response.stderr)
            paths.append(str(out))
            runs.append(json.loads(out.read_bytes()))
        for run in runs:
            self.assertEqual([r["decision"] for r in run["decisions"]].count("ineligible"), 2)
            self.assertEqual(run["corpus_sha256"], hashlib.sha256(data).hexdigest())
        projected = [[(r["posting_id"], [q["evidence"] for q in r["requirements"]]) for r in run["decisions"]] for run in runs]
        self.assertEqual(projected[0], projected[1])
        self.assertEqual(projected[1], projected[2])
        self.assertEqual(check(json.loads(data), runs, expect_different=True)["postings"], 3)
        verification = subprocess.run([sys.executable, "-B", str(ROOT / "verify_contract.py"),
                                       "--corpus", "corpus.json", "--runs", *paths, "--expect-different-decisions"],
                                      cwd=self.root, capture_output=True, text=True)
        self.assertEqual(verification.returncode, 0, verification.stderr)
        self.assertEqual(json.loads(verification.stdout)["result"], "manifest_contract_pass")

    def test_revalidates_all_versions_corpus_binding_and_review_flags(self):
        data = corpus_bytes(self.root, posting(1, "Work location: US-WA"))
        bundle = build_snapshot(data, self.profile, self.policy, self.history)
        for change in ({"corpus_sha256": "0" * 64}, {"versions": bundle["versions"] | {"history": "0" * 64}},
                       {"review_flags": [{"kind": "invented"}]},
                       {"policy": bundle["policy"] | {"profile_id": "other"}}):
            with self.subTest(fields=list(change)), self.assertRaises(InvalidInput):
                assess_corpus(data, bundle | change)

    def test_conditional_and_unparsed_or_never_create_a_false_exclusion(self):
        self.profile["evidence"] = [fact("license", "Credential: active nursing license = not held")]
        inline, continuation, open_equivalence = self.run_rows(
            posting(1, "Active nursing license required if assigned to clinical duties."),
            posting(2, "Active nursing license required.", "Or equivalent credential accepted."),
            posting(3, "Active nursing license or equivalent experience required."),
        )
        self.assertEqual([r["decision"] for r in (inline, continuation, open_equivalence)], ["conditional"] * 3)
        self.assertEqual(open_equivalence["requirements"][0]["paths"][1]["verdict"], "unknown")

    def test_pay_ranges_separate_currencies_bands_and_exact_basis(self):
        cases = self.run_rows(
            posting(1, "Base salary: USD 60,000 to CAD 65,000 per year."),
            posting(2, "Regional pay band.", "For candidates in California:", "Base salary: USD 55,000 per year."),
            posting(3, "Base salary: USD 95,000 per year.", "Base salary: USD 55,000 per year."),
            posting(4, "Base salary: USD 45 per hour.", "Total compensation: USD 100,000 per year."),
        )
        self.assertEqual([r["checks"]["compensation"]["verdict"] for r in cases], ["unknown"] * 4)

    def test_explicit_pay_units_are_preserved_without_guessing_dollar_currency(self):
        stated, untyped = self.run_rows(posting(1, "Annual base salary: $80,000 USD."),
                                        posting(2, "Base salary: $60,000 per year."))
        self.assertEqual(stated["checks"]["compensation"]["verdict"], "met")
        self.assertEqual(stated["compensation"][0]["currency"], "USD")
        self.assertEqual(untyped["compensation"][0]["low"], "60000")
        self.assertIsNone(untyped["compensation"][0]["currency"])
        self.assertEqual(untyped["checks"]["compensation"]["verdict"], "unknown")

    def test_unresolved_employer_label_is_review_not_a_match(self):
        self.history["events"] = [submission(employer=None, vacancy=None)]
        self.profile["evidence"] = [fact("aws", "Credential: AWS certification = held")]
        (row,) = self.run_rows(posting(1, "AWS certification required.", "Work location: US-WA",
                                       "Base salary: USD 80,000 per year."))
        self.assertEqual(row["checks"]["history"]["verdict"], "unknown")
        self.assertEqual(row["checks"]["history"]["vacancy_event_refs"], [])
        self.assertEqual(row["decision"], "conditional")
        self.assertNotEqual(row["screening_state"], "cleared")

    def test_preserves_unassessed_rows_and_ignores_script_blocks(self):
        omitted, scripted = self.run_rows(
            posting(1) | {"jobDescription": None, "salaryMin": None},
            posting(2, "Work location: US-WA") | {
                "jobDescription": "<script>Active nursing license required.</script><p>Work location: US-WA</p>"},
        )
        self.assertEqual(omitted["decision"], "unassessed")
        self.assertEqual(scripted["requirements"], [])
        self.assertEqual(scripted["decision"], "conditional")

    def test_cli_writes_private_output_without_mutating_corpus_or_profile(self):
        data = corpus_bytes(self.root, posting(1, "Work location: US-WA"))
        frozen = encoded(build_snapshot(data, self.profile, self.policy, self.history))
        (self.root / "corpus.json").write_bytes(data)
        (self.root / "bundle.json").write_bytes(frozen)
        cmd = [sys.executable, "-B", "-m", "discovery", "qualify", "--offline", "--corpus", "corpus.json",
               "--profile", "bundle.json", "--out", "private/run.json"]
        invoke = lambda args: subprocess.run(args, cwd=self.root, env=os.environ | {"PYTHONPATH": str(ROOT)},
                                             capture_output=True, text=True)
        finished = invoke(cmd)
        self.assertEqual(finished.returncode, 0, finished.stderr)
        self.assertEqual(invoke(cmd).returncode, 1)
        self.assertEqual(invoke(cmd[:-1] + ["untracked.json"]).returncode, 2)
        self.assertEqual((self.root / "corpus.json").read_bytes(), data)
        self.assertEqual((self.root / "bundle.json").read_bytes(), frozen)
        self.assertEqual(json.loads((self.root / "private/run.json").read_bytes())["schema_version"], "e003-assessment-v1")
