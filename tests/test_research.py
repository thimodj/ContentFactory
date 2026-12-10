from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from factory.api import create_app
from factory.jobs import create_job, list_jobs
from factory.llm_cost import actual_eur, estimate_eur
from factory.research import load_strategy, norm_url

D = Decimal
AG = {"Authorization": "Bearer agent-token", "X-Agent": "research"}
ANTHROPIC = "  anthropic: {enabled: true, paid: true, monthly_cap_eur: 8, allowed_models: [claude-sonnet-5-5]}\n"


@pytest.fixture
def client(engine, policy, stop_file, tmp_path):
    policy.text = policy.text.replace("  mock:", ANTHROPIC + "  mock:")
    app = create_app(engine, tokens={"agents": "agent-token", "approval": "approval-token"},
                     policy_loader=policy, stop_file=stop_file, data_dir=tmp_path, providers={})
    with TestClient(app) as c:
        c.policy, c.data = policy, tmp_path
        yield c


# ── kosten ──
def test_actual_cost_from_usage():
    usage = {"input_tokens": 10_000, "output_tokens": 2_000, "cache_read_input_tokens": 1_000_000,
             "cache_creation_input_tokens": 0, "server_tool_use": {"web_search_requests": 3}}
    # 10k×$2 + 2k×$10 = $0,04 ; 1M cache-read × $0,10 = $0,10 ; 3 searches = $0,03 → $0,17 × 0,9
    assert actual_eur("claude-sonnet-5-5", usage, D("0.9")) == D("0.153")


def test_estimate_includes_search_tokens_and_fee():
    est = estimate_eur("claude-sonnet-5-5", 5_000, 8_000, 5, D("1"))
    assert est == (D(5_000 + 5 * 15_000) * 2 + D(8_000) * 10) / 1_000_000 + D("0.05")


def test_bad_usage_rejected():
    with pytest.raises(ValueError):
        actual_eur("claude-sonnet-5-5", {"input_tokens": -1}, D("1"))


# ── reserveren / afrekenen ──
def reserve(c, **kw):
    body = {"model": "claude-sonnet-5-5", "est_input_tokens": 5000, "max_output_tokens": 8000,
            "max_web_searches": 5, "purpose": "research", **kw}
    return c.post("/llm/reserve", headers=AG, json=body)


def test_reserve_and_settle_on_usage(client, guard):
    r = reserve(client)
    assert r.status_code == 200, r.text
    rid = r.json()["reservation_id"]
    s = client.post("/llm/settle", headers=AG, json={"reservation_id": rid, "usage": {
        "input_tokens": 20_000, "output_tokens": 3_000, "server_tool_use": {"web_search_requests": 2}}})
    assert s.json()["status"] == "settled"
    # ($0,04 + $0,03 + $0,02) × 0,9 = €0,081
    assert guard.status()["month_committed_micros"] == 81_000
    assert client.post("/llm/settle", headers=AG, json={"reservation_id": rid, "usage": {}}).status_code == 409


def test_reserve_denied_by_kill_switch(client):
    client.policy.set("production_enabled: true", "production_enabled: false")
    r = reserve(client)
    assert r.status_code == 403 and r.json()["detail"]["denied"] == "KILL_SWITCH"


def test_reserve_unknown_or_disallowed_model(client):
    assert reserve(client, model="claude-opus-9").status_code == 400          # geen prijs bekend
    assert reserve(client, model="claude-haiku-5-5").status_code == 403       # niet toegestaan in policy


def test_failed_call_released_unknown_kept(client, guard):
    rid = reserve(client).json()["reservation_id"]
    assert client.post("/llm/settle", headers=AG, json={"reservation_id": rid, "http_status": 529}).json()["status"] == "released"
    rid2 = reserve(client).json()["reservation_id"]
    assert client.post("/llm/settle", headers=AG, json={"reservation_id": rid2}).json()["status"] == "kept"
    assert guard.status()["open_reservations"] == 1


def test_settle_only_anthropic_reservations(client, guard):
    res = guard.reserve("paidprov", "m1", D("0.5"))
    assert client.post("/llm/settle", headers=AG, json={"reservation_id": res.id, "usage": {}}).status_code == 404


# ── research-rapport ──
CONTENT = [  # zoals in een echt Claude-antwoord
    {"type": "server_tool_use", "name": "web_search", "input": {"query": "x"}},
    {"type": "web_search_tool_result", "content": [
        {"type": "web_search_result", "url": "https://Example.com/a/", "title": "a"},
        {"type": "web_search_result", "url": "http://insecure.example/c", "title": "c"}]},
    {"type": "text", "text": "{...}", "citations": [{"url": "https://news.example.org/b#top"}]},
]


