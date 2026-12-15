import json
import unittest
from unittest.mock import patch
from agent import connect
from ai_batch import prepare


class AIRotationTests(unittest.TestCase):
    def setUp(self):
        self.db=connect(":memory:")
        self.addCleanup(self.db.close)
        self.cfg={"salary_target":190000,"tracks":{"frontend":{"titles":["React"],"skills":["React"],"verified_skills":["React"],"verified_summary":"React developer"}}}
        for i in range(3):
            self.db.execute("INSERT INTO jobs(id,title,description,track,score,status,letter) VALUES (?,?,?,?,?,'draft','Reviewed')",
                            ("hh:"+str(i),"React Developer "+str(i),"React development "+str(i),"frontend",90-i))
        self.db.commit()

    @patch("ai_batch.request_json")
    def test_cached_results_do_not_consume_limit(self, ask):
        ask.return_value={"score":90,"matches":["React"],"gaps":[],"unknowns":[]}
        for expected in (1,2,3):
            result=prepare(self.db,self.cfg,"test",limit=1,per_track=3)
            self.assertEqual(result["assessed"],expected)
            self.assertEqual(result["new_attempts"],1)
            self.assertEqual(result["remaining"],3-expected)
            self.assertEqual(len(result["queue"]),expected)
        result=prepare(self.db,self.cfg,"test",limit=1,per_track=3)
        self.assertEqual(result["new_attempts"],0)
        self.assertEqual(result["cache_hits"],3)
        self.assertEqual(ask.call_count,3)

    @patch("ai_batch.request_json")
    def test_failure_does_not_starve_next_candidate(self, ask):
        ask.side_effect=[OSError("test"),{"score":90,"matches":["React"],"gaps":[],"unknowns":[]}]
        first=prepare(self.db,self.cfg,"test",limit=1)
        self.assertEqual(first["errors"][0]["id"],"hh:0")
        second=prepare(self.db,self.cfg,"test",limit=1)
        self.assertEqual(second["assessments"][0]["id"],"hh:1")
        self.assertEqual(second["new_attempts"],1)
