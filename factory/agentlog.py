"""Logging van alle agentacties naar de database (auditspoor)."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import Engine, insert, select

from .db import agent_log, utcnow


def log_action(
    engine: Engine,
    agent: str,
    action: str,
    *,
    outcome: str = "ok",
    job_id: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    cost_micros: int | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    with engine.begin() as conn:
        conn.execute(
            insert(agent_log).values(
                ts=utcnow(), job_id=job_id, agent=agent, action=action, provider=provider,
                model=model, input_tokens=input_tokens, output_tokens=output_tokens,
                cost_micros=cost_micros, outcome=outcome,
                detail=json.dumps(detail, default=str, ensure_ascii=False) if detail else None,
            )
        )


def recent(engine: Engine, limit: int = 50) -> list[dict]:
    with engine.connect() as conn:
        rows = conn.execute(select(agent_log).order_by(agent_log.c.id.desc()).limit(limit)).mappings().all()
    return [dict(r) for r in rows]
