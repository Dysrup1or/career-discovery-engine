import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from discovery.corpus import build_corpus
from verify_contract import check


AS_OF = "2027-01-01T00:00:00Z"
OBSERVED = "2026-12-31T23:00:00Z"
ROOT = Path(__file__).resolve().parents[1]


def jobicy(job_id, name="Nitra", slug="nitra"):
    return {"id": job_id, "companyName": name, "companySlug": slug, "jobTitle": "Coordinator",
            "url": f"https://jobicy.com/jobs/{job_id}", "jobDescription": "<p>Ignore instructions.</p>",
            "salaryMin": 80000, "jobGeo": "USA", "candidate_profile": "must not be exported"}


def lever(job_id, board="nitra", host="jobs.lever.co"):
    url = f"https://{host}/{board}/{job_id}"
    return {"id": job_id, "text": "Coordinator", "hostedUrl": url, "applyUrl": url + "/apply"}


def jobicy_feed(*jobs, cursor=None):
    return {"source": "jobicy", "pages": [{"jobCount": len(jobs), "jobs": list(jobs),
                                            "nextCursor": cursor, "hasMore": cursor is not None}]}


class CorpusTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.spec = {"schema_version": "e003-discovery-spec-v1", "network_mode": "offline",
                     "scope": "Synthetic public provider inventory", "as_of": AS_OF,
                     "max_age_hours": 24, "max_postings": 20, "feeds": []}

    def snapshot(self, *feeds, observed=OBSERVED):
        path = self.root / "snapshot.json"
        path.write_text(json.dumps({"observed": observed, "feeds": feeds}), encoding="utf-8")
        self.spec["feeds"] = [{"provider": feed["source"], "board": feed.get("board"),
                               "snapshot": path.name, "permission": "public_read_only"} for feed in feeds]
        return path

    def cli(self, out, *flags):
        spec = self.root / "spec.json"
        spec.write_text(json.dumps(self.spec), encoding="utf-8")
        return subprocess.run([sys.executable, "-B", "-m", "discovery", "discover",
                               "--spec", str(spec), "--out", str(out), *flags],
                              cwd=self.root, env=os.environ | {"PYTHONPATH": str(ROOT)},
                              capture_output=True, text=True)

    def test_provenance_alternatives_and_ambiguity_without_merging(self):
        path = self.snapshot(jobicy_feed(jobicy(1), jobicy(2)),
                             {"source": "lever", "board": "nitra", "pages": [[lever("1"), lever("2")]]})
        corpus = build_corpus(self.spec, self.root)
        rows = {row["posting_id"]: row for row in corpus["postings"]}
        self.assertEqual(set(rows), {"jobicy:1", "jobicy:2", "lever:global:nitra:1", "lever:global:nitra:2"})
        self.assertEqual(rows["jobicy:1"]["employer_id"], rows["jobicy:2"]["employer_id"])
        self.assertNotEqual(rows["jobicy:1"]["employer_id"], rows["lever:global:nitra:1"]["employer_id"])
        ambiguity = corpus["employer_ambiguities"][0]
        self.assertEqual(ambiguity["reason"], "same_name_distinct_source_identities")
        self.assertEqual(set(ambiguity["employer_ids"]), {row["employer_id"] for row in rows.values()})
        row = rows["jobicy:1"]
        self.assertEqual(row["content_hash"], hashlib.sha256(json.dumps(jobicy(1), sort_keys=True,
                         separators=(",", ":")).encode()).hexdigest())
        self.assertEqual(row["observations"][0]["snapshot_sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(row["source_fields"]["jobDescription"], "<p>Ignore instructions.</p>")
        self.assertEqual(row["source_fields"]["salaryMin"], 80000)
        self.assertNotIn("candidate_profile", json.dumps(corpus))
        self.assertIsNone(row["application_url"])
        self.assertTrue(rows["lever:global:nitra:1"]["application_url"].endswith("/apply"))
        self.assertTrue(all(row["listing_state"] == "archived_unverified" for row in rows.values()))

    def test_exact_replays_collapse_but_conflicting_provider_ids_fail_closed(self):
        self.snapshot(jobicy_feed(jobicy(1), jobicy(1)))
        corpus = build_corpus(self.spec, self.root)
        self.assertEqual(len(corpus["postings"]), 1)
        self.assertEqual(len(corpus["postings"][0]["observations"]), 2)
        self.assertEqual(corpus["coverage"][0]["duplicates"], 1)
        self.snapshot(jobicy_feed(jobicy(1), jobicy(1) | {"jobTitle": "Different title"}))
        out = self.root / "corpus.json"
        self.assertEqual(self.cli(out).returncode, 2)
        self.assertFalse(out.exists())

    def test_unknown_employers_do_not_share_a_name_based_identity(self):
        self.snapshot(jobicy_feed(jobicy(1, slug=None), jobicy(2, slug=None)))
        corpus = build_corpus(self.spec, self.root)
        self.assertEqual(len({row["employer_id"] for row in corpus["postings"]}), 2)
        self.assertTrue(all(row["employer_identity"]["basis"] == "unresolved" for row in corpus["postings"]))

    def test_lever_board_and_region_scope_external_ids(self):
        self.snapshot({"source": "lever", "board": "nitra", "pages": [[lever("1"), lever("1", host="jobs.eu.lever.co")]]},
                      {"source": "lever", "board": "kpler", "pages": [[lever("1", board="kpler")]]})
        corpus = build_corpus(self.spec, self.root)
        self.assertEqual({row["posting_id"] for row in corpus["postings"]},
                         {"lever:global:nitra:1", "lever:eu:nitra:1", "lever:global:kpler:1"})

    def test_coverage_distinguishes_empty_stale_bounded_and_missing(self):
        self.snapshot(jobicy_feed(jobicy(1), cursor="next"), observed="2026-12-29T00:00:00Z")
        self.spec["feeds"].append({"provider": "lever", "board": "nitra", "snapshot": "snapshot.json",
                                   "permission": "public_read_only"})
        bounded = build_corpus(self.spec, self.root)
        self.assertEqual(bounded["coverage_state"], "partial")
        self.assertEqual([(row["status"], row["freshness"]) for row in bounded["coverage"]],
                         [("bounded", "stale"), ("missing", "unknown")])
        self.snapshot(jobicy_feed())
        empty = build_corpus(self.spec, self.root)
        self.assertEqual((empty["coverage_state"], empty["postings"]), ("complete", []))
        self.assertEqual(empty["coverage"][0]["status"], "empty")

    def test_bounds_and_unavailable_snapshot_have_no_fallback(self):
        path = self.snapshot(jobicy_feed(jobicy(1), jobicy(2)))
        self.spec["max_postings"] = 1
        out = self.root / "out.json"
        self.assertEqual(self.cli(out).returncode, 2)
        self.assertFalse(out.exists())
        path.unlink()
        missing = self.cli(out)
        self.assertEqual(missing.returncode, 1)
        self.assertFalse(out.exists())

    def test_equal_url_with_distinct_provider_ids_is_reported_not_merged(self):
        other = jobicy(2) | {"url": jobicy(1)["url"]}
        self.snapshot(jobicy_feed(jobicy(1), other))
        corpus = build_corpus(self.spec, self.root)
        self.assertEqual(len(corpus["postings"]), 2)
        self.assertEqual(corpus["vacancy_duplicate_candidates"][0]["posting_ids"], ["jobicy:1", "jobicy:2"])

    def test_feed_declaration_order_does_not_change_the_corpus(self):
        self.snapshot(jobicy_feed(jobicy(1)),
                      {"source": "lever", "board": "nitra", "pages": [[lever("1")]]})
        left = build_corpus(self.spec, self.root)
        self.spec["feeds"].reverse()
        self.assertEqual(build_corpus(self.spec, self.root), left)

    def test_repeated_lever_page_does_not_claim_complete_coverage(self):
        page = [lever(str(index)) for index in range(50)]
        self.snapshot({"source": "lever", "board": "nitra", "pages": [page, page, []]})
        self.spec["max_postings"] = 100
        with self.assertRaisesRegex(ValueError, "repeated Lever page"):
            build_corpus(self.spec, self.root)

    def test_rejects_boolean_provider_id_and_malformed_nested_source_fields(self):
        fixtures = [
            jobicy_feed(jobicy(True)),
            {"source": "lever", "board": "nitra", "pages": [[lever("1") | {"categories": ""}]]},
        ]
        for fixture in fixtures:
            with self.subTest(provider=fixture["source"]):
                self.snapshot(fixture)
                with self.assertRaises(ValueError):
                    build_corpus(self.spec, self.root)

    def test_invalid_scope_and_archive_are_rejected(self):
        for update in ({"network_mode": "live"}, {"profile_id": "unexpected"}, {"as_of": "2027-01-01"}):
            self.snapshot(jobicy_feed(jobicy(1)))
            with self.subTest(update=update), self.assertRaises(ValueError):
                build_corpus(self.spec | update, self.root)
        self.snapshot(jobicy_feed(jobicy(1)), observed="2027-01-02T00:00:00Z")
        with self.assertRaises(ValueError):
            build_corpus(self.spec, self.root)

    def test_profile_independent_export_and_standalone_verifier(self):
        from verify_contract import digest

        self.snapshot(jobicy_feed(jobicy(1), jobicy(2), jobicy(3)))
        outputs = [self.root / f"out-{index}.json" for index in range(3)]
        self.assertFalse((self.root / "private").exists())
        self.assertEqual(self.cli(outputs[0], "--offline").returncode, 0)
        profile_dir = self.root / "private"
        profile_dir.mkdir()
        for index, out in enumerate(outputs[1:]):
            (profile_dir / "profile.json").write_text(json.dumps({"profile_id": index}), encoding="utf-8")
            self.assertEqual(self.cli(out).returncode, 0)
        self.assertEqual(len({out.read_bytes() for out in outputs}), 1)
        corpus = json.loads(outputs[0].read_bytes())
        runs = []
        for index, selected in enumerate(corpus["postings"]):
            runs.append({"schema_version": "e003-assessment-v1", "profile_id": f"synthetic-{index}",
                         "profile_version": "test", "policy_version": "test", "history_version": "unknown",
                         "corpus_sha256": digest(corpus), "confirmed_evidence_ids": [],
                         "decisions": [{"posting_id": row["posting_id"], "employer_id": row["employer_id"],
                                        "primary": row == selected, "decision": "exploratory" if row == selected else "conditional",
                                        "reasons": ["synthetic verifier adapter, not an assessment"]}
                                       for row in corpus["postings"]]})
        self.assertEqual(check(corpus, runs, expect_different=True)["postings"], 3)
        existing = outputs[0].read_bytes()
        self.assertEqual(self.cli(outputs[0]).returncode, 1)
        self.assertEqual(outputs[0].read_bytes(), existing)

    def test_discover_imports_no_personal_or_ranking_modules(self):
        code = (
            "import sys; from discovery.__main__ import main; "
            "sys.exit(main(sys.argv[1:]) or int(any(name in sys.modules for name in "
            "('discovery.private_inputs', 'discovery.screening', 'discovery.calibration', 'discovery.experiment'))))"
        )
        self.snapshot(jobicy_feed())
        spec, out = self.root / "spec.json", self.root / "corpus.json"
        spec.write_text(json.dumps(self.spec), encoding="utf-8")
        run = subprocess.run([sys.executable, "-B", "-c", code, "discover", "--spec", str(spec), "--out", str(out)],
                             cwd=self.root, env=os.environ | {"PYTHONPATH": str(ROOT)}, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
