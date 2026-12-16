"""Local resume selection and package assembly; never invent CV content."""
import hashlib
import io
import json
import re
import zipfile
from pathlib import Path
from agent import terms

ACTIVE = ("new","review","draft")
MAX_PDF = 15*1024*1024


def language(job):
    return "en" if job["id"].startswith(("jobicy:","wwr:","greenhouse:","lever:","ashby:")) else "ru"


def catalog(config, root, job):
    expected = Path(root).resolve()/"resumes.local"
    base = expected.resolve()
    if base != expected:
        raise ValueError("resumes.local must not be a symbolic link")
    from candidate_mode import enabled, validate
    validate(config)
    entries = config.get("resumes", [])
    if not isinstance(entries,list):
        raise ValueError("resumes must be a list")
    result = []
    seen = set()
    for entry in entries[:50]:
        if not isinstance(entry,dict):
            raise ValueError("Invalid resume entry")
        ident = entry.get("id","")
        name = entry.get("file","")
        if not isinstance(ident,str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,60}",ident) or ident in seen:
            raise ValueError("Invalid or duplicate resume ID")
        seen.add(ident)
        if not isinstance(name,str) or Path(name).name != name or not name.lower().endswith(".pdf") or re.search(r"[\x00-\x1f\\/]",name):
            raise ValueError("Resume must be a PDF filename in resumes.local")
        path = (base/name).resolve()
        if path.parent != base:
            raise ValueError("Resume path escapes resumes.local")
        track, lang = entry.get("track"), entry.get("language")
        if track not in ("frontend","ai") or lang not in ("ru","en"):
            raise ValueError("Resume track and language must be configured")
        available = False
        error = None
        if not path.is_file():
            error = "missing"
        elif not 0 < path.stat().st_size <= MAX_PDF:
            error = "size"
        else:
            with path.open("rb") as stream:
                available = stream.read(5) == b"%PDF-"
            if not available:
                error = "pdf_header"
        result.append({"id":ident,"label":str(entry.get("label") or ident)[:120],
                       "filename":name,"track":track,"language":lang,"available":available,"error":error,
                       "recommended":available and track==job["track"] and lang==language(job),
                       "_path":path})
    return result


def inventory(config, root):
    rows = catalog(config,root,{"id":"inventory:0","track":"unknown"})
    versions = [{"track":t,"language":lang,"available":any(r["available"] and r["track"]==t and r["language"]==lang for r in rows)}
                for t in (("ai",) if config.get("candidate_mode")=="fullstack_ai" else ("frontend","ai")) for lang in ("ru","en")]
    return {"resumes":[{k:v for k,v in r.items() if k not in ("_path","recommended")} for r in rows],
            "versions":versions,"all_four_available":all(v["available"] for v in versions),"all_available":all(v["available"] for v in versions),"candidate_mode":config.get("candidate_mode")}


def eligible_job(db, job_id):
    row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if row is None:
        raise LookupError("Vacancy not found")
    if row["status"] not in ACTIVE or db.execute("SELECT 1 FROM email_outbox WHERE job_id=?",(job_id,)).fetchone():
        raise ValueError("Application already submitted or has an outbox attempt")
    if job_is_inactive_board(row):
        raise ValueError("Vacancy no longer qualifies in the latest career board feed")
    return dict(row)


def job_is_inactive_board(row):
    return row["id"].startswith(("greenhouse:","lever:","ashby:")) and (row["description"] or "").startswith("Источник ATS: вакансия не входит в последнюю полную подходящую выдачу.")


def overview(db, config, root, job_id):
    job = eligible_job(db,job_id)
    resumes = catalog(config,root,job)
    profile = config.get("tracks",{}).get(job["track"],{})
    verified = [s for s in (profile.get("verified_skills") or []) if isinstance(s,str) and s.strip()]
    return {"job_id":job_id,"title":job["title"],"track":job["track"],"language":language(job),
            "resumes":[{k:v for k,v in entry.items() if k!="_path"} for entry in resumes],
            "letter_saved":bool((job["letter"] or "").strip()),
            "relevant_verified_skills":terms(job["title"]+" "+(job["description"] or ""),verified)}


