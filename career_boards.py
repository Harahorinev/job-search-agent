"""Read-only public Greenhouse, Lever and Ashby posting feeds.

No credentials, scraping, application POSTs or inferred contact addresses.
"""
import hashlib
import json
import re
import time
from html import unescape
from urllib.parse import urlsplit, urlencode
from urllib.request import Request, build_opener
from urllib.error import HTTPError

from agent import store, score_job
from eligibility import FRONT, AI, exclusion
from ollama_preview import NoRedirect
from sources import plain, ensure_source_tables, parse_date

PREFIXES=("greenhouse:","lever:","ashby:")
CLOSED="Источник ATS: вакансия не входит в последнюю полную подходящую выдачу."
COOLDOWN=6*3600
DEFAULT_BOARDS=[
    {"provider":"greenhouse","board":"canonical","company":"Canonical"},
    {"provider":"greenhouse","board":"gitlab","company":"GitLab"},
    {"provider":"ashby","board":"camunda","company":"Camunda"},
    {"provider":"lever","board":"omnisend","company":"Omnisend"},
]
WORLDWIDE={"anywhere","worldwide","global","remote worldwide","worldwide remote","remote global",
           "global remote","remote anywhere","anywhere remote","home based worldwide",
           "home based global","anywhere in the world","remote anywhere in the world",
           "remote work from anywhere","work from anywhere","remote international","international remote"}
MAX_BYTES=12_000_000


def boards(config):
    rows=config.get("career_boards",DEFAULT_BOARDS)
    if not isinstance(rows,list) or len(rows)>10:
        raise ValueError("career_boards: список не более 10 досок")
    result=[]
    seen=set()
    for row in rows:
        if not isinstance(row,dict):
            raise ValueError("Invalid career board")
        p,b,c=row.get("provider"),row.get("board"),row.get("company")
        region=row.get("region","global")
        if p not in ("greenhouse","lever","ashby") or not isinstance(b,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}",b):
            raise ValueError("Invalid career board provider or slug")
        if not isinstance(c,str) or not c.strip() or len(c)>150 or region not in ("global","eu") or (region!="global" and p!="lever"):
            raise ValueError("Invalid career board company or region")
        key=(p,region,b.casefold())
        if key in seen:
            raise ValueError("Duplicate career board")
        seen.add(key)
        result.append({"provider":p,"board":b,"company":c.strip(),"region":region})
    return result


def key(board):
    return board["provider"]+":"+board["region"]+":"+board["board"].lower()+":"


def endpoint(board,skip=0):
    p,b=board["provider"],board["board"]
    if p=="greenhouse":
        return "https://boards-api.greenhouse.io/v1/boards/"+b+"/jobs?content=true"
    if p=="ashby":
        return "https://api.ashbyhq.com/posting-api/job-board/"+b+"?includeCompensation=true"
    host="api.eu.lever.co" if board["region"]=="eu" else "api.lever.co"
    return "https://"+host+"/v0/postings/"+b+"?"+urlencode({"mode":"json","limit":100,"skip":skip})


def fetch(url):
    req=Request(url,headers={"Accept":"application/json","User-Agent":"PersonalJobSearchAgent/0.8"})
    with build_opener(NoRedirect()).open(req,timeout=30) as response:
        raw=response.read(MAX_BYTES+1)
    if len(raw)>MAX_BYTES:
        raise ValueError("Career board response exceeds size limit")
    return json.loads(raw)


def fetch_board(board):
    p=board["provider"]
    if p!="lever":
        data=fetch(endpoint(board))
        if not isinstance(data,dict) or not isinstance(data.get("jobs"),list):
            raise ValueError("Invalid career board response")
        rows=data["jobs"]
        if p=="greenhouse" and isinstance(data.get("meta"),dict):
            total=data["meta"].get("total")
            if isinstance(total,int) and total!=len(rows):
                raise ValueError("Incomplete Greenhouse board response")
        if len(rows)>2000:
            raise ValueError("Too many postings")
        return rows
    rows=[]
    for page in range(10):
        data=fetch(endpoint(board,page*100))
        if not isinstance(data,list) or len(data)>100:
            raise ValueError("Invalid Lever page")
        rows.extend(data)
        if len(data)<100:
            return rows
        time.sleep(2)
    raise ValueError("Lever board exceeds pagination limit; no partial import")


def clean(value):
    return plain(unescape(value)) if isinstance(value,str) else ""


