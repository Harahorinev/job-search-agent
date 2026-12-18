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

    @patch("ai_batch.request_json")
    def test_unlimited_mode_reuses_cache(self, ask):
        ask.return_value={"score":90,"matches":["React"],"gaps":[],"unknowns":[]}
        result=prepare(self.db,self.cfg,"test",limit=0,per_track=3)
        self.assertEqual(result["new_attempts"],3)
        self.assertEqual(result["remaining"],0)
        self.assertEqual(len(result["queue"]),3)
        result=prepare(self.db,self.cfg,"test",limit=0,per_track=3)
        self.assertEqual(result["new_attempts"],0)
        self.assertEqual(ask.call_count,3)

    @patch("ai_batch.request_json")
    def test_stop_after_first_inference_keeps_cache(self, ask):
        ask.return_value={"score":90,"matches":["React"],"gaps":[],"unknowns":[]}
        result=prepare(self.db,self.cfg,"test",limit=0,stop_requested=lambda:ask.call_count>=1)
        self.assertTrue(result["stopped"])
        self.assertEqual(ask.call_count,1)
        result=prepare(self.db,self.cfg,"test",limit=0,per_track=3)
        self.assertEqual(result["new_attempts"],2)
        self.assertEqual(result["cache_hits"],1)
        self.assertEqual(result["assessed"],3)

    def test_skill_levels_are_optional_and_verified(self):
        from ollama_preview import analysis_payload
        job=dict(self.db.execute("SELECT * FROM jobs LIMIT 1").fetchone())
        profile=self.cfg["tracks"]["frontend"]
        before=analysis_payload(job,profile,"test")
        profile["skill_levels"]={"React":"advanced"}
        after=analysis_payload(job,profile,"test")
        self.assertNotEqual(before,after)
        self.assertEqual(json.loads(after["messages"][1]["content"])["verified_profile"]["skill_levels"],{"React":"advanced"})
        profile["skill_levels"]={"Rust":"advanced"}
        with self.assertRaises(ValueError):
            analysis_payload(job,profile,"test")

    @patch("ai_batch.request_json")
    def test_near_matches_are_visible_without_letters(self, ask):
        from pipeline import save_queue, read_queue
        ask.return_value={"score":68,"matches":["React"],"gaps":["Vue"],"unknowns":[]}
        result=prepare(self.db,self.cfg,"test",limit=0,min_score=70)
        self.assertEqual(result["queue"],[])
        self.assertEqual(ask.call_count,3)
        save_queue(self.db,result)
        self.assertEqual(len(read_queue(self.db,self.cfg)["near_matches"]),3)
        self.db.execute("UPDATE jobs SET status='applied' WHERE id='hh:0'")
        self.db.execute("UPDATE jobs SET description='Different' WHERE id='hh:1'")
        self.db.commit()
        self.assertEqual([a["id"] for a in read_queue(self.db,self.cfg)["near_matches"]],["hh:2"])
