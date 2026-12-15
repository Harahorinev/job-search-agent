import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from agent import connect
from api import create_app


class ApiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "test.sqlite3"
        cfg = Path(tmp.name) / "config.json"
        cfg.write_text(json.dumps({
            "salary_target": 190000,
            "tracks": {"frontend": {"titles": ["React"], "skills": ["React"],
                                    "verified_skills": ["React"], "verified_summary": ""}}
        }), encoding="utf-8")
        self.client = TestClient(create_app(self.db, cfg), base_url="http://localhost")
        self.addCleanup(self.client.close)

    def test_health_and_empty_list(self):
        self.assertEqual(self.client.get("/api/health").json()["status"], "ok")
        self.assertEqual(self.client.get("/api/jobs").json()["total"], 0)

    def test_add_and_filter(self):
        vacancy = {"url": "https://hh.ru/vacancy/123", "title": "React Developer", "description": "React"}
        response = self.client.post("/api/jobs", json=vacancy)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["id"], "hh:123")
        self.assertEqual(self.client.get("/api/jobs?track=frontend").json()["total"], 1)
        self.assertEqual(self.client.get("/api/jobs?track=ai").json()["total"], 0)
        self.assertEqual(self.client.get("/api/jobs/hh:123").json()["description"], "React")
        self.assertEqual(self.client.get("/api/stats").json()["total"], 1)
        self.assertEqual(self.client.get("/api/jobs/missing").status_code, 404)
        db = connect(self.db)
        try:
            db.execute("UPDATE jobs SET status='applied', letter='Reviewed' WHERE id='hh:123'")
            db.commit()
        finally:
            db.close()
        response = self.client.post("/api/jobs", json={"url": vacancy["url"], "title": "Updated React"})
        self.assertEqual(response.json()["status"], "applied")
        self.assertEqual(response.json()["letter"], "Reviewed")
        self.assertEqual(response.json()["description"], "React")

    def test_invalid_inputs(self):
        self.assertEqual(self.client.post("/api/jobs", json={"url": "https://evil.example/vacancy/123", "title": "X"}).status_code, 422)
        self.assertEqual(self.client.get("/api/jobs?limit=201").status_code, 422)
        self.assertEqual(self.client.post("/api/ai/queue", json={"min_score": -1}).status_code, 422)
        self.assertEqual(self.client.get("/api/health", headers={"Host": "evil.example"}).status_code, 400)

    @patch("api.prepare")
    def test_ai_queue(self, prepare):
        prepare.return_value = {"queue": [], "errors": [], "assessed": 0, "cache_hits": 0}
        response = self.client.post("/api/ai/queue", json={"limit": 2, "min_score": 0, "per_track": 1})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), prepare.return_value)
        self.assertEqual(prepare.call_args.args[3:7], (2, 0, 1, False))
