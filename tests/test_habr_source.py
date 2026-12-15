import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from agent import connect
from habr_source import items, normalize, sync_habr


FIXTURE = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
<item><title>Senior Frontend React Developer</title>
<link>https://career.habr.com/vacancies/123?utm_source=rss</link>
<pubDate>Tue, 15 Dec 2026 08:00:00 GMT</pubDate>
<description><![CDATA[<p>React and TypeScript</p>]]></description></item>
<item><title>QA Engineer</title><link>https://career.habr.com/vacancies/124</link>
<description>Testing</description></item>
</channel></rss>"""


class HabrTests(unittest.TestCase):
    def test_normalize(self):
        now = datetime(2026,12,15,12,tzinfo=timezone.utc)
        job, reason = normalize(items(FIXTURE)[0], {}, now)
        self.assertIsNone(reason)
        self.assertEqual(job["id"], "habr:123")
        self.assertEqual(job["url"], "https://career.habr.com/vacancies/123")
        self.assertIn("React and TypeScript",job["description"])
        self.assertNotIn("salary_to",job)
        self.assertEqual(normalize(items(FIXTURE)[1],{},now)[1],"title")

    def test_reject_unsafe_xml_and_link(self):
        with self.assertRaises(ValueError):
            items(b'<!DOCTYPE rss [<!ENTITY x "test">]><rss><channel/></rss>')
        with self.assertRaises(ValueError):
            items(b"<html/>")
        item = items(FIXTURE.replace(b"career.habr.com",b"example.org"))[0]
        self.assertEqual(normalize(item,{},datetime(2026,12,15,12,tzinfo=timezone.utc))[1],"url")

    @patch("habr_source.time.sleep")
    @patch("habr_source.fetch")
    def test_sync_and_cooldown(self, fetch, sleep):
        # Use a fixture without a date so this test runs on any date.
        fetch.return_value = FIXTURE.replace(b"<pubDate>Tue, 15 Dec 2026 08:00:00 GMT</pubDate>",b"")
        db=connect(":memory:")
        self.addCleanup(db.close)
        config={"salary_target":190000,"tracks":{"frontend":{"skills":["React"],"titles":["Frontend"]}}}
        report=sync_habr(db,config)
        self.assertEqual(report["added"],1)
        self.assertEqual(report["duplicates"],5)
        self.assertEqual(report["excluded"],{"title":6})
        self.assertEqual(report["errors"],[])
        self.assertTrue(sync_habr(db,config)["cooldown"])
        self.assertEqual(fetch.call_count,6)
        self.assertEqual(db.execute("SELECT count(*) FROM jobs").fetchone()[0],1)
