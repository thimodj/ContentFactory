from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from factory import POLICY_PATH
from factory.budget import BudgetGuard
from factory.db import init_db, make_engine
from factory.policy import parse_policy

TEST_POLICY = """
version: 1
production_enabled: true
timezone: Europe/Amsterdam
fx: {usd_to_eur: 0.90}
budget:
  monthly_cap_eur: 10
  daily_cap_eur: 5
  per_job_cap_eur: 3
  per_call_cap_eur: 2
  estimate_safety_margin: 1.0
  reservation_ttl_minutes: 30
  alert_at_fraction: 0.8
providers:
  paidprov: {enabled: true, paid: true, monthly_cap_eur: 8, allowed_models: [m1]}
  cheapcap: {enabled: true, paid: true, monthly_cap_eur: 1, allowed_models: [m1]}
  offprov:  {enabled: false, paid: true, monthly_cap_eur: 5, allowed_models: [m1]}
  mock:     {enabled: true, paid: false, monthly_cap_eur: 0, allowed_models: [mock-model]}
production:
  max_masters_per_day: 1
  require_human_approval: true
  platforms:
    tiktok: {enabled: true, mode: aggregator, max_posts_per_day: 1}
learning:
  min_videos_per_variant: 10
  min_days_measured: 7
  auto_adjustable: [hook_weights]
  video_length_seconds: {min: 25, max: 60}
"""


class PolicyBox:
    """Veranderbaar beleid voor tests (simuleert dat de eigenaar policy.yaml aanpast)."""

    def __init__(self, text: str = TEST_POLICY):
        self.text = text

    def __call__(self):
        return parse_policy(self.text), "testhash"

    def set(self, old: str, new: str) -> None:
        assert old in self.text, old
        self.text = self.text.replace(old, new)


class Clock:
    def __init__(self, now: datetime):
        self.now = now

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def engine(tmp_path: Path):
    eng = make_engine(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    init_db(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def policy() -> PolicyBox:
    return PolicyBox()


@pytest.fixture
def clock() -> Clock:
    return Clock(datetime(2026, 12, 9, 12, 0, 0))  # naïeve UTC


@pytest.fixture
def stop_file(tmp_path: Path) -> Path:
    return tmp_path / "STOP"


@pytest.fixture
def guard(engine, policy, clock, stop_file) -> BudgetGuard:
    return BudgetGuard(engine, policy, stop_file=stop_file, clock=clock)


@pytest.fixture
def real_policy_path() -> Path:
    return POLICY_PATH
