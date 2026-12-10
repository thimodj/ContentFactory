"""CEO-dagstart: deterministische grenzen vóór Claude, en een harde clamp erna.

De n8n-workflow "01 · CEO dagstart" vraagt `GET /ceo/status`. Alleen als `go` waar is, mag
Claude (via n8n) een dagplan voorstellen. `POST /ceo/dagplan` legt dat plan vast, maar
begrensd door wat hier berekend is: Claude kan nooit meer video's plannen dan policy en
budget toelaten.
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Engine, select

from .agentlog import log_action
from .budget import period_starts_utc
from .db import agent_log, utcnow
from .jobs import PROBLEM_STATES, TERMINAL, State
from .money import from_micros, to_micros
from .policy import Policy

# Staan er zoveel video's op jouw goedkeuring te wachten, dan maakt de CEO er geen nieuwe bij.
MAX_AWAITING_APPROVAL = 3
DONE_STATES = TERMINAL | {State.PUBLISHED, State.SCHEDULED}


def compute_status(policy: Policy, budget: dict, jobs: list[dict], now_utc: datetime | None = None) -> dict:
    now_utc = now_utc or utcnow()
    day_start, _ = period_starts_utc(now_utc, policy.tz)

    counts: dict[str, int] = {}
    for j in jobs:
        counts[j["state"]] = counts.get(j["state"], 0) + 1
    awaiting = counts.get(State.AWAITING_APPROVAL, 0)
    in_progress = sum(n for s, n in counts.items() if s not in DONE_STATES and s not in PROBLEM_STATES
                      and s != State.AWAITING_APPROVAL)
    problems = sum(n for s, n in counts.items() if s in PROBLEM_STATES)
    started_today = sum(1 for j in jobs if j["created_at"] >= day_start and j["state"] != State.REJECTED)

    day_left = budget["day_cap_micros"] - budget["day_committed_micros"]
    month_left = budget["month_cap_micros"] - budget["month_committed_micros"]
    per_job = to_micros(policy.budget.per_job_cap_eur)
    affordable = max(0, min(day_left, month_left) // per_job) if per_job > 0 else 0
    max_new = max(0, min(policy.production.max_masters_per_day - started_today, affordable))

    blockers: list[str] = []
    if budget.get("stop_file_active"):
        blockers.append("noodstop actief (python -m factory resume om op te heffen)")
    if not policy.production_enabled:
        blockers.append("production_enabled=false in policy (kill-switch dicht)")
    if budget.get("expired_unreconciled", 0) > 0:
        blockers.append(f"{budget['expired_unreconciled']} verlopen reservering(en): eerst reconciliëren")
    if awaiting >= MAX_AWAITING_APPROVAL:
        blockers.append(f"{awaiting} video's wachten op goedkeuring eigenaar (max {MAX_AWAITING_APPROVAL})")
    if affordable == 0:
        blockers.append("budget vandaag/deze maand te laag voor een video (per-job-plafond)")
    elif max_new == 0:
        blockers.append(f"dagmaximum bereikt ({policy.production.max_masters_per_day} per dag)")

    eur = lambda m: str(from_micros(m).quantize(Decimal("0.01")))  # noqa: E731
    return {
        "go": not blockers,
        "blockers": blockers,
        "max_new_videos": 0 if blockers else max_new,
        "budget": {
            "day_spent_eur": eur(budget["day_committed_micros"]), "day_cap_eur": eur(budget["day_cap_micros"]),
            "month_spent_eur": eur(budget["month_committed_micros"]),
            "month_cap_eur": eur(budget["month_cap_micros"]),
            "per_video_cap_eur": eur(per_job),
        },
        "jobs": {"by_state": counts, "in_progress": in_progress, "awaiting_approval": awaiting,
                 "problems": problems, "started_today": started_today},
        "policy": {"max_masters_per_day": policy.production.max_masters_per_day,
                   "require_human_approval": policy.production.require_human_approval,
                   "platforms": [n for n, p in policy.production.platforms.items() if p.enabled]},
        "date": now_utc.replace(tzinfo=None).isoformat(timespec="minutes") + "Z",
    }


def record_plan(engine: Engine, status: dict, plan: dict[str, Any]) -> dict:
    """Clamp het voorstel van Claude op de berekende grenzen en leg het vast in het agentlog."""
    asked = int(plan.get("videos_today", 0))
    allowed = status["max_new_videos"] if status["go"] else 0
    final = {
        "videos_today": max(0, min(asked, allowed)),
        "videos_requested": asked,
        "clamped": asked != max(0, min(asked, allowed)),
        "focus": plan.get("focus", ""),
        "research_brief": plan.get("research_brief", ""),
        "escalations": list(plan.get("escalations", [])),
        "status_blockers": status["blockers"],
    }
    log_action(engine, "ceo", "dagplan", outcome="ok", detail=final)
    return final


def latest_plan(engine: Engine) -> dict | None:
    with engine.connect() as conn:
        row = conn.execute(
            select(agent_log.c.ts, agent_log.c.detail)
            .where(agent_log.c.agent == "ceo", agent_log.c.action == "dagplan")
            .order_by(agent_log.c.id.desc()).limit(1)
        ).first()
    if row is None:
        return None
    return {"ts": row.ts.isoformat(timespec="seconds") + "Z", **json.loads(row.detail or "{}")}
