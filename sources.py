"""Official public Jobicy feed. One pass per hour; no automatic applications."""
import argparse
import imaplib
import sqlite3
import sys
import json
import re
import time
from datetime import datetime, timezone, timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit, urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from contextlib import closing

from agent import connect, store, terms
from mail_adapter import extract_jobs, read_gmail

ENDPOINT = "https://jobicy.com/api/jobs?" + urlencode({
    "count":100, "geo":"anywhere", "industry":"engineering,data-science",
})
TITLE_TERMS = {
    "frontend": ["frontend", "front-end", "front end", "react", "react native", "next.js", "typescript"],
    "ai": ["ai engineer", "ai developer", "llm", "machine learning", "ml engineer", "rag", "applied ai", "generative ai"],
}


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1
        elif tag in ("p", "li", "br", "div", "h2", "h3"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = max(0, self.hidden - 1)
        elif tag in ("p", "li", "div"):
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def plain(value):
    parser = PlainText()
    parser.feed(str(value or ""))
    return "\n".join(" ".join(line.split()) for line in "".join(parser.parts).splitlines() if line.strip())


def parse_date(value):
    try:
        text = str(value).replace("Z", "+00:00")
        # Python 3.10 requires a colon in the UTC offset; the feed uses +0300.
        text = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", text)
        date = datetime.fromisoformat(text)
        return date if date.tzinfo else date.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def normalize(item, config, now, excluded=None):
    def reject(reason):
        if excluded is not None:
            excluded[reason] = excluded.get(reason, 0) + 1
        return None

    if not isinstance(item, dict):
        return reject("invalid_item")
    ident = str(item.get("id", ""))
    title = plain(item.get("jobTitle"))[:300]
    if not ident.isdigit():
        return reject("invalid_id")
    from candidate_mode import enabled, role_focus
    if enabled(config) and not role_focus(title,plain(item.get("jobDescription") or item.get("jobExcerpt"))):
        return reject("title")
    if not enabled(config) and not any(terms(title, words) for words in TITLE_TERMS.values()):
        return reject("title")
    url = str(item.get("url", ""))
    try:
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname != "jobicy.com" or parts.username or parts.password or not parts.path.startswith("/jobs/"):
            return reject("invalid_url")
    except ValueError:
        return reject("invalid_url")
    published = parse_date(item.get("pubDate"))
    expiry = parse_date(item.get("expiryDate"))
    if not published or published > now or published < now - timedelta(days=min(7, max(1, int(config.get("period_days", 7))))):
        return reject("publication_date")
    if expiry and expiry <= now:
        return reject("expired")
    if item.get("jobLevelSlugs") and not set(item["jobLevelSlugs"]).intersection({"senior","midweight","director"}):
        return reject("level")
    geo = str(item.get("jobGeo", ""))
    if geo.strip().lower() != "anywhere":
        return reject("geography")
    desc = plain(item.get("jobDescription") or item.get("jobExcerpt"))[:25000]
    pay = " ".join(str(item.get(k) or "") for k in ("salaryMin", "salaryMax", "salaryCurrency", "salaryPeriod")).strip()
    metadata = f"Источник: Jobicy\nРегион: {geo}\nФормат: remote\nДата публикации: {published.isoformat()}\n"
    if pay:
        metadata += "Зарплата по источнику (без пересчёта): " + pay + "\n"
    return dict(id="jobicy:"+ident,title=title,company=plain(item.get("companyName"))[:300],url=url,description=metadata+"\n"+desc)


def fetch_jobs():
    req = Request(ENDPOINT, headers={"Accept":"application/json","User-Agent":"PersonalJobSearchAgent/0.3"})
    with urlopen(req, timeout=30) as response:
        raw = response.read(12_000_001)
    if len(raw) > 12_000_000:
        raise ValueError("Feed too large")
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("success") is False or not isinstance(data.get("jobs"), list):
        raise ValueError("Invalid Jobicy feed")
    return data


def ensure_source_tables(db):
    db.execute("CREATE TABLE IF NOT EXISTS source_runs (source TEXT PRIMARY KEY, attempted REAL NOT NULL)")
    db.execute("""CREATE TABLE IF NOT EXISTS source_reports (
        source TEXT PRIMARY KEY, attempted REAL NOT NULL, finished REAL NOT NULL,
        result TEXT NOT NULL
    )""")
    db.commit()


def jobicy_status(db):
    ensure_source_tables(db)
    row = db.execute("SELECT attempted FROM source_runs WHERE source='jobicy'").fetchone()
    if not row:
        return {"source":"Jobicy","state":"never","attempted_at":None,
                "next_at":None,"cooldown":False,"last_result":None}
    attempted = row[0]
    saved = db.execute("SELECT result,finished FROM source_reports WHERE source='jobicy' AND attempted=?", (attempted,)).fetchone()
    report = json.loads(saved[0]) if saved else None
    return {"source":"Jobicy", "state":report["state"] if report else "unknown",
            "attempted_at":datetime.fromtimestamp(attempted,timezone.utc).isoformat(),
            "finished_at":datetime.fromtimestamp(saved[1],timezone.utc).isoformat() if saved else None,
            "next_at":datetime.fromtimestamp(attempted+3600,timezone.utc).isoformat(),
            "cooldown":time.time()-attempted < 3600, "last_result":report}


def save_report(db, attempted, report):
    db.execute("""INSERT INTO source_reports(source,attempted,finished,result)
        VALUES ('jobicy',?,?,?) ON CONFLICT(source) DO UPDATE SET
        attempted=excluded.attempted, finished=excluded.finished, result=excluded.result
        WHERE excluded.attempted >= source_reports.attempted""",
        (attempted, time.time(), json.dumps(report,ensure_ascii=False)))
    db.commit()


def sync_jobicy(db, config):
    ensure_source_tables(db)
    db.execute("BEGIN IMMEDIATE")
    now = time.time()
    previous = db.execute("SELECT attempted FROM source_runs WHERE source='jobicy'").fetchone()
    if previous and now - previous[0] < 3600:
        db.rollback()
        return {**jobicy_status(db),"added":0,"duplicates":0,"matched":0}
    db.execute("INSERT INTO source_runs VALUES ('jobicy',?) ON CONFLICT(source) DO UPDATE SET attempted=excluded.attempted",(now,))
    db.commit()
    report = {"source":"Jobicy","state":"success","cooldown":False,"received":None,
              "matched":0,"added":0,"duplicates":0,"excluded":{}}
    try:
        data = fetch_jobs()
        report["received"] = len(data["jobs"])
        report["sample_titles"] = [plain(item.get("jobTitle"))[:150] for item in data["jobs"][:10] if isinstance(item, dict)]
        report["has_more"] = bool(data.get("hasMore") or data.get("nextCursor"))
        with db:
            db.execute("BEGIN IMMEDIATE")
            for item in data["jobs"]:
                job = normalize(item, config, datetime.now(timezone.utc), report["excluded"])
                if job is None:
                    continue
                report["matched"] += 1
                if db.execute("SELECT 1 FROM jobs WHERE id=?", (job["id"],)).fetchone():
                    report["duplicates"] += 1
                    continue
                store(db, job, config)
                report["added"] += 1
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        db.rollback()
        report.update(state="error", added=0, error=type(exc).__name__)
        if isinstance(exc, HTTPError):
            report["http_status"] = exc.code
        elif isinstance(exc, URLError):
            report["network_error"] = type(exc.reason).__name__
        save_report(db, now, report)
        raise
    save_report(db, now, report)
    return {**report, "attempted_at":datetime.fromtimestamp(now,timezone.utc).isoformat(),
            "next_at":datetime.fromtimestamp(now+3600,timezone.utc).isoformat()}



def sync_gmail(db, config, label, limit=100):
    """Import selected notifications; do not mark messages read or infer outcomes."""
    from leads import import_lead
    report = {"source":"HH/getmatch/Gmail","messages":0,"added":0,"duplicates":0,"updated":0,"errors":[]}
    for raw in read_gmail(label, limit):
        report["messages"] += 1
        try:
            jobs = extract_jobs(raw)
        except (ValueError,TypeError,LookupError) as exc:
            report["errors"].append({"error":type(exc).__name__})
            continue
        with db:
            db.execute("BEGIN IMMEDIATE")
            for job in jobs:
                report[import_lead(db,job,config)] += 1
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="jobs.sqlite3")
    parser.add_argument("--config", default="config.local.json")
    parser.add_argument("--every-minutes", type=int, default=0, help="0 = once, otherwise repeat while process runs (60–1440)")
    parser.add_argument("--gmail-label", help="Optional explicitly selected Gmail label with HH notifications")
    parser.add_argument("--status", action="store_true", help="Show local Jobicy status without a network request")
    parser.add_argument("--no-jobicy", action="store_true", help="Only sync Gmail")
    args = parser.parse_args()
    if args.status:
        with closing(connect(args.db)) as db:
            print(json.dumps(jobicy_status(db), ensure_ascii=False, indent=2))
        return 0
    if args.every_minutes and not 60 <= args.every_minutes <= 1440:
        parser.error("--every-minutes must be 0 or 60–1440")
    if args.no_jobicy and not args.gmail_label:
        parser.error("Select at least one source")
    try:
        while True:
            failed = False
            try:
                cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                parser.exit(1, f"Config error: {type(exc).__name__}\n")
            operations = []
            if not args.no_jobicy:
                operations.append(("Jobicy", lambda db: sync_jobicy(db, cfg)))
            if args.gmail_label:
                operations.append(("HH/Gmail", lambda db: sync_gmail(db, cfg, args.gmail_label)))
            for name, operation in operations:
                try:
                    with closing(connect(args.db)) as db:
                        result = operation(db)
                    print(json.dumps(result, ensure_ascii=False), flush=True)
                except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, imaplib.IMAP4.error) as exc:
                    failed = True
                    print(f"{name}: {type(exc).__name__}; check connection/configuration", file=sys.stderr, flush=True)
            if not args.every_minutes:
                return int(failed)
            time.sleep(args.every_minutes * 60)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
