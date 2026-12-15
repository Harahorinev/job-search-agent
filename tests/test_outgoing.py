import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent import connect
from outgoing import contacts, preview, send_selected
from pipeline import save_queue


class OutgoingTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        (self.root/"resumes.local").mkdir()
        self.pdf=self.root/"resumes.local"/"frontend.pdf"
        self.pdf.write_bytes(b"%PDF-1.4 fixture only")
        self.db=connect(":memory:")
        self.addCleanup(self.db.close)
        self.cfg={"outgoing_daily_limit":2,"outgoing_min_score":80,
                  "resumes":[{"id":"frontend-ru","file":"frontend.pdf","track":"frontend","language":"ru"}]}
        self.queue=[]
        self.add_job("trudvsem:1","Отправьте резюме на hr@example.test")
        self.add_job("trudvsem:2","Присылайте резюме на jobs@example.test")
        self.add_job("trudvsem:3","React Developer. Контакт: hello@example.test")
        self.add_job("hh:4","Отправьте резюме на team@example.test")
        self.add_job("trudvsem:5","Отправьте резюме на recruiter@example.test",score=75)
        save_queue(self.db,{"queue":self.queue})

    def add_job(self,ident,description,score=90):
        self.db.execute("INSERT INTO jobs(id,title,company,url,description,track,status,letter) VALUES (?,?,?,?,?,'frontend','new','')",
                        (ident,"React Developer","Example Company","https://example.test/jobs/"+ident,description))
        self.db.commit()
        self.queue.append({"id":ident,"title":"React Developer","track":"frontend","url":"https://example.test/jobs/"+ident,
                           "score":score,"description_hash":hashlib.sha256(description.encode()).hexdigest(),"letter":"Здравствуйте! Мой опыт React."})

    def selections(self):
        return [{"id":x["id"],"approval_token":x["approval_token"]} for x in preview(self.db,self.cfg,self.root)["items"]]

    def test_explicit_contact_only_and_no_platform_bypass(self):
        data=preview(self.db,self.cfg,self.root)
        self.assertEqual(len(data["items"]),2)
        self.assertEqual({x["reason"] for x in data["blocked"]},{"score","platform_only","no_contact"})
        self.assertEqual(contacts("Do not send your CV to hr@example.test"),[])
        self.assertEqual(contacts("Send your CV to support@example.test"),[])
        self.assertEqual(contacts("Company contact hr@example.test"),[])
        self.assertEqual(self.db.execute("SELECT count(*) FROM email_outbox").fetchone()[0],0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs WHERE status='new'").fetchone()[0],5)

    @patch("mail_adapter.deliver")
    @patch("mail_adapter.credentials",return_value=("me@example.test","test"))
    def test_approval_and_exact_package(self,credentials,deliver):
        selected=self.selections()
        with self.assertRaises(ValueError):
            send_selected(self.db,self.cfg,self.root,selected,False)
        self.pdf.write_bytes(b"%PDF-1.4 changed")
        with self.assertRaises(ValueError):
            send_selected(self.db,self.cfg,self.root,selected,True)
        deliver.assert_not_called()
        selected=self.selections()
        result=send_selected(self.db,self.cfg,self.root,selected,True)
        self.assertEqual([x["state"] for x in result["results"]],["accepted","accepted"])
        self.assertEqual(deliver.call_count,2)
        self.assertEqual(preview(self.db,self.cfg,self.root)["remaining"],0)
        with self.assertRaises(ValueError):
            send_selected(self.db,self.cfg,self.root,selected,True)
        self.assertEqual(deliver.call_count,2)
        self.assertEqual(self.db.execute("SELECT count(*) FROM jobs WHERE status='applied'").fetchone()[0],2)

    @patch("mail_adapter.deliver",side_effect=OSError("test lost connection"))
    @patch("mail_adapter.credentials",return_value=("me@example.test","test"))
    def test_uncertain_stops_batch(self,credentials,deliver):
        result=send_selected(self.db,self.cfg,self.root,self.selections(),True)
        self.assertEqual([x["state"] for x in result["results"]],["uncertain","not_attempted"])
        self.assertEqual(deliver.call_count,1)
        self.assertEqual(preview(self.db,self.cfg,self.root)["remaining"],1)
        self.assertEqual(self.db.execute("SELECT state FROM email_outbox").fetchone()[0],"uncertain")

    @patch("mail_adapter.deliver")
    @patch("mail_adapter.credentials",return_value=("me@example.test","test"))
    def test_daily_cap_and_duplicate_address(self,credentials,deliver):
        self.cfg["outgoing_daily_limit"]=1
        with self.assertRaises(ValueError):
            send_selected(self.db,self.cfg,self.root,self.selections(),True)
        self.cfg["outgoing_daily_limit"]=3
        self.add_job("trudvsem:6","Отправьте резюме на hr@example.test")
        save_queue(self.db,{"queue":self.queue})
        with self.assertRaises(ValueError):
            send_selected(self.db,self.cfg,self.root,self.selections(),True)
        deliver.assert_not_called()
