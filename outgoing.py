"""Review-only batch of job-specific applications. No web crawling or guessed emails."""
import hashlib
import json
import re
import sqlite3

from application_pack import catalog, prepare_pack, send_pack
from pipeline import read_queue
import application_channels as channels

EMAIL = re.compile(r"(?<![\w.+-])[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}@[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?\.[A-Za-z]{2,24}(?![\w.-])")
SEND = re.compile(r"send|submit|email|e-mail|forward|отправ|присыл|направ|высыла|присыла|пишите", re.I)
APPLICATION = re.compile(r"resume|résumé|\bcv\b|application|cover letter|резюме|отклик", re.I)
NEGATIVE = re.compile(r"do not|don't|never|no email|not accept|не\s+(?:отправ|присыл|направ|высыла|принима|пишите)|только через|only via", re.I)
BLOCKED_LOCAL = re.compile(r"^(?:noreply|no-reply|donotreply|unsubscribe|privacy|abuse|support|security|legal|sales|billing|info)(?:[+._-]|$)", re.I)
MAX_BATCH = 5


def contacts(description):
    """Only explicit instructions to submit a resume/application by email."""
    found = {}
    for line in (description or "").splitlines():
        # Flattened HTML sometimes puts the entire description on one line.
        for m in EMAIL.finditer(line):
            address=m.group()
            window=line[max(0,m.start()-220):m.end()+80]
            if not SEND.search(window) or not APPLICATION.search(window) or NEGATIVE.search(window):
                continue
            if BLOCKED_LOCAL.match(address.split("@",1)[0]):
                continue
            # A contact is a lead, not proof of identity or authorization.
            found[address.casefold()]={"recipient":address,"evidence":window.strip()[:400]}
    return list(found.values())


def bounded(value,lo,hi,name):
    if type(value) is not int or not lo<=value<=hi:
        raise ValueError(f"{name}: допустимый диапазон {lo}–{hi}")
    return value


def limits(config):
    return {"daily_limit":bounded(config.get("outgoing_daily_limit",10),1,20,"outgoing_daily_limit"),
            "min_score":bounded(config.get("outgoing_min_score",80),70,100,"outgoing_min_score")}


def used_today(db):
    return db.execute("SELECT count(*) FROM email_outbox WHERE created_at>=datetime('now','-24 hours')").fetchone()[0]


def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True).encode()).hexdigest()


def preview(db,config,root):
    channels.ensure(db)
    settings=limits(config)
    result={"items":[],"blocked":[],"limits":settings,"max_batch":MAX_BATCH,"used":used_today(db)}
    for entry in read_queue(db,config)["queue"]:
        row=db.execute("SELECT * FROM jobs WHERE id=?",(entry["id"],)).fetchone()
        if not row:
            continue
        job=dict(row)
        base={"id":job["id"],"title":job["title"],"company":job["company"] or "","url":job["url"],"score":entry["score"]}
        reason=None
        h=hashlib.sha256((job["description"] or "").encode()).hexdigest()
        if entry["score"]<settings["min_score"]:
            reason="score"
        elif entry.get("description_hash")!=h:
            reason="stale"
        elif job["id"].startswith(("hh:","getmatch:","greenhouse:","lever:","ashby:")):
            # These job boards use their own application flows. Do not bypass them.
            reason="platform_only"
        elif not (job["company"] or "").strip():
            reason="company_unknown"
        verified=channels.get(db,job)
        if verified and verified["kind"]=="form" and not reason:
            reason="platform_only"
        addresses=([{"recipient":verified["target"],"evidence":verified["evidence"],"contact_source_url":verified["source_url"]}] if verified and verified["kind"]=="email" else contacts(job["description"])) if not reason else []
        if not reason and len(addresses)!=1:
            reason="no_contact" if not addresses else "ambiguous_contact"
        if not reason and db.execute("SELECT 1 FROM email_outbox WHERE lower(recipient)=lower(?) AND created_at>=datetime('now','-24 hours')",(addresses[0]["recipient"],)).fetchone():
            reason="recipient_recent"
        if not reason:
            try:
                resumes=[r for r in catalog(config,root,job) if r["recommended"]]
                if len(resumes)!=1:
                    reason="resume"
                else:
                    meta,_=prepare_pack(db,config,root,job["id"],resumes[0]["id"],draft_letter=entry["letter"])
            except (ValueError,OSError,LookupError):
                reason="package"
        if reason:
            result["blocked"].append({**base,"reason":reason})
            continue
        item={**base,**addresses[0],"description_hash":h,"letter":meta["letter"],"subject":meta["subject"],
              "resume_id":meta["resume_id"],"filename":meta["filename"],"resume_language":meta["resume_language"],
              "resume_sha256":meta["resume_sha256"],"fingerprint":meta["fingerprint"]}
        item["approval_token"]=digest(item)
        result["items"].append(item)
    result["remaining"]=max(0,settings["daily_limit"]-result["used"])
    return result


def send_selected(db,config,root,selected,confirmed):
    if not confirmed or not 1<=len(selected)<=MAX_BATCH:
        raise ValueError("Подтвердите от 1 до 5 проверенных пакетов")
    if len({s["id"] for s in selected})!=len(selected):
        raise ValueError("Повторяющиеся вакансии")
    current=preview(db,config,root)
    by_id={item["id"]:item for item in current["items"]}
    if len(selected)>current["remaining"]:
        raise ValueError("Недостаточно дневного лимита попыток отправки")
    rows=[]
    for selection in selected:
        item=by_id.get(selection["id"])
        if item is None or item["approval_token"]!=selection["approval_token"]:
            raise ValueError("Очередь или пакет изменились. Обновите и проверьте снова.")
        rows.append(item)
    if len({r["recipient"].casefold() for r in rows})!=len(rows):
        raise ValueError("Выберите только один отклик на каждый адрес")
    results=[]
    for i,item in enumerate(rows):
        try:
            sent=send_pack(db,config,root,item["id"],item["resume_id"],item["fingerprint"],item["recipient"],True,
                           draft_letter=item["letter"],expected_description_hash=item["description_hash"],expected_company=item["company"],
                           daily_limit=current["limits"]["daily_limit"],unique_recipient=True)
            results.append({"id":item["id"],**sent})
            if sent["state"]!="accepted":
                break
        except (ValueError,OSError,LookupError,sqlite3.Error) as exc:
            results.append({"id":item["id"],"state":"error","message":type(exc).__name__})
            break
    for item in rows[len(results):]:
        results.append({"id":item["id"],"state":"not_attempted","message":"Группа остановлена после ошибки"})
    return {"results":results}


def journal(db):
    return [dict(row) for row in db.execute("""SELECT o.job_id,o.recipient,o.state,o.created_at,o.message_id,j.title,j.company
        FROM email_outbox o LEFT JOIN jobs j ON j.id=o.job_id ORDER BY o.created_at DESC,o.job_id LIMIT 100""")]
