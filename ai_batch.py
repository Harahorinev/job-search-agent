"""Batch local AI assessment and draft generation; never sends applications."""
import argparse
import hashlib
import json
import sqlite3
import sys
from pathlib import Path
from eligibility import exclusion

from ollama_preview import (
    analysis_payload, letter_payload, request_json, validate_analysis, validate_grounded_letter, safe_letter,
)


def cached(db, body, kind, validator, refresh=False):
    key = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    if not refresh:
        row = db.execute("SELECT result FROM ai_cache WHERE cache_key=?", (key,)).fetchone()
        if row:
            return validator(json.loads(row[0])), True
    raw = request_json(body)
    result = validator(raw)
    db.execute(
        "INSERT INTO ai_cache(cache_key,kind,result) VALUES (?,?,?) "
        "ON CONFLICT(cache_key) DO UPDATE SET result=excluded.result, created_at=CURRENT_TIMESTAMP",
        (key, kind, json.dumps(raw, ensure_ascii=False)),
    )
    db.commit()
    return result, False


def prepare(db, config, model, limit=30, min_score=70, per_track=10, refresh=False, progress=None):
    db.execute("""CREATE TABLE IF NOT EXISTS ai_cache (
        cache_key TEXT PRIMARY KEY, kind TEXT NOT NULL, result TEXT NOT NULL,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    db.commit()
    from habr_source import repair_imported
    repaired = repair_imported(db, config)
    report = {"queue": [], "errors": [], "assessed": 0, "cache_hits": 0, "prefiltered": {},
              "assessments": [], "remaining": 0, "metadata_repaired": repaired, "needs_details": []}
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
        rows = db.execute(
            """SELECT * FROM jobs WHERE track=? AND status IN ('new','review','draft')
            AND trim(coalesce(description,'')) <> ''
            AND NOT EXISTS (SELECT 1 FROM email_outbox o WHERE o.job_id=jobs.id)
            ORDER BY score DESC, id""", (track,)
        ).fetchall()
        ranked = []
        attempted = 0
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
            if attempted >= limit:
                report["remaining"] += 1
                continue
            attempted += 1
            notify("analysis", job)
            try:
                result, hit = cached(db, analysis_payload(job, profile, model),
                                     "analysis", validate_analysis, refresh)
                report["assessed"] += 1
                report["cache_hits"] += int(hit)
                report["assessments"].append({"id":job["id"], "title":job["title"], "track":track,
                    "score":result["score"], "algorithm_score":job["score"], "description_length":len(job["description"]),
                    "matches":result["matches"], "gaps":result["gaps"], "unknowns":result["unknowns"], "cache_hit":hit})
                if result["score"] >= min_score:
                    ranked.append((job, result))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                report["errors"].append({"id": job["id"], "stage": "analysis", "error": type(exc).__name__})
        notify("ranking")
        ranked.sort(key=lambda pair: (-pair[1]["score"], pair[0]["id"]))
        for job, result in ranked[:per_track]:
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
    parser.add_argument("--limit", type=int, default=30, help="Max assessment candidates per track")
    parser.add_argument("--min-score", type=int, default=70)
    parser.add_argument("--per-track", type=int, default=10)
    parser.add_argument("--refresh", action="store_true", help="Ignore cached results")
    args = parser.parse_args()
    if not (1 <= args.limit <= 200 and 0 <= args.min_score <= 100 and 1 <= args.per_track <= 50):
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
