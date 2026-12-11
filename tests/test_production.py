import json
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from factory.api import create_app
from factory.jobs import State, create_job, get_job, resume, transition
from factory.media.pipeline import ShortResult
from factory.media.qa import QAIssue, QAReport
from factory.providers.base import Provider, ProviderResult
from factory.providers.higgsfield import HiggsfieldError, HiggsfieldPending

AG = {"Authorization": "Bearer agent-token", "X-Agent": "producer"}
HF = "  higgsfield: {enabled: true, paid: true, monthly_cap_eur: 8, allowed_models: [nano_banana_3], eur_per_credit: 0.036}\n"


class FakeImages(Provider):
    def __init__(self):
        self.calls, self.fail_at, self.pending_at, self.ready = [], None, None, False
        self.collected = []

    def collect(self, job_id, wait="2m"):
        self.collected.append(job_id)
        if not self.ready:
            raise HiggsfieldPending(job_id, "nog bezig")
        return [f"https://cdn.example/{job_id}.png"]

    def estimate_cost_eur(self, model, request, policy):
        return Decimal("0.027")

    def execute(self, model, request):
        self.calls.append(request)
        if self.fail_at == len(self.calls):
            raise HiggsfieldError("boom")
        if self.pending_at == len(self.calls):
            raise HiggsfieldPending("hf-77", "time-out", Decimal("0.027"))
        return ProviderResult(output={"urls": [f"https://cdn.example/{len(self.calls)}.png"], "job_id": "x"},
                              actual_cost_eur=Decimal("0.027"))

    def charged_on_failure(self, model, request, err):
        return Decimal(0)


def fake_download(url, dest, name):
    dest.mkdir(parents=True, exist_ok=True)
    f = dest / f"{name}.png"
    f.write_bytes(b"png")
    return f


def strategy_with(mode, **kw):
    from factory.research import load_strategy
    st = load_strategy()
    return st.model_copy(update={"production": st.production.model_copy(update={"mode": mode, **kw})})


@pytest.fixture
def mode():
    return "images"


@pytest.fixture
def setup(engine, policy, stop_file, tmp_path, monkeypatch, mode):
    monkeypatch.setattr("factory.api.load_strategy", lambda: strategy_with(mode))
    policy.text = policy.text.replace("  mock:", HF + "  mock:")
    imgs, renders = FakeImages(), []
    qa_ok = {"v": True}

    def render(script, images, workdir, **kw):
        renders.append((script, images, kw))
        workdir.mkdir(parents=True, exist_ok=True)
        v = (workdir / "short.mp4").resolve()
        v.write_bytes(b"mp4")
        issues = [] if qa_ok["v"] else [QAIssue("loudness", "te zacht", "error")]
        return ShortResult(video=v, voiceover=workdir / "v.wav", captions=workdir / "c.ass", qa=QAReport(issues=issues))

    app = create_app(engine, tokens={"agents": "agent-token", "approval": "approval-token"}, policy_loader=policy,
                     stop_file=stop_file, data_dir=tmp_path, providers={"higgsfield": imgs},
                     downloader=fake_download, render_fn=render)
    app.state.renders = renders
    with TestClient(app) as c:
        yield c, imgs, renders, qa_ok, tmp_path, policy


def scripted_job(engine, data_dir, n=3):
    jid = create_job(engine, "Shooting stars")
    for s in (State.IDEA_APPROVED, State.SCRIPTED, State.SCRIPT_QA):
        transition(engine, jid, s, actor="test")
    scenes = [{"narration": "word " * (i + 1), "image_prompt": f"meteor {i}", "motion": "zoom_in"} for i in range(n)]
    d = data_dir / "jobs" / jid / "script"
    d.mkdir(parents=True)
    (d / "script.json").write_text(json.dumps({"script": {"scenes": scenes}}), encoding="utf-8")
    return jid


