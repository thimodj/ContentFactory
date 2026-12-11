import pytest
from fastapi.testclient import TestClient

from factory.api import create_app
from factory.jobs import create_job, get_job

AG = {"Authorization": "Bearer agent-token", "X-Agent": "scriptwriter"}
ANTHROPIC = "  anthropic: {enabled: true, paid: true, monthly_cap_eur: 8, allowed_models: [claude-sonnet-5-5]}\n"
HF = "  higgsfield: {enabled: true, paid: true, monthly_cap_eur: 8, allowed_models: [nano_banana_3], eur_per_credit: 0.036}\n"
SRC = "https://earthsky.org/geminids/"
FETCHED = "https://science.nasa.gov/phaethon"


def strategy_with(mode, lo=25, hi=60):
    from factory.research import LengthTarget, load_strategy
    st = load_strategy()
    return st.model_copy(update={"production": st.production.model_copy(
        update={"mode": mode, "target_seconds": LengthTarget(min=lo, max=hi)})})


@pytest.fixture(autouse=True)
def images_mode(monkeypatch):
    monkeypatch.setattr("factory.api.load_strategy", lambda: strategy_with("images"))


@pytest.fixture
def client(engine, policy, stop_file, tmp_path):
    policy.text = policy.text.replace("  mock:", ANTHROPIC + HF + "  mock:")
    app = create_app(engine, tokens={"agents": "agent-token", "approval": "approval-token"},
                     policy_loader=policy, stop_file=stop_file, data_dir=tmp_path, providers={})
    with TestClient(app) as c:
        c.data = tmp_path
        yield c


def idea(engine, title="Tonight's Shooting Stars Are Dust From a Dead Rock"):
    return create_job(engine, title, niche="space", payload={"hook": "Those streaks?", "sources": [SRC]})


def settled(c, job_id, content=None):
    rid = c.post("/llm/reserve", headers=AG, json={"model": "claude-sonnet-5-5", "est_input_tokens": 5000,
                                                   "max_output_tokens": 4000, "purpose": "script",
                                                   "job_id": job_id}).json()["reservation_id"]
    content = content if content is not None else [
        {"type": "web_fetch_tool_result", "content": {"type": "web_fetch_result", "url": FETCHED}},
        {"type": "web_fetch_tool_result", "content": {"type": "web_fetch_tool_result_error", "error_code": "x"}}]
    r = c.post("/llm/settle", headers=AG, json={"reservation_id": rid, "content": content,
                                               "usage": {"input_tokens": 100, "output_tokens": 100}})
    assert r.json()["status"] == "settled"
    return rid


HOOK = "Those streaks in the sky tonight are not from a comet at all"


def script(**kw):
    body = ("The Geminid meteor shower peaks this week and it can show over one hundred meteors per hour "
            "under dark skies far away from the city lights where you live ")
    scenes = [{"narration": HOOK + ".", "image_prompt": "A bright meteor streaking over a dark desert, cinematic"}]
    scenes += [{"narration": body, "image_prompt": f"Night sky over mountains with meteors, angle {i}",
                "motion": "zoom_in"} for i in range(4)]
    s = {"title": "Dust From a Dead Rock", "hook": HOOK, "scenes": scenes,
         "claims": [{"text": "Geminids come from asteroid 3200 Phaethon", "source": FETCHED},
                    {"text": "Peak of 120 per hour", "source": SRC}],
         "caption": "Look up this week!", "hashtags": ["#space", "geminids"]}
    s.update(kw)
    return s


def test_next_approves_oldest_idea(client, engine):
    a = idea(engine, "First idea here")
    idea(engine, "Second idea here")
    job = client.post("/script/next", headers=AG).json()["job"]
    assert job["job_id"] == a and job["min_words"] == 62 and job["max_words"] == 150
    assert get_job(engine, a)["state"] == "IDEA_APPROVED"
    # herkansing gaat voor: dezelfde job komt terug zolang hij IDEA_APPROVED is
    assert client.post("/script/next", headers=AG).json()["job"]["job_id"] == a


def test_next_none_when_empty(client):
    assert client.post("/script/next", headers=AG).json() == {"job": None}


def test_submit_ok_moves_to_script_qa(client, engine):
    jid = idea(engine)
    client.post("/script/next", headers=AG)
    rid = settled(client, jid)
    r = client.post("/script/submit", headers=AG, json={"job_id": jid, "reservation_id": rid, "script": script()})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "ok", out
    assert out["info"]["est_media_cost_eur"] == "0.135"  # 5 × 0,75 × 0,036
    job = get_job(engine, jid)
    assert job["state"] == "SCRIPT_QA"
    assert (client.data / "jobs" / jid / "script" / "script.json").is_file()


