"""Local, user-verified application routes. No network lookup or automated form submission."""
import hashlib
import json
import re
from urllib.parse import urlsplit
from application_pack import eligible_job, catalog, prepare_pack
from pipeline import read_queue

EMAIL=re.compile(r"[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}@[A-Za-z0-9.-]+\.[A-Za-z]{2,24}")
DENIED=re.compile(r"^(?:noreply|no-reply|donotreply|unsubscribe|privacy|abuse|support|security|legal|sales|billing|info)(?:[+._-]|$)",re.I)
PLATFORM=("hh:","getmatch:","greenhouse:","lever:","ashby:")


def safe_url(url):
    try:
        p=urlsplit(url)
        if p.scheme=="https" and p.hostname and "." in p.hostname and not p.username and not p.password and p.port in (None,443) and not re.search(r"[\x00-\x20\\]",url):
            return url
    except (ValueError,TypeError):
        pass
    raise ValueError("Укажите действительную HTTPS-ссылку на официальный источник")


def ensure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS application_channels (
        job_id TEXT PRIMARY KEY, kind TEXT NOT NULL, target TEXT NOT NULL,
        source_url TEXT NOT NULL, evidence TEXT NOT NULL, company TEXT NOT NULL,
        description_hash TEXT NOT NULL, verified_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    db.commit()


def desc_hash(job):
    return hashlib.sha256((job["description"] or "").encode()).hexdigest()


def get(db,job):
    row=db.execute("SELECT * FROM application_channels WHERE job_id=?",(job["id"],)).fetchone()
    if row and row["company"]==(job["company"] or "") and row["description_hash"]==desc_hash(job):
        return dict(row)
    return None


def save(db,job_id,kind,target,source_url,evidence,confirmed):
    ensure(db)
    if not confirmed:
        raise ValueError("Подтвердите официальный способ подачи резюме")
    source_url=safe_url(source_url.strip())
    target=target.strip()
    evidence=evidence.strip()
    if not 10<=len(evidence)<=1000:
        raise ValueError("Вставьте инструкцию работодателя из официального источника")
    if kind=="email":
        if not EMAIL.fullmatch(target) or DENIED.match(target.split("@")[0]) or target.casefold() not in evidence.casefold():
            raise ValueError("Нужен адрес для резюме, явно указанный в инструкции")
        if job_id.startswith(PLATFORM):
            raise ValueError("Для этой площадки используйте официальную форму отклика")
    elif kind=="form":
        safe_url(target)
    else:
        raise ValueError("Unknown application channel")
    with db:
        db.execute("BEGIN IMMEDIATE")
        job=eligible_job(db,job_id)
        if not (job["company"] or "").strip():
            raise ValueError("Сначала уточните компанию")
        db.execute("""INSERT INTO application_channels(job_id,kind,target,source_url,evidence,company,description_hash)
            VALUES (?,?,?,?,?,?,?) ON CONFLICT(job_id) DO UPDATE SET kind=excluded.kind,target=excluded.target,
            source_url=excluded.source_url,evidence=excluded.evidence,company=excluded.company,
            description_hash=excluded.description_hash,verified_at=CURRENT_TIMESTAMP""",
            (job_id,kind,target,source_url,evidence,job["company"],desc_hash(job)))
    return get(db,job)


def forms(db,config,root):
    ensure(db)
    rows=[]
    for entry in read_queue(db,config)["queue"]:
        try:
            job=eligible_job(db,entry["id"])
            if entry.get("description_hash")!=desc_hash(job):
                continue
            verified=get(db,job)
            if verified and verified["kind"]=="email":
                continue
            url=safe_url(verified["target"] if verified else job["url"])
            available=[r for r in catalog(config,root,job) if r["recommended"]]
            if len(available)!=1:
                continue
            meta,_=prepare_pack(db,config,root,job["id"],available[0]["id"],draft_letter=entry["letter"])
            rows.append({"id":job["id"],"title":job["title"],"company":job["company"],"url":url,
                "original_url":job["url"],"score":entry["score"],"letter":meta["letter"],
                "filename":meta["filename"],"resume_id":meta["resume_id"],"fingerprint":meta["fingerprint"],
                "description_hash":desc_hash(job),"verified":bool(verified)})
            rows[-1]["form_token"]=hashlib.sha256(json.dumps(rows[-1],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        except (ValueError,TypeError,OSError,LookupError):
            continue
    return rows


def form_package(db,config,root,job_id,token):
    row=next((x for x in forms(db,config,root) if x["id"]==job_id),None)
    if not row or row["form_token"]!=token:
        raise ValueError("Пакет изменился; обновите очередь")
    return row


def mark_applied(db,config,root,job_id,token,confirmed):
    if not confirmed:
        raise ValueError("Подтвердите, что заявка действительно отправлена")
    row=form_package(db,config,root,job_id,token)
    with db:
        db.execute("BEGIN IMMEDIATE")
        job=eligible_job(db,job_id)
        meta,_=prepare_pack(db,config,root,job_id,row["resume_id"],draft_letter=row["letter"])
        if meta["fingerprint"]!=row["fingerprint"] or desc_hash(job)!=row["description_hash"]:
            raise ValueError("Пакет изменился")
        db.execute("UPDATE jobs SET status='applied',letter=? WHERE id=?",(meta["letter"],job_id))
        db.execute("INSERT INTO history(job_id,status,note) VALUES (?,'applied',?)",
                   (job_id,"Пользователь подтвердил отправку через внешнюю форму: "+row["url"]))
    return {"ok":True}
