"""Read public vacancies from Rostrud. No account or contact collection."""
import json
import re
import time
from datetime import datetime, timezone, timedelta
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

from agent import store
from sources import plain, parse_date

BASE = "https://opendata.trudvsem.ru/api/v1/vacancies"
QUERIES = ("React", "Frontend", "фронтенд", "React Native", "AI Engineer", "LLM", "машинное обучение", "RAG")


def fetch_page(query):
    # Use the simple search shape verified against the live API; filter dates locally.
    params = urlencode({"text":query,"limit":100})
    req = Request(BASE+"?"+params,headers={"Accept":"application/json","User-Agent":"PersonalJobSearchAgent/0.4"})
    with urlopen(req, timeout=20) as res:
        raw = res.read(10_000_001)
    if len(raw) > 10_000_000:
        raise ValueError("Feed too large")
    data = json.loads(raw)
    if str(data.get("status")) != "200" or not isinstance(data.get("results",{}).get("vacancies"),list):
        raise ValueError("Unexpected Trudvsem response")
    return data["results"]["vacancies"]


def normalize(record, since, now):
    if not isinstance(record,dict):
        return None
    v = record.get("vacancy")
    if not isinstance(v,dict):
        return None
    ident = str(v.get("id",""))
    if not re.fullmatch(r"[a-zA-Z0-9-]{1,100}",ident):
        return None
    title = plain(v.get("job-name"))[:300]
    if not title:
        return None
    # Search queries may match descriptions; keep only recognizable technical roles.
    if not re.search(r"react|front.?end|фронтенд|typescript|next\.js|\bai\b|\bllm\b|\bml\b|\brag\b|machine learning|машинн.*обучен|искусственн.*интеллект|разработчик|инженер",title,re.I):
        return None
    created = parse_date(v.get("creation-date"))
    modified = parse_date(v.get("date_modify"))
    recent = modified or created
    if not recent or recent < since or recent > now:
        return None
    url = str(v.get("vac_url") or "")
    try:
        p = urlsplit(url)
        if p.scheme not in ("http","https") or p.hostname not in ("trudvsem.ru","www.trudvsem.ru") or p.username or p.password or not p.path.startswith("/vacancy/card/"):
            return None
        url = p._replace(scheme="https",fragment="").geturl()
    except ValueError:
        return None
    company = v.get("company") or {}
    if not isinstance(company,dict):
        company = {}
    region = v.get("region") or {}
    region = region.get("name","") if isinstance(region,dict) else str(region)
    details = [
        "Источник: портал «Работа России», trudvsem.ru, открытые данные Роструда",
        "Дата создания: "+(created.date().isoformat() if created else "не указана"),
        "Дата обновления: "+(modified.isoformat() if modified else "не указана"),
        "Регион: "+plain(region),
        "График: "+plain(v.get("schedule")),
        "Занятость: "+plain(v.get("employment")),
        "Зарплата по источнику: "+plain(v.get("salary")),
        plain(v.get("duty")),plain(v.get("requirements")),plain(v.get("qualification")),
        plain((v.get("term") or {}).get("text")) if isinstance(v.get("term"),dict) else "",
    ]
    def amount(key):
        try:
            n=int(v.get(key))
            return n if n>0 else None
        except (ValueError,TypeError):
            return None
    currency=str(v.get("currency") or "").strip().strip("«»").strip().upper()
    return dict(id="trudvsem:"+ident,title=title,company=plain(company.get("name"))[:300],
                url=url,description="\n".join(details)[:28000],
                salary_from=amount("salary_min"),salary_to=amount("salary_max"),
                currency="RUR" if currency in ("RUB","RUR","РУБ.","РУБ","₽") else currency or None,gross=None)


def sync_trudvsem(db,config):
    db.execute("CREATE TABLE IF NOT EXISTS source_runs (source TEXT PRIMARY KEY, attempted REAL NOT NULL)")
    db.commit()
    with db:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT attempted FROM source_runs WHERE source='trudvsem'").fetchone()
        now=time.time()
        if row and now-row[0]<3600:
            return {"cooldown":True,"added":0,"duplicates":0,"received":0}
        db.execute("INSERT INTO source_runs VALUES ('trudvsem',?) ON CONFLICT(source) DO UPDATE SET attempted=excluded.attempted",(now,))
    current=datetime.now(timezone.utc)
    since=current-timedelta(days=max(1,min(30,int(config.get("trudvsem_period_days",30)))))
    report={"cooldown":False,"received":0,"added":0,"duplicates":0,"excluded":0,"errors":[]}
    seen=set()
    from candidate_mode import source_queries,enabled,role_focus
    for query in source_queries(config,QUERIES):
        try:
            page=fetch_page(query)
        except (OSError,ValueError,TypeError,KeyError) as exc:
            error = {"query":query,"error":type(exc).__name__}
            if isinstance(exc, HTTPError):
                error["http_status"] = exc.code
            elif isinstance(exc, URLError):
                error["network_error"] = type(exc.reason).__name__
                error["detail"] = str(exc.reason)[:300]
            elif isinstance(exc, ValueError):
                error["detail"] = str(exc)[:300]
            report["errors"].append(error)
            break
        report["received"]+=len(page)
        with db:
            db.execute("BEGIN IMMEDIATE")
            for item in page:
                job=normalize(item,since,current)
                if job is None or (enabled(config) and not role_focus(job["title"],job["description"])):
                    report["excluded"]+=1
                    continue
                if job["id"] in seen or db.execute("SELECT 1 FROM jobs WHERE id=?",(job["id"],)).fetchone():
                    report["duplicates"]+=1
                    continue
                seen.add(job["id"])
                store(db,job,config)
                report["added"]+=1
        time.sleep(1)
    return report
