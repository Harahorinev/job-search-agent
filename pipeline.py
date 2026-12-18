"""Local pipeline. Scheduling is opt-in and stops with the API process."""
import json
import hashlib
import time
from contextlib import closing
from threading import Event, Lock, Thread

from agent import connect
from eligibility import exclusion
from ai_batch import prepare
from sources import sync_jobicy, sync_gmail


def ensure_tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS queue_snapshot (
        id INTEGER PRIMARY KEY CHECK(id=1), report TEXT NOT NULL, updated REAL NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS pipeline_runs (
        id INTEGER PRIMARY KEY, started REAL NOT NULL, finished REAL,
        state TEXT NOT NULL, report TEXT NOT NULL DEFAULT '{}'
    )""")
    db.commit()


def load_settings(db):
    db.execute("CREATE TABLE IF NOT EXISTS scheduler_settings (id INTEGER PRIMARY KEY CHECK(id=1), settings TEXT NOT NULL)")
    row = db.execute("SELECT settings FROM scheduler_settings WHERE id=1").fetchone()
    db.commit()
    return json.loads(row[0]) if row else None


def save_settings(db, settings):
    db.execute("CREATE TABLE IF NOT EXISTS scheduler_settings (id INTEGER PRIMARY KEY CHECK(id=1), settings TEXT NOT NULL)")
    with db:
        db.execute("INSERT INTO scheduler_settings(id,settings) VALUES (1,?) ON CONFLICT(id) DO UPDATE SET settings=excluded.settings",
                   (json.dumps(settings,ensure_ascii=False),))


def save_queue(db, report):
    ensure_tables(db)
    with db:
        db.execute("""INSERT INTO queue_snapshot VALUES (1,?,?)
            ON CONFLICT(id) DO UPDATE SET report=excluded.report,updated=excluded.updated""",
            (json.dumps(report,ensure_ascii=False),time.time()))


def read_queue(db, config=None):
    ensure_tables(db)
    row = db.execute("SELECT report,updated FROM queue_snapshot WHERE id=1").fetchone()
    if not row:
        return {"queue":[],"errors":[],"assessed":0,"cache_hits":0,"updated_at":None}
    result = json.loads(row[0])
    from candidate_mode import enabled, fingerprint
    if enabled(config or {}) and result.get("profile_fingerprint")!=fingerprint(config):
        return {"queue":[],"errors":[],"assessed":0,"cache_hits":0,"updated_at":None,"profile_changed":True}
    active = []
    for candidate in result["queue"]:
        job = db.execute("""SELECT * FROM jobs WHERE id=?
            AND status IN ('new','review','draft')
            AND NOT EXISTS (SELECT 1 FROM email_outbox o WHERE o.job_id=jobs.id)""",
            (candidate["id"],)).fetchone()
        if job is None or job["title"] != candidate["title"] or job["url"] != candidate["url"] or job["track"] != candidate["track"] or exclusion(dict(job), config or {}):
            continue
        if candidate.get("description_hash") and candidate["description_hash"] != hashlib.sha256((job["description"] or "").encode()).hexdigest():
            continue
        if not candidate.get("description_hash") and any(marker in (job["description"] or "") for marker in ("Описание уточнено пользователем:\n","Описание получено из публичной карточки:\n")):
            continue
        if str(job["id"]).startswith("habr:") and not any(marker in (job["description"] or "") for marker in ("Описание уточнено пользователем:\n","Описание получено из публичной карточки:\n")):
            continue
        if job["letter"]:
            candidate = {**candidate,"letter":job["letter"],"letter_source":"existing"}
        active.append(candidate)
    needs_details = []
    for lead in result.get("needs_details", []):
        job = db.execute("SELECT * FROM jobs WHERE id=? AND status IN ('new','review','draft') AND NOT EXISTS (SELECT 1 FROM email_outbox WHERE job_id=jobs.id)", (lead["id"],)).fetchone()
        if job and (not (job["description"] or "").strip() or (job["id"].startswith("habr:") and not any(marker in (job["description"] or "") for marker in ("Описание уточнено пользователем:\n","Описание получено из публичной карточки:\n")))) and not exclusion(dict(job),config or {}):
            needs_details.append(lead)
    # Near matches are review-only. Never create drafts or change status for them.
    near_matches = []
    threshold = result.get("min_score",70)
    for assessment in result.get("assessments",[]):
        if not 60 <= assessment["score"] < threshold:
            continue
        job = db.execute("SELECT * FROM jobs WHERE id=? AND status IN ('new','review','draft') AND NOT EXISTS (SELECT 1 FROM email_outbox o WHERE o.job_id=jobs.id)",(assessment["id"],)).fetchone()
        if not job or job["track"] != assessment["track"] or job["title"] != assessment["title"] or exclusion(dict(job),config or {}):
            continue
        if assessment.get("description_hash") and assessment["description_hash"] != hashlib.sha256((job["description"] or "").encode()).hexdigest():
            continue
        if not assessment.get("description_hash") and assessment.get("description_length") != len(job["description"] or ""):
            continue
        near_matches.append({**assessment,"url":job["url"],"company":job["company"]})
    near_matches.sort(key=lambda a:(-a["score"],a["id"]))
    return {**result,"queue":active,"needs_details":needs_details,"near_matches":near_matches,"updated_at":row[1]}


def recent_runs(db):
    ensure_tables(db)
    return [{**dict(row),"report":json.loads(row["report"])} for row in
            db.execute("SELECT * FROM pipeline_runs ORDER BY id DESC LIMIT 20")]


def run_cycle(db, cfg, model, options, stop_requested=None):
    ensure_tables(db)
    with db:
        run_id = db.execute("INSERT INTO pipeline_runs(started,state) VALUES (?,'running')",(time.time(),)).lastrowid
    report = {"sources":{},"errors":[]}
    def step(name, action):
        if stop_requested is not None and stop_requested():
            report["stopped"] = True
            return
        try:
            result = action()
            report["sources"][name] = result
            if result.get("errors"):
                report["errors"].append({"stage":name,"error":"PartialFailure"})
        except Exception as exc:
            db.rollback()
            report["errors"].append({"stage":name,"error":type(exc).__name__})
    try:
        if options.get("jobicy"):
            step("jobicy",lambda:sync_jobicy(db,cfg))
        if options.get("gmail_label"):
            step("gmail",lambda:sync_gmail(db,cfg,options["gmail_label"]))
        if options.get("replies_label"):
            from tracker import sync_replies
            step("replies", lambda:sync_replies(db,options["replies_label"]))
        if options.get("classify_replies"):
            from reply_ai import classify_pending
            step("reply_ai",lambda:classify_pending(db,model,limit=10,stop_requested=stop_requested))
        if options.get("prepare_reply_drafts"):
            from reply_drafts import prepare_pending
            step("reply_drafts",lambda:prepare_pending(db,limit=10,stop_requested=stop_requested))
        if options.get("habr"): 
            from habr_source import sync_habr
            step("habr",lambda:sync_habr(db,cfg))
        if options.get("trudvsem"):
            from trudvsem_source import sync_trudvsem
            step("trudvsem",lambda:sync_trudvsem(db,cfg))
        from candidate_mode import enabled
        if options.get("wwr") and not enabled(cfg):
            from wwr_source import sync_wwr
            step("wwr",lambda:sync_wwr(db,cfg))
        if options.get("career_boards"):
            from career_boards import sync_career_boards
            step("career_boards",lambda:sync_career_boards(db,cfg,stop_requested))
        if options.get("habr_details"):
            from habr_details import sync_details
            step("habr_details",lambda:sync_details(db,cfg,options.get("habr_details_limit",5)))
        try:
            kwargs = {"stop_requested":stop_requested} if stop_requested is not None else {}
            result = prepare(db,cfg,model,options["limit"],options["min_score"],options["per_track"],False,**kwargs)
            if result.get("stopped"):
                report["stopped"] = True
            else:
                save_queue(db,result)
            report["ai"] = {k:result[k] for k in ("assessed","cache_hits","errors")}
            report["ai"]["queued"] = len(result["queue"])
            report["ai"]["prefiltered"] = result.get("prefiltered", {})
            report["ai"]["remaining"] = result.get("remaining", 0)
            report["ai"]["new_attempts"] = result.get("new_attempts", 0)
            report["ai"]["needs_details"] = len(result.get("needs_details", []))
            report["ai"]["metadata_repaired"] = result.get("metadata_repaired", 0)
            if result["errors"]:
                report["errors"].append({"stage":"ai","error":"PartialFailure"})
        except Exception as exc:
            db.rollback()
            report["errors"].append({"stage":"ai","error":type(exc).__name__})
    finally:
        with db:
            db.execute("UPDATE pipeline_runs SET finished=?,state=?,report=? WHERE id=?",
                (time.time(),"stopped" if report.get("stopped") else "partial" if report["errors"] else "success",
                 json.dumps(report,ensure_ascii=False),run_id))
    return report


class Scheduler:
    def __init__(self, db_path, config, model, batch_lock):
        self.db_path, self.config, self.model, self.batch_lock = db_path,config,model,batch_lock
        self.guard = Lock()
        self.stop_event = Event()
        self.thread = None
        self.options = None
        self.running_cycle = False
        self.next_at = None
        self.error = None

    def status(self):
        with self.guard:
            active = self.thread is not None and self.thread.is_alive()
            return {"active":active,"stopping":active and self.stop_event.is_set(),
                    "running_cycle":self.running_cycle,"next_at":self.next_at,
                    "options":self.options,"error":self.error}

    def start(self, options, once=False):
        with self.guard:
            if self.thread is not None and self.thread.is_alive():
                return False
            self.stop_event.clear()
            self.options = dict(options)
            self.error = None
            self.next_at = None
            self.thread = Thread(target=self._loop,args=(dict(options),once),daemon=True)
            self.thread.start()
            return True

    def stop(self):
        with self.guard:
            self.stop_event.set()
            self.next_at = None

    def _loop(self, options, once):
        try:
            while not self.stop_event.is_set():
                if self.batch_lock.acquire(blocking=False):
                    with self.guard:
                        self.running_cycle = True
                        self.next_at = None
                    try:
                        cfg = self.config()
                        with closing(connect(self.db_path)) as db:
                            run_cycle(db,cfg,self.model,options,self.stop_event.is_set)
                    except Exception as exc:
                        with self.guard:
                            self.error = type(exc).__name__
                    finally:
                        self.batch_lock.release()
                        with self.guard:
                            self.running_cycle = False
                else:
                    with self.guard:
                        self.error = "AI processing already running; cycle skipped"
                if once or self.stop_event.is_set():
                    break
                delay = options["interval_minutes"]*60
                with self.guard:
                    self.next_at = time.time()+delay
                self.stop_event.wait(delay)
        finally:
            with self.guard:
                self.next_at = None
                self.running_cycle = False
