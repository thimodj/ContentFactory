"""Budget Guard — de externe kostencontrole vóór elke betaalde aanroep.

Werking: reserve() → (betaalde call) → settle() of release().
- Alle controles + de reservering gebeuren in één transactie met schrijflock.
- Het beleid wordt bij elke reservering opnieuw geladen (kill-switch werkt direct).
- Verlopen reserveringen tellen conservatief mee als uitgegeven.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, Engine, case, func, select, update
from sqlalchemy import insert as sa_insert

from .db import budget_lock, cost_ledger, utcnow
from .money import fmt_eur, to_micros
from .policy import Policy

log = logging.getLogger(__name__)

PolicyLoader = Callable[[], tuple[Policy, str]]


class DenyReason(StrEnum):
    STOP_FILE = "STOP_FILE"
    KILL_SWITCH = "KILL_SWITCH"
    PROVIDER_UNKNOWN = "PROVIDER_UNKNOWN"
    PROVIDER_DISABLED = "PROVIDER_DISABLED"
    MODEL_NOT_ALLOWED = "MODEL_NOT_ALLOWED"
    INVALID_ESTIMATE = "INVALID_ESTIMATE"
    PER_CALL_CAP = "PER_CALL_CAP"
    PER_JOB_CAP = "PER_JOB_CAP"
    DAILY_CAP = "DAILY_CAP"
    MONTHLY_CAP = "MONTHLY_CAP"
    PROVIDER_CAP = "PROVIDER_CAP"


class BudgetDenied(Exception):
    def __init__(self, reason: DenyReason, message: str):
        super().__init__(f"[{reason}] {message}")
        self.reason = reason


class LedgerStateError(Exception):
    """Ongeldige statusovergang in de kostenadministratie."""


@dataclass(frozen=True)
class Reservation:
    id: str
    provider: str
    model: str
    job_id: str | None
    estimated_micros: int


# Bedrag dat telt als "vastgelegd": afgerekend = werkelijk, open/verlopen = schatting.
_COMMITTED = case(
    (cost_ledger.c.status == "settled", cost_ledger.c.actual_micros),
    (cost_ledger.c.status.in_(("reserved", "expired")), cost_ledger.c.estimated_micros),
    else_=0,
)


def period_starts_utc(now_utc: datetime, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """Begin van de lokale dag en maand, terug omgezet naar naïeve UTC."""
    local = now_utc.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
    day = local.replace(hour=0, minute=0, second=0, microsecond=0)
    month = day.replace(day=1)
    to_utc = lambda d: d.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)  # noqa: E731
    return to_utc(day), to_utc(month)


class BudgetGuard:
    def __init__(
        self,
        engine: Engine,
        policy_loader: PolicyLoader,
        stop_file: Path | None = None,
        clock: Callable[[], datetime] = utcnow,
    ):
        self._engine = engine
        self._load_policy = policy_loader
        self._stop_file = stop_file
        self._clock = clock

    # ── reserveren ────────────────────────────────────────────────────────────
    def reserve(
        self,
        provider: str,
        model: str,
        estimated_eur: Decimal,
        job_id: str | None = None,
        purpose: str = "",
    ) -> Reservation:
        policy, policy_hash = self._load_policy()
        b = policy.budget

        if self._stop_file is not None and self._stop_file.exists():
            raise BudgetDenied(DenyReason.STOP_FILE, f"noodstop actief ({self._stop_file})")

        pp = policy.providers.get(provider)
        if pp is None:
            raise BudgetDenied(DenyReason.PROVIDER_UNKNOWN, f"provider '{provider}' staat niet in policy")
        if not pp.enabled:
            raise BudgetDenied(DenyReason.PROVIDER_DISABLED, f"provider '{provider}' is uitgeschakeld")
        if pp.paid and not policy.production_enabled:
            raise BudgetDenied(DenyReason.KILL_SWITCH, "production_enabled=false in policy")
        if model not in pp.allowed_models:
            raise BudgetDenied(DenyReason.MODEL_NOT_ALLOWED, f"model '{model}' niet toegestaan voor {provider}")

        estimated_eur = Decimal(estimated_eur)
        if estimated_eur < 0 or not estimated_eur.is_finite():
            raise BudgetDenied(DenyReason.INVALID_ESTIMATE, f"ongeldige schatting {estimated_eur}")
        est = to_micros(estimated_eur * b.estimate_safety_margin)

        if est > to_micros(b.per_call_cap_eur):
            raise BudgetDenied(
                DenyReason.PER_CALL_CAP,
                f"{fmt_eur(est)} > per-call-plafond {fmt_eur(to_micros(b.per_call_cap_eur))}",
            )

        now = self._clock()
        day_start, month_start = period_starts_utc(now, policy.tz)

        with self._engine.begin() as conn:
            self._lock(conn)
            self._expire_stale(conn, now, b.reservation_ttl_minutes)

            month_total = self._committed(conn, since=month_start)
            day_total = self._committed(conn, since=day_start)
            provider_total = self._committed(conn, since=month_start, provider=provider)
            job_total = self._committed(conn, job_id=job_id) if job_id else 0

            checks = [
                (job_id is not None and job_total + est > to_micros(b.per_job_cap_eur),
                 DenyReason.PER_JOB_CAP, job_total, b.per_job_cap_eur),
                (day_total + est > to_micros(b.daily_cap_eur), DenyReason.DAILY_CAP, day_total, b.daily_cap_eur),
                (month_total + est > to_micros(b.monthly_cap_eur),
                 DenyReason.MONTHLY_CAP, month_total, b.monthly_cap_eur),
                (provider_total + est > to_micros(pp.monthly_cap_eur),
                 DenyReason.PROVIDER_CAP, provider_total, pp.monthly_cap_eur),
            ]
            for failed, reason, used, cap in checks:
                if failed:
                    raise BudgetDenied(
                        reason, f"al {fmt_eur(used)} + {fmt_eur(est)} > plafond {fmt_eur(to_micros(cap))}"
                    )

            rid = str(uuid.uuid4())
            conn.execute(
                sa_insert(cost_ledger).values(
                    id=rid, created_at=now, updated_at=now, job_id=job_id, provider=provider,
                    model=model, purpose=purpose[:256], status="reserved",
                    estimated_micros=est, actual_micros=None, policy_hash=policy_hash,
                )
            )

        if month_total + est >= to_micros(b.monthly_cap_eur * b.alert_at_fraction):
            log.warning("Budgetwaarschuwing: %s van %s maandbudget vastgelegd",
                        fmt_eur(month_total + est), fmt_eur(to_micros(b.monthly_cap_eur)))
        return Reservation(rid, provider, model, job_id, est)

    # ── afrekenen / vrijgeven ────────────────────────────────────────────────
    def settle(self, reservation_id: str, actual_eur: Decimal, note: str | None = None) -> None:
        actual = to_micros(Decimal(actual_eur))
        if actual < 0:
            raise ValueError("werkelijke kosten kunnen niet negatief zijn")
        with self._engine.begin() as conn:
            row = self._get(conn, reservation_id)
            if row.status not in ("reserved", "expired"):
                raise LedgerStateError(f"reservering {reservation_id} heeft status {row.status}")
            if actual > row.estimated_micros:
                note = f"OVERSCHRIJDING: schatting {fmt_eur(row.estimated_micros)}, werkelijk {fmt_eur(actual)}" + (
                    f"; {note}" if note else "")
                log.warning("%s (reservering %s)", note, reservation_id)
            conn.execute(
                update(cost_ledger).where(cost_ledger.c.id == reservation_id).values(
                    status="settled", actual_micros=actual, updated_at=self._clock(), note=note)
            )

    def release(self, reservation_id: str, note: str | None = None) -> None:
        """Alleen gebruiken als zeker is dat er niets in rekening is gebracht."""
        with self._engine.begin() as conn:
            row = self._get(conn, reservation_id)
            if row.status not in ("reserved", "expired"):
                raise LedgerStateError(f"reservering {reservation_id} heeft status {row.status}")
            conn.execute(
                update(cost_ledger).where(cost_ledger.c.id == reservation_id).values(
                    status="released", updated_at=self._clock(), note=note)
            )

    # ── rapportage ────────────────────────────────────────────────────────────
    def status(self) -> dict:
        policy, policy_hash = self._load_policy()
        now = self._clock()
        day_start, month_start = period_starts_utc(now, policy.tz)
        with self._engine.begin() as conn:
            self._expire_stale(conn, now, policy.budget.reservation_ttl_minutes)
            per_provider = {
                name: {
                    "committed_micros": self._committed(conn, since=month_start, provider=name),
                    "cap_micros": to_micros(p.monthly_cap_eur),
                    "enabled": p.enabled,
                }
                for name, p in policy.providers.items()
            }
            counts = dict(
                conn.execute(
                    select(cost_ledger.c.status, func.count())
                    .where(cost_ledger.c.status.in_(("reserved", "expired")))
                    .group_by(cost_ledger.c.status)
                ).all()
            )
            return {
                "policy_hash": policy_hash,
                "production_enabled": policy.production_enabled,
                "stop_file_active": bool(self._stop_file and self._stop_file.exists()),
                "month_committed_micros": self._committed(conn, since=month_start),
                "month_cap_micros": to_micros(policy.budget.monthly_cap_eur),
                "day_committed_micros": self._committed(conn, since=day_start),
                "day_cap_micros": to_micros(policy.budget.daily_cap_eur),
                "open_reservations": counts.get("reserved", 0),
                "expired_unreconciled": counts.get("expired", 0),
                "providers": per_provider,
            }

    # ── intern ────────────────────────────────────────────────────────────────
    @staticmethod
    def _lock(conn: Connection) -> None:
        # SQLite: BEGIN IMMEDIATE heeft de lock al. PostgreSQL: rijlock.
        if conn.dialect.name != "sqlite":
            conn.execute(select(budget_lock.c.id).where(budget_lock.c.id == 1).with_for_update())

    @staticmethod
    def _expire_stale(conn: Connection, now: datetime, ttl_minutes: int) -> None:
        conn.execute(
            update(cost_ledger)
            .where(cost_ledger.c.status == "reserved")
            .where(cost_ledger.c.created_at < now - timedelta(minutes=ttl_minutes))
            .values(status="expired", updated_at=now)
        )

    @staticmethod
    def _committed(conn: Connection, since: datetime | None = None,
                   provider: str | None = None, job_id: str | None = None) -> int:
        q = select(func.coalesce(func.sum(_COMMITTED), 0))
        if since is not None:
            q = q.where(cost_ledger.c.created_at >= since)
        if provider is not None:
            q = q.where(cost_ledger.c.provider == provider)
        if job_id is not None:
            q = q.where(cost_ledger.c.job_id == job_id)
        return int(conn.execute(q).scalar_one())

    @staticmethod
    def _get(conn: Connection, reservation_id: str):  # noqa: ANN205
        row = conn.execute(select(cost_ledger).where(cost_ledger.c.id == reservation_id)).first()
        if row is None:
            raise KeyError(f"reservering {reservation_id} bestaat niet")
        return row
