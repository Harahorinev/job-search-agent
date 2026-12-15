import json
import unittest
from email.message import EmailMessage
from unittest.mock import patch, MagicMock

from inspect_mail import inspect
from ollama_preview import payload, preview, validate


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.job = {"title": "Developer", "description": "Python", "company": "Example"}
        self.profile = {"verified_skills": ["Python"], "verified_summary": ""}
        self.result = {"score": 70, "matches": ["Python"], "gaps": [], "unknowns": [], "letter": "Здравствуйте!"}

    def test_mail_deduplicates_and_does_not_expose_title(self):
        msg = EmailMessage()
        msg.set_content("https://hh.ru/vacancy/123 https://hh.ru/vacancy/123")
        result = inspect(msg.as_bytes())
        self.assertEqual(result["recognized_vacancies"], 1)
        self.assertEqual(result["missing_title"], 1)
        self.assertNotIn("123", json.dumps(result))

    def test_payload_requires_verified_profile(self):
        with self.assertRaises(ValueError):
            payload(self.job, {}, "example")

    def test_payload_requires_description(self):
        with self.assertRaises(ValueError):
            payload({"title": "Developer"}, self.profile, "example")

    def test_invalid_score(self):
        for score in (-1, 101, True, "70"):
            with self.subTest(score=score), self.assertRaises(ValueError):
                validate(dict(self.result, score=score))

    def test_invalid_letter(self):
        with self.assertRaises(ValueError):
            validate(dict(self.result, letter=" "))

    @patch("ollama_preview.build_opener")
    def test_preview_offline(self, opener):
        response = MagicMock()
        response.read.return_value = json.dumps({"message": {"content": json.dumps(self.result)}}).encode()
        opener.return_value.open.return_value.__enter__.return_value = response
        self.assertEqual(preview(self.job, self.profile, "example"), self.result)
        req = opener.return_value.open.call_args.args[0]
        self.assertEqual(req.full_url, "http://127.0.0.1:11434/api/chat")
        body = json.loads(req.data)
        self.assertFalse(body["stream"])
        self.assertFalse(body["think"])
        self.assertEqual(body["options"]["num_ctx"], 8192)
        self.assertEqual(body["options"]["num_predict"], 2048)
        self.assertEqual(body["model"], "example")


if __name__ == "__main__":
    unittest.main()
