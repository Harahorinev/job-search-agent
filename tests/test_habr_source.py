import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from agent import connect
from habr_source import items, normalize, sync_habr, title_metadata, repair_imported, QUERIES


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
        self.assertEqual(report["duplicates"],len(QUERIES)-1)
        self.assertEqual(report["excluded"],{"title":len(QUERIES)})
        self.assertEqual(report["errors"],[])
        self.assertTrue(sync_habr(db,config)["cooldown"])
        self.assertEqual(fetch.call_count,len(QUERIES))
        self.assertEqual(db.execute("SELECT count(*) FROM jobs").fetchone()[0],1)

    def test_title_salary_and_track_repair(self):
        for raw, expected in [
            ("Требуется «Frontend разработчик» (Москва, от 200 000 до 300 000 ₽)", (200000,300000)),
            ("Требуется «AI инженерия, LLM» (Москва, до 100 000 ₽)", (None,100000)),
            ("Требуется «AI-Native Go Engineer» (Москва, от 450 000 ₽)", (450000,None)),
            ("Требуется «Frontend» (250 000 ₽)", (250000,250000)),
        ]:
            title, pay = title_metadata(raw)
            self.assertNotIn("Требуется",title)
            self.assertEqual((pay["salary_from"],pay["salary_to"]),expected)
        db=connect(":memory:")
        self.addCleanup(db.close)
        db.execute("INSERT INTO jobs(id,title,description,track,score,status,letter) VALUES (?,?,?,?,?,?,?)",
                   ("habr:1","Требуется «Frontend разработчик» (Москва, от 200 000 до 300 000 ₽)","Python LLM","ai",99,"draft","reviewed"))
        db.commit()
        cfg={"salary_target":190000,"tracks":{"frontend":{"skills":["React"],"titles":["Frontend"]},"ai":{"skills":["Python","LLM"],"titles":["AI"]}}}
        self.assertEqual(repair_imported(db,cfg),1)
        self.assertEqual(tuple(db.execute("SELECT title,track,salary_from,salary_to,status,letter FROM jobs").fetchone()),
                         ("Frontend разработчик","frontend",200000,300000,"draft","reviewed"))
        self.assertEqual(repair_imported(db,cfg),0)

    def test_public_details_parser(self):
        import json
        from habr_details import extract
        description = "<p>" + ("React and TypeScript. Build user interfaces. " * 15) + "</p>"
        document = {"@graph":[{"@type":"JobPosting","description":description,"hiringOrganization":{"name":"Fixture company"}}]}
        raw = ('<script type="application/ld+json">'+json.dumps(document)+'</script>').encode()
        text,company=extract(raw)
        self.assertIn("React and TypeScript",text)
        self.assertEqual(company,"Fixture company")
        with self.assertRaises(ValueError):
            extract(b"<html>not a vacancy</html>")

    @patch("habr_details.time.sleep")
    @patch("habr_details.fetch")
    @patch("habr_details.robots")
    def test_details_opt_in_and_cooldown(self, robots, fetch, sleep):
        import json
        from urllib.robotparser import RobotFileParser
        from habr_details import sync_details, MARKER
        db=connect(":memory:")
        self.addCleanup(db.close)
        cfg={"salary_target":190000,"tracks":{"frontend":{"skills":["React"],"titles":["Frontend"]}}}
        db.execute("INSERT INTO jobs(id,title,url,description,track,score,status,letter) VALUES (?,?,?,?,?,?,?,?)",
                   ("habr:1","Frontend React","https://career.habr.com/vacancies/1","React RSS","frontend",90,"draft","Reviewed"))
        db.execute("INSERT INTO jobs(id,title,url,description,track,score) VALUES (?,?,?,?,?,?)",
                   ("habr:2","Frontend React","https://career.habr.com/vacancies/2","React RSS","frontend",80))
        db.commit()
        with self.assertRaises(ValueError):
            sync_details(db,cfg,1)
        self.assertFalse(fetch.called)
        policy=RobotFileParser()
        policy.parse(["User-agent: *","Allow: /"])
        robots.return_value=policy
        fetch.return_value=('<script type="application/ld+json">'+json.dumps({"@type":"JobPosting","description":"React frontend. "*40})+'</script>').encode()
        cfg["habr_public_details_allowed"]=True
        self.assertEqual(sync_details(db,cfg,1)["added"],1)
        row=db.execute("SELECT description,letter,status FROM jobs WHERE id='habr:1'").fetchone()
        self.assertIn(MARKER,row["description"])
        self.assertEqual((row["letter"],row["status"]),("Reviewed","draft"))
        self.assertTrue(sync_details(db,cfg,1)["cooldown"])
        self.assertEqual(fetch.call_count,1)
