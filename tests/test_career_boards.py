import unittest
from unittest.mock import patch
from agent import connect
from career_boards import boards, normalize, endpoint, sync_career_boards, CLOSED
from eligibility import exclusion
from application_pack import language

DESC = "Build React and TypeScript applications. " * 12
CFG = {"salary_target":190000,
       "tracks":{"frontend":{"titles":["React","Frontend"],"skills":["React","TypeScript"]},
                 "ai":{"titles":["AI Engineer"],"skills":["Python","LLM"]}},
       "career_boards":[{"provider":"greenhouse","board":"example","company":"Example"}]}

class CareerBoardTests(unittest.TestCase):
    def setUp(self):
        self.db=connect(":memory:")
        self.addCleanup(self.db.close)
        self.board=boards(CFG)[0]
        self.row={"id":123,"title":"Senior React Developer","location":{"name":"Home based - Worldwide"},
                  "content":DESC,"absolute_url":"https://job-boards.greenhouse.io/example/jobs/123",
                  "updated_at":"2026-01-01T10:00:00Z"}

    def test_greenhouse_and_geography(self):
        job,reason=normalize(self.row,self.board,CFG)
        self.assertIsNone(reason)
        self.assertEqual(job["id"],"greenhouse:global:example:123")
        self.assertEqual(language(job),"en")
        self.assertIn("Канал отклика",job["description"])
        for loc in ("Remote, US","Europe","Remote","Anywhere in the US"):
            self.assertEqual(normalize(dict(self.row,location={"name":loc}),self.board,CFG)[1],"geography")
        self.assertEqual(normalize(dict(self.row,absolute_url="https://evil.test/example/jobs/123"),self.board,CFG)[1],"url")

    def test_lever_ashby(self):
        ident="12345678-1234-1234-1234-123456789abc"
        lever=boards({"career_boards":[{"provider":"lever","board":"example","company":"Example","region":"eu"}]})[0]
        self.assertIn("api.eu.lever.co",endpoint(lever,100))
        row={"id":ident,"text":"Senior Frontend Developer","categories":{"location":"Worldwide"},
             "workplaceType":"remote","descriptionPlain":DESC,
             "hostedUrl":"https://jobs.eu.lever.co/example/"+ident,
             "applyUrl":"https://jobs.eu.lever.co/example/"+ident+"/apply"}
        job,reason=normalize(row,lever,CFG)
        self.assertIsNone(reason)
        self.assertTrue(job["url"].endswith("/apply"))
        ashby=boards({"career_boards":[{"provider":"ashby","board":"example","company":"Example"}]})[0]
        row={"title":"Senior React Engineer","location":"Remote - Worldwide","isListed":True,"isRemote":True,
             "descriptionPlain":DESC,"jobUrl":"https://jobs.ashbyhq.com/example/"+ident,
             "applyUrl":"https://jobs.ashbyhq.com/example/"+ident+"/apply"}
        job,reason=normalize(row,ashby,CFG)
        self.assertIsNone(reason)
        self.assertTrue(job["id"].startswith("ashby:"))
        self.assertEqual(normalize(dict(row,isListed=False),ashby,CFG)[1],"unlisted")

    @patch("career_boards.time.sleep")
    @patch("career_boards.fetch_board")
    def test_sync_cooldown_closed_and_reopened(self,fetch,sleep):
        fetch.return_value=[self.row]
        self.assertEqual(sync_career_boards(self.db,CFG)["added"],1)
        self.assertTrue(sync_career_boards(self.db,CFG)["boards"][0]["cooldown"])
        self.assertEqual(fetch.call_count,1)
        self.db.execute("UPDATE source_runs SET attempted=0")
        self.db.commit()
        fetch.side_effect=OSError("network")
        self.assertTrue(sync_career_boards(self.db,CFG)["errors"])
        row=dict(self.db.execute("SELECT * FROM jobs").fetchone())
        self.assertFalse(row["description"].startswith(CLOSED))
        self.db.execute("UPDATE source_runs SET attempted=0")
        self.db.commit()
        fetch.side_effect=None
        fetch.return_value=[]
        self.assertEqual(sync_career_boards(self.db,CFG)["unlisted"],1)
        row=dict(self.db.execute("SELECT * FROM jobs").fetchone())
        self.assertEqual(exclusion(row,CFG),"not_in_current_board")
        self.assertEqual(row["status"],"new")
        self.db.execute("UPDATE source_runs SET attempted=0")
        self.db.commit()
        fetch.return_value=[self.row]
        self.assertEqual(sync_career_boards(self.db,CFG)["updated"],1)
        row=dict(self.db.execute("SELECT * FROM jobs").fetchone())
        self.assertFalse(row["description"].startswith(CLOSED))

    def test_invalid_slug(self):
        with self.assertRaises(ValueError):
            boards({"career_boards":[{"provider":"lever","board":"../secret","company":"Example"}]})
