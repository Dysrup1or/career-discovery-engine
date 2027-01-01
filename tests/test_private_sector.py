import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from datetime import datetime, timezone

from discovery.sector import live, normalize_jobicy, normalize_lever, save_snapshot, reserve_jobicy, SourceUnavailable
from discovery.screening import assess as _assess, load_policy, _sector_geography

from functools import partial

# Exercise explicitly historical compensation semantics.
assess = partial(_assess, compensation_neutral=False)


class SectorTest(unittest.TestCase):
    def test_feed_replay_and_missing_never_deletes(self):
        job = {"id": 1, "companyName": "Example", "jobTitle": "Account Manager",
               "url": "https://jobicy.com/jobs/example", "jobDescription": "<p>Sales</p>"}
        payload = {"jobs": [job], "jobCount": 1, "nextCursor": None, "hasMore": False}
        rows = normalize_jobicy(payload)
        self.assertEqual(rows[0]["description"], "Sales")
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp, "sector.sqlite")
            self.assertEqual(save_snapshot(db, rows, "one")["new"], 1)
            self.assertEqual(save_snapshot(db, rows, "one")["new"], 0)
            self.assertEqual(save_snapshot(db, [], "two")["stored"], 1)

    def test_poll_limit_survives_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp, "sector.sqlite")
            now = datetime.now(timezone.utc)
            reserve_jobicy(db, now)
            with self.assertRaises(ValueError):
                reserve_jobicy(db, now)

    def test_entire_advertised_annual_range_below_floor_is_conflict(self):
        policy = load_policy()
        policy["annual_base_floor_usd"] = 65000
        record = {"source": "jobicy", "job_id": "1", "title": "Sales", "agency": "Example",
                  "salary_from": "40000", "salary_to": "60000", "salary_frequency": "Annual",
                  "salary_currency": "USD"}
        self.assertEqual(assess(record, policy)["outcome"], "conflict")
        foreign = assess(record | {"salary_currency": "EUR"}, policy)
        self.assertEqual(foreign["outcome"], "review")
        self.assertNotIn("proposed_annual_below_floor", {r["code"] for r in foreign["reasons"]})
        record["salary_frequency"] = "Hourly"
        self.assertEqual(assess(record, policy)["outcome"], "review")

    def test_us_label_is_not_a_commute_check(self):
        self.assertFalse(_sector_geography({"location": "Phoenix, USA", "workplace": "onsite"}))
        self.assertTrue(_sector_geography({"location": "USA", "workplace": "remote"}))
        self.assertTrue(_sector_geography({"location": "Brooklyn, NY", "workplace": "onsite"}))

    def test_repeated_lever_page_does_not_publish_board(self):
        page = [{"id": str(i), "text": "Representative",
                 "hostedUrl": f"https://jobs.lever.co/example/{i}"} for i in range(50)]
        with tempfile.TemporaryDirectory() as tmp, patch("discovery.sector.BOARDS", {"example": ("Example", "https://example.com/careers")}), patch(
            "discovery.sector.get_json", return_value=page
        ), patch("discovery.sector.sleep"):
            path = Path(tmp)
            with self.assertRaises(SourceUnavailable):
                live(path / "jobs.sqlite", path / "snapshot.json", "lever", 100)
            self.assertFalse((path / "snapshot.json").exists())

    def test_lever_real_heading_and_interval_shapes(self):
        row = normalize_lever([{"id": "abc", "text": "Account Executive",
                                "hostedUrl": "https://jobs.lever.co/nitra/abc",
                                "salaryRange": {"min": 40000, "max": 60000, "currency": "USD",
                                                "interval": "per-year-salary"},
                                "lists": [{"text": "What You'll Bring", "content": "<li>Sales experience</li>"},
                                          {"text": "What You'll Do", "content": "<li>Run demos</li>"}]}], "nitra")[0]
        self.assertEqual(row["salary_frequency"], "Annual")
        self.assertIn("Sales experience", row["requirements"])
        self.assertIn("Run demos", row["description"])