def test_produce_happy_path(setup, engine):
    c, imgs, renders, _qa, data, _p = setup
    jid = scripted_job(engine, data)
    out = c.post("/produce/next", headers=AG).json()
    assert out["status"] == "awaiting_approval", out
    assert get_job(engine, jid)["state"] == "AWAITING_APPROVAL"
    assert len(imgs.calls) == 3
    assert imgs.calls[0]["params"] == {"prompt": "meteor 0", "aspect_ratio": "9:16", "resolution": "2k"}
    script, images, kw = renders[0]
    assert script == "word word word word word word"
    assert [p.name for p in images] == ["scene-01.png", "scene-02.png", "scene-03.png"]
    assert kw["weights"] == [1.0, 2.0, 3.0] and kw["motions"] == ["zoom_in"] * 3
    assert out["video"] == f"jobs/{jid}/render/short.mp4"


def test_resume_after_failure_does_not_pay_twice(setup, engine):
    c, imgs, _r, _qa, data, _p = setup
    jid = scripted_job(engine, data)
    imgs.fail_at = 2
    out = c.post("/produce/next", headers=AG).json()
    assert out["status"] == "retryable" and get_job(engine, jid)["state"] == "FAILED_RETRYABLE"
    resume(engine, jid, actor="orchestrator")
    imgs.fail_at = None
    out = c.post("/produce/next", headers=AG).json()
    assert out["status"] == "awaiting_approval"
    assert out["media_reused"] == 1 and out["media_made"] == 2
    assert len(imgs.calls) == 4  # 1 ok + 1 fout + 2 bij hervatten


def test_qa_failure_retries_then_fails(setup, engine):
    c, imgs, _r, qa_ok, data, _p = setup
    jid = scripted_job(engine, data)
    qa_ok["v"] = False
    assert c.post("/produce/next", headers=AG).json()["status"] == "qa_failed"
    assert get_job(engine, jid)["state"] == "ASSETS"
    assert c.post("/produce/next", headers=AG).json()["status"] == "failed"
    assert get_job(engine, jid)["state"] == "FAILED"
    assert len(imgs.calls) == 3  # tweede render maakte geen nieuwe beelden


def test_kill_switch_blocks_before_any_image(setup, engine):
    c, imgs, renders, _qa, data, policy = setup
    jid = scripted_job(engine, data)
    policy.set("production_enabled: true", "production_enabled: false")
    out = c.post("/produce/next", headers=AG).json()
    assert out["status"] == "blocked_budget" and get_job(engine, jid)["state"] == "BLOCKED_BUDGET"
    assert imgs.calls == [] and renders == []


def test_nothing_to_do(setup):
    c = setup[0]
    assert c.post("/produce/next", headers=AG).json()["status"] == "nothing_to_do"


def test_review_page_escapes_llm_text(engine, tmp_path):
    from factory.review import build_page
    jid = create_job(engine, "t")
    d = tmp_path / "jobs" / jid / "script"
    d.mkdir(parents=True)
    s = {"title": "<script>alert(1)</script>", "caption": "c", "hashtags": ["space"],
         "scenes": [{"narration": "<img src=x onerror=alert(1)>", "image_prompt": "p"}],
         "claims": [{"text": "t", "source": "javascript:alert(1)"}, {"text": "u", "source": "https://ok.example/a"}]}
    (d / "script.json").write_text(json.dumps({"script": s, "writer": "w"}), encoding="utf-8")
    html_ = build_page(tmp_path, get_job(engine, jid)).read_text(encoding="utf-8")
    assert "<script>" not in html_ and "<img" not in html_
    assert 'href="javascript' not in html_ and 'href="https://ok.example/a"' in html_


