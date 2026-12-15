import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

from agent import connect
from pipeline import save_queue, read_queue, run_cycle, recent_runs
from trudvsem_source import normalize


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("INSERT INTO jobs(id,title,url,track,status) VALUES ('x','React','https://example.org','frontend','new')")
        self.db.commit()
        self.report = {"queue":[{"id":"x","title":"React","url":"https://example.org","track":"frontend","letter":"AI draft","letter_source":"ai"}],
                       "assessed":1,"cache_hits":0,"errors":[]}

    def test_queue_persists_and_filters(self):
        save_queue(self.db,self.report)
        self.assertEqual(read_queue(self.db)["queue"][0]["letter"],"AI draft")
        self.db.execute("UPDATE jobs SET letter='Reviewed' WHERE id='x'")
        self.assertEqual(read_queue(self.db)["queue"][0]["letter"],"Reviewed")
        self.db.execute("UPDATE jobs SET status='applied' WHERE id='x'")
        self.assertEqual(read_queue(self.db)["queue"],[])

    @patch("pipeline.prepare")
    @patch("pipeline.sync_jobicy")
    def test_cycle_continues_after_source_error(self,sync,prepare):
        sync.side_effect=OSError("network")
        prepare.return_value=self.report
        report=run_cycle(self.db,{},"test",{"jobicy":True,"limit":5,"min_score":70,"per_track":3})
        self.assertEqual(report["ai"]["queued"],1)
        self.assertEqual(recent_runs(self.db)[0]["state"],"partial")
        self.assertEqual(read_queue(self.db)["queue"][0]["id"],"x")

    def test_russian_source(self):
        now=datetime.now(timezone.utc)
        record={"vacancy":{"id":"a-b","job-name":"React разработчик",
                "vac_url":"http://trudvsem.ru/vacancy/card/123/a-b",
                "creation-date":(now-timedelta(days=1)).isoformat(),
                "company":{"name":"Example"},"salary_min":"190000","currency":"RUB",
                "duty":"<p>React</p>","contact_person":"Not needed"}}
        job=normalize(record,now-timedelta(days=7),now)
        self.assertEqual(job["id"],"trudvsem:a-b")
        self.assertEqual(job["salary_from"],190000)
        self.assertEqual(job["currency"],"RUR")
        self.assertIsNone(job["gross"])
        self.assertNotIn("Not needed",job["description"])
        self.assertIsNone(normalize(record,now,now))
