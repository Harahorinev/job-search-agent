"""Local API for the job search agent. Run on loopback only."""
import base64
import binascii
import json
import logging
import time
import os
import sqlite3
from contextlib import closing, asynccontextmanager
from pathlib import Path
from threading import Lock, Thread, Event
from uuid import uuid4
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Response
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from agent import connect, store
from mail_adapter import vacancy_ref, extract_jobs
from ai_batch import prepare
from sources import sync_jobicy, jobicy_status
from pipeline import Scheduler, save_queue, read_queue, recent_runs, load_settings, save_settings
from local_env import load_mail_env
import tracker
import reply_ai
import reply_drafts
import outgoing
import application_channels as channels
import habr_contacts
import source_quality
import leads
import application_pack as packs
from analytics import report as analytics_report

ROOT = Path(__file__).resolve().parent
Track = Literal["frontend", "ai", "unknown"]
Status = Literal["new", "review", "draft", "applied", "rejected", "interview", "offer", "skipped"]


class BatchRequest(BaseModel):
    limit: int = Field(default=30, ge=0, le=200)
    min_score: int = Field(default=70, ge=0, le=100)
    per_track: int = Field(default=10, ge=1, le=50)
    refresh: bool = False


class SchedulerInput(BatchRequest):
    interval_minutes: int = Field(default=180, ge=60, le=1440)
    jobicy: bool = True
    trudvsem: bool = False
    habr: bool = False
    wwr: bool = False
    career_boards: bool = False
    habr_details: bool = False
    habr_details_limit: int = Field(default=5, ge=1, le=5)
    gmail_label: str | None = Field(default=None, max_length=80)
    replies_label: str | None = Field(default=None, max_length=80)
    classify_replies: bool = False
    prepare_reply_drafts: bool = False
    once: bool = False


class VacancyInput(BaseModel):
    url: str = Field(max_length=2048)
    title: str = Field(min_length=1, max_length=300)
    company: str | None = Field(default=None, max_length=300)
    description: str | None = Field(default=None, max_length=30000)


