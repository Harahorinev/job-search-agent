import unittest
from datetime import datetime, timezone
from agent import connect
from analytics import report
from tracker import ensure, resolve


class AnalyticsTests(unittest.TestCase):
    def setUp(self):
        self.db=connect(":memory:")
        self.addCleanup(self.db.close)
        ensure(self.db)
        self.now=datetime(2026,12,15,12,tzinfo=timezone.utc)

    def job(self, ident, track, status):
        self.db.execute("INSERT INTO jobs(id,title,track,status) VALUES (?,?,?,?)",(ident,ident,track,status))

    def event(self,ident,status,when):
        self.db.execute("INSERT INTO history(job_id,status,created_at) VALUES (?,?,?)",(ident,status,when))

    def test_cohort_history_and_missing_dates(self):
        self.job("hh:1","frontend","rejected")
        self.event("hh:1","applied","2026-12-10 10:00:00")
        self.event("hh:1","interview","2026-12-11 10:00:00")
        self.event("hh:1","rejected","2026-12-12 10:00:00")
        self.job("habr:2","ai","applied")
        self.event("habr:2","applied","2026-11-20 10:00:00")
        self.job("getmatch:3","ai","offer")
        self.job("hh:4","frontend","new")
        self.db.commit()
        all_time=report(self.db,now=self.now)
        total=all_time["total"]
        self.assertEqual(total["applications"],3)
        self.assertEqual(total["responses"],2)
        self.assertEqual(total["interviews"],1)
        self.assertEqual(total["rejections"],1)
        self.assertEqual(total["offers"],1)
        self.assertEqual(total["interviews_pct"],33.3)
        self.assertEqual(total["unknown_applied_date"],1)
        self.assertEqual(total["median_recorded_response_hours"],24)
        self.assertEqual(total["timed_responses"],1)
        self.assertEqual(all_time["rejection_reasons"],{"not_stated":1})
        week=report(self.db,7,self.now)
        self.assertEqual(week["total"]["applications"],1)
        self.assertEqual(week["undated_excluded"],1)
        self.assertEqual(week["by_source"][0]["key"],"hh")

    def test_confirmed_reply_reason_and_no_fake_application_date(self):
        self.job("hh:1","frontend","applied")
        self.db.execute("INSERT INTO reply_inbox(id,subject,sender,excerpt,received_at) VALUES ('r1','reply','','','')")
        self.db.commit()
        resolve(self.db,"r1","hh:1","applied","Still reviewing",True)
        self.assertEqual(report(self.db)["total"]["unknown_applied_date"],1)
        self.assertEqual(report(self.db)["total"]["responses"],1)
        self.db.execute("INSERT INTO reply_inbox(id,subject,sender,excerpt,received_at) VALUES ('r2','reply','','','')")
        self.db.commit()
        resolve(self.db,"r2","hh:1","rejected","Salary mismatch confirmed",True,reason="salary")
        self.assertEqual(report(self.db)["rejection_reasons"],{"salary":1})
        self.assertEqual(report(self.db)["total"]["responses"],1)

    def test_empty_database(self):
        result=report(self.db,now=self.now)
        self.assertEqual(result["total"]["applications"],0)
        self.assertIsNone(result["total"]["interviews_pct"])
        self.assertEqual(result["by_source"],[])
