import threading
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from factory.budget import BudgetDenied, BudgetGuard, DenyReason, LedgerStateError, period_starts_utc
from factory.db import cost_ledger, make_engine
from factory.money import to_micros

D = Decimal


def deny_reason(fn):
    with pytest.raises(BudgetDenied) as e:
        fn()
    return e.value.reason


def test_reserve_and_settle(guard):
    r = guard.reserve("paidprov", "m1", D("1.00"), job_id="j1", purpose="test")
    guard.settle(r.id, D("0.40"))
    s = guard.status()
    assert s["month_committed_micros"] == to_micros(D("0.40"))
    assert s["open_reservations"] == 0


def test_kill_switch_blocks_paid_but_not_free(guard, policy):
    policy.set("production_enabled: true", "production_enabled: false")
    assert deny_reason(lambda: guard.reserve("paidprov", "m1", D("0.01"))) == DenyReason.KILL_SWITCH
    guard.reserve("mock", "mock-model", D("0"))  # gratis provider mag wel


def test_stop_file_blocks_everything(guard, stop_file):
    stop_file.write_text("stop")
    assert deny_reason(lambda: guard.reserve("mock", "mock-model", D("0"))) == DenyReason.STOP_FILE


@pytest.mark.parametrize("provider,model,amount,reason", [
    ("onbekend", "m1", "0.1", DenyReason.PROVIDER_UNKNOWN),
    ("offprov", "m1", "0.1", DenyReason.PROVIDER_DISABLED),
    ("paidprov", "duur-model", "0.1", DenyReason.MODEL_NOT_ALLOWED),
    ("paidprov", "m1", "-1", DenyReason.INVALID_ESTIMATE),
    ("paidprov", "m1", "2.01", DenyReason.PER_CALL_CAP),
    ("cheapcap", "m1", "1.01", DenyReason.PROVIDER_CAP),
])
def test_static_denials(guard, provider, model, amount, reason):
    assert deny_reason(lambda: guard.reserve(provider, model, D(amount))) == reason


def test_per_job_cap(guard):
    guard.reserve("paidprov", "m1", D("2"), job_id="j1")
    assert deny_reason(lambda: guard.reserve("paidprov", "m1", D("1.5"), job_id="j1")) == DenyReason.PER_JOB_CAP
    guard.reserve("paidprov", "m1", D("1.5"), job_id="j2")  # andere job mag wel


def test_daily_cap(guard):
    for i in range(2):
        guard.reserve("paidprov", "m1", D("2"), job_id=f"j{i}")
    assert deny_reason(lambda: guard.reserve("paidprov", "m1", D("1.5"), job_id="j9")) == DenyReason.DAILY_CAP


def test_monthly_cap_across_days(guard, clock):
    # 2 dagen × €4 = €8 (provider-cap ook 8) → dag 3 moet op maand of provider stuiten
    for day in range(2):
        clock.now = datetime(2026, 12, 2 + day, 12)
        guard.reserve("paidprov", "m1", D("2"), job_id=f"a{day}")
        guard.reserve("paidprov", "m1", D("2"), job_id=f"b{day}")
    clock.now = datetime(2026, 12, 4, 12)
    guard.reserve("cheapcap", "m1", D("1"))
    assert deny_reason(lambda: guard.reserve("paidprov", "m1", D("1.5"))) in (
        DenyReason.MONTHLY_CAP, DenyReason.PROVIDER_CAP)
    assert deny_reason(lambda: guard.reserve("cheapcap", "m1", D("0.5"))) in (
        DenyReason.MONTHLY_CAP, DenyReason.PROVIDER_CAP)


