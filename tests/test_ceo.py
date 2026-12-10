from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from factory.api import create_app
from factory.ceo import MAX_AWAITING_APPROVAL, compute_status
from factory.jobs import State
from factory.policy import parse_policy
from tests.conftest import TEST_POLICY

NOW = datetime(2026, 12, 10, 9, 0)  # naïeve UTC
AG = {"Authorization": "Bearer agent-token", "X-Agent": "ceo"}


def budget(day=0, month=0, **kw):
    return {"day_cap_micros": 5_000_000, "day_committed_micros": day, "month_cap_micros": 10_000_000,
            "month_committed_micros": month, "stop_file_active": False, "expired_unreconciled": 0, **kw}


def job(state, created=NOW):
    return {"state": state, "created_at": created}


P = parse_policy(TEST_POLICY)  # per_job 3, daily 5, max_masters 1, production on


def test_go_when_all_clear():
    s = compute_status(P, budget(), [], NOW)
    assert s["go"] and s["max_new_videos"] == 1 and s["blockers"] == []


def test_kill_switch_blocks():
    p = parse_policy(TEST_POLICY.replace("production_enabled: true", "production_enabled: false"))
    s = compute_status(p, budget(), [], NOW)
    assert not s["go"] and s["max_new_videos"] == 0 and "kill-switch" in s["blockers"][0]


def test_stop_file_and_unreconciled_block():
    s = compute_status(P, budget(stop_file_active=True, expired_unreconciled=2), [], NOW)
    assert not s["go"] and len(s["blockers"]) == 2


def test_budget_too_low_for_a_video():
    s = compute_status(P, budget(day=2_500_000), [], NOW)  # 2,50 over < 3,00 per video
    assert not s["go"] and "budget" in s["blockers"][0]


def test_daily_max_counts_jobs_started_today():
    s = compute_status(P, budget(), [job(State.SCRIPTED)], NOW)
    assert not s["go"] and "dagmaximum" in s["blockers"][0]
    s = compute_status(P, budget(), [job(State.SCRIPTED, NOW - timedelta(days=1))], NOW)
    assert s["go"]
    s = compute_status(P, budget(), [job(State.REJECTED)], NOW)  # afgewezen telt niet
    assert s["go"]


def test_too_many_awaiting_approval():
    old = NOW - timedelta(days=2)
    s = compute_status(P, budget(), [job(State.AWAITING_APPROVAL, old)] * MAX_AWAITING_APPROVAL, NOW)
    assert not s["go"] and "goedkeuring" in s["blockers"][0]
    assert s["jobs"]["awaiting_approval"] == MAX_AWAITING_APPROVAL


def make_client(engine, policy, stop_file, tmp_path):
    app = create_app(engine, tokens={"agents": "agent-token", "approval": "approval-token"},
                     policy_loader=policy, stop_file=stop_file, data_dir=tmp_path, providers={})
    return TestClient(app)


def test_dagplan_is_clamped_to_status(engine, policy, stop_file, tmp_path):
    c = make_client(engine, policy, stop_file, tmp_path)
    assert c.get("/ceo/status", headers=AG).json()["max_new_videos"] == 1
    r = c.post("/ceo/dagplan", headers=AG, json={"videos_today": 5, "focus": "x", "escalations": ["kies niche"]})
    assert r.status_code == 200
    assert r.json()["videos_today"] == 1 and r.json()["clamped"] is True
    latest = c.get("/ceo/dagplan", headers=AG).json()
    assert latest["videos_today"] == 1 and latest["escalations"] == ["kies niche"]


def test_dagplan_zero_when_blocked(engine, policy, stop_file, tmp_path):
    policy.set("production_enabled: true", "production_enabled: false")
    c = make_client(engine, policy, stop_file, tmp_path)
    r = c.post("/ceo/dagplan", headers=AG, json={"videos_today": 1})
    assert r.json()["videos_today"] == 0 and r.json()["status_blockers"]


def test_dagplan_validation(engine, policy, stop_file, tmp_path):
    c = make_client(engine, policy, stop_file, tmp_path)
    assert c.post("/ceo/dagplan", headers=AG, json={"videos_today": -1}).status_code == 422
    assert c.post("/ceo/dagplan", headers=AG, json={"videos_today": 1, "escalations": ["x"] * 6}).status_code == 422
    assert c.get("/ceo/dagplan", headers=AG).status_code == 404
    assert c.get("/ceo/status").status_code in (401, 403)
