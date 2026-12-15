import unittest
from email.message import EmailMessage
from unittest.mock import patch
from agent import connect
from tracker import import_reply, replies, resolve
from reply_ai import classify_one
from reply_drafts import generate, save, reviewed, prepare_pending


class ReplyDraftTests(unittest.TestCase):
    def setUp(self):
        self.db=connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("INSERT INTO jobs(id,title,company,status,track) VALUES ('hh:1','React Developer','Example Company','applied','frontend')")
        self.db.commit()

    def message(self,body):
        msg=EmailMessage()
        msg["From"]="hr@example.test"
        msg["Subject"]="Hiring update"
        msg.set_content(body)
        import_reply(self.db,msg.as_bytes())
        return next(r for r in replies(self.db) if r["excerpt"]==body)

    @patch("reply_drafts.request_json")
    def test_preview_edit_and_cache(self,ask):
        reply=self.message("We would like to invite you for an interview.")
        ask.return_value={"draft":"Hello! Could you share possible interview times?"}
        draft,hit=generate(self.db,reply["id"],"test","en","I prefer mornings",preview=True)
        self.assertFalse(hit)
        self.assertEqual(draft["source"],"ai")
        self.assertIsNone(replies(self.db)[0]["draft"])
        self.assertNotIn("hr@example.test",str(ask.call_args))
        saved=save(self.db,reply["id"],"en","My edited answer.")
        self.assertEqual(saved["source"],"manual")
        cached,hit=generate(self.db,reply["id"],"test","en")
        self.assertTrue(hit)
        self.assertEqual(cached["body"],"My edited answer.")
        self.assertEqual(ask.call_count,1)
        self.assertEqual(self.db.execute("SELECT status FROM jobs").fetchone()[0],"applied")
        resolve(self.db,reply["id"],"hh:1","interview","Confirmed by user",True)
        self.assertEqual(reviewed(self.db)[0]["body"],"My edited answer.")

    @patch("reply_drafts.request_json")
    def test_invalid_ai_uses_neutral_template(self,ask):
        reply=self.message("Thanks for applying.")
        ask.return_value={"unexpected":"private output"}
        draft,hit=generate(self.db,reply["id"],"test","en")
        self.assertFalse(hit)
        self.assertEqual(draft["source"],"template_fallback")
        self.assertNotIn("private output",draft["body"])

    @patch("reply_ai.request_json")
    @patch("reply_drafts.request_json")
    def test_automatic_only_actionable_and_never_overwrites(self,ask_draft,ask_classify):
        reply=self.message("Приглашаем вас на техническое собеседование. Уточните удобное время.")
        ask_classify.return_value={"kind":"interview","evidence":"Приглашаем вас на техническое собеседование","summary":"Приглашение"}
        classify_one(self.db,reply["id"],"test")
        report=prepare_pending(self.db)
        self.assertEqual(report["added"],1)
        self.assertEqual(replies(self.db)[0]["draft"]["language"],"ru")
        self.assertEqual(replies(self.db)[0]["draft"]["source"],"template")
        save(self.db,reply["id"],"ru","Мой ответ")
        self.assertEqual(prepare_pending(self.db)["added"],0)
        self.assertEqual(replies(self.db)[0]["draft"]["body"],"Мой ответ")
        ask_draft.assert_not_called()
        self.assertEqual(self.db.execute("SELECT status FROM jobs").fetchone()[0],"applied")

    def test_invalid_and_dismissed(self):
        reply=self.message("Thanks for applying.")
        with self.assertRaises(ValueError):
            save(self.db,reply["id"],"en","   ")
        resolve(self.db,reply["id"],None,"applied","",False,dismiss=True)
        with self.assertRaises(LookupError):
            save(self.db,reply["id"],"en","Hello")
