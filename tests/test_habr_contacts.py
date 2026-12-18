import json
import time
import unittest
from unittest.mock import patch
from urllib.robotparser import RobotFileParser

from agent import connect
from application_channels import ensure, get
from application_pack import eligible_job
from habr_contacts import company_url, discover, profile_candidates, vacancy
from habr_details import ROOT

COMPANY = "Example AI"
JOB_ID = "habr:123"
JOB_URL = ROOT + "/vacancies/123"
PROFILE = ROOT + "/companies/example-ai"
CONFIG = {"habr_public_details_allowed": True}


def vacancy_html(company=COMPANY, description="Build Python services.", links=None):
    if links is None:
        links = '<a href="/companies/example-ai">Example AI</a><a href="/companies/other">Other</a>'
    posting = {"@type": "JobPosting", "hiringOrganization": {"name": company}, "description": description}
    return ('<script type="application/ld+json">' + json.dumps(posting) + "</script>" + links).encode()


def profile_html(company=COMPANY):
    return (f"<h1>{company}</h1><p>jobs@unrelated.example</p><h2>Контакты</h2>"
            "<p>info@example.org</p><a href='mailto:job@example.org'>job@example.org</a>"
            "<script>hr@hidden.example</script><p>support@example.org</p>"
            "<h2>News</h2><p>career@news.example</p>").encode()


class HabrContactsTests(unittest.TestCase):
    def setUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("INSERT INTO jobs(id,title,company,url,description,track,status) VALUES (?,?,?,?,?,'ai','new')",
                        (JOB_ID, "Python AI Engineer", COMPANY, JOB_URL, "Python LLM"))
        self.db.commit()
        ensure(self.db)

    def test_links_and_profile_identity(self):
        self.assertEqual(vacancy(vacancy_html(), COMPANY)[1], PROFILE)
        self.assertIsNone(vacancy(vacancy_html(links='<a href="/companies/a">A</a><a href="/companies/b">B</a>'), COMPANY)[1])
        self.assertIsNone(company_url("https://career.habr.com.evil.test/companies/a"))
        self.assertIsNone(company_url("//evil.test/companies/a"))
        self.assertIsNone(company_url("/companies/a/contacts"))
        with self.assertRaises(ValueError):
            vacancy(vacancy_html(company="Other"), COMPANY)
        with self.assertRaises(ValueError):
            profile_candidates(profile_html("Other"), COMPANY, PROFILE)
        self.assertEqual(profile_candidates(profile_html(), COMPANY, PROFILE),
                         [{"recipient":"job@example.org","evidence":"job@example.org","source_url":PROFILE,"scope":"company"}])

    @patch("habr_contacts.time.sleep")
    @patch("habr_contacts.habr.fetch")
    @patch("habr_contacts.habr.robots")
    def test_profile_suggestion_not_saved_and_cooldown(self, robots, fetch, sleep):
        with self.assertRaises(ValueError):
            discover(self.db, {}, JOB_ID)
        self.assertFalse(robots.called)
        self.assertFalse(fetch.called)
        policy = RobotFileParser()
        policy.parse(["User-agent: *", "Allow: /"])
        robots.return_value = policy
        fetch.side_effect = [vacancy_html(), profile_html()]
        result = discover(self.db, CONFIG, JOB_ID)
        self.assertEqual(result["suggestions"][0]["recipient"],"job@example.org")
        self.assertEqual([x.args[0] for x in fetch.call_args_list], [JOB_URL, PROFILE])
        self.assertIsNone(get(self.db, eligible_job(self.db, JOB_ID)))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM email_outbox").fetchone()[0],0)
        self.assertEqual([x.args[0] for x in sleep.call_args_list], [5,5])
        with self.assertRaises(ValueError):
            discover(self.db, CONFIG, JOB_ID)
        self.assertEqual(fetch.call_count,2)

    @patch("habr_contacts.time.sleep")
    @patch("habr_contacts.habr.fetch")
    @patch("habr_contacts.habr.robots")
    def test_direct_vacancy_and_robots_denial(self, robots, fetch, sleep):
        policy = RobotFileParser()
        policy.parse(["User-agent: *", "Disallow: /companies/"])
        robots.return_value = policy
        fetch.return_value = vacancy_html()
        with self.assertRaises(ValueError):
            discover(self.db, CONFIG, JOB_ID)
        self.assertEqual(fetch.call_count,1)
        self.db.execute("DELETE FROM source_runs")
        self.db.commit()
        fetch.reset_mock()
        fetch.return_value = vacancy_html(description="Send your resume to hr@example.org")
        result = discover(self.db, CONFIG, JOB_ID)["suggestions"]
        self.assertEqual(result[0]["scope"],"vacancy")
        self.assertEqual(result[0]["source_url"],JOB_URL)
        self.assertEqual(fetch.call_count,1)

    @patch("habr_details.robots")
    def test_description_sync_respects_contact_cooldown(self, robots):
        from habr_details import sync_details
        from sources import ensure_source_tables
        ensure_source_tables(self.db)
        self.db.execute("INSERT INTO source_runs VALUES ('habr_contacts',?)", (time.time(),))
        self.db.commit()
        self.assertTrue(sync_details(self.db, CONFIG, 1)["cooldown"])
        self.assertFalse(robots.called)
