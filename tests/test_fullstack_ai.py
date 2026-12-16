import tempfile
import unittest
from pathlib import Path
from agent import connect, score_job
from candidate_mode import fingerprint
from migrate_fullstack_ai import migrate_config, migrate_db
from eligibility import exclusion
from application_pack import inventory, prepare_pack
from pipeline import save_queue, read_queue
from ollama_preview import analysis_payload, letter_payload


class FullstackAITests(unittest.TestCase):
    def setUp(self):
        self.db=connect(":memory:")
        self.addCleanup(self.db.close)
        self.old={"salary_target":190000,"tracks":{
            "frontend":{"titles":["React"],"skills":["React","Node.js"],"verified_skills":["React","Node.js"]},
            "ai":{"titles":["AI Engineer"],"skills":["Python","RAG"],"verified_skills":["Python","RAG"]}},
            "resumes":[{"id":"frontend-ru","file":"frontend.pdf","track":"frontend","language":"ru"},
                {"id":"ai-ru","file":"ai.pdf","track":"ai","language":"ru"},
                {"id":"ai-en","file":"ai-en.pdf","track":"ai","language":"en"}]}
        self.cfg=migrate_config(self.old)
        self.db.executemany("INSERT INTO jobs(id,title,description,track,status,letter) VALUES (?,?,?,?,?,?)",[
            ("hh:1","AI-first Fullstack Developer","Python and RAG","frontend","draft","Old frontend letter"),
            ("hh:2","Senior React Developer","React","frontend","new",""),
            ("hh:3","React Developer","React","frontend","applied","Sent letter"),
            ("hh:4","AI Engineer","Python","ai","draft","Old AI letter")])
        self.db.commit()

    def test_single_profile(self):
        self.assertEqual(list(self.cfg["tracks"]),["ai"])
        self.assertEqual([x["id"] for x in self.cfg["resumes"]],["ai-ru","ai-en"])
        self.assertIn("Node.js",self.cfg["tracks"]["ai"]["verified_skills"])
        self.assertEqual(migrate_config(self.cfg),self.cfg)
        self.assertEqual(score_job({"title":"AI-first Fullstack Developer","description":"Python React"},self.cfg)[1],"ai")
        self.assertEqual(score_job({"title":"Senior React Developer","description":"React"},self.cfg)[1],"unknown")
        job={"id":"hh:1","title":"AI-first Fullstack Developer","description":"Python and RAG","track":"ai"}
        self.assertIsNone(exclusion(job,self.cfg))
        self.assertIn("Fullstack AI Developer",analysis_payload(job,self.cfg["tracks"]["ai"],"local")["messages"][0]["content"])
        self.assertIn("not a frontend specialist",letter_payload(job,self.cfg["tracks"]["ai"],"local")["messages"][0]["content"])

    def test_preserve_history_and_archive_drafts(self):
        save_queue(self.db,{"queue":[],"assessed":10})
        self.assertTrue(read_queue(self.db,self.cfg)["profile_changed"])
        result=migrate_db(self.db,self.cfg)
        self.db.commit()
        self.assertEqual(result["changed"],3)
        self.assertEqual(result["archived_letters"],2)
        jobs={r["id"]:dict(r) for r in self.db.execute("SELECT * FROM jobs")}
        self.assertEqual(jobs["hh:1"]["track"],"ai")
        self.assertEqual(jobs["hh:1"]["letter"],"")
        self.assertEqual(jobs["hh:1"]["status"],"review")
        self.assertEqual(jobs["hh:2"]["track"],"unknown")
        self.assertEqual(jobs["hh:3"]["status"],"applied")
        self.assertEqual(jobs["hh:3"]["letter"],"Sent letter")
        self.assertEqual(jobs["hh:3"]["track"],"frontend")
        self.assertTrue(migrate_db(self.db,self.cfg)["already_migrated"])
        self.db.commit()
        save_queue(self.db,{"queue":[],"assessed":1,"profile_fingerprint":fingerprint(self.cfg)})
        self.assertEqual(read_queue(self.db,self.cfg)["assessed"],1)

    def test_only_ai_resume_available(self):
        migrate_db(self.db,self.cfg)
        self.db.commit()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"resumes.local").mkdir()
            for name in ("ai.pdf","ai-en.pdf","frontend.pdf"):
                (root/"resumes.local"/name).write_bytes(b"%PDF-1.4 fixture only")
            data=inventory(self.cfg,root)
            self.assertEqual(len(data["versions"]),2)
            self.assertTrue(data["all_available"])
            with self.assertRaises(ValueError):
                prepare_pack(self.db,self.cfg,root,"hh:1","frontend-ru",draft_letter="letter")
            with self.assertRaises(ValueError):
                prepare_pack(self.db,self.cfg,root,"hh:2","ai-ru",draft_letter="letter")
            self.assertEqual(prepare_pack(self.db,self.cfg,root,"hh:1","ai-ru",draft_letter="letter")[0]["resume_id"],"ai-ru")
