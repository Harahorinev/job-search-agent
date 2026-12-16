"""Read-only source effectiveness report. Never infer hiring success from imported volume."""
from collections import defaultdict
import hashlib
from eligibility import exclusion
from pipeline import read_queue, recent_runs
from analytics import report as application_report
from outgoing import limits, preview as outgoing_preview

SOURCES=("hh","getmatch","habr","trudvsem","jobicy","wwr","greenhouse","lever","ashby")
ACTIVE=("new","review","draft")


def source_of(ident):
    return ident.partition(":")[0] if ":" in ident else "unknown"


def details_missing(job):
    desc=(job["description"] or "").strip()
    return not desc or (job["id"].startswith("habr:") and not any(
        marker in desc for marker in ("Описание уточнено пользователем:", "Описание получено из публичной карточки:")))


def report(db,config,root=None):
    queue=read_queue(db,config)
    minimum=queue.get("min_score",70)
    outgoing_min=limits(config)["min_score"]
    counts=defaultdict(lambda:{"stored":0,"active":0,"excluded":0,"needs_details":0,
        "eligible":0,"assessed":0,"above_threshold":0,"above_outgoing_threshold":0,"queued":0,
        "frontend_above_threshold":0,"ai_above_threshold":0,"email_ready":0,"applications":0,"responses":0,"interviews":0,"offers":0})
    for s in SOURCES:
        counts[s]
    jobs={r["id"]:dict(r) for r in db.execute("SELECT * FROM jobs")}
    attempts={r[0] for r in db.execute("SELECT job_id FROM email_outbox")}
    eligible={}
    for ident,job in jobs.items():
        group=counts[source_of(ident)]
        group["stored"]+=1
        if job["status"] not in ACTIVE or ident in attempts:
            continue
        group["active"]+=1
        if exclusion(job,config):
            group["excluded"]+=1
        elif details_missing(job):
            group["needs_details"]+=1
        elif job["track"] in ("frontend","ai"):
            group["eligible"]+=1
            eligible[ident]=job
    assessed=set()
    for entry in queue.get("assessments",[]):
        ident=entry.get("id")
        job=eligible.get(ident)
        if not job or ident in assessed or entry.get("title")!=job["title"] or entry.get("track")!=job["track"] or entry.get("url")!=job["url"]:
            continue
        # Older reports without content fingerprints are not comparable.
        if entry.get("description_hash")!=hashlib.sha256((job["description"] or "").encode()).hexdigest():
            continue
        score=entry.get("score")
        if type(score) is not int or not 0<=score<=100:
            continue
        assessed.add(ident)
        group=counts[source_of(ident)]
        group["assessed"]+=1
        if score>=minimum:
            group["above_threshold"]+=1
            group[job["track"]+"_above_threshold"]+=1
        if score>=outgoing_min:
            group["above_outgoing_threshold"]+=1
    queued=set()
    for entry in queue.get("queue",[]):
        ident=entry["id"]
        if ident in eligible and ident not in queued:
            queued.add(ident)
            counts[source_of(ident)]["queued"]+=1
    email_ready_available=False
    if root is not None:
        try:
            outgoing=outgoing_preview(db,config,root)
            for item in outgoing["items"]:
                counts[source_of(item["id"])]["email_ready"]+=1
            email_ready_available=True
        except (ValueError,OSError):
            pass
    for row in application_report(db,0)["by_source"]:
        for name in ("applications","responses","interviews","offers"):
            counts[row["key"]][name]=row[name]
    # Import counters refer to returned records/messages, not distinct vacancies.
    # Do not apportion combined Gmail or ATS runs among individual sources.
    stages=defaultdict(lambda:{"runs":0,"received":0,"received_runs":0,"added":0,"duplicates":0,"errors":0})
    for run in recent_runs(db):
        for name,data in run["report"].get("sources",{}).items():
            if name in ("replies","reply_ai","reply_drafts","habr_details") or data.get("cooldown"):
                continue
            group=stages[name]
            group["runs"]+=1
            if type(data.get("received")) is int:
                group["received"]+=data["received"]
                group["received_runs"]+=1
            for field in ("added","duplicates"):
                if type(data.get(field)) is int:
                    group[field]+=data[field]
            group["errors"]+=len(data.get("errors",[]))
    return {"updated_at":queue.get("updated_at"),"min_score":minimum,"outgoing_min_score":outgoing_min,
            "email_ready_available":email_ready_available,
            "sources":[{"source":s,**g} for s,g in sorted(counts.items())],
            "import_stages":[{"source":s,**g} for s,g in sorted(stages.items())]}
