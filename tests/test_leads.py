import unittest
from email.message import EmailMessage
from agent import connect
from leads import inbox, import_lead
from mail_adapter import extract_jobs


CFG={"salary_target":190000,
     "tracks":{"frontend":{"titles":["React","Frontend"],"skills":["React"]},
               "ai":{"titles":["AI Engineer","LLM"],"skills":["Python"]}}}


class LeadTests(unittest.TestCase):
    def setUp(self):
        self.db=connect(":memory:")
        self.addCleanup(self.db.close)

    def test_inbox_independent_of_ai_snapshot(self):
        rows=[
            ("hh:1","HH #1 (уточнить название)","","unknown","new"),
            ("getmatch:2","Senior React Developer","","frontend","new"),
            ("habr:3","AI Engineer","Short RSS","ai","new"),
            ("hh:4","React Developer","Full description","frontend","new"),
            ("hh:5","Junior React Developer","","frontend","new"),
            ("hh:6","React Developer","","frontend","applied"),
            ("hh:7","React Developer","","frontend","new"),
            ("habr:8","AI Engineer","Описание уточнено пользователем: full","ai","draft")
        ]
        self.db.executemany("INSERT INTO jobs(id,title,description,track,status) VALUES (?,?,?,?,?)",rows)
        self.db.execute("INSERT INTO email_outbox(job_id,recipient,message_id,state) VALUES ('hh:7','hr@example.test','<one@example.test>','uncertain')")
        self.db.commit()
        data=inbox(self.db,CFG)
        self.assertEqual(data["total"],3)
        self.assertEqual(data["counts"],{"hh":1,"getmatch":1,"habr":1})
        self.assertEqual(data["items"][-1]["id"],"hh:1")
        self.assertEqual(inbox(self.db,CFG,"habr")["items"][0]["id"],"habr:3")
        self.assertEqual(inbox(self.db,CFG,offset=1,limit=1)["total"],3)
        self.assertEqual(len(inbox(self.db,CFG,offset=1,limit=1)["items"]),1)

    def test_repeated_mail_updates_only_placeholder(self):
        msg=EmailMessage()
        msg.set_content("https://hh.ru/vacancy/123")
        first=extract_jobs(msg.as_bytes())[0]
        self.assertEqual(import_lead(self.db,first,CFG),"added")
        msg.add_alternative('<a href="https://hh.ru/vacancy/123">Senior React Developer</a>',subtype="html")
        second=extract_jobs(msg.as_bytes())[0]
        self.assertEqual(import_lead(self.db,second,CFG),"updated")
        self.assertEqual(self.db.execute("SELECT title FROM jobs").fetchone()[0],"Senior React Developer")
        self.assertEqual(import_lead(self.db,dict(second,title="Other title"),CFG),"duplicates")
        self.db.execute("UPDATE jobs SET title='HH #123 (уточнить название)',description='Human reviewed text',status='draft',letter='Reviewed letter'")
        self.assertEqual(import_lead(self.db,second,CFG),"duplicates")
        row=self.db.execute("SELECT * FROM jobs").fetchone()
        self.assertEqual(row["letter"],"Reviewed letter")
        self.assertEqual(row["description"],"Human reviewed text")