def test_pending_image_is_collected_not_paid_again(setup, engine):
    c, imgs, _r, _qa, data, _p = setup
    jid = scripted_job(engine, data)
    imgs.pending_at = 2
    out = c.post("/produce/next", headers=AG).json()
    assert out["status"] == "retryable" and out["pending"] == "hf-77"
    resume(engine, jid, actor="orchestrator")
    out = c.post("/produce/next", headers=AG).json()           # nog niet klaar → geen nieuwe betaling
    assert out["status"] == "retryable" and len(imgs.calls) == 2
    resume(engine, jid, actor="orchestrator")
    imgs.ready, imgs.pending_at = True, None
    out = c.post("/produce/next", headers=AG).json()
    assert out["status"] == "awaiting_approval", out
    assert out["media_collected"] == 1 and out["media_made"] == 1 and len(imgs.calls) == 3
    assert json.loads(get_job(engine, jid)["payload"])["pending_images"] == {}


def test_render_crash_is_retryable(setup, engine, monkeypatch):
    c, _i, renders, _qa, data, _p = setup
    jid = scripted_job(engine, data)
    renders.append("crash")
    import factory.production as prod
    real = prod.produce

    def crashing(*a, **k):
        k["tools"].render_fn = lambda *x, **y: (_ for _ in ()).throw(RuntimeError("ffmpeg weg"))
        return real(*a, **k)
    monkeypatch.setattr("factory.api.produce", crashing)
    out = c.post("/produce/next", headers=AG).json()
    assert out["status"] == "retryable" and get_job(engine, jid)["state"] == "FAILED_RETRYABLE"



# ── stand video (Seedance) ──
class FakeVideos(FakeImages):
    def __init__(self, balance="1000"):
        super().__init__()
        self._balance, self.quotes = Decimal(balance), []

    def execute(self, model, request):
        res = super().execute(model, request)
        res.output["urls"] = [u.replace(".png", ".mp4") for u in res.output["urls"]]
        return res

    def balance(self):
        return self._balance

    def quote_credits(self, model, params):
        self.quotes.append((model, params["duration"]))
        return Decimal(7 * params["duration"])


def fake_dl_any(url, dest, name):
    dest.mkdir(parents=True, exist_ok=True)
    f = dest / f"{name}{Path(url).suffix}"
    f.write_bytes(b"media")
    return f


@pytest.fixture
def video(engine, policy, stop_file, tmp_path, monkeypatch):
    from factory.media.pipeline import VoicePlan
    monkeypatch.setattr("factory.api.load_strategy", lambda: strategy_with("video"))
    policy.text = policy.text.replace("  mock:", HF.replace("[nano_banana_3]", "[seedance_2_5]") + "  mock:")
    vids, calls = FakeVideos(), {"plan": 0, "assemble": []}
    state = {"match": 0.97}

    def plan_voice(texts, workdir, **kw):
        calls["plan"] += 1
        workdir.mkdir(parents=True, exist_ok=True)
        (workdir / "voiceover.wav").write_bytes(b"wav")
        (workdir / "words.json").write_text("[]", encoding="utf-8")
        return VoicePlan(workdir / "voiceover.wav", [], state["match"], 13.4, [3.2, 5.6, 4.6][:len(texts)])

    def assemble(plan, media, workdir, **kw):
        calls["assemble"].append((plan.spans, [m.name for m in media]))
        v = (workdir / "short.mp4").resolve()
        v.write_bytes(b"mp4")
        return ShortResult(video=v, voiceover=workdir / "v.wav", captions=workdir / "c.ass", qa=QAReport())

    app = create_app(engine, tokens={"agents": "agent-token", "approval": "approval-token"}, policy_loader=policy,
                     stop_file=stop_file, data_dir=tmp_path, providers={"higgsfield": vids},
                     downloader=fake_dl_any, plan_voice_fn=plan_voice, assemble_fn=assemble)
    with TestClient(app) as c:
        yield c, vids, calls, state, tmp_path, policy


