"""Batch local AI assessment and draft generation; never sends applications."""
import argparse
import hashlib
import json
import sqlite3
import sys
import time
from pathlib import Path
from eligibility import exclusion

from ollama_preview import (
    analysis_payload, letter_payload, request_json, validate_analysis, validate_grounded_letter, safe_letter,
)


def cache_key(body):
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def read_cached(db, body, validator):
    row = db.execute("SELECT result FROM ai_cache WHERE cache_key=?", (cache_key(body),)).fetchone()
    if row:
        try:
            return validator(json.loads(row[0]))
        except (ValueError, KeyError, TypeError):
            return None
    return None


def cached(db, body, kind, validator, refresh=False):
    key = cache_key(body)
    if not refresh:
        result = read_cached(db, body, validator)
        if result is not None:
            return result, True
    raw = request_json(body)
    result = validator(raw)
    db.execute(
        "INSERT INTO ai_cache(cache_key,kind,result) VALUES (?,?,?) "
        "ON CONFLICT(cache_key) DO UPDATE SET result=excluded.result, created_at=CURRENT_TIMESTAMP",
        (key, kind, json.dumps(raw, ensure_ascii=False)),
    )
    db.commit()
    return result, False


def prepare(db, config, model, limit=30, min_score=70, per_track=10, refresh=False, progress=None, stop_requested=None):
    from candidate_mode import validate, fingerprint
    validate(config)
    db.execute("""CREATE TABLE IF NOT EXISTS ai_cache (
        cache_key TEXT PRIMARY KEY, kind TEXT NOT NULL, result TEXT NOT NULL,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS ai_attempts (
        job_id TEXT NOT NULL, cache_key TEXT NOT NULL, attempted REAL NOT NULL,
        PRIMARY KEY(job_id,cache_key)
    )""")
    db.commit()
    from habr_source import repair_imported
    repaired = repair_imported(db, config)
    report = {"queue": [], "errors": [], "assessed": 0, "cache_hits": 0, "prefiltered": {},
              "assessments": [], "min_score": min_score, "stopped": False, "remaining": 0, "new_attempts": 0, "refresh_pending": 0, "metadata_repaired": repaired, "needs_details": [], "profile_fingerprint":fingerprint(config)}
    def stopped():
        if stop_requested is not None and stop_requested():
            report["stopped"] = True
            return True
        return False
    def notify(stage, job=None):
        if progress is not None:
            progress({"stage":stage,"title":job["title"] if job else None,
                      "assessed":report["assessed"],"queued":len(report["queue"]),
                      "errors":len(report["errors"]),"needs_details":len(report["needs_details"])})
    notify("selecting")
    db.row_factory = sqlite3.Row
    # Mail leads without descriptions (including unknown titles) need human clarification, not AI guesses.
    for row in db.execute("""SELECT * FROM jobs WHERE (id LIKE 'hh:%' OR id LIKE 'getmatch:%')
            AND status IN ('new','review','draft') AND trim(coalesce(description,'')) = ''
            AND NOT EXISTS (SELECT 1 FROM email_outbox o WHERE o.job_id=jobs.id) ORDER BY score DESC,id"""):
        job = dict(row)
        reason = exclusion(job, config)
        if reason:
            report["prefiltered"][reason] = report["prefiltered"].get(reason, 0) + 1
            continue
        report["needs_details"].append({k:job[k] for k in ("id","title","url","track","description","salary_from","salary_to","currency")} | {"algorithm_score":job["score"],"description":""})
    for track, profile in config["tracks"].items():
        if stopped():
            return report
        rows = db.execute(
            """SELECT * FROM jobs WHERE track=? AND status IN ('new','review','draft')
            AND trim(coalesce(description,'')) <> ''
            AND NOT EXISTS (SELECT 1 FROM email_outbox o WHERE o.job_id=jobs.id)
            ORDER BY score DESC, id""", (track,)
        ).fetchall()
        ranked = []
        attempted = 0
        pending = []
        def record(job, result, hit):
            report["assessed"] += 1
            report["cache_hits"] += int(hit)
            report["assessments"].append({"id":job["id"], "title":job["title"], "track":track,
                "score":result["score"], "url":job["url"], "description_hash":hashlib.sha256(job["description"].encode()).hexdigest(), "algorithm_score":job["score"], "description_length":len(job["description"]),
                "matches":result["matches"], "gaps":result["gaps"], "unknowns":result["unknowns"], "cache_hit":hit})
            if result["score"] >= min_score:
                ranked.append((job, result))
        for row in rows:
            job = dict(row)
            reason = exclusion(job, config)
            if reason:
                report["prefiltered"][reason] = report["prefiltered"].get(reason, 0) + 1
                continue
            if job["id"].startswith("habr:") and not any(marker in job["description"] for marker in ("Описание уточнено пользователем:\n", "Описание получено из публичной карточки:\n")):
                report["needs_details"].append({"id":job["id"], "title":job["title"], "url":job["url"], "track":track,
                    "algorithm_score":job["score"], "description":job["description"],
                    "salary_from":job["salary_from"], "salary_to":job["salary_to"], "currency":job["currency"]})
                continue
            try:
                body = analysis_payload(job, profile, model)
                previous = read_cached(db, body, validate_analysis)
                key = cache_key(body)
                if previous is not None and not refresh:
                    record(job, previous, True)
                    continue
                last = db.execute("SELECT attempted FROM ai_attempts WHERE job_id=? AND cache_key=?",
                                  (job["id"],key)).fetchone()
                pending.append((last[0] if last else -1, job, body, key, previous))
            except (ValueError, KeyError, TypeError) as exc:
                report["errors"].append({"id":job["id"],"stage":"analysis","error":type(exc).__name__})
        # Fresh candidates first, then least recently attempted; the existing score order
        # is stable for ties. Cached candidates never consume the normal inference budget.
        pending.sort(key=lambda entry: (entry[0], -entry[1]["score"], entry[1]["id"]))
        for _, job, body, key, previous in pending:
            if stopped():
                return report
            if limit and attempted >= limit:
                if previous is not None:
                    record(job,previous,True)
                    report["refresh_pending"] += int(refresh)
                else:
                    report["remaining"] += 1
                continue
            attempted += 1
            report["new_attempts"] += 1
            db.execute("INSERT INTO ai_attempts(job_id,cache_key,attempted) VALUES (?,?,?) "
                       "ON CONFLICT(job_id,cache_key) DO UPDATE SET attempted=excluded.attempted",
                       (job["id"],key,time.time()))
            db.commit()
            notify("analysis", job)
            try:
                result, hit = cached(db,body,"analysis",validate_analysis,refresh=True)
                record(job,result,hit)
            except (OSError,ValueError,KeyError,TypeError) as exc:
                report["errors"].append({"id":job["id"],"stage":"analysis","error":type(exc).__name__})
                if previous is not None:
                    record(job,previous,True)
        notify("ranking")
        ranked.sort(key=lambda pair: (-pair[1]["score"], pair[0]["id"]))
        for job, result in ranked[:per_track]:
            if stopped():
                return report
            # Keep the existing human-reviewed draft untouched.
            letter = job.get("letter") or ""
            source = "existing" if letter.strip() else "ai"
            if source == "ai":
                notify("letter", job)
                try:
                    letter, hit = cached(db, letter_payload(job, profile, model, result),
                                         "letter", lambda raw: validate_grounded_letter(raw, job, profile, result), refresh)
                    report["cache_hits"] += int(hit)
                except ValueError:
                    letter = safe_letter(job, profile, result)
                    source = "template"
                except (OSError, KeyError, TypeError) as exc:
                    report["errors"].append({"id": job["id"], "stage": "letter", "error": type(exc).__name__})
                    continue
            report["queue"].append({"id": job["id"], "title": job["title"], "url": job["url"],
                                    "track": track, **result, "letter": letter, "letter_source": source,
                                    "description_hash": hashlib.sha256(job["description"].encode()).hexdigest()})
    notify("saving")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="jobs.sqlite3")
    parser.add_argument("--config", default="config.local.json")
    parser.add_argument("--model", default="qwen3.5:9b")
    parser.add_argument("--limit", type=int, default=30, help="Max new or refreshed AI assessments per track; 0 = all eligible")
    parser.add_argument("--min-score", type=int, default=70)
    parser.add_argument("--per-track", type=int, default=10)
    parser.add_argument("--refresh", action="store_true", help="Ignore cached results")
    args = parser.parse_args()
    if not (0 <= args.limit <= 200 and 0 <= args.min_score <= 100 and 1 <= args.per_track <= 50):
        parser.error("Invalid limit, min-score or per-track")
    try:
        config = json.loads(Path(args.config).read_text(encoding="utf-8"))
        uri = Path(args.db).resolve().as_uri() + "?mode=rw"
        db = sqlite3.connect(uri, uri=True)
        try:
            report = prepare(db, config, args.model, args.limit, args.min_score, args.per_track, args.refresh)
        finally:
            db.close()
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1 if report["errors"] else 0
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        print(f"Ошибка batch: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
