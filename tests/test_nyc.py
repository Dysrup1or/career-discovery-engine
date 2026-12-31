import json
import tempfile
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from discovery.__main__ import main
from discovery.nyc import SourceUnavailable, _windows_get, run


def posting(key="12345", **changes):
    return {"job_id": key, "agency": " SYNTHETIC AGENCY ", "business_title": " Coordinator ",
            "posting_type": "External", "salary_frequency": "Hourly", **changes}


class NycTest(unittest.TestCase):
    def test_windows_transport_rejects_redirect(self):
        with patch("discovery.nyc.subprocess.run",
                   return_value=subprocess.CompletedProcess([], 0, b"[]\n302", b"")):
            with self.assertRaisesRegex(SourceUnavailable, "302"):
                _windows_get("https://data.cityofnewyork.us/resource/kpav-sd4t.json")

    def test_reopen_replay_export_and_no_false_removal(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "nyc.sqlite"
            with patch("discovery.nyc.fetch", side_effect=[
                [posting(), posting(), posting("99999")], [posting()]]):
                first = run(db, Path(folder) / "first.jsonl", 100)
                output = Path(folder) / "second.jsonl"
                second = run(db, output, 100)
            self.assertEqual((first["received"], first["new"], second["new"], second["stored"]), (3, 2, 0, 2))
            records = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([(row["job_id"], row["title"]) for row in records], [("12345", "Coordinator")])
            self.assertNotIn("qualified", records[0])

    def test_invalid_feed_leaves_output_and_database_unchanged(self):
        with tempfile.TemporaryDirectory() as folder:
            db, output = [Path(folder) / name for name in ("nyc.sqlite", "existing.jsonl")]
            for payload in ([], [posting(posting_type="Internal")], [posting(), posting(business_title="Different")]):
                with self.subTest(payload=payload), patch("discovery.nyc.fetch", return_value=payload):
                    with self.assertRaises(ValueError):
                        run(db, output, 100)
                    self.assertFalse(db.exists())
                    self.assertFalse(output.exists())

    def test_cli_requires_live_and_reports_source_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "nyc.sqlite"
            with patch("discovery.nyc.fetch", side_effect=SourceUnavailable("HTTP 429")) as fetch:
                with self.assertRaises(SystemExit) as stopped:
                    main(["nyc-sample", "--out", str(Path(folder) / "out.jsonl")])
                self.assertEqual(stopped.exception.code, 2)
                fetch.assert_not_called()
                self.assertEqual(main(["--db", str(db), "nyc-sample", "--live",
                                       "--out", str(Path(folder) / "out.jsonl")]), 3)
            self.assertFalse(db.exists())

    def test_bounds_checked_before_fetch(self):
        with patch("discovery.nyc.fetch") as fetch:
            with self.assertRaises(ValueError):
                run(Path("unused.sqlite"), Path("unused.jsonl"), 101)
            fetch.assert_not_called()
