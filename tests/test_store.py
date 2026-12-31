import unittest
from discovery.demo import A, B, seed
from discovery.store import connect, observe, register


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)
        seed(self.db)
        self.sync("1", [A, B])

    def sync(self, run, rows, ok=True, board="demo:example"):
        return observe(self.db, board, run, rows, complete=ok)

    def job(self):
        return self.db.execute("SELECT * FROM jobs WHERE board='demo:example' AND external_id='10'").fetchone()

    def test_rename_keeps_first_seen(self):
        first = self.job()["first_seen"]
        self.sync("2", [("10", "New", A[2]), B])
        self.assertEqual((self.job()["title"], self.job()["first_seen"]), ("New", first))
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs").fetchone()[0], 2)

    def test_failure_and_empty(self):
        self.sync("2", [B], False)
        self.sync("3", [])
        self.assertEqual(self.job()["misses"], 0)

    def test_replay_close_reopen(self):
        self.sync("2", [B])
        self.assertEqual(self.sync("2", [B]), "replay")
        self.assertEqual(self.job()["state"], "missing")
        self.sync("3", [B])
        self.assertEqual(self.job()["state"], "presumed_closed")
        self.sync("4", [A, B])
        self.assertEqual(self.job()["state"], "active")

    def test_boards_isolated(self):
        seed(self.db, "demo:other")
        self.sync("1", [B], board="demo:other")
        self.assertEqual(self.job()["misses"], 0)

    def test_conflict(self):
        with self.assertRaises(ValueError):
            register(self.db, "other.invalid", "Other", "", "", "", "demo:example")
        self.assertEqual(self.db.execute("SELECT count(*) FROM employers").fetchone()[0], 1)

    def test_atomic(self):
        with self.assertRaises(ValueError):
            self.sync("2", [("10", "Changed", A[2]), B, B])
        self.assertEqual(self.job()["title"], A[1])
