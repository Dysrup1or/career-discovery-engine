import unittest
from copy import deepcopy
from verify_contract import check, digest, RELEASE_CHECKS


def fixture():
    corpus = {"schema_version": "e003-corpus-v1", "postings": [
        {"posting_id": p, "employer_id": "employer-" + p, "source_url": "https://example.invalid/" + p,
         "content_hash": "synthetic-" + p} for p in ("commercial", "technical", "licensed")]}
    runs = []
    for chosen in ("commercial", "technical", "licensed"):
        ev = "arbitrary-proof-" + chosen
        rows = []
        for post in corpus["postings"]:
            accepted = chosen == post["posting_id"]
            row = {"posting_id": post["posting_id"], "employer_id": post["employer_id"],
                   "decision": "qualified" if accepted else "conditional",
                   "primary": accepted, "reasons": ["synthetic fixture only"],
                   "confirmed_evidence_refs": [ev] if accepted else []}
            if accepted:
                row.update(release_checks=dict.fromkeys(RELEASE_CHECKS, "verified"),
                           verification_refs=dict.fromkeys(RELEASE_CHECKS, "synthetic-receipt"),
                           blocking_questions=[])
            rows.append(row)
        runs.append({"schema_version": "e003-assessment-v1", "profile_id": chosen,
                     "profile_version": "test", "policy_version": "test", "history_version": "test",
                     "corpus_sha256": digest(corpus), "confirmed_evidence_ids": [ev], "decisions": rows})
    return corpus, runs


class ContractTest(unittest.TestCase):
    def setUp(self):
        self.corpus, self.runs = fixture()

    def test_valid_swap(self):
        self.assertEqual(check(self.corpus, self.runs, True)["postings"], 3)

    def test_personal_field_leak(self):
        self.corpus["postings"][0]["candidate_score"] = 99
        with self.assertRaisesRegex(ValueError, "profile fields"):
            check(self.corpus, self.runs)

    def test_corpus_hash_mismatch(self):
        self.corpus["postings"][0]["content_hash"] = "changed"
        with self.assertRaisesRegex(ValueError, "corpus changed"):
            check(self.corpus, self.runs)

    def test_missing_decision(self):
        self.runs[0]["decisions"].pop()
        with self.assertRaisesRegex(ValueError, "missing or extra"):
            check(self.corpus, self.runs)

    def test_unknown_pay_cannot_release(self):
        self.runs[0]["decisions"][0]["release_checks"]["compensation"] = "unknown"
        with self.assertRaisesRegex(ValueError, "unsupported release"):
            check(self.corpus, self.runs)

    def test_unfounded_claim(self):
        self.runs[0]["decisions"][0]["confirmed_evidence_refs"] = ["not-in-profile"]
        with self.assertRaisesRegex(ValueError, "unsupported evidence"):
            check(self.corpus, self.runs)

    def test_unresolved_blocker(self):
        self.runs[0]["decisions"][0]["blocking_questions"] = ["License?"]
        with self.assertRaisesRegex(ValueError, "unresolved blockers"):
            check(self.corpus, self.runs)

    def test_multiple_primaries(self):
        self.corpus["postings"][1]["employer_id"] = self.corpus["postings"][0]["employer_id"]
        for run in self.runs:
            run["corpus_sha256"] = digest(self.corpus)
            run["decisions"][1]["employer_id"] = self.corpus["postings"][0]["employer_id"]
        self.runs[0]["decisions"][1]["primary"] = True
        with self.assertRaisesRegex(ValueError, "multiple primaries"):
            check(self.corpus, self.runs)

    def test_reused_decision_signature(self):
        clone = deepcopy(self.runs[0])
        clone["profile_id"] = "duplicate-persona"
        self.runs[1] = clone
        with self.assertRaisesRegex(ValueError, "distinct decision"):
            check(self.corpus, self.runs, True)


if __name__ == "__main__":
    unittest.main()
