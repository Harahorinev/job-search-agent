"""Local application-cohort statistics; dates are recording times, not inferred dates."""
from collections import defaultdict, Counter
from datetime import datetime, timedelta, timezone
from statistics import median
from tracker import ensure, REASONS

OUTCOMES = {"rejected", "interview", "offer"}


def parse_time(value):
    try:
        dt = datetime.fromisoformat(value)
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def aggregate(rows):
    n = len(rows)
    count = lambda key: sum(bool(r[key]) for r in rows)
    lags = [r["lag_hours"] for r in rows if r["lag_hours"] is not None]
    result = {"applications": n, "responses": count("responded"), "interviews": count("interview"),
              "rejections": count("rejected"), "offers": count("offer"),
              "without_recorded_response": n-count("responded"), "unknown_applied_date": count("unknown_date"),
              "median_recorded_response_hours": round(median(lags),1) if lags else None,
              "timed_responses": len(lags)}
    for key in ("responses","interviews","rejections","offers"):
        result[key+"_pct"] = round(100*result[key]/n,1) if n else None
    return result


def report(db, days=0, now=None):
    ensure(db)
    now = now or datetime.now(timezone.utc)
    jobs = [dict(r) for r in db.execute("SELECT id,track,status FROM jobs WHERE status IN ('applied','rejected','interview','offer')")]
    history = defaultdict(list)
    for r in db.execute("""SELECT h.id,h.job_id,h.status,h.created_at FROM history h
        JOIN jobs j ON j.id=h.job_id WHERE j.status IN ('applied','rejected','interview','offer')
        AND h.status IN ('applied','rejected','interview','offer') ORDER BY h.id"""):
        history[r["job_id"]].append(dict(r))
    reviewed = defaultdict(list)
    for r in db.execute("""SELECT i.job_id,e.reviewed_at,h.status,e.reason FROM reply_inbox i
        LEFT JOIN reply_review_events e ON i.id=e.reply_id LEFT JOIN history h ON h.id=e.history_id
        WHERE i.state='reviewed' ORDER BY e.reviewed_at,e.history_id"""):
        reviewed[r["job_id"]].append(dict(r))
    reply_history = {r[0] for r in db.execute("SELECT history_id FROM reply_review_events")}
    rows = []
    undated = 0
    for job in jobs:
        events = history[job["id"]]
        replies = reviewed[job["id"]]
        dates = [parse_time(e["created_at"]) for e in events if e["status"]=="applied" and e["id"] not in reply_history]
        dates = [d for d in dates if d is not None and d <= now]
        # A reviewed informational reply is not a new submission.
        first = min(dates) if dates else None
        if first is None:
            undated += 1
        if days and (first is None or first < now-timedelta(days=days)):
            continue
        statuses = {job["status"]} | {e["status"] for e in events}
        responded = bool(statuses & OUTCOMES or replies)
        response_times = [parse_time(e["created_at"]) for e in events if e["status"] in OUTCOMES]
        response_times += [parse_time(r["reviewed_at"]) for r in replies]
        # Do not silently skip an earlier out-of-order response to produce a plausible duration.
        valid = [d for d in response_times if d is not None]
        first_response = min(valid) if valid else None
        lag = (first_response-first).total_seconds()/3600 if first and first_response and first <= first_response <= now else None
        reason = next((r["reason"] for r in reversed(replies) if r["status"]=="rejected"),None)
        rows.append({"track":job["track"] or "unknown","source":job["id"].partition(":")[0] if ":" in job["id"] else "unknown",
                     "responded":responded,"interview":"interview" in statuses,"rejected":"rejected" in statuses,
                     "offer":"offer" in statuses,"unknown_date":first is None,"lag_hours":lag,
                     "reason":reason if reason in REASONS else "not_stated"})
    def groups(key):
        return [{"key":k,**aggregate([r for r in rows if r[key]==k])} for k in sorted({r[key] for r in rows})]
    reasons = Counter(r["reason"] for r in rows if r["rejected"])
    return {"days":days,"total":aggregate(rows),"by_track":groups("track"),"by_source":groups("source"),
            "rejection_reasons":dict(reasons),"undated_excluded":undated if days else 0}
