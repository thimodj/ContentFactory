import pytest

from factory.jobs import (
    HUMAN,
    MAX_ATTEMPTS,
    State,
    TransitionError,
    create_job,
    get_job,
    resume,
    transition,
)

S = State
HAPPY_PATH = [S.IDEA_APPROVED, S.SCRIPTED, S.SCRIPT_QA, S.ASSETS, S.RENDERED, S.MEDIA_QA,
              S.AWAITING_APPROVAL]


def advance_to_approval(engine, jid):
    for st in HAPPY_PATH:
        transition(engine, jid, st, actor="orchestrator")


def test_happy_path_with_human_approval(engine):
    jid = create_job(engine, "Test", niche="history")
    advance_to_approval(engine, jid)
    transition(engine, jid, S.SCHEDULED, actor=HUMAN)
    transition(engine, jid, S.PUBLISHED, actor="distribution")
    transition(engine, jid, S.MEASURED, actor="analytics")
    assert get_job(engine, jid)["state"] == S.MEASURED
    with pytest.raises(TransitionError):  # terminal
        transition(engine, jid, S.FAILED, actor="x")


def test_agent_cannot_self_approve(engine):
    jid = create_job(engine, "Test")
    advance_to_approval(engine, jid)
    with pytest.raises(TransitionError, match="menselijke goedkeuring"):
        transition(engine, jid, S.SCHEDULED, actor="orchestrator")


def test_cannot_skip_steps(engine):
    jid = create_job(engine, "Test")
    with pytest.raises(TransitionError):
        transition(engine, jid, S.PUBLISHED, actor="distribution")


def test_retry_until_max_then_failed(engine):
    jid = create_job(engine, "Test")
    transition(engine, jid, S.IDEA_APPROVED, actor="o")
    for i in range(MAX_ATTEMPTS):
        transition(engine, jid, S.FAILED_RETRYABLE, actor="o", note=f"fout {i}")
        dst = resume(engine, jid, actor="o")
        expected = S.IDEA_APPROVED if i < MAX_ATTEMPTS - 1 else S.FAILED
        assert dst == expected, i
    assert get_job(engine, jid)["state"] == S.FAILED


def test_blocked_budget_resumes_to_previous(engine):
    jid = create_job(engine, "Test")
    transition(engine, jid, S.IDEA_APPROVED, actor="o")
    transition(engine, jid, S.SCRIPTED, actor="o")
    transition(engine, jid, S.BLOCKED_BUDGET, actor="gateway", note="DAILY_CAP")
    assert resume(engine, jid, actor="o") == S.SCRIPTED


def test_blocked_policy_needs_human(engine):
    jid = create_job(engine, "Test")
    transition(engine, jid, S.BLOCKED_POLICY, actor="qa", note="ongefundeerde claim")
    with pytest.raises(TransitionError):
        resume(engine, jid, actor="orchestrator")
    assert resume(engine, jid, actor=HUMAN) == S.IDEA
