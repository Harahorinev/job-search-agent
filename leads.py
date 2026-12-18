"""Incomplete vacancy inbox and conservative improvements to imported mail leads."""
import re
from agent import store
from eligibility import FRONT, AI, exclusion

SOURCES=("hh","getmatch","habr")
ACTIVE=("new","review","draft")


def placeholder(title):
    return bool(re.match(r"^(?:HH|getmatch) #",title or ""))


def details_missing(job):
    desc=(job["description"] or "").strip()
    return not desc or (job["id"].startswith("habr:") and not any(
        marker in desc for marker in ("Описание уточнено пользователем:", "Описание получено из публичной карточки:")))


def import_lead(db,job,config):
    """Call inside the import transaction. Never replace a reviewed or enriched lead."""
    old=db.execute("SELECT * FROM jobs WHERE id=?",(job["id"],)).fetchone()
    if old is None:
        store(db,job,config)
        return "added"
    if (old["status"] in ("new","review") and placeholder(old["title"])
            and not placeholder(job["title"]) and job["title"].strip()
            and not (old["description"] or "").strip() and not (old["letter"] or "").strip()
            and not db.execute("SELECT 1 FROM email_outbox WHERE job_id=?",(job["id"],)).fetchone()):
        merged=dict(old)
        merged["title"]=job["title"]
        store(db,merged,config)
        return "updated"
    return "duplicates"


def inbox(db,config,source="all",offset=0,limit=50):
    if source not in ("all",*SOURCES):
        raise ValueError("Invalid lead source")
    counts={s:0 for s in SOURCES}
    rows=[]
    for row in db.execute("""SELECT * FROM jobs WHERE status IN ('new','review','draft')
         AND NOT EXISTS (SELECT 1 FROM email_outbox WHERE job_id=jobs.id)"""):
        job=dict(row)
        src=job["id"].partition(":")[0]
        if src not in SOURCES or not details_missing(job) or exclusion(job,config):
            continue
        counts[src]+=1
        if source!="all" and src!=source:
            continue
        priority=bool(FRONT.search(job["title"]) or AI.search(job["title"]))
        rows.append({**job,"source":src,"title_known":not placeholder(job["title"]),"title_focus":priority})
    rows.sort(key=lambda j:(not j["title_focus"],not j["title_known"],-(j["score"] or 0),j["id"]))
    return {"items":rows[offset:offset+limit],"total":len(rows),"counts":counts,"offset":offset,"limit":limit}
