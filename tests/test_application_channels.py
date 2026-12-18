import hashlib
import tempfile
import unittest
from pathlib import Path
from agent import connect
from application_channels import save, forms, mark_applied
from outgoing import preview
from pipeline import save_queue


class ApplicationChannelTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        (self.root/"resumes.local").mkdir()
        (self.root/"resumes.local"/"frontend.pdf").write_bytes(b"%PDF-1.4 fixture only")
        self.db=connect(":memory:")
        self.addCleanup(self.db.close)
        self.cfg={"outgoing_min_score":70,"resumes":[{"id":"frontend-ru","file":"frontend.pdf","track":"frontend","language":"ru"}]}
        self.id="trudvsem:123"
        self.desc="React TypeScript remote work"
        self.url="https://example.test/jobs/123"
        self.db.execute("INSERT INTO jobs(id,title,company,url,description,track,status,letter) VALUES (?,?,?,?,?,'frontend','new','')",(self.id,"Senior React Developer","Example",self.url,self.desc))
        self.db.commit()
        self.entry={"id":self.id,"title":"Senior React Developer","url":self.url,"track":"frontend","score":68,"description_hash":hashlib.sha256(self.desc.encode()).hexdigest(),"letter":"Reviewed cover letter"}
        save_queue(self.db,{"queue":[self.entry]})

    def test_form_below_email_threshold(self):
        self.assertEqual(preview(self.db,self.cfg,self.root)["items"],[])
        row=forms(self.db,self.cfg,self.root)[0]
        self.assertEqual(row["score"],68)
        with self.assertRaises(ValueError):
            mark_applied(self.db,self.cfg,self.root,self.id,row["form_token"],False)
        save(self.db,self.id,"form","https://example.test/careers","https://example.test/careers","Submit an application through the careers form.",True)
        with self.assertRaises(ValueError):
            mark_applied(self.db,self.cfg,self.root,self.id,row["form_token"],True)
        row=forms(self.db,self.cfg,self.root)[0]
        self.assertEqual(row["url"],"https://example.test/careers")
        mark_applied(self.db,self.cfg,self.root,self.id,row["form_token"],True)
        self.assertEqual(self.db.execute("SELECT status FROM jobs").fetchone()[0],"applied")
        self.assertEqual(self.db.execute("SELECT count(*) FROM email_outbox").fetchone()[0],0)
        self.assertEqual(forms(self.db,self.cfg,self.root),[])

    def test_short_evidence_is_accepted(self):
        channel=save(self.db,self.id,"form",self.url,self.url,"Отклик",True)
        self.assertEqual(channel["evidence"],"Отклик")
        channel=save(self.db,self.id,"email","a@b.co",self.url,"a@b.co",True)
        self.assertEqual(channel["target"],"a@b.co")
        for evidence in ("   ","x"*1001):
            with self.subTest(evidence=evidence), self.assertRaises(ValueError):
                save(self.db,self.id,"form",self.url,self.url,evidence,True)

    def test_verified_email_requires_evidence_and_current_description(self):
        self.entry["score"]=85
        save_queue(self.db,{"queue":[self.entry]})
        with self.assertRaises(ValueError):
            save(self.db,self.id,"email","hr@example.test",self.url,"Some unrelated instruction",True)
        with self.assertRaises(ValueError):
            save(self.db,self.id,"email","hr@example.test",self.url,"Send resume to hr@example.test",False)
        save(self.db,self.id,"email","hr@example.test",self.url,"Send resume to hr@example.test",True)
        item=preview(self.db,self.cfg,self.root)["items"][0]
        self.assertEqual(item["recipient"],"hr@example.test")
        self.assertEqual(item["contact_source_url"],self.url)
        self.db.execute("UPDATE jobs SET description='Changed requirements'")
        self.db.commit()
        self.entry["description_hash"]=hashlib.sha256(b"Changed requirements").hexdigest()
        save_queue(self.db,{"queue":[self.entry]})
        self.assertEqual(preview(self.db,self.cfg,self.root)["items"],[])
