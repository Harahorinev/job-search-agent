import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

from agent import connect
from sources import normalize, sync_jobicy, sync_gmail, jobicy_status
from ollama_preview import letter_payload, validate_letter


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)
        self.now = datetime.now(timezone.utc)
        self.cfg = {"period_days": 7, "salary_target": 190000,
                    "tracks": {"frontend": {"titles": ["React"], "skills": ["React"]}}}
        self.item = {"id": 123, "url": "https://jobicy.com/jobs/123-react",
                     "jobTitle": "Senior React Developer", "jobGeo": "Anywhere",
                     "jobLevelSlugs": ["senior"], "companyName": "Example",
                     "pubDate": (self.now-timedelta(days=1)).isoformat(),
                     "jobDescription": "<p>React &amp; TypeScript</p><script>hidden</script>"}

    def test_normalize(self):
        job = normalize(self.item, self.cfg, self.now)
        self.assertEqual(job["id"], "jobicy:123")
        self.assertIn("React & TypeScript", job["description"])
        self.assertNotIn("hidden", job["description"])
        self.assertIn("Источник: Jobicy", job["description"])

    def test_filters(self):
        for changes in ({"jobGeo": "USA"}, {"jobTitle": "Accountant"},
                        {"jobLevelSlugs": ["junior"]},
                        {"pubDate": (self.now-timedelta(days=8)).isoformat()},
                        {"expiryDate": (self.now-timedelta(days=1)).isoformat()},
                        {"url":"https://evil.example/jobs/123"}):
            with self.subTest(changes=changes):
                self.assertIsNone(normalize(dict(self.item, **changes), self.cfg, self.now))

    @patch("sources.fetch_jobs")
    def test_sync_and_cooldown(self, fetch):
        fetch.return_value = {"jobs":[self.item,self.item], "hasMore":False}
        first = sync_jobicy(self.db,self.cfg)
        self.assertEqual(first["added"],1)
        self.assertEqual(first["duplicates"],1)
        self.assertTrue(sync_jobicy(self.db,self.cfg)["cooldown"])
        self.assertEqual(fetch.call_count,1)
        self.db.execute("UPDATE jobs SET status='applied', letter='Reviewed'")
        self.db.execute("UPDATE source_runs SET attempted=0")
        self.db.commit()
        self.assertEqual(sync_jobicy(self.db,self.cfg)["duplicates"],2)
        self.assertEqual(tuple(self.db.execute("SELECT status,letter FROM jobs").fetchone()),("applied","Reviewed"))

    @patch("sources.read_gmail")
    def test_gmail_import_preserves_status(self, read):
        from email.message import EmailMessage
        msg = EmailMessage()
        msg.set_content("https://hh.ru/vacancy/999")
        read.return_value = [msg.as_bytes()]
        self.assertEqual(sync_gmail(self.db,self.cfg,"JobAgent")["added"],1)
        self.db.execute("UPDATE jobs SET status='applied' WHERE id='hh:999'")
        self.db.commit()
        self.assertEqual(sync_gmail(self.db,self.cfg,"JobAgent")["duplicates"],1)
        self.assertEqual(self.db.execute("SELECT status FROM jobs WHERE id='hh:999'").fetchone()[0],"applied")

    def test_legacy_attempt_unknown(self):
        import time
        self.db.execute("CREATE TABLE source_runs (source TEXT PRIMARY KEY, attempted REAL NOT NULL)")
        self.db.execute("INSERT INTO source_runs VALUES ('jobicy',?)",(time.time(),))
        self.db.commit()
        self.assertEqual(jobicy_status(self.db)["state"],"unknown")
        self.assertTrue(jobicy_status(self.db)["cooldown"])

    @patch("sources.fetch_jobs")
    def test_persist_outcomes(self, fetch):
        from urllib.error import HTTPError
        fetch.side_effect = HTTPError("https://jobicy.com/api/jobs",429,"Too Many Requests",None,None)
        with self.assertRaises(HTTPError):
            sync_jobicy(self.db,self.cfg)
        result = jobicy_status(self.db)
        self.assertEqual(result["state"],"error")
        self.assertEqual(result["last_result"]["http_status"],429)
        self.assertTrue(sync_jobicy(self.db,self.cfg)["cooldown"])
        self.db.execute("UPDATE source_runs SET attempted=0")
        self.db.commit()
        fetch.side_effect = None
        fetch.return_value = {"jobs":[dict(self.item, jobGeo="USA"),self.item]}
        sync_jobicy(self.db,self.cfg)
        result = jobicy_status(self.db)
        self.assertEqual(result["state"],"success")
        self.assertEqual(result["last_result"]["excluded"],{"geography":1})
        self.assertEqual(result["last_result"]["added"],1)

    def test_english_letter(self):
        job = normalize(self.item, self.cfg, self.now)
        body = letter_payload(job, {"verified_skills":["React"]}, "test")
        self.assertIn("English cover letter", body["messages"][0]["content"])
        self.assertTrue(validate_letter({"letter":"Dear Hiring Team, I am interested in your React position."}))


if __name__ == "__main__":
    unittest.main()
