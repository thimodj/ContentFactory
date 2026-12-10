"""Datalaag (SQLAlchemy Core). Lokaal SQLite, later PostgreSQL via FACTORY_DATABASE_URL.

Alle tijden worden als naïeve UTC-datetimes opgeslagen.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    Engine,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    event,
    insert,
    select,
)

from . import DATA_DIR

metadata = MetaData()

# Eén rij die bij elke budgetreservering vergrendeld wordt (PostgreSQL: SELECT ... FOR UPDATE).
budget_lock = Table("budget_lock", metadata, Column("id", Integer, primary_key=True))

cost_ledger = Table(
    "cost_ledger",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("created_at", DateTime, nullable=False),
    Column("updated_at", DateTime, nullable=False),
    Column("job_id", String(36), nullable=True),
    Column("provider", String(64), nullable=False),
    Column("model", String(128), nullable=False),
    Column("purpose", String(256), nullable=False, default=""),
    # reserved | settled | released | expired
    Column("status", String(16), nullable=False),
    Column("estimated_micros", BigInteger, nullable=False),
    Column("actual_micros", BigInteger, nullable=True),
    Column("policy_hash", String(16), nullable=False),
    Column("note", Text, nullable=True),
)
Index("ix_cost_ledger_created", cost_ledger.c.created_at)
Index("ix_cost_ledger_job", cost_ledger.c.job_id)
Index("ix_cost_ledger_status", cost_ledger.c.status)

jobs = Table(
    "jobs",
    metadata,
    Column("id", String(36), primary_key=True),
    Column("created_at", DateTime, nullable=False),
    Column("updated_at", DateTime, nullable=False),
    Column("kind", String(32), nullable=False),  # short | long
    Column("niche", String(128), nullable=True),
    Column("title", String(512), nullable=False),
    Column("state", String(32), nullable=False),
    Column("previous_state", String(32), nullable=True),
    Column("attempts", Integer, nullable=False, default=0),
    Column("last_error", Text, nullable=True),
    Column("payload", Text, nullable=False, default="{}"),  # JSON
)
Index("ix_jobs_state", jobs.c.state)

job_events = Table(
    "job_events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("job_id", String(36), ForeignKey("jobs.id"), nullable=False),
    Column("ts", DateTime, nullable=False),
    Column("from_state", String(32), nullable=True),
    Column("to_state", String(32), nullable=False),
    Column("actor", String(64), nullable=False),
    Column("note", Text, nullable=True),
)
Index("ix_job_events_job", job_events.c.job_id)

agent_log = Table(
    "agent_log",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ts", DateTime, nullable=False),
    Column("job_id", String(36), nullable=True),
    Column("agent", String(64), nullable=False),
    Column("action", String(128), nullable=False),
    Column("provider", String(64), nullable=True),
    Column("model", String(128), nullable=True),
    Column("input_tokens", Integer, nullable=True),
    Column("output_tokens", Integer, nullable=True),
    Column("cost_micros", BigInteger, nullable=True),
    Column("outcome", String(32), nullable=False),  # ok | denied | error
    Column("detail", Text, nullable=True),  # JSON
)
Index("ix_agent_log_ts", agent_log.c.ts)


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def default_url() -> str:
    url = os.environ.get("FACTORY_DATABASE_URL")
    if url:
        return url
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{(DATA_DIR / 'factory.db').as_posix()}"


def make_engine(url: str | None = None) -> Engine:
    engine = create_engine(url or default_url())
    if engine.dialect.name == "sqlite":
        _configure_sqlite(engine)
    return engine


def _configure_sqlite(engine: Engine) -> None:
    """Elke transactie start met BEGIN IMMEDIATE (schrijflock) zodat budgetcontroles
    en reserveringen atomair zijn, ook met meerdere processen/threads."""

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_conn, _record):  # noqa: ANN001
        dbapi_conn.isolation_level = None  # wij beheren BEGIN zelf
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.execute("PRAGMA journal_mode=WAL")
        cur.close()

    @event.listens_for(engine, "begin")
    def _on_begin(conn):  # noqa: ANN001
        conn.exec_driver_sql("BEGIN IMMEDIATE")


def init_db(engine: Engine) -> None:
    metadata.create_all(engine)
    with engine.begin() as conn:
        if conn.execute(select(budget_lock.c.id)).first() is None:
            conn.execute(insert(budget_lock).values(id=1))
