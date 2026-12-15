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
    return "en" if job["id"].startswith(("jobicy:","wwr:")) else "ru"


def catalog(config, root, job):
    base = (Path(root)/"resumes.local").resolve()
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
        available = path.is_file() and 0 < path.stat().st_size <= MAX_PDF
        result.append({"id":ident,"label":str(entry.get("label") or ident)[:120],
                       "filename":name,"track":track,"language":lang,"available":available,
                       "recommended":available and track==job["track"] and lang==language(job),
                       "_path":path})
    return result


def eligible_job(db, job_id):
    row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if row is None:
        raise LookupError("Vacancy not found")
    if row["status"] not in ACTIVE or db.execute("SELECT 1 FROM email_outbox WHERE job_id=?",(job_id,)).fetchone():
        raise ValueError("Application already submitted or has an outbox attempt")
    return dict(row)


def overview(db, config, root, job_id):
    job = eligible_job(db,job_id)
    resumes = catalog(config,root,job)
    profile = config.get("tracks",{}).get(job["track"],{})
    verified = [s for s in (profile.get("verified_skills") or []) if isinstance(s,str) and s.strip()]
    return {"job_id":job_id,"title":job["title"],"track":job["track"],"language":language(job),
            "resumes":[{k:v for k,v in entry.items() if k!="_path"} for entry in resumes],
            "letter_saved":bool((job["letter"] or "").strip()),
            "relevant_verified_skills":terms(job["title"]+" "+(job["description"] or ""),verified)}


def prepare_pack(db, config, root, job_id, resume_id):
    job = eligible_job(db,job_id)
    entry = next((e for e in catalog(config,root,job) if e["id"]==resume_id),None)
    if entry is None or not entry["available"]:
        raise ValueError("Select an available local resume")
    letter = (job["letter"] or "").strip()
    if not letter or job["status"]!="draft":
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
