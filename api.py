"""Local API for the job search agent. Run on loopback only."""
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from threading import Lock
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from agent import connect, store
from mail_adapter import hh_id
from ai_batch import prepare

ROOT = Path(__file__).resolve().parent
Track = Literal["frontend", "ai", "unknown"]
Status = Literal["new", "review", "draft", "applied", "rejected", "interview", "offer", "skipped"]


class BatchRequest(BaseModel):
    limit: int = Field(default=30, ge=1, le=200)
    min_score: int = Field(default=70, ge=0, le=100)
    per_track: int = Field(default=10, ge=1, le=50)
    refresh: bool = False


class VacancyInput(BaseModel):
    url: str = Field(max_length=2048)
    title: str = Field(min_length=1, max_length=300)
    company: str | None = Field(default=None, max_length=300)
    description: str | None = Field(default=None, max_length=30000)


def create_app(db_path=None, config_path=None, model="qwen3.5:9b"):
    db_path = Path(db_path or os.environ.get("JOB_AGENT_DB", ROOT / "jobs.sqlite3"))
    config_path = Path(config_path or os.environ.get("JOB_AGENT_CONFIG", ROOT / "config.local.json"))
    app = FastAPI(title="Job Search Agent", version="0.3.0")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
    batch_lock = Lock()

    def config():
        try:
            return json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise HTTPException(503, "Configure config.local.json first")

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
        ident = hh_id(data.url)
        if not ident or not data.title.strip():
            raise HTTPException(422, "A direct HH vacancy URL and title are required")
        cfg = config()
        job_id = "hh:" + ident
        with closing(connect(db_path)) as db, db:
            old = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            job = dict(old) if old else {}
            job.update(id=job_id, url="https://hh.ru/vacancy/" + ident, title=data.title.strip())
            for key in ("company", "description"):
                value = getattr(data, key)
                if value is not None:
                    job[key] = value
            store(db, job, cfg)
            return dict(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())

    @app.get("/api/stats")
    def stats():
        with closing(connect(db_path)) as db:
            rows = db.execute("SELECT track,status,count(*) AS count FROM jobs GROUP BY track,status ORDER BY track,status").fetchall()
            return {"total": sum(row["count"] for row in rows), "groups": [dict(row) for row in rows]}

    @app.post("/api/ai/queue")
    def ai_queue(data: BatchRequest):
        cfg = config()
        if not batch_lock.acquire(blocking=False):
            raise HTTPException(409, "AI processing already running")
        try:
            with closing(connect(db_path)) as db:
                return prepare(db, cfg, model, data.limit, data.min_score, data.per_track, data.refresh)
        except (ValueError, KeyError, TypeError, sqlite3.Error):
            raise HTTPException(500, "AI queue failed; check local configuration and database")
        finally:
            batch_lock.release()

    return app


app = create_app()
