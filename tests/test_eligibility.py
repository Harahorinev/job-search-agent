import unittest
from unittest.mock import patch

from agent import connect
from ai_batch import prepare
from eligibility import exclusion
from ollama_preview import analysis_payload, letter_payload


class EligibilityTests(unittest.TestCase):
    def test_explicit_rejections(self):
        for job, reason in [
            ({"title":"Разработчик интерфейсов (React)","track":"frontend","salary_to":40000,"currency":"RUR"},"salary_below_minimum"),
            ({"title":"DevOps-инженер","track":"ai"},"off_track"),
            ({"title":"Разработчик TESSA","track":"frontend"},"off_track"),
            ({"title":"Стажер инженер по тестированию","track":"frontend"},"junior"),
            ({"title":"Инженер-программист","track":"ai","description":"WMS, Django, RAG"},"missing_ai_focus"),
            ({"title":"Старший ML-инженер","track":"ai","currency":"RUB","salary_to":80000},"salary_below_minimum"),
        ]:
            with self.subTest(job=job):
                self.assertEqual(exclusion(job,{}),reason)

    def test_keep_unknown_and_mixed(self):
        for job in [
            {"title":"Middle/Junior Frontend","track":"frontend"},
            {"title":"Frontend Developer","track":"frontend","salary_from":100000,"currency":"RUR"},
            {"title":"AI Engineer","track":"ai","salary_to":120000,"currency":"USD"},
            {"title":"AI Engineer","track":"ai"},
        ]:
            with self.subTest(job=job):
                self.assertIsNone(exclusion(job,{}))

    def test_settings(self):
        job={"title":"React Developer","track":"frontend","salary_to":160000,"currency":"RUR"}
        self.assertIsNone(exclusion(job,{}))
        self.assertEqual(exclusion(job,{"min_salary_rub":190000}),"salary_below_minimum")
        job["description"]="Регион: Москва\nРабота только в офисе"
        self.assertEqual(exclusion(job,{"preferred_city":"Новосибирск"}),"onsite_other_region")

    @patch("ai_batch.request_json")
    def test_filter_before_limit(self, request):
        db=connect(":memory:")
        self.addCleanup(db.close)
        for ident,title,salary,score in [
            ("bad","React Developer",40000,99),("good","React Developer",190000,50)
        ]:
            db.execute("INSERT INTO jobs(id,title,description,track,salary_to,currency,score) VALUES (?,?,?,'frontend',?,'RUR',?)",(ident,title,"React",salary,score))
        db.commit()
        request.side_effect=[
            {"score":85,"matches":["React"],"gaps":[],"unknowns":[]},
            {"letter":"Здравствуйте! Меня заинтересовала вакансия разработчика с использованием React."}
        ]
        result=prepare(db,{"tracks":{"frontend":{"verified_skills":["React"]}}},"test",limit=1)
        self.assertEqual(result["assessed"],1)
        self.assertEqual(result["prefiltered"],{"salary_below_minimum":1})
        self.assertEqual([x["id"] for x in result["queue"]],["good"])
        self.assertEqual(db.execute("SELECT count(*) FROM jobs").fetchone()[0],2)

    def test_prompt_constraints(self):
        job={"title":"React","description":"React"}
        profile={"verified_skills":["React"]}
        self.assertIn("не выше 40",analysis_payload(job,profile,"test")["messages"][0]["content"])
        self.assertIn("уровень английского",letter_payload(job,profile,"test")["messages"][0]["content"])

    def test_irrelevant_roles_seen_in_live_run(self):
        for title in ("Lifecycle CRM Lead EU", "Senior Creative Specialist",
                      "Assistant VIP Relationship Manager - Western Europe", "VIP Lead, Northeast Asia",
                      "Engineering Manager, Switchboard", "Инженер данных", "Старший дата-инженер",
                      "Руководитель проектов по искусственному интеллекту"):
            self.assertEqual(exclusion({"title":title,"track":"frontend"},{}),"off_track",title)
        self.assertEqual(exclusion({"title":"Staff Software Engineer (TS/SCI)","track":"frontend"},{}),"security_clearance")
        self.assertIsNone(exclusion({"title":"AI Engineer / Python Developer | LLM Agents & RAG |","track":"ai"},{}))
        self.assertIsNone(exclusion({"title":"Senior React Developer","track":"frontend"},{}))
