from decimal import Decimal

import pytest

from factory.agentlog import recent
from factory.budget import BudgetDenied
from factory.gateway import PaidCallGateway
from factory.providers.mock import MockProvider

D = Decimal


def make_gw(engine, guard, policy, provider):
    return PaidCallGateway(engine, guard, policy, {provider.name: provider})


def test_success_settles_actual_and_logs(engine, guard, policy):
    p = MockProvider("paidprov", cost_eur=D("0.25"))
    gw = make_gw(engine, guard, policy, p)
    res = gw.call("paidprov", "m1", {"x": 1}, agent="scriptwriter", job_id="j1", purpose="script")
    assert res.output == {"echo": {"x": 1}}
    assert guard.status()["month_committed_micros"] == 250_000
    entry = recent(engine, 1)[0]
    assert entry["outcome"] == "ok" and entry["agent"] == "scriptwriter" and entry["cost_micros"] == 250_000


def test_denied_call_never_reaches_provider(engine, guard, policy):
    policy.set("production_enabled: true", "production_enabled: false")
    p = MockProvider("paidprov", cost_eur=D("0.25"))
    gw = make_gw(engine, guard, policy, p)
    with pytest.raises(BudgetDenied):
        gw.call("paidprov", "m1", {}, agent="video_production")
    assert p.calls == 0
    assert recent(engine, 1)[0]["outcome"] == "denied"


def test_failure_not_charged_releases(engine, guard, policy):
    p = MockProvider("paidprov", cost_eur=D("1"), fail_with=RuntimeError("boom"), charged_on_fail=D("0"))
    gw = make_gw(engine, guard, policy, p)
    with pytest.raises(RuntimeError):
        gw.call("paidprov", "m1", {}, agent="a")
    assert guard.status()["month_committed_micros"] == 0


def test_failure_unknown_cost_keeps_reservation(engine, guard, policy):
    p = MockProvider("paidprov", cost_eur=D("1"), fail_with=TimeoutError("timeout"), charged_on_fail=None)
    gw = make_gw(engine, guard, policy, p)
    with pytest.raises(TimeoutError):
        gw.call("paidprov", "m1", {}, agent="a")
    s = guard.status()
    assert s["open_reservations"] == 1 and s["month_committed_micros"] == 1_000_000
    assert recent(engine, 1)[0]["outcome"] == "error"


def test_failure_charged_settles(engine, guard, policy):
    p = MockProvider("paidprov", cost_eur=D("1"), fail_with=RuntimeError("x"), charged_on_fail=D("0.6"))
    gw = make_gw(engine, guard, policy, p)
    with pytest.raises(RuntimeError):
        gw.call("paidprov", "m1", {}, agent="a")
    assert guard.status()["month_committed_micros"] == 600_000


def test_unregistered_provider(engine, guard, policy):
    gw = PaidCallGateway(engine, guard, policy, {})
    with pytest.raises(KeyError):
        gw.call("paidprov", "m1", {}, agent="a")
