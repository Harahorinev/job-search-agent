"""Load local mail credentials without shell execution or interpolation."""
import os
from pathlib import Path
from dotenv import dotenv_values

MAIL_KEYS = ("GMAIL_USER", "GMAIL_APP_PASSWORD")


def load_mail_env(path):
    path = Path(path)
    if not path.is_file():
        return
    values = dotenv_values(path, interpolate=False, encoding="utf-8")
    for key in MAIL_KEYS:
        value = values.get(key)
        if isinstance(value, str) and value.strip():
            os.environ.setdefault(key, value)
