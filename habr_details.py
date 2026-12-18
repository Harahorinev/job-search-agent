"""Personal local enrichment of public Habr cards, only with permission.

No authenticated/private endpoints, no browser impersonation, no redirects.
Use only when the site's terms and permissions allow this local use.
"""
import argparse
import json
import re
import time
from contextlib import closing
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.request import Request, build_opener
from urllib.error import HTTPError
from urllib.robotparser import RobotFileParser

from agent import connect, store
from sources import plain, ensure_source_tables
from eligibility import exclusion
from ollama_preview import NoRedirect

ROOT = "https://career.habr.com"
UA = "PersonalJobSearchAgent/0.6"
LIMIT = 3_000_000
MARKER = "Описание получено из публичной карточки:\n"


class JobPostingParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.active = False
        self.parts = []
        self.documents = []

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("type", "").lower() == "application/ld+json":
            self.active = True
            self.parts = []

    def handle_data(self, data):
        if self.active:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.active:
            self.active = False
            try:
                self.documents.append(json.loads("".join(self.parts)))
            except ValueError:
                pass


def postings(value):
    if isinstance(value, list):
        for item in value:
            yield from postings(item)
    elif isinstance(value, dict):
        kind = value.get("@type", [])
        if kind == "JobPosting" or isinstance(kind, list) and "JobPosting" in kind:
            yield value
        if "@graph" in value:
            yield from postings(value["@graph"])


def extract(raw):
    parser = JobPostingParser()
    parser.feed(raw.decode("utf-8-sig"))
    jobs = [job for doc in parser.documents for job in postings(doc)]
    if len(jobs) != 1:
        raise ValueError("Expected exactly one public JobPosting object")
    item = jobs[0]
    description = plain(unescape(str(item.get("description") or ""))).strip()
    if len(description) < 400:
        raise ValueError("Full description not available in JobPosting")
    organization = item.get("hiringOrganization")
    company = plain(organization.get("name"))[:300] if isinstance(organization, dict) else ""
    return description[:27000], company


def fetch(url, limit=LIMIT):
    req = Request(url, headers={"User-Agent":UA,"Accept":"text/html,text/plain"})
    with build_opener(NoRedirect()).open(req, timeout=20) as res:
        raw = res.read(limit+1)
    if len(raw) > limit:
        raise ValueError("Response too large")
    return raw


def robots():
    raw = fetch(ROOT+"/robots.txt", 200000).decode("utf-8-sig")
    if not re.search(r"(?im)^\s*user-agent\s*:", raw):
        raise ValueError("Could not verify robots.txt")
    parser = RobotFileParser()
    parser.parse(raw.splitlines())
    return parser


def sync_details(db, config, limit=5):
    if config.get("habr_public_details_allowed") is not True:
        raise ValueError("Explicit permission required: habr_public_details_allowed")
    if not 1 <= limit <= 5:
        raise ValueError("Limit must be 1–5")
    ensure_source_tables(db)
    report = {"source":"Habr details","received":0,"added":0,"errors":[],"cooldown":False}
    candidates = []
    for row in db.execute("SELECT * FROM jobs WHERE id LIKE 'habr:%' AND status IN ('new','review','draft') AND NOT EXISTS (SELECT 1 FROM email_outbox WHERE job_id=jobs.id) ORDER BY score DESC,id"):
        job = dict(row)
        if MARKER in (job["description"] or "") or "Описание уточнено пользователем:\n" in (job["description"] or "") or exclusion(job,config):
            continue
        if re.fullmatch(r"habr:\d+",job["id"]) and job["url"] == ROOT+"/vacancies/"+job["id"][5:]:
            candidates.append(job)
    # Alternate tracks; prefer strongest preliminary match within each.
    front = [j for j in candidates if j["track"] == "frontend"]
    ai = [j for j in candidates if j["track"] == "ai"]
    chosen = []
    while len(chosen)<limit and (front or ai):
        for group in (front,ai):
            if group and len(chosen)<limit:
                chosen.append(group.pop(0))
    if not chosen:
        return report
    with db:
        db.execute("BEGIN IMMEDIATE")
        now = time.time()
        previous = db.execute("SELECT attempted FROM source_runs WHERE source='habr_details'").fetchone()
        recent_contact = db.execute("SELECT attempted FROM source_runs WHERE source='habr_contacts'").fetchone()
        if (previous and now-previous[0]<3600) or (recent_contact and now-recent_contact[0]<60):
            report["cooldown"] = True
            return report
        db.execute("INSERT INTO source_runs VALUES ('habr_details',?) ON CONFLICT(source) DO UPDATE SET attempted=excluded.attempted",(now,))
    try:
        policy = robots()
        delay = max(5, policy.crawl_delay(UA) or 0)
        rate = policy.request_rate(UA)
        if rate and rate.requests:
            delay = max(delay, rate.seconds / rate.requests)
        if delay > 60:
            raise ValueError("Site requests a longer delay; automatic enrichment disabled")
    except (OSError,ValueError) as exc:
        report["errors"].append({"error":type(exc).__name__,"detail":"robots.txt could not be verified"})
        return report
    for job in chosen:
        if not policy.can_fetch(UA,job["url"]):
            report["errors"].append({"error":"RobotsDenied","detail":job["id"]})
            break
        time.sleep(delay)
        try:
            description, company = extract(fetch(job["url"]))
            report["received"] += 1
        except (OSError,ValueError) as exc:
            err = {"error":type(exc).__name__,"detail":job["id"]}
            if isinstance(exc,HTTPError):
                err["http_status"] = exc.code
            report["errors"].append(err)
            # Do not retry or continue on denial, throttle, or malformed source.
            break
        with db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM jobs WHERE id=? AND status IN ('new','review','draft') AND NOT EXISTS (SELECT 1 FROM email_outbox WHERE job_id=jobs.id)",(job["id"],)).fetchone()
            if row is None or row["description"] != job["description"]:
                continue
            updated = dict(row)
            updated["description"] = (job["description"] or "")[:1500]+"\n"+MARKER+description
            if company and not updated["company"]:
                updated["company"] = company
            store(db,updated,config)
            report["added"] += 1
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",default="jobs.sqlite3")
    parser.add_argument("--config",default="config.local.json")
    parser.add_argument("--limit",type=int,choices=range(1,6),default=5)
    args = parser.parse_args()
    cfg=json.loads(Path(args.config).read_text(encoding="utf-8"))
    with closing(connect(args.db)) as db:
        try:
            result=sync_details(db,cfg,args.limit)
        except ValueError as exc:
            parser.exit(1,str(exc)+"\n")
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return int(bool(result["errors"]))


if __name__=="__main__":
    raise SystemExit(main())
