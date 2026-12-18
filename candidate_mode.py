"""Unified AI profile; retain the internal ai track ID for backward compatibility."""
import hashlib
import json
import re

MODE="fullstack_ai"
POSITION="Fullstack AI Developer / AI Engineer"
QUERIES=("Fullstack AI Developer","AI-first Fullstack","AI Engineer","LLM Engineer",
         "AI Agent Developer","Python AI","RAG","Applied AI","AI-агенты","LLM")


def enabled(config):
    return config.get("candidate_mode")==MODE


def validate(config):
    if enabled(config):
        if set(config.get("tracks",{}))!={"ai"}:
            raise ValueError("Fullstack AI mode requires only the ai track")
        if any(r.get("track")!="ai" for r in config.get("resumes",[])):
            raise ValueError("Remove standalone frontend resumes from config")
    return config


def fingerprint(config):
    if not enabled(config):
        return None
    data={"mode":MODE,"tracks":config["tracks"]}
    return hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def role_focus(title,description=""):
    """Broad AI role gate; generic software roles need explicit AI work."""
    from eligibility import AI, FRONT, GENERIC
    if AI.search(title):
        return True
    if FRONT.search(title) and not re.search(r"full[ -]?stack|фул[л]?ст[еэ]к",title,re.I):
        return False
    return bool(GENERIC.search(title) and AI.search(description))


def source_queries(config,default):
    return QUERIES if enabled(config) else default
