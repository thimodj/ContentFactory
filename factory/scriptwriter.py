"""Scriptwriter: van idee (IDEA) naar gecontroleerd script (SCRIPT_QA).

Stroom: /script/next kiest het oudste idee en keurt het goed binnen de strategie (IDEA → IDEA_APPROVED);
Claude (via n8n) schrijft het script; /script/submit controleert het en zet de job door
(IDEA_APPROVED → SCRIPTED → SCRIPT_QA). SCRIPT_QA = script klaar voor productie (en later de
eigenaar-vergelijking Claude ↔ OpenAI). De menselijke goedkeuring blijft vóór publicatie.

Controles (de toolbox vertrouwt het script niet blind):
- schema, aantal scènes, lengte voice-over in woorden (≈ seconden × spreektempo);
- de hook staat aan het begin van de eerste scène;
- elke feitelijke bewering heeft een bron uit het idee (door research geverifieerd) of uit de
  pagina's die Claude in díe run zelf heeft opgehaald (door de toolbox vastgelegd bij afrekenen);
- beeldprompts zonder tekst-in-beeld-verzoeken en zonder URL's;
- geschatte beeldkosten passen in het jobplafond.
"""

from __future__ import annotations

import json
import math
import re
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine, update

from .agentlog import log_action
from .db import jobs as jobs_table
from .db import utcnow
from .jobs import State, TransitionError, get_job, list_jobs, transition
from .research import ProductionSettings, Strategy, norm_url

WORDS_PER_SECOND = Decimal("2.5")      # Kokoro-stem op snelheid 1.0 (≈150 woorden/min)
MIN_SCENES, MAX_SCENES = 4, 10
MAX_SCRIPT_ATTEMPTS = 2
# Beeldkosten per scène: nano_banana_3 op 2k = 0,75 credits (kalibratie 2026-12-10).
IMAGE_MODEL = "nano_banana_3"
IMAGE_CREDITS = Decimal("0.75")
ACTOR = "n8n:scriptwriter"


class Scene(BaseModel):
    model_config = ConfigDict(extra="forbid")
    narration: str = Field(min_length=3, max_length=400)
    image_prompt: str = Field(min_length=10, max_length=800)
    motion: Literal["zoom_in", "zoom_out", "pan_left", "pan_right", "auto"] = "auto"


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=3, max_length=400)
    source: str = Field(max_length=1000)


class Script(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=5, max_length=100)
    hook: str = Field(min_length=5, max_length=200)
    scenes: list[Scene] = Field(min_length=1, max_length=20)
    claims: list[Claim] = Field(default_factory=list, max_length=15)
    caption: str = Field("", max_length=500)
    hashtags: list[str] = Field(default_factory=list, max_length=8)


class SubmitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_id: str = Field(max_length=36)
    reservation_id: str = Field(max_length=36)
    script: Script


# ── helpers ───────────────────────────────────────────────────────────────────
def word_bounds(min_s: int, max_s: int) -> tuple[int, int]:
    return int(min_s * WORDS_PER_SECOND), int(max_s * WORDS_PER_SECOND)


