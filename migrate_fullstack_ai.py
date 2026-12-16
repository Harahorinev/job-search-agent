"""Run with the backend stopped. Back up the DB and config privately before migration."""
import argparse
import copy
import json
import os
import sqlite3
import tempfile
from pathlib import Path
from agent import connect, score_job
from candidate_mode import MODE, POSITION, QUERIES, validate


def unique(items):
    return list(dict.fromkeys(x for x in items if isinstance(x,str) and x.strip()))


def migrate_config(config):
    cfg=copy.deepcopy(config)
    tracks=cfg.get("tracks",{})
    ai=tracks.get("ai")
    if not isinstance(ai,dict) or not ai.get("verified_skills"):
        raise ValueError("An existing verified AI profile is required")
    if cfg.get("candidate_mode")==MODE:
        return validate(cfg)
    front=tracks.get("frontend",{})
    for k in ("skills","verified_skills"):
        ai[k]=unique(ai.get(k,[])+front.get(k,[]))
    levels=dict(front.get("skill_levels") or {})
    levels.update(ai.get("skill_levels") or {})
    if levels:
        ai["skill_levels"]={k:v for k,v in levels.items() if k in ai["verified_skills"]}
    ai["positioning"]=POSITION
    ai["titles"]=unique(list(QUERIES)+["Fullstack","Full Stack","LLM","AI","ИИ","ML","Python","RAG","Machine Learning","Generative AI","Разработчик AI","AI-first"])
    # Do not invent years of AI-specific employment or strengthen skill levels.
    ai["verified_summary"]="Fullstack AI Developer / AI Engineer. Более 6 лет коммерческой разработки ПО в целом. Практический опыт разработки с Python и Node.js, веб-приложений и AI-решений. Опыт AI-прототипов и личных проектов не равнозначен коммерческому AI-стажу."
    cfg["tracks"]={"ai":ai}
    cfg["resumes"]=[r for r in cfg.get("resumes",[]) if r.get("track")=="ai"]
    cfg["queries"]=list(QUERIES)
    cfg["candidate_mode"]=MODE
    return validate(cfg)


def table_exists(db,name):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(name,)).fetchone())


def migrate_db(db,cfg):
    """Preserve historical applications and old letters; reset only active unsubmitted drafts."""
    db.execute("BEGIN IMMEDIATE")
    db.execute("""CREATE TABLE IF NOT EXISTS candidate_migrations (
        mode TEXT PRIMARY KEY, completed_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    if db.execute("SELECT 1 FROM candidate_migrations WHERE mode=?",(MODE,)).fetchone():
        return {"changed":0,"archived_letters":0,"already_migrated":True}
    db.execute("""CREATE TABLE IF NOT EXISTS archived_candidate_drafts (
        job_id TEXT NOT NULL, old_track TEXT, old_status TEXT, letter TEXT NOT NULL,
        mode TEXT NOT NULL, archived_at TEXT DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(job_id,mode)
    )""")
    changed=archived=0
    rows=db.execute("""SELECT * FROM jobs WHERE status IN ('new','review','draft')
        AND NOT EXISTS (SELECT 1 FROM email_outbox o WHERE o.job_id=jobs.id)""").fetchall()
    for row in rows:
        job=dict(row)
        score,track,matches=score_job(job,cfg)
        if (job["letter"] or "").strip():
            db.execute("INSERT OR IGNORE INTO archived_candidate_drafts(job_id,old_track,old_status,letter,mode) VALUES (?,?,?,?,?)",
                       (job["id"],job["track"],job["status"],job["letter"],MODE))
            archived+=1
        status="review" if job["status"]=="draft" else job["status"]
        db.execute("UPDATE jobs SET track=?,score=?,matches=?,status=?,letter='' WHERE id=?",
                   (track,score,", ".join(matches),status,job["id"]))
        changed+=1
    if table_exists(db,"queue_snapshot"):
        db.execute("DELETE FROM queue_snapshot")
    if table_exists(db,"scheduler_settings"):
        row=db.execute("SELECT settings FROM scheduler_settings WHERE id=1").fetchone()
        if row:
            settings=json.loads(row[0])
            settings["wwr"]=False
            db.execute("UPDATE scheduler_settings SET settings=? WHERE id=1",(json.dumps(settings,ensure_ascii=False),))
    db.execute("INSERT INTO candidate_migrations(mode) VALUES (?)",(MODE,))
    return {"changed":changed,"archived_letters":archived,"already_migrated":False}


def write_atomic(path,data):
    fd,tmp=tempfile.mkstemp(prefix=".config-",suffix=".tmp",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config",default="config.local.json")
    parser.add_argument("--db",default="jobs.sqlite3")
    args=parser.parse_args()
    path=Path(args.config).resolve()
    dbpath=Path(args.db).resolve()
    if not path.is_file() or not dbpath.is_file():
        parser.error("Existing local config and database are required")
    original=path.read_bytes()
    cfg=migrate_config(json.loads(original))
    backup_root=Path.home()/".job-search-agent-backups"
    backup_root.mkdir(mode=0o700,exist_ok=True)
    backup=Path(tempfile.mkdtemp(prefix="fullstack-ai-",dir=backup_root))
    (backup/"config.local.json").write_bytes(original)
    os.chmod(backup/"config.local.json",0o600)
    db=connect(dbpath)
    replaced=False
    try:
        with sqlite3.connect(backup/"jobs.sqlite3") as dest:
            db.backup(dest)
        os.chmod(backup/"jobs.sqlite3",0o600)
        result=migrate_db(db,cfg)
        write_atomic(path,(json.dumps(cfg,ensure_ascii=False,indent=2)+"\n").encode())
        replaced=True
        db.commit()
    except Exception:
        db.rollback()
        if replaced:
            write_atomic(path,original)
        raise
    finally:
        db.close()
    print(json.dumps({"backup":str(backup),**result,"positioning":POSITION},ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