def test_new_month_resets(guard, clock):
    for day in (29, 30):  # €8 in november = provider-plafond vol
        clock.now = datetime(2026, 11, day, 12)
        guard.reserve("paidprov", "m1", D("2"), job_id=f"a{day}")
        guard.reserve("paidprov", "m1", D("2"), job_id=f"b{day}")
    assert deny_reason(lambda: guard.reserve("paidprov", "m1", D("1"))) == DenyReason.PROVIDER_CAP
    clock.now = datetime(2026, 12, 1, 12)
    guard.reserve("paidprov", "m1", D("2"))  # december: weer ruimte


def test_safety_margin_applied(guard, policy):
    policy.set("estimate_safety_margin: 1.0", "estimate_safety_margin: 1.5")
    r = guard.reserve("paidprov", "m1", D("1"))
    assert r.estimated_micros == to_micros(D("1.5"))
    assert deny_reason(lambda: guard.reserve("paidprov", "m1", D("1.4"))) == DenyReason.PER_CALL_CAP


def test_release_frees_budget(guard):
    r1 = guard.reserve("paidprov", "m1", D("2"), job_id="j")
    guard.reserve("paidprov", "m1", D("1"), job_id="j")
    assert deny_reason(lambda: guard.reserve("paidprov", "m1", D("0.5"), job_id="j")) == DenyReason.PER_JOB_CAP
    guard.release(r1.id)
    guard.reserve("paidprov", "m1", D("0.5"), job_id="j")


def test_double_settle_and_release_rejected(guard):
    r = guard.reserve("paidprov", "m1", D("1"))
    guard.settle(r.id, D("1"))
    with pytest.raises(LedgerStateError):
        guard.settle(r.id, D("1"))
    with pytest.raises(LedgerStateError):
        guard.release(r.id)
    with pytest.raises(KeyError):
        guard.settle("bestaat-niet", D("1"))


def test_overrun_is_recorded(guard, engine):
    r = guard.reserve("paidprov", "m1", D("0.5"))
    guard.settle(r.id, D("0.9"))
    with engine.connect() as c:
        row = c.execute(select(cost_ledger).where(cost_ledger.c.id == r.id)).first()
    assert row.actual_micros == to_micros(D("0.9"))
    assert "OVERSCHRIJDING" in row.note


def test_stale_reservation_expires_but_still_counts(guard, clock):
    r = guard.reserve("paidprov", "m1", D("2"), job_id="j")
    clock.now += timedelta(minutes=31)
    s = guard.status()
    assert s["expired_unreconciled"] == 1 and s["open_reservations"] == 0
    assert s["month_committed_micros"] == to_micros(D("2"))  # telt conservatief mee
    guard.settle(r.id, D("0.3"))  # late reconciliatie toegestaan
    assert guard.status()["month_committed_micros"] == to_micros(D("0.3"))


def test_period_boundaries_use_local_timezone():
    from zoneinfo import ZoneInfo
    # 23:30 UTC op 31 dec = 00:30 lokaal op 1 jan → nieuwe dag én maand.
    day, month = period_starts_utc(datetime(2026, 12, 31, 23, 30), ZoneInfo("Europe/Amsterdam"))
    assert day == datetime(2026, 12, 31, 23, 0) and month == datetime(2026, 12, 31, 23, 0)


def test_concurrent_reservations_never_exceed_cap(tmp_path, policy):
    """20 threads (elk eigen engine/verbinding) proberen tegelijk €1 te reserveren bij dagplafond €5."""
    url = f"sqlite:///{(tmp_path / 'conc.db').as_posix()}"
    from factory.db import init_db
    init_db(make_engine(url))
    ok, denied, errors = [], [], []
    barrier = threading.Barrier(20)

    def worker(i):
        eng = make_engine(url)
        g = BudgetGuard(eng, policy, clock=lambda: datetime(2026, 12, 9, 12))
        barrier.wait()
        try:
            g.reserve("paidprov", "m1", D("1"), job_id=f"c{i}")
            ok.append(i)
        except BudgetDenied:
            denied.append(i)
        except Exception as e:  # noqa: BLE001
            errors.append(e)
        finally:
            eng.dispose()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(ok) == 5 and len(denied) == 15
