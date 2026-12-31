import unittest

from discovery.greenhouse import normalize_snapshot


class GreenhouseTest(unittest.TestCase):
    def snapshot(self, jobs):
        return {'meta': {'total': len(jobs)}, 'jobs': jobs}

    def job(self):
        return {'id': 123, 'title': 'Coordinator', 'absolute_url': 'https://job-boards.greenhouse.io/example/jobs/123', 'content': '<p>Support &amp; service</p>', 'location': {'name': 'New York'}}

    def test_normalizes_plain_text(self):
        result = normalize_snapshot(self.snapshot([self.job()]))
        self.assertEqual(result[0]['external_id'], '123')
        self.assertEqual(result[0]['description'], 'Support & service')

    def test_incomplete_or_duplicate_snapshot_fails_closed(self):
        job = self.job()
        for payload in ({'meta': {'total': 2}, 'jobs': [job]}, self.snapshot([job, job]), self.snapshot([{'id': 1}])):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                normalize_snapshot(payload)