def test_unsourced_claim_and_bad_prompts_rejected_after_two_attempts(client, engine):
    jid = idea(engine)
    client.post("/script/next", headers=AG)
    bad = script(claims=[{"text": "Made up", "source": "https://not-fetched.example/x"}])
    bad["scenes"][1]["image_prompt"] = "A sign with text saying GEMINIDS over a field"
    bad["scenes"][2]["image_prompt"] = "Photo from https://evil.example/a.png"
    out = client.post("/script/submit", headers=AG, json={"job_id": jid, "reservation_id": settled(client, jid),
                                                          "script": bad}).json()
    assert out["status"] == "retry"
    assert any("bron" in i for i in out["issues"]) and any("tekst in beeld" in i for i in out["issues"])
    assert any("URL" in i for i in out["issues"])
    assert get_job(engine, jid)["state"] == "IDEA_APPROVED"
    nxt = client.post("/script/next", headers=AG).json()["job"]
    assert nxt["job_id"] == jid and nxt["previous_issues"]
    out = client.post("/script/submit", headers=AG, json={"job_id": jid, "reservation_id": settled(client, jid),
                                                          "script": bad}).json()
    assert out["status"] == "rejected" and get_job(engine, jid)["state"] == "REJECTED"


def test_length_and_hook_checks(client, engine):
    jid = idea(engine)
    client.post("/script/next", headers=AG)
    short = script()
    short["scenes"] = short["scenes"][:4]
    for s in short["scenes"][1:]:
        s["narration"] = "Too short."
    short["hook"] = "Something completely different here"
    out = client.post("/script/submit", headers=AG, json={"job_id": jid, "reservation_id": settled(client, jid),
                                                          "script": short}).json()
    assert any("woorden" in i for i in out["issues"]) and any("hook" in i for i in out["issues"])


def test_submit_requires_matching_settled_script_reservation(client, engine):
    jid, other = idea(engine), idea(engine, "Another idea title")
    client.post("/script/next", headers=AG, params={"job_id": jid})
    rid_other = settled(client, other)
    body = {"job_id": jid, "reservation_id": rid_other, "script": script()}
    assert client.post("/script/submit", headers=AG, json=body).status_code == 409   # andere job
    rid = settled(client, jid)
    body["reservation_id"] = rid
    assert client.post("/script/submit", headers=AG, json=body).json()["status"] == "ok"
    assert client.post("/script/submit", headers=AG, json=body).status_code == 409   # eenmalig


def test_fetched_url_only_counts_when_fetch_succeeded(client, engine):
    jid = idea(engine)
    client.post("/script/next", headers=AG)
    rid = settled(client, jid, content=[{"type": "web_fetch_tool_result",
                                          "content": {"type": "web_fetch_tool_result_error", "error_code": "x"}}])
    out = client.post("/script/submit", headers=AG, json={"job_id": jid, "reservation_id": rid,
                                                          "script": script()}).json()
    assert any("Made" in i or "Phaethon" in i for i in out["issues"])


def test_video_mode_length_scene_words_and_credits(client, engine, monkeypatch):
    monkeypatch.setattr("factory.api.load_strategy", lambda: strategy_with("video", 25, 35))
    jid = idea(engine)
    nxt = client.post("/script/next", headers=AG).json()["job"]
    assert (nxt["min_words"], nxt["max_words"], nxt["max_words_per_scene"], nxt["media"]) == (62, 87, 25, "video")
    rid = settled(client, jid)
    out = client.post("/script/submit", headers=AG, json={"job_id": jid, "reservation_id": rid,
                                                          "script": script()}).json()
    assert any("voice-over is" in i for i in out["issues"]) and any("max 25" in i for i in out["issues"])
    # hook (13 w) + 4 × 16 woorden = 77 woorden ≈ 31 s
    good = script()
    body = "Every December our planet sweeps through this dusty trail and the grains burn up high above"
    for sc in good["scenes"][1:]:
        sc["narration"] = body
    client.post("/script/next", headers=AG)
    out = client.post("/script/submit", headers=AG, json={"job_id": jid, "reservation_id": settled(client, jid),
                                                          "script": good}).json()
    # clips 6+7+7+7+7 = 34 s × 7 credits = 238 credits × €0,036 = €8,57 > testplafond €3
    assert out["info"]["est_media_credits"] == "238" and out["info"]["media_model"] == "seedance_2_5"
    assert any("jobplafond" in i for i in out["issues"])
