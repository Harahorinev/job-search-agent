import sqlite3
import unittest
from unittest.mock import patch

from agent import connect
from ai_batch import prepare


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.db = connect(":memory:")
        self.addCleanup(self.db.close)
        self.cfg = {"tracks": {"frontend": {"verified_skills": ["React"]}}}
        for ident, status, desc in [
            ("good", "new", "React developer"),
            ("low", "new", "Other requirements"),
            ("applied", "applied", "React developer"),
            ("empty", "new", ""),
            ("pending", "new", "React developer"),
        ]:
            self.db.execute("INSERT INTO jobs(id,title,description,track,score,status) VALUES (?,?,?,?,?,?)",
                            (ident, ident, desc, "frontend", 80, status))
        self.db.execute("INSERT INTO email_outbox(job_id,recipient,message_id,state) VALUES ('pending','example@example.org','test','pending')")
        self.db.commit()

    @staticmethod
    def answer(body):
        if "letter" in body["format"]["properties"]:
            return {"letter": "Здравствуйте! Меня заинтересовала вакансия, у меня есть опыт React."}
        score = 30 if "Other requirements" in body["messages"][1]["content"] else 85
        return {"score": score, "matches": [], "gaps": [], "unknowns": []}

    @patch("ai_batch.request_json")
    def test_batch_and_cache(self, request):
        request.side_effect = self.answer
        first = prepare(self.db, self.cfg, "test")
        self.assertEqual(first["assessed"], 2)
        self.assertEqual([x["id"] for x in first["queue"]], ["good"])
        self.assertEqual(first["errors"], [])
        self.assertEqual(request.call_count, 3)
        second = prepare(self.db, self.cfg, "test")
        self.assertEqual(second["cache_hits"], 3)
        self.assertEqual(request.call_count, 3)
        self.assertEqual(self.db.execute("SELECT status FROM jobs WHERE id='good'").fetchone()[0], "new")
        prepare(self.db, self.cfg, "test", refresh=True)
        self.assertEqual(request.call_count, 6)

    @patch("ai_batch.request_json")
    def test_failure_not_cached(self, request):
        request.side_effect = ValueError("invalid result")
        result = prepare(self.db, self.cfg, "test")
        self.assertEqual(len(result["errors"]), 2)
        self.assertEqual(self.db.execute("SELECT count(*) FROM ai_cache").fetchone()[0], 0)

    @patch("ai_batch.request_json")
    def test_existing_letter_preserved(self, request):
        request.side_effect = self.answer
        self.db.execute("UPDATE jobs SET letter='Manual draft' WHERE id='good'")
        result = prepare(self.db, self.cfg, "test")
        self.assertEqual(result["queue"][0]["letter"], "Manual draft")
        self.assertEqual(result["queue"][0]["letter_source"], "existing")
        self.assertEqual(request.call_count, 2)

    @patch("ai_batch.request_json")
    def test_unverified_skill_uses_safe_template(self, request):
        self.db.execute("UPDATE jobs SET description='React developer; Vite' WHERE id='good'")
        def answer(body):
            import json
            if "letter" in body["format"]["properties"]:
                data = json.loads(body["messages"][1]["content"])
                self.assertEqual(data["assessment"]["gaps"], ["Vite"])
                return {"letter":"Здравствуйте! Я уверенно владею Vite и React и готов работать."}
            score = 30 if "Other requirements" in body["messages"][1]["content"] else 95
            return {"score":score,"matches":["React"],"gaps":["Vite"],"unknowns":[]}
        request.side_effect = answer
        result = prepare(self.db,self.cfg,"test")
        self.assertEqual(result["queue"][0]["letter_source"],"template")
        self.assertNotIn("Vite",result["queue"][0]["letter"])
        self.assertIn("React",result["queue"][0]["letter"])
        self.assertEqual(result["errors"],[])

    @patch("ai_batch.request_json")
    def test_habr_announcement_does_not_spend_ai_limit(self, request):
        self.cfg["salary_target"]=190000
        self.cfg["tracks"]["frontend"].update(skills=["React"],titles=["Frontend"])
        self.db.execute("INSERT INTO jobs(id,title,url,description,track,score,status) VALUES (?,?,?,?,?,?,?)",
                        ("habr:1","Frontend React","https://career.habr.com/vacancies/1","Краткое RSS описание React","frontend",99,"new"))
        self.db.commit()
        request.side_effect=self.answer
        result=prepare(self.db,self.cfg,"test")
        self.assertEqual(result["assessed"],2)
        self.assertEqual([x["id"] for x in result["needs_details"]],["habr:1"])
        self.assertNotIn("habr:1",[x["id"] for x in result["queue"]])
        self.assertEqual(request.call_count,3)