def test_video_mode_clips_match_voice_durations(video, engine):
    c, vids, calls, _s, data, _p = video
    jid = scripted_job(engine, data)
    out = c.post("/produce/next", headers=AG).json()
    assert out["status"] == "awaiting_approval", out
    assert out["clip_seconds"] == [4, 6, 5]            # 3,2 → min 4 · 5,6 → 6 · 4,6 → 5
    p = vids.calls[0]["params"]
    assert p["duration"] == 4 and p["resolution"] == "720p" and p["generate_audio"] is False
    assert p["mode"] == "t2v" and p["aspect_ratio"] == "9:16"
    assert "meteor 0" in p["prompt"] and "slow camera push-in" in p["prompt"] and "no text" in p["prompt"]
    assert calls["assemble"][0][1] == ["scene-01.mp4", "scene-02.mp4", "scene-03.mp4"]
    assert sorted(d for _m, d in vids.quotes) == [4, 5, 6]


def test_video_mode_not_enough_credits_pays_nothing(video, engine):
    c, vids, _calls, _s, data, _p = video
    jid = scripted_job(engine, data)
    vids._balance = Decimal("100")                    # nodig 7×(4+6+5) = 105
    out = c.post("/produce/next", headers=AG).json()
    assert out["status"] == "blocked_budget" and out["credits_needed"] == "105"
    assert vids.calls == [] and get_job(engine, jid)["state"] == "BLOCKED_BUDGET"


def test_video_mode_bad_voice_fails_before_paying(video, engine):
    c, vids, _calls, state, data, _p = video
    jid = scripted_job(engine, data)
    state["match"] = 0.6
    out = c.post("/produce/next", headers=AG).json()
    assert out["status"] == "failed" and vids.calls == [] and get_job(engine, jid)["state"] == "FAILED"


def test_video_mode_resume_reuses_voice_plan_and_clips(video, engine):
    c, vids, calls, _s, data, _p = video
    jid = scripted_job(engine, data)
    vids.fail_at = 3
    assert c.post("/produce/next", headers=AG).json()["status"] == "retryable"
    resume(engine, jid, actor="orchestrator")
    vids.fail_at = None
    out = c.post("/produce/next", headers=AG).json()
    assert out["status"] == "awaiting_approval" and out["media_reused"] == 2 and out["media_made"] == 1
    assert calls["plan"] == 1                          # stem niet opnieuw gemaakt → zelfde clipduren
    assert out["clip_seconds"] == [4, 6, 5]


def test_video_mode_kill_switch_skips_balance_and_quotes(video, engine):
    c, vids, _calls, _s, data, policy = video
    jid = scripted_job(engine, data)
    policy.set("production_enabled: true", "production_enabled: false")
    out = c.post("/produce/next", headers=AG).json()
    assert out["status"] == "blocked_budget" and vids.quotes == [] and vids.calls == []


def test_video_prompt_does_not_repeat_style():
    from factory.production import video_prompt
    style = "Cinematic, photorealistic, smooth slow camera motion, no text."
    once = video_prompt({"image_prompt": "Low sun over snow. " + style, "motion": "zoom_in"}, style)
    assert once.count("Cinematic") == 1 and "slow camera push-in" in once
    added = video_prompt({"image_prompt": "Low sun over snow", "motion": "pan_left"}, style)
    assert added.endswith(style)


def test_export_for_upload(engine, tmp_path):
    from factory.review import export_for_upload
    jid = create_job(engine, "t")
    (tmp_path / "jobs" / jid / "script").mkdir(parents=True)
    (tmp_path / "jobs" / jid / "render").mkdir(parents=True)
    (tmp_path / "jobs" / jid / "render" / "short.mp4").write_bytes(b"mp4")
    s = {"title": "Why the Sun 'Stands Still' on Dec/21?", "caption": "Look up!", "hashtags": ["space", "#sun"],
         "claims": [{"text": "x", "source": "https://a.example"}], "scenes": []}
    (tmp_path / "jobs" / jid / "script" / "script.json").write_text(json.dumps({"script": s}), encoding="utf-8")
    out = export_for_upload(tmp_path, get_job(engine, jid), dest=tmp_path / "up")
    assert out.read_bytes() == b"mp4" and "/" not in out.name and "?" not in out.name
    txt = out.with_suffix(".txt").read_text(encoding="utf-8")
    assert "Look up!" in txt and "#space #sun" in txt
