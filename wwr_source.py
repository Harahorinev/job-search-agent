"""We Work Remotely public Front-End RSS; retain attribution and original links."""
import re
import time
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit
from urllib.request import Request, build_opener
from urllib.error import HTTPError, URLError
from xml.etree.ElementTree import ParseError

from agent import store
from sources import plain, ensure_source_tables
from habr_source import items
from ollama_preview import NoRedirect
from eligibility import OFF_TRACK, NON_ENGINEERING, JUNIOR, MIXED_LEVEL, exclusion

URL = "https://weworkremotely.com/categories/remote-front-end-programming-jobs.rss"
COOLDOWN = 6 * 3600
MAX_BYTES = 8_000_000


def fetch():
    req = Request(URL, headers={"Accept":"application/rss+xml, application/xml",
                               "User-Agent":"PersonalJobSearchAgent/0.6"})
    with build_opener(NoRedirect()).open(req, timeout=30) as res:
        raw = res.read(MAX_BYTES+1)
    if len(raw)>MAX_BYTES:
        raise ValueError("RSS too large")
    return raw


def normalize(item, config, now):
    raw_title = plain(item.findtext("title"))
    company = plain(item.findtext("company"))
    title = raw_title
    if ": " in raw_title:
        prefix, title = raw_title.split(": ",1)
        company = company or prefix
    title = title[:300]
    if not title or OFF_TRACK.search(title) or NON_ENGINEERING.search(title) or (JUNIOR.search(title) and not MIXED_LEVEL.search(title)):
        return None, "title"
    try:
        p = urlsplit((item.findtext("link") or "").strip())
        match = re.fullmatch(r"/remote-jobs/([a-zA-Z0-9-]+)/?",p.path)
        if p.scheme != "https" or p.netloc != "weworkremotely.com" or not match:
            return None, "url"
    except ValueError:
        return None, "url"
    try:
        date = parsedate_to_datetime(item.findtext("pubDate") or "")
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
    except (ValueError,TypeError,OverflowError):
        return None, "date"
    days = max(1,min(30,int(config.get("period_days",7))))
    if date > now+timedelta(minutes=5) or date < now-timedelta(days=days):
        return None,"date"
    region = plain(item.findtext("region"))
    # The RSS exposes a region field. Do not treat unknown or regional remote jobs as worldwide.
    if region.casefold() not in ("anywhere in the world","worldwide","anywhere","global"):
        return None,"geography" if region else "unknown_geography"
    body = plain(item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or item.findtext("description"))
    if len(body)<400:
        return None,"short_description"
    url = "https://weworkremotely.com"+p.path.rstrip("/")
    desc = ("Источник: We Work Remotely\nОригинал: "+url+
            "\nРегион: "+region+"\nФормат: remote\nДата публикации: "+date.isoformat()+
            "\nРабота из страны кандидата и условия найма требуют проверки работодателем.\n\n"+body)
    job = dict(id="wwr:"+match.group(1),title=title,company=company[:300],
               url=url,description=desc[:28000])
    reason = exclusion(dict(job,track="frontend"),config)
    return (None,reason) if reason else (job,None)


def sync_wwr(db,config):
    ensure_source_tables(db)
    report = {"source":"We Work Remotely","received":0,"added":0,"duplicates":0,
              "excluded":{},"errors":[],"sample_titles":[],"sample_regions":[],"cooldown":False}
    with db:
        db.execute("BEGIN IMMEDIATE")
        now=time.time()
        previous=db.execute("SELECT attempted FROM source_runs WHERE source='wwr'").fetchone()
        if previous and now-previous[0]<COOLDOWN:
            report["cooldown"]=True
            return report
        db.execute("INSERT INTO source_runs VALUES ('wwr',?) ON CONFLICT(source) DO UPDATE SET attempted=excluded.attempted",(now,))
    try:
        page=items(fetch())
        report["received"]=len(page)
        report["sample_titles"]=[plain(item.findtext("title"))[:150] for item in page[:10]]
        report["sample_regions"]=[plain(item.findtext("region"))[:100] for item in page[:10]]
        current=datetime.now(timezone.utc)
        with db:
            db.execute("BEGIN IMMEDIATE")
            for item in page:
                job,reason=normalize(item,config,current)
                if job is None:
                    report["excluded"][reason]=report["excluded"].get(reason,0)+1
                elif db.execute("SELECT 1 FROM jobs WHERE id=?",(job["id"],)).fetchone():
                    report["duplicates"]+=1
                else:
                    store(db,job,config)
                    report["added"]+=1
    except (OSError,ValueError,ParseError) as exc:
        report["added"]=0
        err={"error":type(exc).__name__}
        if isinstance(exc,HTTPError):
            err["http_status"]=exc.code
        elif isinstance(exc,URLError):
            err["network_error"]=type(exc.reason).__name__
        else:
            err["detail"]=str(exc)[:250]
        report["errors"].append(err)
    return report
