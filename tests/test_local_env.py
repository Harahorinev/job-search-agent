import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from local_env import load_mail_env


class LocalEnvTests(unittest.TestCase):
    def test_only_mail_keys_and_no_interpolation(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{},clear=True):
            path = Path(tmp)/".env"
            path.write_text('GMAIL_USER=example@example.test\nGMAIL_APP_PASSWORD="sample password"\nOTHER_SECRET=unused\n',encoding="utf-8")
            load_mail_env(path)
            self.assertEqual(os.environ["GMAIL_USER"],"example@example.test")
            self.assertEqual(os.environ["GMAIL_APP_PASSWORD"],"sample password")
            self.assertNotIn("OTHER_SECRET",os.environ)

    def test_explicit_environment_wins(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{"GMAIL_USER":"explicit@example.test"},clear=True):
            path = Path(tmp)/".env"
            path.write_text("GMAIL_USER=local@example.test\n",encoding="utf-8")
            load_mail_env(path)
            self.assertEqual(os.environ["GMAIL_USER"],"explicit@example.test")
            load_mail_env(Path(tmp)/"missing")
