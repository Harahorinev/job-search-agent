import base64
import json
from email.message import EmailMessage
import tempfile
import time
from threading import Event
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

    def test_channel_accepts_short_evidence(self):
        url = "https://hh.ru/vacancy/123"
        response = self.client.post("/api/jobs", json={"url":url,"title":"React Developer","company":"Example"})
        self.assertEqual(response.status_code, 200)
        channel = {"kind":"form","target":url,"source_url":url,"evidence":"Отклик","confirmed":True}
        response = self.client.post("/api/jobs/hh:123/channel", json=channel)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["evidence"],"Отклик")
        response = self.client.post("/api/jobs/hh:123/channel", json={**channel,"evidence":"   "})
        self.assertEqual(response.status_code, 422)

    @patch("api.habr_contacts.discover")
    def test_contact_discovery_route(self, discover):
        discover.return_value = {"suggestions":[]}
        response = self.client.post("/api/jobs/habr:123/channel/discover", json={})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"suggestions":[]})
        self.assertEqual(discover.call_args.args[2], "habr:123")
        discover.side_effect = ValueError("Permission required")
        self.assertEqual(self.client.post("/api/jobs/habr:123/channel/discover", json={}).status_code, 422)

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

    def test_letter_status_and_history(self):
        self.client.post("/api/jobs", json={"url":"https://hh.ru/vacancy/123","title":"React"})
        url = "/api/jobs/hh:123"
        self.assertEqual(self.client.post(url+"/letter", json={"letter":"   "}).status_code, 422)
        saved = self.client.post(url+"/letter", json={"letter":"Reviewed letter"})
        self.assertEqual(saved.json()["status"], "draft")
        self.assertEqual(self.client.post(url+"/status", json={"status":"applied"}).status_code, 422)
        response = self.client.post(url+"/status", json={"status":"applied","confirmed":True,"note":"Confirmed on HH"})
        self.assertEqual(response.json()["status"], "applied")
        self.assertEqual(self.client.post(url+"/letter", json={"letter":"Another"}).status_code, 409)
        self.assertEqual(self.client.post(url+"/status", json={"status":"new"}).status_code, 409)
        history = self.client.get(url+"/history").json()
        self.assertEqual([x["status"] for x in history], ["applied","draft"])
        self.assertEqual(self.client.get(url).json()["letter"], "Reviewed letter")

    def test_mail_import_is_idempotent(self):
        msg = EmailMessage()
        msg.set_content("https://hh.ru/vacancy/123")
        data = {"eml_base64":base64.b64encode(msg.as_bytes()).decode()}
        url = "/api/import/mail"
        self.assertEqual(self.client.post(url,json=data).json(), {"found":1,"added":1,"duplicates":0})
        self.client.post("/api/jobs",json={"url":"https://hh.ru/vacancy/123","title":"React","description":"Reviewed"})
        self.assertEqual(self.client.post(url,json=data).json(), {"found":1,"added":0,"duplicates":1})
        self.assertEqual(self.client.get("/api/jobs/hh:123").json()["description"],"Reviewed")
        self.assertEqual(self.client.post(url,json={"eml_base64":"!!!"}).status_code,422)

    def test_outbox_blocks_changes(self):
        self.client.post("/api/jobs",json={"url":"https://hh.ru/vacancy/123","title":"React"})
        db = connect(self.db)
        try:
            db.execute("INSERT INTO email_outbox(job_id,recipient,message_id,state) VALUES ('hh:123','example@example.org','test','pending')")
            db.commit()
        finally:
            db.close()
        self.assertEqual(self.client.post("/api/jobs/hh:123/letter",json={"letter":"Draft"}).status_code,409)
        self.assertEqual(self.client.post("/api/jobs/hh:123/status",json={"status":"review"}).status_code,409)

    def test_description_enrichment_preserves_draft_and_blocks_applied(self):
        db=connect(self.db)
        try:
            db.execute("INSERT INTO jobs(id,title,url,description,track,status,letter) VALUES (?,?,?,?,?,?,?)",
                       ("habr:1","Frontend React","https://career.habr.com/vacancies/1",
                        "Источник: Хабр Карьера (RSS)\nКраткое описание","frontend","draft","Reviewed"))
            db.commit()
        finally:
            db.close()
        path="/api/jobs/habr:1"
        self.assertEqual(self.client.post(path+"/description",json={"description":"short"}).status_code,422)
        response=self.client.post(path+"/description",json={"description":"React и TypeScript. Разработка интерфейсов, удалённая работа."})
        self.assertEqual(response.status_code,200)
        self.assertIn("Описание уточнено пользователем:",response.json()["description"])
        self.assertEqual(response.json()["letter"],"Reviewed")
        self.assertEqual(response.json()["status"],"draft")
        self.client.post(path+"/status",json={"status":"applied","confirmed":True,"note":"Confirmed manually"})
        self.assertEqual(self.client.post(path+"/description",json={"description":"React and TypeScript, full remote position."}).status_code,409)

    @patch("api.prepare")
    def test_async_ai_task_and_conflict(self, prepare):
        entered, release = Event(), Event()
        result = {"queue": [], "errors": [], "assessed": 1, "cache_hits": 0}
        def work(*args, **kwargs):
            kwargs["progress"]({"stage":"analysis","title":"React","assessed":0,"queued":0,"errors":0,"needs_details":0})
            entered.set()
            if not release.wait(5):
                raise RuntimeError("test timed out")
            return result
        prepare.side_effect = work
        self.assertEqual(self.client.get("/api/ai/task").json()["state"],"idle")
        try:
            response = self.client.post("/api/ai/task",json={"limit":2})
            self.assertEqual(response.status_code,202)
            self.assertTrue(entered.wait(2))
            status = self.client.get("/api/ai/task").json()
            self.assertEqual(status["state"],"running")
            self.assertTrue(status["busy"])
            self.assertEqual(status["progress"]["title"],"React")
            self.assertEqual(self.client.post("/api/ai/task",json={}).status_code,409)
            self.assertEqual(self.client.post("/api/ai/queue",json={}).status_code,409)
        finally:
            release.set()
        for _ in range(100):
            status = self.client.get("/api/ai/task").json()
            if not status["busy"]:
                break
            time.sleep(.02)
        self.assertEqual(status["state"],"success")
        self.assertFalse(status["busy"])
        self.assertEqual(self.client.get("/api/ai/queue").json()["assessed"],1)

    def test_scheduler_details_requires_permission(self):
        response = self.client.post("/api/scheduler/start", json={"habr_details": True, "once": True})
        self.assertEqual(response.status_code, 422)
        self.assertFalse(self.client.get("/api/scheduler").json()["active"])

    def test_scheduler_details_limit(self):
        response = self.client.post("/api/scheduler/start", json={"habr_details": True, "habr_details_limit": 6})
        self.assertEqual(response.status_code, 422)

    def test_getmatch_mail_lead_and_manual_enrichment(self):
        from ai_batch import prepare
        from pipeline import save_queue
        msg=EmailMessage()
        msg.set_content("https://getmatch.ru/vacancies/123-react?utm_source=mail\nhttps://getmatch.ru/vacancies/123-react-new\nhttps://evil.example/vacancies/123-react")
        data={"eml_base64":base64.b64encode(msg.as_bytes()).decode()}
        response=self.client.post("/api/import/mail",json=data)
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json(),{"found":1,"added":1,"duplicates":0})
        self.assertEqual(self.client.post("/api/import/mail",json=data).json()["duplicates"],1)
        job=self.client.get("/api/jobs/getmatch:123").json()
        self.assertEqual(job["track"],"unknown")
        self.assertEqual(job["description"],"")
        cfg={"salary_target":190000,"tracks":{"frontend":{"titles":["React"],"skills":["React"]}}}
        db=connect(self.db)
        try:
            with patch("ai_batch.request_json") as ask:
                result=prepare(db,cfg,"test")
                ask.assert_not_called()
            self.assertEqual(result["needs_details"][0]["id"],"getmatch:123")
            save_queue(db,result)
        finally:
            db.close()
        self.assertEqual(len(self.client.get("/api/ai/queue").json()["needs_details"]),1)
        body={"title":"React Developer","description":"React и TypeScript. Разработка интерфейсов, удалённая работа."}
        response=self.client.post("/api/jobs/getmatch:123/description",json=body)
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()["track"],"frontend")
        self.assertEqual(self.client.get("/api/ai/queue").json()["needs_details"],[])

    def test_tracker_reply_requires_review_and_dedupes(self):
        self.client.post("/api/jobs",json={"url":"https://hh.ru/vacancy/123","title":"React Developer"})
        self.client.post("/api/jobs/hh:123/status",json={"status":"applied","confirmed":True,"note":"Confirmed on HH"})
        msg=EmailMessage()
        msg["From"]="hr@example.org"
        msg["Subject"]="Interview"
        msg.set_content("We would like to invite you. https://hh.ru/vacancy/123")
        data={"eml_base64":base64.b64encode(msg.as_bytes()).decode()}
        self.assertEqual(self.client.post("/api/tracker/import",json=data).json()["added"],1)
        self.assertEqual(self.client.post("/api/tracker/import",json=data).json()["duplicates"],1)
        track=self.client.get("/api/tracker").json()
        self.assertEqual(track["applications"][0]["status"],"applied")
        self.assertTrue(track["applications"][0]["applied_at"])
        reply=track["replies"][0]
        self.assertEqual(reply["suggested_job_id"],"hh:123")
        path="/api/tracker/replies/"+reply["id"]
        payload={"job_id":"hh:123","status":"interview","note":"Invitation verified"}
        self.assertEqual(self.client.post(path,json=payload).status_code,409)
        self.assertEqual(self.client.get("/api/jobs/hh:123").json()["status"],"applied")
        payload["confirmed"]=True
        self.assertEqual(self.client.post(path,json=payload).status_code,200)
        self.assertEqual(self.client.get("/api/jobs/hh:123").json()["status"],"interview")
        self.assertEqual(self.client.get("/api/tracker").json()["replies"],[])
        self.assertEqual(self.client.post(path,json=payload).status_code,409)

    def test_reply_cannot_create_application(self):
        self.client.post("/api/jobs",json={"url":"https://hh.ru/vacancy/222","title":"React Developer"})
        msg=EmailMessage()
        msg.set_content("https://hh.ru/vacancy/222")
        data={"eml_base64":base64.b64encode(msg.as_bytes()).decode()}
        self.client.post("/api/tracker/import",json=data)
        reply=self.client.get("/api/tracker").json()["replies"][0]
        self.assertIsNone(reply["suggested_job_id"])
        path="/api/tracker/replies/"+reply["id"]
        self.assertEqual(self.client.post(path,json={"job_id":"hh:222","status":"interview","note":"Check","confirmed":True}).status_code,409)
        self.assertEqual(self.client.post(path,json={"dismiss":True}).status_code,200)
        self.assertEqual(self.client.get("/api/jobs/hh:222").json()["status"],"new")

    def test_distinct_mail_labels(self):
        self.assertEqual(self.client.post("/api/scheduler/start",json={"gmail_label":"JobAgent","replies_label":"jobagent","once":True}).status_code,422)

    def test_resume_inventory_route(self):
        response=self.client.get("/api/resumes")
        self.assertEqual(response.status_code,200)
        self.assertFalse(response.json()["all_four_available"])
        self.assertEqual(len(response.json()["versions"]),4)

    @patch("api.prepare")
    def test_stop_unlimited_ai_task(self, prepare):
        entered, release = Event(), Event()
        def work(*args, **kwargs):
            self.assertEqual(args[3],0)
            entered.set()
            if not release.wait(5):
                raise RuntimeError("test timed out")
            self.assertTrue(kwargs["stop_requested"]())
            return {"queue":[],"errors":[],"assessed":1,"cache_hits":0,"stopped":True}
        prepare.side_effect=work
        try:
            self.assertEqual(self.client.post("/api/ai/task",json={"limit":0}).status_code,202)
            self.assertTrue(entered.wait(2))
            self.assertTrue(self.client.post("/api/ai/task/stop").json()["stopping"])
        finally:
            release.set()
        for _ in range(100):
            status=self.client.get("/api/ai/task").json()
            if not status["busy"]:
                break
            time.sleep(.02)
        self.assertEqual(status["state"],"stopped")
        self.assertFalse(status["busy"])
        self.assertEqual(self.client.get("/api/ai/queue").json()["assessed"],0)

    def test_scheduler_settings_persist_without_start(self):
        initial=self.client.get("/api/scheduler/settings").json()
        self.assertFalse(initial["saved"])
        settings={"limit":0,"interval_minutes":60,"per_track":10,"gmail_label":"JobAgent","replies_label":"JobReplies","jobicy":False}
        result=self.client.post("/api/scheduler/settings",json=settings)
        self.assertEqual(result.status_code,200)
        self.assertTrue(result.json()["saved"])
        other=TestClient(create_app(self.db,self.db.parent/"config.json"),base_url="http://localhost")
        self.addCleanup(other.close)
        loaded=other.get("/api/scheduler/settings").json()["settings"]
        for key,value in settings.items():
            self.assertEqual(loaded[key],value)
        self.assertFalse(other.get("/api/scheduler").json()["active"])
        self.assertEqual(other.post("/api/scheduler/settings",json={"gmail_label":"JobAgent","replies_label":"jobagent"}).status_code,422)
        self.assertEqual(other.get("/api/scheduler/settings").json()["settings"],loaded)

    def test_lead_inbox_metadata(self):
        self.client.post("/api/jobs",json={"url":"https://hh.ru/vacancy/789","title":"React Developer"})
        data=self.client.get("/api/leads?source=hh").json()
        self.assertEqual(data["total"],1)
        self.assertEqual(data["items"][0]["id"],"hh:789")
        body={"title":"Senior React Developer","company":"Example Company","description":"React и TypeScript. Полное описание, обязанности и условия.","salary_from":180000,"salary_to":250000,"gross":False}
        path="/api/jobs/hh:789/description"
        invalid=self.client.post(path,json={**body,"salary_from":300000})
        self.assertEqual(invalid.status_code,422)
        response=self.client.post(path,json=body)
        self.assertEqual(response.status_code,200)
        row=response.json()
        self.assertEqual(row["company"],"Example Company")
        self.assertEqual(row["salary_from"],180000)
        self.assertEqual(row["salary_to"],250000)
        self.assertEqual(row["currency"],"RUR")
        self.assertEqual(row["gross"],0)
        self.assertEqual(self.client.get("/api/leads?source=hh").json()["total"],0)
