import unittest
from datetime import datetime, timezone
from email.utils import format_datetime
from unittest.mock import patch
from agent import connect
from habr_source import items
from wwr_source import normalize, sync_wwr
from ollama_preview import letter_payload


def fixture(region="Anywhere in the World", link="https://weworkremotely.com/remote-jobs/example-react", date=None):
    date = date or datetime.now(timezone.utc)
    return (f'<rss version="2.0"><channel><item><title>Example: Senior React Developer</title>'
            f'<link>{link}</link><pubDate>{format_datetime(date)}</pubDate><region>{region}</region>'
            '<description><![CDATA[<p>'+("Build React applications with TypeScript. "*20)+
            '</p>]]></description></item></channel></rss>').encode()


class WWRTests(unittest.TestCase):
    def test_normalize(self):
        now=datetime.now(timezone.utc)
        job,reason=normalize(items(fixture(date=now))[0],{},now)
        self.assertIsNone(reason)
        self.assertEqual(job["id"],"wwr:example-react")
        self.assertEqual(job["company"],"Example")
        self.assertEqual(job["title"],"Senior React Developer")
        self.assertIn("We Work Remotely",job["description"])
        self.assertIn(job["url"],job["description"])
        self.assertIn("English cover letter",letter_payload(job,{"verified_skills":["React"]},"test")["messages"][0]["content"])
        for region,reason in [("US only","geography"),("","unknown_geography")]:
            self.assertEqual(normalize(items(fixture(region))[0],{},now)[1],reason)
        self.assertEqual(normalize(items(fixture(link="https://example.org/remote-jobs/example-react"))[0],{},now)[1],"url")

    @patch("wwr_source.fetch")
    def test_sync_and_cooldown(self,fetch):
        fetch.return_value=fixture()
        db=connect(":memory:")
        self.addCleanup(db.close)
        cfg={"salary_target":190000,"tracks":{"frontend":{"skills":["React"],"titles":["Frontend"]},"ai":{"skills":["TypeScript"],"titles":["React"]}}}
        report=sync_wwr(db,cfg)
        self.assertEqual(report["added"],1)
        self.assertEqual(report["errors"],[])
        self.assertEqual(db.execute("SELECT track FROM jobs").fetchone()[0],"frontend")
        self.assertTrue(sync_wwr(db,cfg)["cooldown"])
        self.assertEqual(fetch.call_count,1)

    def test_category_does_not_override_nonengineering_title(self):
        raw=fixture().replace(b"Senior React Developer",b"Senior Creative Specialist")
        job,reason=normalize(items(raw)[0],{},datetime.now(timezone.utc))
        self.assertIsNone(job)
        self.assertEqual(reason,"title")
        raw=fixture().replace(b"Senior React Developer",b"Customer Success Associate")
        job,reason=normalize(items(raw)[0],{},datetime.now(timezone.utc))
        self.assertIsNone(job)
        self.assertEqual(reason,"missing_frontend_focus")
