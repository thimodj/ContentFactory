"""State machine voor contentjobs. Elke overgang wordt gevalideerd en gelogd in job_events."""

from __future__ import annotations

import json
import uuid
from enum import StrEnum
from typing import Any

from sqlalchemy import Engine, insert, select, update

from .db import job_events, jobs, utcnow

MAX_ATTEMPTS = 3
HUMAN = "human"


class State(StrEnum):
    IDEA = "IDEA"
    IDEA_APPROVED = "IDEA_APPROVED"
    SCRIPTED = "SCRIPTED"
    SCRIPT_QA = "SCRIPT_QA"
    ASSETS = "ASSETS"
    RENDERED = "RENDERED"
    MEDIA_QA = "MEDIA_QA"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    SCHEDULED = "SCHEDULED"
    PUBLISHED = "PUBLISHED"
    MEASURED = "MEASURED"
    FAILED_RETRYABLE = "FAILED_RETRYABLE"
    BLOCKED_BUDGET = "BLOCKED_BUDGET"
    BLOCKED_POLICY = "BLOCKED_POLICY"
    REJECTED = "REJECTED"
    FAILED = "FAILED"


S = State
TERMINAL = {S.REJECTED, S.FAILED, S.MEASURED}
PROBLEM_STATES = {S.FAILED_RETRYABLE, S.BLOCKED_BUDGET, S.BLOCKED_POLICY, S.FAILED}

# Normale vooruitgang (+ terugstappen voor herschrijven/hergenereren).
FORWARD: dict[State, set[State]] = {
    S.IDEA: {S.IDEA_APPROVED, S.REJECTED},
    S.IDEA_APPROVED: {S.SCRIPTED},
    S.SCRIPTED: {S.SCRIPT_QA},
    S.SCRIPT_QA: {S.ASSETS, S.SCRIPTED, S.REJECTED},
    S.ASSETS: {S.RENDERED},
    S.RENDERED: {S.MEDIA_QA},
    S.MEDIA_QA: {S.AWAITING_APPROVAL, S.ASSETS, S.REJECTED},
    S.AWAITING_APPROVAL: {S.SCHEDULED, S.SCRIPTED, S.REJECTED},
    S.SCHEDULED: {S.PUBLISHED},
    S.PUBLISHED: {S.MEASURED},
}

# Overgangen die alleen een mens mag maken (bij require_human_approval).
HUMAN_ONLY: set[tuple[State, State]] = {
    (S.AWAITING_APPROVAL, S.SCHEDULED),
}


class TransitionError(Exception):
    pass


def _allowed(src: State, dst: State) -> bool:
    if src in TERMINAL:
        return False
    if dst in FORWARD.get(src, set()):
        return True
    # Vanuit elke actieve (niet-probleem) state mag naar een probleemstate.
    return src not in PROBLEM_STATES and dst in PROBLEM_STATES


def create_job(engine: Engine, title: str, *, kind: str = "short", niche: str | None = None,
               payload: dict[str, Any] | None = None, actor: str = "orchestrator") -> str:
    jid = str(uuid.uuid4())
    now = utcnow()
    with engine.begin() as conn:
        conn.execute(insert(jobs).values(
            id=jid, created_at=now, updated_at=now, kind=kind, niche=niche, title=title,
            state=S.IDEA, previous_state=None, attempts=0,
            payload=json.dumps(payload or {}, ensure_ascii=False)))
        conn.execute(insert(job_events).values(job_id=jid, ts=now, from_state=None,
                                               to_state=S.IDEA, actor=actor, note="aangemaakt"))
    return jid


def get_job(engine: Engine, job_id: str) -> dict:
    with engine.connect() as conn:
        row = conn.execute(select(jobs).where(jobs.c.id == job_id)).mappings().first()
    if row is None:
        raise KeyError(f"job {job_id} bestaat niet")
    return dict(row)


def list_jobs(engine: Engine, state: State | None = None) -> list[dict]:
    q = select(jobs).order_by(jobs.c.created_at.desc())
    if state is not None:
        q = q.where(jobs.c.state == state)
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(q).mappings().all()]


def transition(engine: Engine, job_id: str, to: State, *, actor: str, note: str | None = None,
               require_human_approval: bool = True) -> None:
    to = State(to)
    with engine.begin() as conn:
        row = conn.execute(select(jobs).where(jobs.c.id == job_id)).mappings().first()
        if row is None:
            raise KeyError(f"job {job_id} bestaat niet")
        src = State(row["state"])
        if not _allowed(src, to):
            raise TransitionError(f"overgang {src} → {to} niet toegestaan")
        if require_human_approval and (src, to) in HUMAN_ONLY and actor != HUMAN:
            raise TransitionError(f"overgang {src} → {to} vereist menselijke goedkeuring")

        values: dict[str, Any] = {"state": to, "updated_at": utcnow()}
        if to in PROBLEM_STATES:
            values["previous_state"] = src
            values["last_error"] = note
        if to == S.FAILED_RETRYABLE:
            values["attempts"] = row["attempts"] + 1
        conn.execute(update(jobs).where(jobs.c.id == job_id).values(**values))
        conn.execute(insert(job_events).values(job_id=job_id, ts=utcnow(), from_state=src,
                                               to_state=to, actor=actor, note=note))


def resume(engine: Engine, job_id: str, *, actor: str, note: str | None = None) -> State:
    """Herstart een job uit FAILED_RETRYABLE / BLOCKED_BUDGET / BLOCKED_POLICY.
    - FAILED_RETRYABLE: na MAX_ATTEMPTS → FAILED.
    - BLOCKED_POLICY: alleen door een mens."""
    with engine.begin() as conn:
        row = conn.execute(select(jobs).where(jobs.c.id == job_id)).mappings().first()
        if row is None:
            raise KeyError(f"job {job_id} bestaat niet")
        src = State(row["state"])
        if src not in {S.FAILED_RETRYABLE, S.BLOCKED_BUDGET, S.BLOCKED_POLICY}:
            raise TransitionError(f"job staat in {src}, niets te hervatten")
        if src == S.BLOCKED_POLICY and actor != HUMAN:
            raise TransitionError("BLOCKED_POLICY kan alleen door een mens worden vrijgegeven")
        if src == S.FAILED_RETRYABLE and row["attempts"] >= MAX_ATTEMPTS:
            dst = S.FAILED
            note = f"max {MAX_ATTEMPTS} pogingen bereikt" + (f"; {note}" if note else "")
        else:
            dst = State(row["previous_state"])
        conn.execute(update(jobs).where(jobs.c.id == job_id).values(state=dst, updated_at=utcnow()))
        conn.execute(insert(job_events).values(job_id=job_id, ts=utcnow(), from_state=src,
                                               to_state=dst, actor=actor, note=note))
    return dst