def geo_ok(location):
    return re.sub(r"[^a-z]+"," ",location.lower()).strip() in WORLDWIDE


def safe_post_url(value,board,ident=None):
    if not isinstance(value,str) or len(value)>2048:
        return None
    try:
        p=urlsplit(value)
        if p.scheme!="https" or p.username or p.password or p.port not in (None,443):
            return None
        parts=p.path.strip("/").split("/")
        if not parts or parts[0].casefold()!=board["board"].casefold():
            return None
        provider=board["provider"]
        if provider=="greenhouse":
            if p.hostname not in ("boards.greenhouse.io","job-boards.greenhouse.io") or len(parts)!=3 or parts[1]!="jobs" or not parts[2].isdigit():
                return None
            if ident is not None and parts[2]!=str(ident):
                return None
        else:
            host="jobs.ashbyhq.com" if provider=="ashby" else ("jobs.eu.lever.co" if board["region"]=="eu" else "jobs.lever.co")
            if p.hostname!=host or len(parts) not in (2,3) or (len(parts)==3 and parts[2]!="apply") or not re.fullmatch(r"[0-9a-fA-F-]{36}",parts[1]):
                return None
            if ident is not None and parts[1].casefold()!=str(ident).casefold():
                return None
        return p._replace(fragment="").geturl()
    except ValueError:
        return None


def normalize(row,board,config):
    if not isinstance(row,dict):
        return None,"invalid_item"
    p=board["provider"]
    location=""
    date=""
    apply=None
    if p=="greenhouse":
        ident=str(row.get("id",""))
        title=clean(row.get("title"))
        loc=row.get("location") or {}
        location=clean(loc.get("name")) if isinstance(loc,dict) else ""
        desc=clean(row.get("content"))
        url=safe_post_url(row.get("absolute_url"),board,ident)
        date=row.get("updated_at")
        date_label="Обновлено в источнике"
    elif p=="lever":
        ident=str(row.get("id",""))
        title=clean(row.get("text"))
        cat=row.get("categories") or {}
        location=clean(cat.get("location")) if isinstance(cat,dict) else ""
        if isinstance(cat,dict) and isinstance(cat.get("allLocations"),list) and any(not geo_ok(clean(v)) for v in cat["allLocations"]):
            return None,"geography"
        if row.get("workplaceType") not in (None,"remote","Remote"):
            return None,"geography"
        parts=[clean(row.get("descriptionPlain") or row.get("description"))]
        for section in row.get("lists") or []:
            if isinstance(section,dict):
                parts.extend([clean(section.get("text")),clean(section.get("content"))])
        parts.append(clean(row.get("additionalPlain") or row.get("additional")))
        desc="\n".join(parts)
        url=safe_post_url(row.get("hostedUrl"),board,ident)
        apply=safe_post_url(row.get("applyUrl"),board,ident)
        date_label="Дата публикации"
    else:
        if row.get("isListed") is False:
            return None,"unlisted"
        title=clean(row.get("title"))
        location=clean(row.get("location"))
        if row.get("isRemote") is False or row.get("workplaceType") in ("OnSite","Hybrid","Onsite"):
            return None,"geography"
        if any(isinstance(v,dict) and not geo_ok(clean(v.get("location"))) for v in row.get("secondaryLocations") or []):
            return None,"geography"
        desc=clean(row.get("descriptionPlain") or row.get("descriptionHtml"))
        url=safe_post_url(row.get("jobUrl"),board)
        ident=urlsplit(url).path.strip("/").split("/")[1] if url else ""
        apply=safe_post_url(row.get("applyUrl"),board,ident)
        date=row.get("publishedAt")
        date_label="Дата публикации"
    if not url or not ident or not re.fullmatch(r"[a-zA-Z0-9-]{1,100}",ident):
        return None,"url"
    from candidate_mode import enabled, role_focus
    if enabled(config) and not role_focus(title,desc):
        return None,"title"
    if not enabled(config) and (not title or not (FRONT.search(title) or AI.search(title))):
        return None,"title"
    if not geo_ok(location):
        return None,"geography"
    if len(desc.strip())<200:
        return None,"description"
    comp=row.get("compensation")
    pay=clean(comp.get("compensationTierSummary")) if isinstance(comp,dict) else ""
    if p=="lever":
        pay=clean(row.get("salaryDescriptionPlain") or row.get("salaryDescription"))
        salary=row.get("salaryRange")
        if isinstance(salary,dict):
            pay=pay+" "+ " ".join(str(salary.get(k,"")) for k in ("min","max","currency","interval"))
    published=parse_date(date)
    metadata=["Источник: публичная карьерная доска "+p,
              "Регион: "+location,
              "Формат: worldwide по полю источника; допустимость найма из вашей страны необходимо подтвердить.",
              date_label+": "+(published.isoformat() if published else "не указана"),
              "Канал отклика: официальная форма "+(apply or url)]
    if pay.strip():
        metadata.append("Компенсация по источнику (без пересчёта): "+pay.strip()[:500])
    job=dict(id=key(board)+ident.lower(),title=title[:300],company=board["company"],url=apply or url,
             description="\n".join(metadata)+"\n\n"+desc[:26500])
    _,track,_=score_job(job,config)
    job["track"]=track
    reason=exclusion(job,config)
    if reason:
        return None,reason
    return job,None


