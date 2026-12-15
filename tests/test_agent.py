import json
import sqlite3
import unittest
from pathlib import Path
from agent import connect, store, score_job, draft_letter, terms

class AgentTest(unittest.TestCase):
    def setUp(self):
        self.cfg=json.loads(Path('config.json').read_text()); self.db=connect(':memory:')
        self.jobs=json.loads(Path('sample.json').read_text())
    def tearDown(self): self.db.close()
    def test_tracks(self):
        self.assertEqual(score_job(self.jobs[0],self.cfg)[1],'frontend')
        self.assertEqual(score_job(self.jobs[1],self.cfg)[1],'ai')
    def test_dedup_status(self):
        store(self.db,self.jobs[0],self.cfg)
        self.db.execute("UPDATE jobs SET status='applied'")
        store(self.db,self.jobs[0],self.cfg)
        self.assertEqual(self.db.execute('SELECT count(*) FROM jobs').fetchone()[0],1)
        self.assertEqual(self.db.execute('SELECT status FROM jobs').fetchone()[0],'applied')
    def test_no_unverified_claim(self):
        store(self.db,self.jobs[0],self.cfg)
        row=self.db.execute('SELECT * FROM jobs').fetchone()
        self.assertNotIn('свой опыт работы с',draft_letter(row,self.cfg))
    def test_skill_boundary(self): self.assertEqual(terms('React Redux', ['React','act','Redux']),['React','Redux'])
    def test_salary_gross(self):
        net=score_job(self.jobs[0],self.cfg)[0]
        gross=score_job(dict(self.jobs[0],gross=True),self.cfg)[0]
        self.assertEqual(net-gross,10)