def prepare_pack(db, config, root, job_id, resume_id, *, draft_letter=None):
    job = eligible_job(db,job_id)
    from candidate_mode import enabled
    if enabled(config):
        from eligibility import exclusion
        if job["track"]!="ai" or exclusion(job,config):
            raise ValueError("Vacancy outside Fullstack AI target")
    entry = next((e for e in catalog(config,root,job) if e["id"]==resume_id),None)
    if entry is None or not entry["available"] or (enabled(config) and entry["track"]!="ai"):
        raise ValueError("Select an available local resume")
    letter = (job["letter"] or "").strip()
    if draft_letter is not None and not letter:
        letter = draft_letter.strip()
    if not letter or len(letter)>20000 or (job["status"]!="draft" and draft_letter is None):
        raise ValueError("Save the reviewed cover letter as a draft first")
    with entry["_path"].open("rb") as f:
        pdf = f.read(MAX_PDF+1)
    if len(pdf)>MAX_PDF or not pdf.startswith(b"%PDF-"):
        raise ValueError("Invalid PDF or exceeds 15 MB")
    subject = ("Application: " if entry["language"]=="en" else "Отклик: ") + " ".join(job["title"].split())
    metadata = {"job_id":job_id,"title":job["title"],"url":job["url"],"subject":subject,"letter":letter,
                "resume_id":resume_id,"filename":entry["filename"],"resume_sha256":hashlib.sha256(pdf).hexdigest(),
                "resume_language":entry["language"],"resume_track":entry["track"]}
    metadata["fingerprint"] = hashlib.sha256(json.dumps(metadata,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    return metadata,pdf


def archive(metadata,pdf):
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,"w",compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("resume.pdf",pdf)
        z.writestr("cover-letter.txt",metadata["letter"])
        z.writestr("vacancy.txt",metadata["title"]+"\n"+(metadata["url"] or "")+"\n"+metadata["subject"])
    return buf.getvalue()

def send_pack(db,config,root,job_id,resume_id,fingerprint,recipient,confirmed,*,draft_letter=None,expected_description_hash=None,expected_company=None,daily_limit=None,unique_recipient=False):
    """Send exactly the reviewed saved letter and PDF; record before SMTP."""
    from email.message import EmailMessage
    from email.utils import make_msgid
    from mail_adapter import credentials, deliver

    if not confirmed or not re.fullmatch(r"[^\s@,;<>]+@[^\s@,;<>]+\.[^\s@,;<>]+",recipient):
        raise ValueError("Confirm one verified employer email address")
    if job_id.startswith(("greenhouse:","lever:","ashby:")):
        raise ValueError("Apply via the official career board form")
    user,password = credentials()
    with db:
        db.execute("BEGIN IMMEDIATE")
        job=eligible_job(db,job_id)
        if expected_description_hash is not None and (hashlib.sha256((job["description"] or "").encode()).hexdigest()!=expected_description_hash or (job["company"] or "")!=expected_company):
            raise ValueError("Vacancy changed; review it again")
        if daily_limit is not None:
            used=db.execute("SELECT count(*) FROM email_outbox WHERE created_at>=datetime('now','-24 hours')").fetchone()[0]
            if used>=daily_limit:
                raise ValueError("Daily email attempt limit reached")
        if unique_recipient and db.execute("SELECT 1 FROM email_outbox WHERE lower(recipient)=lower(?) AND created_at>=datetime('now','-24 hours')",(recipient,)).fetchone():
            raise ValueError("An application to this address was already attempted in the last 24 hours")
        meta,pdf = prepare_pack(db,config,root,job_id,resume_id,draft_letter=draft_letter)
        if meta["fingerprint"] != fingerprint:
            raise ValueError("Package changed; review it again")
        msg = EmailMessage()
        msg["From"],msg["To"],msg["Subject"] = user,recipient,meta["subject"]
        msg["Message-ID"] = make_msgid()
        msg.set_content(meta["letter"])
        msg.add_attachment(pdf,maintype="application",subtype="pdf",filename=meta["filename"])
        if draft_letter is not None and (job["status"]!="draft" or not (job["letter"] or "").strip()):
            db.execute("UPDATE jobs SET status='draft',letter=? WHERE id=?",(meta["letter"],job_id))
            db.execute("INSERT INTO history(job_id,status,note) VALUES (?,'draft','Письмо подтверждено в групповой очереди')",(job_id,))
        db.execute("INSERT INTO email_outbox(job_id,recipient,message_id,state) VALUES (?,?,?,'pending')",
                   (job_id,recipient,str(msg["Message-ID"])))
    try:
        deliver(msg,password)
    except Exception:
        with db:
            db.execute("UPDATE email_outbox SET state='uncertain' WHERE job_id=?",(job_id,))
        return {"state":"uncertain","message":"SMTP outcome unknown; inspect Sent mail before any further action."}
    with db:
        db.execute("UPDATE email_outbox SET state='accepted' WHERE job_id=?",(job_id,))
        db.execute("UPDATE jobs SET status='applied' WHERE id=? AND status IN ('new','review','draft')",(job_id,))
        db.execute("INSERT INTO history(job_id,status,note) VALUES (?,'applied',?)",
                   (job_id,"SMTP принял письмо: "+str(msg["Message-ID"])))
    return {"state":"accepted","message":"SMTP accepted the message; delivery or reading is not confirmed."}
