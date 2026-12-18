"""Local application tracking; incoming mail never changes status without review."""
import email
import hashlib
import json
import re
from email import policy
from email.utils import parseaddr
from mail_adapter import extract_jobs, read_gmail

TRACKED = ("applied", "rejected", "interview", "offer")
REASONS = ("experience", "skills", "salary", "location", "language", "position_closed", "other", "not_stated")


def ensure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS reply_inbox (
        id TEXT PRIMARY KEY, subject TEXT NOT NULL, sender TEXT NOT NULL,
        excerpt TEXT NOT NULL, suggested_job_id TEXT, received_at TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'pending', job_id TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS reply_review_events (
        reply_id TEXT PRIMARY KEY, history_id INTEGER NOT NULL, reason TEXT,
        reviewed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS reply_match_basis (
        reply_id TEXT PRIMARY KEY, basis TEXT NOT NULL
    )""")
    db.commit()


def applications(db):
    ensure(db)
    return [dict(row) for row in db.execute("""
        SELECT j.id,j.title,j.company,j.url,j.track,j.status,
          (SELECT min(h.created_at) FROM history h WHERE h.job_id=j.id AND h.status='applied' AND NOT EXISTS (SELECT 1 FROM reply_review_events e WHERE e.history_id=h.id)) AS applied_at,
          (SELECT max(h.created_at) FROM history h WHERE h.job_id=j.id AND h.status IN ('applied','rejected','interview','offer')) AS last_event_at,
          (SELECT h.note FROM history h WHERE h.job_id=j.id ORDER BY h.id DESC LIMIT 1) AS last_note
        FROM jobs j WHERE j.status IN ('applied','rejected','interview','offer')
        ORDER BY last_event_at DESC,j.id
    """)]


def match_title_company(reply, jobs):
    # A textual match is weaker than an actual link or a reply-to message ID.
    text = re.sub(r"\s+", " ", reply["subject"]+" "+reply["excerpt"]).casefold()
    matches = []
    for job in jobs:
        title = re.sub(r"\s+", " ", job["title"] or "").strip().casefold()
        company = re.sub(r"\s+", " ", job["company"] or "").strip().casefold()
        if len(title)>=8 and len(company)>=5 and title!=company and title in text and company in text:
            matches.append(job["id"])
    return matches[0] if len(matches)==1 else None


def replies(db):
    from reply_ai import ensure as ensure_ai
    import reply_drafts
    ensure(db)
    ensure_ai(db)
    reply_drafts.ensure(db)
    jobs=applications(db)
    known={job["id"] for job in jobs}
    result=[]
    for row in db.execute("""SELECT i.*,a.result AS ai_result,a.model AS ai_model,m.basis AS match_basis
        FROM reply_inbox i LEFT JOIN reply_ai a ON i.id=a.reply_id
        LEFT JOIN reply_match_basis m ON i.id=m.reply_id
        WHERE i.state='pending' ORDER BY i.created_at DESC,i.id LIMIT 200"""):
        item=dict(row)
        ai=item.pop("ai_result")
        item["classification"]=json.loads(ai) if ai else None
        item["draft"]=reply_drafts.lookup(db,item["id"])
        if item["suggested_job_id"] in known:
            item["match_basis"]=item["match_basis"] or "vacancy_link"
        else:
            item["suggested_job_id"]=None
            if item["match_basis"]!="conflict":
                item["suggested_job_id"]=match_title_company(item,jobs)
                item["match_basis"]="title_company" if item["suggested_job_id"] else None
        result.append(item)
    return result


def import_reply(db, raw):
    """Only user-selected employer messages; no network, no attachments or AI."""
    if len(raw) > 2_000_000:
        raise ValueError("Mail too large")
    ensure(db)
    msg = email.message_from_bytes(raw, policy=policy.default)
    ident = hashlib.sha256(raw).hexdigest()
    subject = str(msg.get("Subject") or "(Без темы)")[:300]
    sender = parseaddr(str(msg.get("From") or ""))[1][:320]
    body = msg.get_body(preferencelist=("plain",))
    excerpt = ""
    if body is not None and body.get_content_disposition() != "attachment":
        content = body.get_content()
        if isinstance(content,str):
            excerpt = re.sub(r"\s+", " ", content).strip()[:1000]
    # Exact direct vacancy links and RFC reply headers are independent evidence.
    links = {job["id"] for job in extract_jobs(raw)}
    known = {row[0] for row in db.execute("SELECT id FROM jobs WHERE status IN ('applied','rejected','interview','offer')")}
    link_matches=links & known
    refs=set(re.findall(r"<[^<>\s]{1,250}>",str(msg.get("In-Reply-To") or "")+" "+str(msg.get("References") or "")))
    thread_matches={row[0] for row in db.execute("SELECT job_id,message_id FROM email_outbox WHERE state='accepted'") if row[0] in known and row[1] in refs}
    combined=link_matches|thread_matches
    suggested=next(iter(combined)) if len(combined)==1 else None
    basis=("thread" if suggested in thread_matches else "vacancy_link") if suggested else ("conflict" if len(combined)>1 else "none")
    with db:
        cursor = db.execute("""INSERT OR IGNORE INTO reply_inbox
            (id,subject,sender,excerpt,suggested_job_id,received_at) VALUES (?,?,?,?,?,?)""",
            (ident,subject,sender,excerpt,suggested,str(msg.get("Date") or "")[:100]))
        if cursor.rowcount == 1:
            db.execute("INSERT INTO reply_match_basis(reply_id,basis) VALUES (?,?)",(ident,basis))
    return {"added":int(cursor.rowcount==1),"duplicates":int(cursor.rowcount==0)}


def sync_replies(db,label,limit=30):
    report={"source":"Employer replies","messages":0,"added":0,"duplicates":0,"errors":[]}
    for raw in read_gmail(label,limit):
        report["messages"]+=1
        try:
            result=import_reply(db,raw)
            for k in ("added","duplicates"):
                report[k]+=result[k]
        except (ValueError,TypeError,LookupError) as exc:
            report["errors"].append({"error":type(exc).__name__})
    return report


def resolve(db, ident, job_id, status, note, confirmed, dismiss=False, reason=None):
    ensure(db)
    with db:
        db.execute("BEGIN IMMEDIATE")
        row=db.execute("SELECT * FROM reply_inbox WHERE id=?",(ident,)).fetchone()
        if row is None:
            raise LookupError("Reply not found")
        if row["state"]!="pending":
            raise ValueError("Reply already reviewed")
        if dismiss:
            db.execute("UPDATE reply_inbox SET state='dismissed' WHERE id=?",(ident,))
            return
        if not confirmed or not note.strip() or status not in TRACKED or not job_id:
            raise ValueError("Confirm the job, status and source note")
        job=db.execute("SELECT status FROM jobs WHERE id=?",(job_id,)).fetchone()
        if job is None or job["status"] not in TRACKED:
            raise ValueError("Only confirmed applications can be linked")
        if reason is not None and (status != "rejected" or reason not in REASONS):
            raise ValueError("Invalid rejection reason")
        db.execute("UPDATE jobs SET status=? WHERE id=?",(status,job_id))
        event = db.execute("INSERT INTO history(job_id,status,note) VALUES (?,?,?)",(job_id,status,note.strip()))
        db.execute("INSERT INTO reply_review_events(reply_id,history_id,reason) VALUES (?,?,?)", (ident,event.lastrowid,reason))
        db.execute("UPDATE reply_inbox SET state='reviewed',job_id=? WHERE id=?",(job_id,ident))