class DescriptionInput(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    company: str | None = Field(default=None,max_length=300)
    salary_from: int | None = Field(default=None,ge=1,le=100000000)
    salary_to: int | None = Field(default=None,ge=1,le=100000000)
    gross: bool | None = None
    description: str = Field(min_length=30, max_length=28000)


class LetterInput(BaseModel):
    letter: str = Field(min_length=1, max_length=20000)


class StatusInput(BaseModel):
    status: Status
    note: str = Field(default="", max_length=2000)
    confirmed: bool = False


class ReplyDraftInput(BaseModel):
    language: Literal["ru","en"] = "ru"
    context: str = Field(default="",max_length=2000)
    preview: bool = False


class ReplyDraftSave(BaseModel):
    language: Literal["ru","en"] = "ru"
    body: str = Field(min_length=1,max_length=4000)


class ReplyResolution(BaseModel):
    job_id: str | None = Field(default=None, max_length=300)
    status: Status = "applied"
    note: str = Field(default="", max_length=2000)
    confirmed: bool = False
    dismiss: bool = False
    reason: str | None = Field(default=None, max_length=40)


class SendPackInput(BaseModel):
    resume_id: str = Field(min_length=1,max_length=60)
    fingerprint: str = Field(min_length=64,max_length=64)
    recipient: str = Field(min_length=3,max_length=320)
    confirmed: bool = False


class OutgoingSelection(BaseModel):
    id: str = Field(min_length=1,max_length=300)
    approval_token: str = Field(min_length=64,max_length=64)


class ChannelInput(BaseModel):
    kind: Literal["email","form"]
    target: str = Field(min_length=3,max_length=2048)
    source_url: str = Field(min_length=8,max_length=2048)
    evidence: str = Field(max_length=1000)
    confirmed: bool = False


class FormAppliedInput(BaseModel):
    token: str = Field(min_length=64,max_length=64)
    confirmed: bool = False


class OutgoingSend(BaseModel):
    selected: list[OutgoingSelection] = Field(min_length=1,max_length=5)
    confirmed: bool = False


class MailInput(BaseModel):
    eml_base64: str = Field(min_length=1, max_length=2_800_000)


def create_app(db_path=None, config_path=None, model="qwen3.5:9b"):
    db_path = Path(db_path or os.environ.get("JOB_AGENT_DB", ROOT / "jobs.sqlite3"))
    config_path = Path(config_path or os.environ.get("JOB_AGENT_CONFIG", ROOT / "config.local.json"))
    batch_lock = Lock()
    scheduler_settings_lock = Lock()
    task_lock = Lock()
    task_stop = Event()
    task = {"id": None, "state": "idle", "progress": None, "error": None,
            "started_at": None, "finished_at": None}

    def task_status():
        with task_lock:
            return {**task, "busy": batch_lock.locked(), "stopping": task["state"] == "running" and task_stop.is_set()}

    def run_ai_task(cfg, data):
        def progress(value):
            with task_lock:
                task["progress"] = value
        try:
            with closing(connect(db_path)) as db:
                result = prepare(db, cfg, model, data.limit, data.min_score, data.per_track,
                                 data.refresh, progress=progress, stop_requested=task_stop.is_set)
                if not result.get("stopped"):
                    save_queue(db, result)
            with task_lock:
                task.update(state="stopped" if result.get("stopped") else "success", finished_at=time.time())
        except Exception as exc:
            logging.getLogger(__name__).exception("AI background task failed")
            with task_lock:
                task.update(state="error", error=type(exc).__name__, finished_at=time.time())
        finally:
            batch_lock.release()

    def config():
        try:
            from candidate_mode import validate
            return validate(json.loads(config_path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            raise HTTPException(503, "Configure config.local.json first")

    scheduler = Scheduler(db_path, config, model, batch_lock)

    @asynccontextmanager
    async def lifespan(app):
        load_mail_env(config_path.parent / ".env")
        yield
        scheduler.stop()

    app = FastAPI(title="Job Search Agent", version="0.4.0", lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.get("/api/scheduler")
    def scheduler_status():
        return scheduler.status()

    def validated_options(data):
        import re
        cfg = config()
        if data.habr_details and cfg.get("habr_public_details_allowed") is not True:
            raise HTTPException(422, "Загрузка карточек Хабра не разрешена в config.local.json")
        if data.career_boards:
            from career_boards import boards
            try:
                boards(cfg)
            except ValueError as exc:
                raise HTTPException(422,str(exc))
        options = data.model_dump(exclude={"once","refresh"})
        from candidate_mode import enabled
        if enabled(cfg):
            options["wwr"]=False
        for key in ("gmail_label","replies_label"):
            value = (options[key] or "").strip()
            if value and not re.fullmatch(r"[A-Za-z0-9_ /-]{1,80}",value):
                raise HTTPException(422,"Используйте имя ярлыка латиницей")
            options[key] = value or None
        if options["replies_label"] and options["replies_label"].casefold() == (options["gmail_label"] or "").casefold():
            raise HTTPException(422, "Используйте разные ярлыки для вакансий и ответов")
        return options

    @app.get("/api/scheduler/settings")
    def scheduler_settings():
        with closing(connect(db_path)) as db:
            saved = load_settings(db)
        default = SchedulerInput(limit=0,per_track=3).model_dump(exclude={"once","refresh"})
        return {"settings":saved if saved is not None else default,"saved":saved is not None}

    @app.post("/api/scheduler/settings")
    def scheduler_save(data: SchedulerInput):
        options = validated_options(data)
        with scheduler_settings_lock:
            if scheduler.status()["active"]:
                raise HTTPException(409,"Остановите планировщик перед изменением настроек")
            with closing(connect(db_path)) as db:
                save_settings(db,options)
        return {"settings":options,"saved":True}

    @app.post("/api/scheduler/start")
    def scheduler_start(data: SchedulerInput):
        options = validated_options(data)
        with scheduler_settings_lock:
            if scheduler.status()["active"]:
                raise HTTPException(409, "Планировщик уже запущен")
            with closing(connect(db_path)) as db:
                save_settings(db,options)
            if not scheduler.start(options, once=data.once):
                raise HTTPException(409, "Планировщик уже запущен")
        return scheduler.status()

    @app.post("/api/scheduler/stop")
    def scheduler_stop():
        scheduler.stop()
        return scheduler.status()

    @app.get("/api/scheduler/runs")
    def scheduler_runs():
        with closing(connect(db_path)) as db:
            return recent_runs(db)

    @app.get("/api/ai/queue")
    def saved_queue():
        with closing(connect(db_path)) as db:
            return read_queue(db, config() if config_path.is_file() else {})

    @app.get("/api/health")
    def health():
        return {"status": "ok", "model": model, "profile_configured": config_path.is_file()}

    @app.get("/api/jobs")
    def jobs(track: Track | None = None, status: Status | None = None,
             limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
        where, params = [], []
        for field, value in (("track", track), ("status", status)):
            if value is not None:
                where.append(field + "=?")
                params.append(value)
        clause = " WHERE " + " AND ".join(where) if where else ""
        with closing(connect(db_path)) as db:
            total = db.execute("SELECT count(*) FROM jobs" + clause, params).fetchone()[0]
            rows = db.execute("SELECT * FROM jobs" + clause + " ORDER BY score DESC, id LIMIT ? OFFSET ?",
                              params + [limit, offset]).fetchall()
            return {"items": [dict(row) for row in rows], "total": total, "limit": limit, "offset": offset}

    @app.get("/api/jobs/{job_id}")
    def job_detail(job_id: str):
        with closing(connect(db_path)) as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "Vacancy not found")
            return dict(row)

    @app.post("/api/jobs")
    def add_job(data: VacancyInput):
        ref = vacancy_ref(data.url)
        if not ref or not data.title.strip():
            raise HTTPException(422, "A direct HH or getmatch vacancy URL and title are required")
        cfg = config()
        job_id, canonical = ref
        with closing(connect(db_path)) as db, db:
            old = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            job = dict(old) if old else {}
            job.update(id=job_id, url=canonical, title=data.title.strip())
            for key in ("company", "description"):
                value = getattr(data, key)
                if value is not None:
                    job[key] = value
            store(db, job, cfg)
            return dict(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())

    @app.get("/api/leads")
    def lead_inbox(source: Literal["all","hh","getmatch","habr"]="all",offset: int=Query(0,ge=0),limit: int=Query(50,ge=1,le=100)):
        with closing(connect(db_path)) as db:
            return leads.inbox(db,config(),source,offset,limit)

    @app.get("/api/sources/quality")
    def source_quality_report():
        try:
            with closing(connect(db_path)) as db:
                return source_quality.report(db,config(),config_path.parent)
        except (ValueError,OSError) as exc:
            raise HTTPException(422,str(exc) if isinstance(exc,ValueError) else "Cannot read source report")

    @app.get("/api/outgoing")
    def outgoing_preview():
        try:
            with closing(connect(db_path)) as db:
                cfg=config()
                return {**outgoing.preview(db,cfg,config_path.parent),"forms":channels.forms(db,cfg,config_path.parent),"journal":outgoing.journal(db)}
        except (ValueError,OSError) as exc:
            raise HTTPException(422,str(exc) if isinstance(exc,ValueError) else "Cannot read local package")

    @app.post("/api/jobs/{job_id}/channel/discover")
    def discover_channel(job_id: str):
        if not batch_lock.acquire(blocking=False):
            raise HTTPException(409,"Дождитесь окончания AI-анализа или планировщика")
        try:
            with closing(connect(db_path)) as db:
                return habr_contacts.discover(db,config(),job_id)
        except LookupError:
            raise HTTPException(404,"Vacancy not found")
        except ValueError as exc:
            raise HTTPException(422,str(exc))
        except OSError:
            raise HTTPException(502,"Не удалось получить публичную страницу Хабр Карьеры; проверьте источник вручную")
        finally:
            batch_lock.release()

    @app.post("/api/jobs/{job_id}/channel")
    def save_channel(job_id: str,data: ChannelInput):
        if not batch_lock.acquire(blocking=False):
            raise HTTPException(409,"Дождитесь окончания AI-анализа или планировщика")
        try:
            with closing(connect(db_path)) as db:
                return channels.save(db,job_id,data.kind,data.target,data.source_url,data.evidence,data.confirmed)
        except LookupError:
            raise HTTPException(404,"Vacancy not found")
        except ValueError as exc:
            raise HTTPException(422,str(exc))
        finally:
            batch_lock.release()

    @app.get("/api/jobs/{job_id}/form/download")
    def download_form_package(job_id: str,token: str=Query(min_length=64,max_length=64)):
        try:
            cfg=config()
            with closing(connect(db_path)) as db:
                row=channels.form_package(db,cfg,config_path.parent,job_id,token)
                meta,pdf=packs.prepare_pack(db,cfg,config_path.parent,job_id,row["resume_id"],draft_letter=row["letter"])
                if meta["fingerprint"]!=row["fingerprint"]:
                    raise ValueError("Пакет изменился")
                return Response(packs.archive(meta,pdf),media_type="application/zip",headers={"Content-Disposition":"attachment; filename=application.zip","Cache-Control":"no-store"})
        except (ValueError,LookupError,OSError) as exc:
            raise HTTPException(409,"Пакет недоступен или изменился")

    @app.post("/api/jobs/{job_id}/form/applied")
    def form_applied(job_id: str,data: FormAppliedInput):
        if not batch_lock.acquire(blocking=False):
            raise HTTPException(409,"Дождитесь окончания AI-анализа или планировщика")
        try:
            with closing(connect(db_path)) as db:
                return channels.mark_applied(db,config(),config_path.parent,job_id,data.token,data.confirmed)
        except (ValueError,LookupError,OSError) as exc:
            raise HTTPException(409,str(exc) if isinstance(exc,ValueError) else "Пакет недоступен")
        finally:
            batch_lock.release()

    @app.post("/api/outgoing/send")
    def outgoing_send(data: OutgoingSend):
        cfg=config()
        if not batch_lock.acquire(blocking=False):
            raise HTTPException(409,"Дождитесь окончания AI-анализа или планировщика")
        try:
            with closing(connect(db_path)) as db:
                return outgoing.send_selected(db,cfg,config_path.parent,[s.model_dump() for s in data.selected],data.confirmed)
        except (ValueError,OSError,sqlite3.Error) as exc:
            raise HTTPException(409,str(exc) if isinstance(exc,ValueError) else "Cannot prepare outgoing group")
        finally:
            batch_lock.release()

    @app.get("/api/resumes")
    def resume_inventory():
        try:
            return packs.inventory(config(),config_path.parent)
        except (ValueError,OSError) as exc:
            raise HTTPException(422,str(exc) if isinstance(exc,ValueError) else "Cannot read local resumes")

    @app.get("/api/jobs/{job_id}/package")
    def package_overview(job_id: str, resume_id: str | None = Query(None,max_length=60)):
        cfg = config()
        try:
            with closing(connect(db_path)) as db:
                if resume_id is None:
                    return packs.overview(db,cfg,config_path.parent,job_id)
                metadata,_ = packs.prepare_pack(db,cfg,config_path.parent,job_id,resume_id)
                return metadata
        except LookupError:
            raise HTTPException(404,"Vacancy not found")
        except (ValueError,OSError) as exc:
            raise HTTPException(409,str(exc) if isinstance(exc,ValueError) else "Cannot read local resume")

    @app.get("/api/jobs/{job_id}/package/download")
    def package_download(job_id: str, resume_id: str = Query(max_length=60), fingerprint: str = Query(min_length=64,max_length=64)):
        cfg = config()
        try:
            with closing(connect(db_path)) as db:
                metadata,pdf = packs.prepare_pack(db,cfg,config_path.parent,job_id,resume_id)
                if metadata["fingerprint"] != fingerprint:
                    raise ValueError("Package changed; review it again")
                return Response(packs.archive(metadata,pdf),media_type="application/zip",
                                headers={"Content-Disposition":"attachment; filename=application.zip","Cache-Control":"no-store"})
        except LookupError:
            raise HTTPException(404,"Vacancy not found")
        except (ValueError,OSError) as exc:
            raise HTTPException(409,str(exc) if isinstance(exc,ValueError) else "Cannot read local resume")

    @app.post("/api/jobs/{job_id}/package/send")
    def package_send(job_id: str, data: SendPackInput):
        cfg = config()
        if not batch_lock.acquire(blocking=False):
            raise HTTPException(409,"Wait for the current batch or scheduler cycle")
        try:
            with closing(connect(db_path)) as db:
                return packs.send_pack(db,cfg,config_path.parent,job_id,data.resume_id,data.fingerprint,data.recipient.strip(),data.confirmed,daily_limit=outgoing.limits(cfg)["daily_limit"])
        except LookupError:
            raise HTTPException(404,"Vacancy not found")
        except (ValueError,OSError,sqlite3.IntegrityError) as exc:
            raise HTTPException(409,str(exc) if isinstance(exc,ValueError) else "Cannot prepare package or duplicate submission")
        finally:
            batch_lock.release()

    @app.post("/api/jobs/{job_id}/description")
    def update_description(job_id: str, data: DescriptionInput):
        description = data.description.strip()
        if len(description) < 30:
            raise HTTPException(422, "Добавьте полное описание вакансии")
        cfg = config()
        if not batch_lock.acquire(blocking=False):
            raise HTTPException(409, "Дождитесь завершения AI-анализа")
        try:
            with closing(connect(db_path)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
                if row is None:
                    raise HTTPException(404, "Vacancy not found")
                if row["status"] not in ("new","review","draft") or db.execute(
                    "SELECT 1 FROM email_outbox WHERE job_id=?", (job_id,)
                ).fetchone():
                    raise HTTPException(409, "Нельзя менять описание после попытки отклика")
                job = dict(row)
                if data.title is not None:
                    if not data.title.strip():
                        raise HTTPException(422, "Укажите название вакансии")
                    job["title"] = data.title.strip()
                if job["title"].startswith(("HH #", "getmatch #")):
                    raise HTTPException(422, "Укажите настоящее название вакансии")
                if data.company is not None and data.company.strip():
                    job["company"]=data.company.strip()
                if data.salary_from is not None or data.salary_to is not None:
                    if data.salary_from is not None and data.salary_to is not None and data.salary_from>data.salary_to:
                        raise HTTPException(422,"Минимальная зарплата не может превышать максимальную")
                    job.update(salary_from=data.salary_from,salary_to=data.salary_to,currency="RUR",gross=data.gross)
                prefix = ""
                if job_id.startswith("habr:"):
                    prefix = "\n".join(line for line in (job["description"] or "").splitlines()
                                       if line.startswith(("Источник: Хабр Карьера", "Заголовок RSS:", "Дата публикации:"))) + "\n"
                job["description"] = prefix + "Описание уточнено пользователем:\n" + description
                store(db, job, cfg)
                return dict(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
        finally:
            batch_lock.release()

    @app.post("/api/jobs/{job_id}/letter")
    def save_letter(job_id: str, data: LetterInput):
        letter = data.letter.strip()
        if not letter:
            raise HTTPException(422, "Письмо не может быть пустым")
        with closing(connect(db_path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "Vacancy not found")
            if row["status"] not in ("new", "review", "draft") or db.execute(
                "SELECT 1 FROM email_outbox WHERE job_id=?", (job_id,)
            ).fetchone():
                raise HTTPException(409, "Нельзя менять письмо после отклика или попытки отправки")
            db.execute("UPDATE jobs SET letter=?, status='draft' WHERE id=?", (letter, job_id))
            db.execute("INSERT INTO history(job_id,status,note) VALUES (?,'draft','Черновик сохранён пользователем')", (job_id,))
            return dict(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())

    @app.post("/api/jobs/{job_id}/status")
    def change_status(job_id: str, data: StatusInput):
        note = data.note.strip()
        if data.status in ("applied", "rejected", "interview", "offer") and (not data.confirmed or not note):
            raise HTTPException(422, "Нужно подтверждение и примечание об источнике статуса")
        with closing(connect(db_path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "Vacancy not found")
            if row["status"] in ("applied", "rejected", "interview", "offer") and data.status in ("new", "review", "draft", "skipped"):
                raise HTTPException(409, "Нельзя вернуть подтверждённый отклик в очередь")
            if data.status in ("new", "review", "draft") and db.execute(
                "SELECT 1 FROM email_outbox WHERE job_id=?", (job_id,)
            ).fetchone():
                raise HTTPException(409, "Сначала проверьте зарегистрированную попытку отправки")
            db.execute("UPDATE jobs SET status=? WHERE id=?", (data.status, job_id))
            db.execute("INSERT INTO history(job_id,status,note) VALUES (?,?,?)", (job_id, data.status, note))
            return dict(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())

    @app.get("/api/jobs/{job_id}/history")
    def history(job_id: str):
        with closing(connect(db_path)) as db:
            if not db.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone():
                raise HTTPException(404, "Vacancy not found")
            return [dict(row) for row in db.execute(
                "SELECT status,note,created_at FROM history WHERE job_id=? ORDER BY id DESC", (job_id,)
            )]

    @app.post("/api/import/mail")
    def import_mail(data: MailInput):
        cfg = config()
        try:
            raw = base64.b64decode(data.eml_base64, validate=True)
            if len(raw) > 2_000_000:
                raise ValueError("File too large")
            found = extract_jobs(raw)
        except (ValueError, binascii.Error, LookupError, TypeError):
            raise HTTPException(422, "Не удалось прочитать EML или файл слишком большой")
        counts={"added":0,"updated":0,"duplicates":0}
        with closing(connect(db_path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for job in found:
                counts[leads.import_lead(db,job,cfg)]+=1
        result={"found":len(found),"added":counts["added"],"duplicates":counts["duplicates"]}
        if counts["updated"]:
            result["updated"]=counts["updated"]
        return result

    @app.get("/api/sources/jobicy")
    def source_status():
        with closing(connect(db_path)) as db:
            return jobicy_status(db)

    @app.post("/api/sources/jobicy")
    def import_jobicy():
        cfg = config()
        try:
            with closing(connect(db_path)) as db:
                return sync_jobicy(db, cfg)
        except (OSError, ValueError, KeyError, sqlite3.Error):
            raise HTTPException(502, "Не удалось получить вакансии Jobicy. Повторите не раньше чем через час.")

    @app.get("/api/tracker/analytics")
    def tracker_analytics(days: int = Query(0)):
        if days not in (0, 7, 30, 90):
            raise HTTPException(422, "Choose 0, 7, 30 or 90 days")
        with closing(connect(db_path)) as db:
            return analytics_report(db, days)

    @app.get("/api/tracker")
    def tracker_status():
        with closing(connect(db_path)) as db:
            return {"applications": tracker.applications(db), "replies": tracker.replies(db), "reviewed_drafts": reply_drafts.reviewed(db)}

    @app.post("/api/tracker/import")
    def import_reply(data: MailInput):
        try:
            raw = base64.b64decode(data.eml_base64, validate=True)
            with closing(connect(db_path)) as db:
                return tracker.import_reply(db, raw)
        except (ValueError, binascii.Error, LookupError, TypeError):
            raise HTTPException(422, "Не удалось прочитать письмо")

    @app.post("/api/tracker/replies/{ident}/draft")
    def generate_reply_draft(ident: str, data: ReplyDraftInput):
        if not batch_lock.acquire(blocking=False):
            raise HTTPException(409,"Дождитесь окончания AI-анализа или планировщика")
        try:
            with closing(connect(db_path)) as db:
                draft,hit=reply_drafts.generate(db,ident,model,data.language,data.context,preview=data.preview)
                return {"draft":draft,"cache_hit":hit}
        except LookupError:
            raise HTTPException(404,"Письмо не найдено")
        except ValueError as exc:
            raise HTTPException(422,str(exc))
        finally:
            batch_lock.release()

    @app.post("/api/tracker/replies/{ident}/draft/save")
    def save_reply_draft(ident: str,data: ReplyDraftSave):
        try:
            with closing(connect(db_path)) as db:
                return {"draft":reply_drafts.save(db,ident,data.language,data.body)}
        except LookupError:
            raise HTTPException(404,"Письмо не найдено")
        except ValueError as exc:
            raise HTTPException(422,str(exc))

    @app.post("/api/tracker/replies/{ident}/classify")
    def classify_reply(ident: str):
        if not batch_lock.acquire(blocking=False):
            raise HTTPException(409,"Дождитесь окончания AI-анализа или планировщика")
        try:
            with closing(connect(db_path)) as db:
                result,hit = reply_ai.classify_one(db,ident,model)
                return {"classification":result,"cache_hit":hit}
        except LookupError:
            raise HTTPException(404,"Письмо не найдено или уже обработано")
        except reply_ai.ReplyAIError as exc:
            raise HTTPException(502,"Локальная AI-классификация: "+str(exc))
        except (ValueError,TypeError,KeyError,OSError) as exc:
            raise HTTPException(502,"Локальная AI-классификация не выполнена: "+type(exc).__name__)
        finally:
            batch_lock.release()

    @app.post("/api/tracker/replies/{ident}")
    def resolve_reply(ident: str, data: ReplyResolution):
        try:
            with closing(connect(db_path)) as db:
                tracker.resolve(db, ident, data.job_id, data.status, data.note, data.confirmed, data.dismiss, data.reason)
        except LookupError:
            raise HTTPException(404, "Письмо не найдено")
        except ValueError as exc:
            raise HTTPException(409, str(exc))
        return {"ok": True}

    @app.get("/api/stats")
    def stats():
        with closing(connect(db_path)) as db:
            rows = db.execute("SELECT track,status,count(*) AS count FROM jobs GROUP BY track,status ORDER BY track,status").fetchall()
            return {"total": sum(row["count"] for row in rows), "groups": [dict(row) for row in rows]}

    @app.get("/api/ai/task")
    def ai_task_status():
        return task_status()

    @app.post("/api/ai/task", status_code=202)
    def start_ai_task(data: BatchRequest):
        cfg = config()
        if not batch_lock.acquire(blocking=False):
            raise HTTPException(409, "AI processing already running")
        try:
            with task_lock:
                task_stop.clear()
                task.update(id=uuid4().hex, state="running", progress={"stage":"starting","title":None,
                            "assessed":0,"queued":0,"errors":0,"needs_details":0},
                            error=None, started_at=time.time(), finished_at=None)
            Thread(target=run_ai_task, args=(cfg, data), daemon=True).start()
        except Exception:
            with task_lock:
                task.update(state="error", error="WorkerStartError", finished_at=time.time())
            batch_lock.release()
            raise HTTPException(500, "Could not start AI task")
        return task_status()

    @app.post("/api/ai/task/stop")
    def stop_ai_task():
        with task_lock:
            if task["state"] == "running":
                task_stop.set()
        return task_status()

    @app.post("/api/ai/queue")
    def ai_queue(data: BatchRequest):
        cfg = config()
        if not batch_lock.acquire(blocking=False):
            raise HTTPException(409, "AI processing already running")
        try:
            with closing(connect(db_path)) as db:
                result = prepare(db, cfg, model, data.limit, data.min_score, data.per_track, data.refresh)
                save_queue(db, result)
                return result
        except (ValueError, KeyError, TypeError, sqlite3.Error):
            raise HTTPException(500, "AI queue failed; check local configuration and database")
        finally:
            batch_lock.release()

    return app


app = create_app()
