import hashlib
import unittest
from agent import connect
from pipeline import save_queue,ensure_tables
from source_quality import report


class SourceQualityTests(unittest.TestCase):
    def setUp(self):
        self.db=connect(":memory:")
        self.addCleanup(self.db.close)
        self.cfg={"outgoing_min_score":80}
        self.db.execute("INSERT INTO jobs(id,title,description,track,status,url) VALUES ('hh:1','Senior React Developer','React','frontend','new','https://hh.ru/vacancy/1')")
        self.db.execute("INSERT INTO jobs(id,title,description,track,status,url) VALUES ('hh:2','AI Engineer','','ai','new','https://hh.ru/vacancy/2')")
        self.db.execute("INSERT INTO jobs(id,title,description,track,status,url) VALUES ('habr:1','Senior React Developer','React','frontend','new','https://career.habr.com/vacancies/1')")
        self.db.execute("INSERT INTO jobs(id,title,description,track,status,url) VALUES ('hh:3','AI Engineer','Python LLM','ai','interview','https://hh.ru/vacancy/3')")
        self.db.execute("INSERT INTO jobs(id,title,description,track,status,url) VALUES ('hh:4','AI Engineer','Python LLM','ai','new','https://hh.ru/vacancy/4')")
        self.db.commit()
        self.entry={"id":"hh:1","title":"Senior React Developer","url":"https://hh.ru/vacancy/1","track":"frontend","score":85,"description_hash":hashlib.sha256(b"React").hexdigest(),"letter":"Hello"}
        stale={"id":"hh:4","title":"AI Engineer","url":"https://hh.ru/vacancy/4","track":"ai","score":95,"description_hash":"stale"}
        save_queue(self.db,{"queue":[self.entry],"assessments":[self.entry,self.entry,stale],"min_score":70})
        ensure_tables(self.db)
        self.db.execute("""INSERT INTO pipeline_runs(started,state,report) VALUES (1,'success','{"sources":{"jobicy":{"received":6,"added":0,"duplicates":1},"gmail":{"messages":5,"added":2},"wwr":{"cooldown":true}}}')""")
        self.db.commit()

    def test_quality(self):
        data=report(self.db,self.cfg)
        rows={r["source"]:r for r in data["sources"]}
        hh=rows["hh"]
        self.assertEqual(hh["stored"],4)
        self.assertEqual(hh["eligible"],2)
        self.assertEqual(hh["needs_details"],1)
        self.assertEqual(hh["assessed"],1)
        self.assertEqual(hh["above_threshold"],1)
        self.assertEqual(hh["above_outgoing_threshold"],1)
        self.assertEqual(hh["queued"],1)
        self.assertEqual(hh["interviews"],1)
        self.assertEqual(rows["habr"]["needs_details"],1)
        self.assertFalse(data["email_ready_available"])
        stages={r["source"]:r for r in data["import_stages"]}
        self.assertNotIn("wwr",stages)
        self.assertEqual(stages["gmail"]["received_runs"],0)
        self.assertEqual(stages["jobicy"]["received"],6)
