"""Local application tracking; incoming mail never changes status without review."""
import email
import hashlib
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


def replies(db):
    ensure(db)
    return [dict(row) for row in db.execute(
        "SELECT * FROM reply_inbox WHERE state='pending' ORDER BY created_at DESC,id LIMIT 200")]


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
    # Link matching only: never infer a job from company/name or message wording.
    links = {job["id"] for job in extract_jobs(raw)}
    known = [row[0] for row in db.execute("SELECT id FROM jobs WHERE status IN ('applied','rejected','interview','offer')") if row[0] in links]
    suggested = known[0] if len(known)==1 else None
    with db:
        cursor = db.execute("""INSERT OR IGNORE INTO reply_inbox
            (id,subject,sender,excerpt,suggested_job_id,received_at) VALUES (?,?,?,?,?,?)""",
            (ident,subject,sender,excerpt,suggested,str(msg.get("Date") or "")[:100]))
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
