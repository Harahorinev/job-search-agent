import contextlib
import io
import json
import os
import tempfile
import unittest
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import patch
from agent import connect, main, store
from mail_adapter import extract_jobs, hh_id, build_message

ROOT=Path(__file__).resolve().parents[1]
class MailTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.path=Path(self.temp.name)
        self.db=self.path/'db.sqlite'; self.cfg=json.loads((ROOT/'config.json').read_text())
        self.resume=self.path/'resume.pdf'; self.resume.write_bytes(b'%PDF-1.4\n%%EOF')
        self.letter=self.path/'letter.txt'; self.letter.write_text('Здравствуйте!')
        self.raw=EmailMessage(); self.raw['Subject']='Вакансии'; self.raw.set_content('https://hh.ru/vacancy/123?utm_source=email https://fakehh.ru/vacancy/999 https://hh.ru.evil.org/vacancy/888'); self.raw.add_alternative('<a href="https://novosibirsk.hh.ru/vacancy/123?from=mail">Senior React Developer</a><a href="https://hh.ru/vacancy/124">Подробнее</a>',subtype='html')
        self.eml=self.path/'mail.eml'; self.eml.write_bytes(self.raw.as_bytes())
    def tearDown(self): self.temp.cleanup()
    def cli(self,*args):
        with patch('sys.argv',['agent.py','--db',str(self.db),*args]),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()): return main()
    def query(self,sql):
        with contextlib.closing(connect(self.db)) as db: return [tuple(r) for r in db.execute(sql)]
    def setup_job(self):
        self.assertEqual(self.cli('add-hh','https://hh.ru/vacancy/123','--title','Senior React Developer','--company','Example'),0)
    def send(self): return self.cli('send-email','hh:123','--to','jobs@example.org','--resume',str(self.resume),'--letter-file',str(self.letter))
    def test_extract(self):
        jobs=extract_jobs(self.raw.as_bytes()); self.assertEqual(len(jobs),2); self.assertEqual(jobs[0]['title'],'Senior React Developer'); self.assertEqual(jobs[1]['title'],'HH #124 (уточнить название)')
        self.assertIsNone(hh_id('https://hh.ru@evil.org/vacancy/123'))
    def test_import_preserves_details(self):
        self.setup_job(); self.cli('status','hh:123','applied','--confirmed','--note','Проверено'); self.cli('import-mail',str(self.eml)); self.cli('import-mail',str(self.eml))
        self.assertEqual(self.query('SELECT id,company,status FROM jobs ORDER BY id'),[('hh:123','Example','applied'),('hh:124','','new')]); self.assertEqual(self.query("SELECT track FROM jobs WHERE id='hh:124'"),[('unknown',)])
    def test_manual_enrich(self):
        self.cli('import-mail',str(self.eml)); self.assertEqual(self.cli('draft','hh:124'),1)
        self.cli('add-hh','https://hh.ru/vacancy/124','--title','AI Engineer'); self.assertEqual(self.cli('draft','hh:124'),0)
    def test_attachment(self):
        msg=build_message('me@example.org','jobs@example.org','Отклик','Тест',self.resume); self.assertEqual(next(msg.iter_attachments()).get_payload(decode=True),self.resume.read_bytes())
        with self.assertRaises(ValueError): build_message('me@example.org','a@b.org, c@d.org','x','test',self.resume)
    def test_cancel(self):
        self.setup_job()
        with patch('agent.credentials',return_value=('me@example.org','secret')),patch('builtins.input',return_value='no'),patch('agent.deliver') as deliver:
            self.assertEqual(self.send(),0); deliver.assert_not_called()
        self.assertEqual(self.query('SELECT state FROM email_outbox'),[])
    def test_accepted_and_no_repeat(self):
        self.setup_job()
        with patch('agent.credentials',return_value=('me@example.org','secret')),patch('builtins.input',return_value='SEND'),patch('agent.deliver') as deliver:
            self.assertEqual(self.send(),0); self.assertEqual(self.send(),1); deliver.assert_called_once()
        self.assertEqual(self.query('SELECT state FROM email_outbox'),[('accepted',)]); self.assertEqual(self.query('SELECT status FROM jobs'),[('applied',)])
    def test_uncertain_and_no_repeat(self):
        self.setup_job()
        with patch('agent.credentials',return_value=('me@example.org','secret')),patch('builtins.input',return_value='SEND'),patch('agent.deliver',side_effect=TimeoutError) as deliver:
            self.assertEqual(self.send(),1); self.assertEqual(self.send(),1); deliver.assert_called_once()
        self.assertEqual(self.query('SELECT state FROM email_outbox'),[('uncertain',)]); self.assertEqual(self.query('SELECT status FROM jobs'),[('new',)])
