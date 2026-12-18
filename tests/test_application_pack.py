import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from agent import connect
from application_pack import overview, prepare_pack, archive, send_pack


class ApplicationPackTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        (self.root/"resumes.local").mkdir()
        self.pdf=self.root/"resumes.local"/"frontend.pdf"
        self.pdf.write_bytes(b"%PDF-1.4 fixture only")
        self.db=connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("INSERT INTO jobs(id,title,description,track,status,letter) VALUES ('hh:1','React Developer','React and Rust','frontend','draft','Reviewed letter')")
        self.db.commit()
        self.cfg={"tracks":{"frontend":{"verified_skills":["React","TypeScript"]}},
                  "resumes":[{"id":"frontend-ru","file":"frontend.pdf","track":"frontend","language":"ru"}]}

    def prepare(self):
        return prepare_pack(self.db,self.cfg,self.root,"hh:1","frontend-ru")

    def test_preview_archive_and_path_guard(self):
        info=overview(self.db,self.cfg,self.root,"hh:1")
        self.assertTrue(info["resumes"][0]["recommended"])
        self.assertEqual(info["relevant_verified_skills"],["React"])
        meta,pdf=self.prepare()
        with zipfile.ZipFile(io.BytesIO(archive(meta,pdf))) as z:
            self.assertEqual(z.read("resume.pdf"),pdf)
            self.assertEqual(z.read("cover-letter.txt"),b"Reviewed letter")
        self.cfg["resumes"][0]["file"]="../secret.pdf"
        with self.assertRaises(ValueError):
            self.prepare()

    @patch("mail_adapter.deliver")
    @patch("mail_adapter.credentials",return_value=("me@example.org","test"))
    def test_review_and_duplicate_guard(self,credentials,deliver):
        meta,pdf=self.prepare()
        args=(self.db,self.cfg,self.root,"hh:1","frontend-ru",meta["fingerprint"],"hr@example.org")
        with self.assertRaises(ValueError):
            send_pack(*args,False)
        self.pdf.write_bytes(b"%PDF-1.4 modified fixture")
        with self.assertRaises(ValueError):
            send_pack(*args,True)
        deliver.assert_not_called()
        meta,pdf=self.prepare()
        args=(self.db,self.cfg,self.root,"hh:1","frontend-ru",meta["fingerprint"],"hr@example.org")
        self.assertEqual(send_pack(*args,True)["state"],"accepted")
        message=deliver.call_args.args[0]
        self.assertEqual(next(message.iter_attachments()).get_payload(decode=True),pdf)
        self.assertEqual(self.db.execute("SELECT status FROM jobs").fetchone()[0],"applied")
        with self.assertRaises(ValueError):
            send_pack(*args,True)
        self.assertEqual(deliver.call_count,1)

    @patch("mail_adapter.deliver",side_effect=OSError("test connection lost"))
    @patch("mail_adapter.credentials",return_value=("me@example.org","test"))
    def test_uncertain_smtp_blocks_retry(self,credentials,deliver):
        meta,_=self.prepare()
        args=(self.db,self.cfg,self.root,"hh:1","frontend-ru",meta["fingerprint"],"hr@example.org",True)
        self.assertEqual(send_pack(*args)["state"],"uncertain")
        self.assertEqual(self.db.execute("SELECT state FROM email_outbox").fetchone()[0],"uncertain")
        self.assertEqual(self.db.execute("SELECT status FROM jobs").fetchone()[0],"draft")
        with self.assertRaises(ValueError):
            send_pack(*args)
        self.assertEqual(deliver.call_count,1)

    def test_inventory_all_four_and_invalid_pdf(self):
        from application_pack import inventory
        for track,lang in (("frontend","en"),("ai","ru"),("ai","en")):
            ident=track+"-"+lang
            name=ident+".pdf"
            (self.root/"resumes.local"/name).write_bytes(b"%PDF-1.4 fixture only")
            self.cfg["resumes"].append({"id":ident,"file":name,"track":track,"language":lang})
        self.assertTrue(inventory(self.cfg,self.root)["all_four_available"])
        (self.root/"resumes.local"/"ai-en.pdf").write_bytes(b"not PDF")
        result=inventory(self.cfg,self.root)
        self.assertFalse(result["all_four_available"])
        self.assertEqual(next(r for r in result["resumes"] if r["id"]=="ai-en")["error"],"pdf_header")
        self.assertNotIn("_path",result["resumes"][0])
        self.cfg["resumes"].append(self.cfg["resumes"][0])
        with self.assertRaises(ValueError):
            inventory(self.cfg,self.root)
