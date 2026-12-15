"""Experimental Habr Career RSS reader. No login, scraping or applications."""
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

from agent import store
from sources import plain, parse_date, ensure_source_tables
from eligibility import FRONT, AI, OFF_TRACK, JUNIOR, MIXED_LEVEL

BASE = "https://career.habr.com/vacancies/rss"
QUERIES = ("Frontend", "React", "React Native", "AI Engineer", "LLM", "Machine Learning")
MAX_BYTES = 5_000_000


def fetch(query):
    req = Request(BASE + "?" + urlencode({"q": query}),
                  headers={"Accept": "application/rss+xml, application/xml, text/xml",
                           "User-Agent": "PersonalJobSearchAgent/0.5"})
    with urlopen(req, timeout=25) as res:
        if urlsplit(res.geturl()).hostname != "career.habr.com":
            raise ValueError("Unexpected RSS host")
        raw = res.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("RSS too large")
    return raw


def items(raw):
    # Reject DTDs/entities and non-UTF8 input before handing XML to the parser.
    text = raw.decode("utf-8-sig")
    if "\x00" in text or re.search(r"<!\s*(?:DOCTYPE|ENTITY)", text, re.I):
        raise ValueError("Unsupported RSS XML")
    root = ET.fromstring(text)
    channel = root.find("channel")
    if root.tag != "rss" or channel is None:
        raise ValueError("Expected RSS 2.0 channel, received another format")
    return channel.findall("item")


def normalize(item, config, now):
    title = plain(item.findtext("title"))[:300]
    if not title or OFF_TRACK.search(title) or (JUNIOR.search(title) and not MIXED_LEVEL.search(title)):
        return None, "title"
    if not (FRONT.search(title) or AI.search(title)):
        return None, "title"
    try:
        p = urlsplit((item.findtext("link") or "").strip())
        match = re.fullmatch(r"/vacancies/(\d+)/?", p.path)
        if p.scheme != "https" or p.netloc != "career.habr.com" or not match:
            return None, "url"
    except ValueError:
        return None, "url"
    date_text = item.findtext("pubDate")
    date = parse_date(date_text)
    if not date and date_text:
        try:
            date = parsedate_to_datetime(date_text)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
        except (ValueError, TypeError, OverflowError):
            return None, "date"
    if date and (date > now + timedelta(minutes=5) or date < now - timedelta(days=max(1,min(30,int(config.get("period_days",7)))))):
        return None, "date"
    body = plain(item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or item.findtext("description"))
    # Do not fabricate full job requirements when only a title is available.
    if not body:
        return None, "missing_description"
    desc = "Источник: Хабр Карьера (RSS)\nДата публикации: " + (date.isoformat() if date else "не указана") + "\nОписание из RSS (может быть неполным):\n" + body
    ident = match.group(1)
    return dict(id="habr:"+ident, title=title, company=plain(item.findtext("company"))[:300],
                url="https://career.habr.com/vacancies/"+ident, description=desc[:28000]), None


def sync_habr(db, config):
    ensure_source_tables(db)
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT attempted FROM source_runs WHERE source='habr'").fetchone()
        now = time.time()
        if row and now-row[0] < 3600:
            return {"source":"Habr Career","cooldown":True,"received":0,"added":0,"duplicates":0}
        db.execute("INSERT INTO source_runs VALUES ('habr',?) ON CONFLICT(source) DO UPDATE SET attempted=excluded.attempted",(now,))
    report = {"source":"Habr Career","cooldown":False,"received":0,"added":0,"duplicates":0,"excluded":{},"errors":[],"sample_titles":[]}
    current = datetime.now(timezone.utc)
    for index, query in enumerate(QUERIES):
        if index:
            time.sleep(2)
        try:
            page = items(fetch(query))
        except (OSError, ValueError, ET.ParseError) as exc:
            err = {"query":query,"error":type(exc).__name__}
            if isinstance(exc,HTTPError):
                err["http_status"] = exc.code
            elif isinstance(exc,URLError):
                err["network_error"] = type(exc.reason).__name__
            else:
                err["detail"] = str(exc)[:250]
            report["errors"].append(err)
            break
        report["received"] += len(page)
        report["sample_titles"].extend(plain(item.findtext("title"))[:150] for item in page[:3])
        with db:
            db.execute("BEGIN IMMEDIATE")
            for item in page:
                job, reason = normalize(item,config,current)
                if job is None:
                    report["excluded"][reason] = report["excluded"].get(reason,0)+1
                elif db.execute("SELECT 1 FROM jobs WHERE id=?",(job["id"],)).fetchone():
                    report["duplicates"] += 1
                else:
                    store(db,job,config)
                    report["added"] += 1
    return report