def _words(text: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9']+", text)


def narration(script: Script) -> str:
    return " ".join(s.narration.strip() for s in script.scenes)


def _job_payload(job: dict) -> dict:
    return json.loads(job["payload"] or "{}")


def _set_payload(engine: Engine, job_id: str, payload: dict) -> None:
    with engine.begin() as conn:
        conn.execute(update(jobs_table).where(jobs_table.c.id == job_id).values(
            payload=json.dumps(payload, ensure_ascii=False), updated_at=utcnow()))


_TEXT_IN_IMAGE = re.compile(r"\b(text|caption|subtitle|title card|words?|letters?|logo|watermark)\s*(saying|reading|that says|:)",
                            re.I)
_URLISH = re.compile(r"(https?://|www\.|file:|[a-z]:\\|\\\\)", re.I)


VIDEO_CREDITS_PER_SECOND = Decimal(7)   # Seedance 2.5, 720p, zonder audio (quote 2026-12-11)


def check_script(script: Script, *, idea_sources: set[str], fetched: set[str], min_s: int, max_s: int,
                 eur_per_credit: Decimal | None, per_job_cap_eur: Decimal,
                 video: "ProductionSettings | None" = None) -> tuple[list[str], dict]:
    issues: list[str] = []
    n = len(script.scenes)
    if not MIN_SCENES <= n <= MAX_SCENES:
        issues.append(f"{n} scènes; verwacht {MIN_SCENES}–{MAX_SCENES}")

    words = _words(narration(script))
    lo, hi = word_bounds(min_s, max_s)
    if not lo <= len(words) <= hi:
        issues.append(f"voice-over is {len(words)} woorden; verwacht {lo}–{hi} ({min_s}–{max_s} s)")

    first = " ".join(_words(script.scenes[0].narration)).lower()
    hook = " ".join(_words(script.hook)).lower()
    if not hook or not first.startswith(hook[: max(12, len(hook) // 2)]):
        issues.append("de eerste scène begint niet met de hook")
    if len(_words(script.scenes[0].narration)) > 25:
        issues.append("eerste scène is te lang voor een hook (max 25 woorden)")

    allowed = idea_sources | fetched
    for c in script.claims:
        if norm_url(c.source) not in allowed:
            issues.append(f"bewering zonder geldige bron: '{c.text[:60]}'")
    if not script.claims:
        issues.append("geen enkele bewering met bron (feiten moeten controleerbaar zijn)")

    for i, s in enumerate(script.scenes, 1):
        if _URLISH.search(s.image_prompt):
            issues.append(f"scène {i}: beeldprompt bevat een URL of pad")
        if _TEXT_IN_IMAGE.search(s.image_prompt):
            issues.append(f"scène {i}: beeldprompt vraagt om tekst in beeld (captions doen dat al)")

    for h in script.hashtags:
        if not re.fullmatch(r"#?[A-Za-z0-9_]{2,40}", h):
            issues.append(f"ongeldige hashtag '{h}'")

    credits = IMAGE_CREDITS * n
    if video is not None:
        max_words = int(video.max_clip_seconds * WORDS_PER_SECOND)
        secs = []
        for i, s in enumerate(script.scenes, 1):
            w = len(_words(s.narration))
            if w > max_words:
                issues.append(f"scène {i} heeft {w} woorden; max {max_words} (clip max {video.max_clip_seconds} s)")
            secs.append(min(max(math.ceil(w / float(WORDS_PER_SECOND)), video.min_clip_seconds),
                            video.max_clip_seconds))
        credits = VIDEO_CREDITS_PER_SECOND * sum(secs)
    est = None
    if eur_per_credit is not None:
        est = (credits * eur_per_credit).quantize(Decimal("0.001"))
        if est > per_job_cap_eur:
            issues.append(f"geschatte beeld-/clipkosten €{est} > jobplafond €{per_job_cap_eur}")

    info = {"scenes": n, "words": len(words),
            "est_seconds": float((Decimal(len(words)) / WORDS_PER_SECOND).quantize(Decimal("0.1"))),
            "est_media_credits": str(credits),
            "est_media_cost_eur": str(est) if est is not None else None,
            "media_model": video.video_model if video is not None else IMAGE_MODEL}
    return issues, info


# ── stappen ───────────────────────────────────────────────────────────────────
def next_job(engine: Engine, strategy: Strategy, *, min_s: int, max_s: int, job_id: str | None = None) -> dict | None:
    """Kies een job om te scripten: eerst een eerder goedgekeurd idee (herkansing), dan het oudste IDEA."""
    if job_id:
        candidates = [get_job(engine, job_id)]
    else:
        approved = sorted(list_jobs(engine, State.IDEA_APPROVED), key=lambda j: j["created_at"])
        ideas = sorted(list_jobs(engine, State.IDEA), key=lambda j: j["created_at"])
        candidates = approved + ideas
    for job in candidates:
        if job["state"] == State.IDEA:
            try:
                transition(engine, job["id"], State.IDEA_APPROVED, actor="ceo",
                           note=f"binnen strategie ({strategy.niche or 'geen niche'}); automatisch naar scriptwriter")
            except TransitionError:
                continue  # tegelijk door een andere run gepakt
        elif job["state"] != State.IDEA_APPROVED:
            continue
        payload = _job_payload(job)
        lo, hi = word_bounds(min_s, max_s)
        return {
            "job_id": job["id"], "title": job["title"], "niche": job["niche"] or strategy.niche,
            "language": strategy.language, "market": strategy.market,
            "hook": payload.get("hook", ""), "angle": payload.get("angle", ""),
            "why_now": payload.get("why_now", ""), "sources": payload.get("sources", []),
            "previous_issues": payload.get("script_issues", []),
            "min_seconds": min_s, "max_seconds": max_s, "min_words": lo, "max_words": hi,
            "min_scenes": MIN_SCENES, "max_scenes": MAX_SCENES,
            "media": strategy.production.mode,
            "max_words_per_scene": int(strategy.production.max_clip_seconds * WORDS_PER_SECOND)
            if strategy.production.mode == "video" else None,
            "style": strategy.production.style,
            "avoid": list(strategy.research.avoid),
        }
    return None


def submit_script(engine: Engine, body: SubmitIn, *, fetched: set[str], out_dir: Path, min_s: int, max_s: int,
                  eur_per_credit: Decimal | None, per_job_cap_eur: Decimal, model: str,
                  video: "ProductionSettings | None" = None) -> dict:
    job = get_job(engine, body.job_id)
    if job["state"] != State.IDEA_APPROVED:
        raise TransitionError(f"job staat in {job['state']}, verwacht IDEA_APPROVED")
    payload = _job_payload(job)
    idea_sources = {n for u in payload.get("sources", []) if (n := norm_url(u))}
    issues, info = check_script(body.script, idea_sources=idea_sources, fetched=fetched, min_s=min_s,
                                max_s=max_s, eur_per_credit=eur_per_credit, per_job_cap_eur=per_job_cap_eur,
                                video=video)

    out_dir.mkdir(parents=True, exist_ok=True)
    attempt = int(payload.get("script_attempts", 0)) + 1
    record = {"script": body.script.model_dump(), "writer": model, "reservation_id": body.reservation_id,
              "attempt": attempt, "issues": issues, "info": info,
              "fetched_urls": sorted(fetched)}
    (out_dir / f"script-attempt{attempt}.json").write_text(json.dumps(record, indent=2, ensure_ascii=False),
                                                           encoding="utf-8")
    payload["script_attempts"] = attempt

    if issues:
        payload["script_issues"] = issues
        _set_payload(engine, body.job_id, payload)
        if attempt >= MAX_SCRIPT_ATTEMPTS:
            transition(engine, body.job_id, State.SCRIPTED, actor=ACTOR, note=f"poging {attempt} door {model}")
            transition(engine, body.job_id, State.SCRIPT_QA, actor=ACTOR, note="automatische controles")
            transition(engine, body.job_id, State.REJECTED, actor=ACTOR,
                       note=f"script na {attempt} pogingen niet door de controles: " + "; ".join(issues)[:500])
            status = "rejected"
        else:
            status = "retry"
        log_action(engine, "scriptwriter", "script_submit", job_id=body.job_id, outcome="error",
                   detail={"attempt": attempt, "issues": issues, "status": status})
        return {"status": status, "issues": issues, "info": info, "attempt": attempt}

    (out_dir / "script.json").write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    payload.pop("script_issues", None)
    payload.update({"script_file": f"jobs/{body.job_id}/script/script.json", "writer": model,
                    "narration": narration(body.script)})
    _set_payload(engine, body.job_id, payload)
    transition(engine, body.job_id, State.SCRIPTED, actor=ACTOR, note=f"geschreven door {model}")
    transition(engine, body.job_id, State.SCRIPT_QA, actor=ACTOR,
               note=f"automatische controles OK ({info['words']} woorden, {info['scenes']} scènes)")
    log_action(engine, "scriptwriter", "script_submit", job_id=body.job_id, detail={"attempt": attempt, **info})
    return {"status": "ok", "issues": [], "info": info, "attempt": attempt}