def sync_career_boards(db,config,stop_requested=None):
    ensure_source_tables(db)
    report={"source":"Career boards","received":0,"added":0,"updated":0,"duplicates":0,
            "unlisted":0,"excluded":{},"boards":[],"errors":[]}
    for board in boards(config):
        if stop_requested and stop_requested():
            break
        source=key(board)
        now=time.time()
        with db:
            db.execute("BEGIN IMMEDIATE")
            last=db.execute("SELECT attempted FROM source_runs WHERE source=?",(source,)).fetchone()
            if last and now-last[0]<COOLDOWN:
                report["boards"].append({"board":source,"cooldown":True})
                continue
            db.execute("INSERT INTO source_runs VALUES (?,?) ON CONFLICT(source) DO UPDATE SET attempted=excluded.attempted",(source,now))
        try:
            rows=fetch_board(board)
            normalized=[]
            counts={}
            # A malformed response must not invalidate previously imported jobs.
            if any(not isinstance(row,dict) for row in rows):
                raise ValueError("Invalid posting row")
            for row in rows:
                job,reason=normalize(row,board,config)
                if job:
                    normalized.append(job)
                else:
                    counts[reason]=counts.get(reason,0)+1
            if len({j["id"] for j in normalized})!=len(normalized):
                raise ValueError("Duplicate posting IDs in board response")
            if stop_requested and stop_requested():
                break
            with db:
                db.execute("BEGIN IMMEDIATE")
                active={j["id"] for j in normalized}
                for job in normalized:
                    old=db.execute("SELECT * FROM jobs WHERE id=?",(job["id"],)).fetchone()
                    if old:
                        if old["status"] not in ("new","review","draft") or db.execute("SELECT 1 FROM email_outbox WHERE job_id=?",(job["id"],)).fetchone():
                            report["duplicates"]+=1
                            continue
                        if old["description"]==job["description"] and old["url"]==job["url"] and old["title"]==job["title"] and old["company"]==job["company"]:
                            report["duplicates"]+=1
                            continue
                        store(db,job,config)
                        report["updated"]+=1
                    else:
                        store(db,job,config)
                        report["added"]+=1
                # Only after a complete, validated board response. Keep history and drafts.
                for old in db.execute("SELECT id,description FROM jobs WHERE substr(id,1,?)=? AND status IN ('new','review','draft') AND NOT EXISTS (SELECT 1 FROM email_outbox o WHERE o.job_id=jobs.id)",(len(source),source)).fetchall():
                    if old["id"] not in active and not (old["description"] or "").startswith(CLOSED):
                        db.execute("UPDATE jobs SET description=? WHERE id=?",(CLOSED+"\n"+(old["description"] or ""),old["id"]))
                        report["unlisted"]+=1
            report["received"]+=len(rows)
            for reason,n in counts.items():
                report["excluded"][reason]=report["excluded"].get(reason,0)+n
            report["boards"].append({"board":source,"received":len(rows),"matched":len(normalized),"excluded":counts})
        except (OSError,ValueError,TypeError,KeyError) as exc:
            db.rollback()
            err={"query":source,"error":type(exc).__name__}
            if isinstance(exc,HTTPError):
                err["http_status"]=exc.code
            report["errors"].append(err)
            # Do not retry or continue on a provider's access/rate limit response.
            if isinstance(exc,HTTPError) and exc.code in (401,403,429):
                break
        time.sleep(2)
    return report