def settled_research(c, content=CONTENT):
    rid = reserve(c).json()["reservation_id"]
    r = c.post("/llm/settle", headers=AG, json={"reservation_id": rid, "content": content,
                                               "usage": {"input_tokens": 10, "output_tokens": 10}})
    assert r.json()["status"] == "settled"
    return rid


def post_report(c, ideas, rid=None, **kw):
    rid = rid or settled_research(c)
    body = {"report": {"market_notes": "x", "recommended_niche": "space facts", "ideas": ideas, **kw},
            "reservation_id": rid}
    return c.post("/research/report", headers=AG, json=body)


def idea(title, sources):
    return {"title": title, "hook": "Did you know...", "angle": "a", "why_now": "b", "sources": sources}


def test_report_creates_only_verified_new_ideas(client, engine):
    create_job(engine, "Black holes explained in 30 seconds")
    r = post_report(client, [
        idea("Why Mars is red", ["https://example.com/a"]),                       # bron in zoekresultaten
        idea("Black holes: explained in 30 seconds!", ["https://example.com/a"]),  # bestaat al
        idea("Made up fact", ["https://not-searched.example/x"]),                 # bron niet gezocht
        idea("Insecure source", ["http://insecure.example/c"]),                   # geen https
        idea("Neutron stars spin fast", ["https://news.example.org/b"]),          # uit citatie
    ])
    assert r.status_code == 200, r.text
    out = r.json()
    assert [c["title"] for c in out["created"]] == ["Why Mars is red", "Neutron stars spin fast"]
    assert {s["title"]: s["reason"] for s in out["skipped"]}["Black holes: explained in 30 seconds!"] == "bestaat al"
    job = next(j for j in list_jobs(engine) if j["title"] == "Why Mars is red")
    assert job["niche"] == (load_strategy().niche or "space facts") and job["state"] == "IDEA"
    assert (client.data / "research" / out["report_file"]).is_file()


def test_report_respects_max_ideas(client):
    n = load_strategy().research.ideas_per_run
    ideas = [idea(f"Unique idea number {i}", ["https://example.com/a"]) for i in range(n + 2)]
    out = post_report(client, ideas).json()
    assert len(out["created"]) == n and len(out["skipped"]) == 2


def test_report_schema_enforced(client):
    r = post_report(client, [idea("ok title", ["https://example.com/a"])],
                    niche_comparison=[{"niche": "x y", "demand": 9, "competition_gap": 1, "cost_fit": 1, "safety": 1}])
    assert r.status_code == 422


def test_context_contains_strategy_and_titles(client, engine):
    create_job(engine, "Existing title here")
    ctx = client.get("/research/context", headers=AG).json()
    assert ctx["language"] == "en" and ctx["market"] == "international"
    assert "Existing title here" in ctx["existing_titles"]


def test_norm_url():
    assert norm_url("https://A.com/x/#f") == "https://a.com/x"
    assert norm_url("http://a.com") is None and norm_url("javascript:alert(1)") is None


def test_context_skips_when_backlog_full(client, engine):
    from factory.research import MAX_OPEN_IDEAS
    assert client.get("/research/context", headers=AG).json()["skip"] is False
    for i in range(MAX_OPEN_IDEAS):
        create_job(engine, f"Backlog idea {i}")
    ctx = client.get("/research/context", headers=AG).json()
    assert ctx["skip"] is True and ctx["open_ideas"] == MAX_OPEN_IDEAS


def test_report_needs_settled_reservation_and_is_single_use(client):
    ideas = [idea("Why Mars is red", ["https://example.com/a"])]
    assert post_report(client, ideas, rid="00000000-0000-0000-0000-000000000000").status_code == 409
    open_rid = reserve(client).json()["reservation_id"]                     # niet afgerekend
    assert post_report(client, ideas, rid=open_rid).status_code == 409
    rid = settled_research(client)
    assert post_report(client, ideas, rid=rid).status_code == 200
    assert post_report(client, [idea("Other title", ["https://example.com/a"])], rid=rid).status_code == 409


def test_caller_supplied_urls_are_ignored(client):
    rid = settled_research(client, content=[])                              # geen zoekresultaten
    body = {"report": {"ideas": [idea("Why Mars is red", ["https://example.com/a"])]}, "reservation_id": rid,
            "search_result_urls": ["https://example.com/a"]}
    r = client.post("/research/report", headers=AG, json=body)
    assert r.status_code == 422  # extra veld bestaat niet meer
    body.pop("search_result_urls")
    out = client.post("/research/report", headers=AG, json=body).json()
    assert out["created"] == [] and out["skipped"][0]["reason"].startswith("geen bron")
