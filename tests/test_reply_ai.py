import unittest
from email.message import EmailMessage
from unittest.mock import patch
from agent import connect
from tracker import import_reply, replies, resolve
from reply_ai import classify_one, classify_pending, validate


class ReplyAITests(unittest.TestCase):
    def setUp(self):
        self.db=connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("INSERT INTO jobs(id,title,company,status,track) VALUES ('hh:1','React Developer','Example Company','applied','frontend')")
        self.db.commit()

    def message(self,body,reference=None):
        msg=EmailMessage()
        msg["From"]="hr@example.test"
        msg["Subject"]="Hiring update"
        if reference:
            msg["In-Reply-To"]=reference
        msg.set_content(body)
        import_reply(self.db,msg.as_bytes())
        return replies(self.db)[0]

    @patch("reply_ai.request_json")
    def test_classification_is_advisory_and_cached(self,ask):
        reply=self.message("Приглашаем вас на собеседование.")
        ask.return_value={"kind":"interview","evidence":"Приглашаем вас на собеседование","summary":"Приглашение на интервью."}
        result,hit=classify_one(self.db,reply["id"],"test")
        self.assertFalse(hit)
        self.assertEqual(result["suggested_status"],"interview")
        self.assertEqual(self.db.execute("SELECT status FROM jobs").fetchone()[0],"applied")
        self.assertEqual(replies(self.db)[0]["classification"],result)
        self.assertTrue(classify_one(self.db,reply["id"],"test")[1])
        self.assertEqual(classify_pending(self.db,"test")["received"],0)
        self.assertEqual(ask.call_count,1)

    def test_missing_evidence_does_not_suggest_status(self):
        result=validate({"kind":"offer","evidence":"We offer you the role","summary":"Offer"} ,{"subject":"Update","excerpt":"Thanks for your application"})
        self.assertEqual(result["kind"],"unclear")
        self.assertIsNone(result["suggested_status"])

    def test_thread_match_and_conflicting_links(self):
        self.db.execute("INSERT INTO email_outbox(job_id,recipient,message_id,state) VALUES ('hh:1','hr@example.test','<one@example.test>','accepted')")
        self.db.execute("INSERT INTO jobs(id,title,company,status,track) VALUES ('hh:2','AI Engineer','Another Company','applied','ai')")
        self.db.commit()
        reply=self.message("Thanks for applying.","<one@example.test>")
        self.assertEqual(reply["suggested_job_id"],"hh:1")
        self.assertEqual(reply["match_basis"],"thread")
        msg=EmailMessage()
        msg["Subject"]="Other reply"
        msg["In-Reply-To"]="<one@example.test>"
        msg.set_content("See https://hh.ru/vacancy/2")
        import_reply(self.db,msg.as_bytes())
        conflict=next(r for r in replies(self.db) if r["subject"]=="Other reply")
        self.assertIsNone(conflict["suggested_job_id"])
        self.assertEqual(conflict["match_basis"],"conflict")

    def test_unique_title_and_company(self):
        reply=self.message("Example Company: React Developer — спасибо за отклик.")
        self.assertEqual(reply["suggested_job_id"],"hh:1")
        self.assertEqual(reply["match_basis"],"title_company")
        self.db.execute("INSERT INTO jobs(id,title,company,status,track) VALUES ('hh:2','React Developer','Example Company','applied','frontend')")
        self.db.commit()
        self.assertIsNone(replies(self.db)[0]["suggested_job_id"])
