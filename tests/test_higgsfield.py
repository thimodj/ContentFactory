"""Higgsfield-adapter met een nep-CLI: er gaat nooit iets naar de echte dienst."""

import json
from pathlib import Path
from decimal import Decimal

import pytest

from factory.agentlog import recent
from factory.budget import BudgetDenied, DenyReason
from factory.gateway import PaidCallGateway
from factory.providers.higgsfield import (
    CliResult,
    HiggsfieldError,
    HiggsfieldJobFailed,
    HiggsfieldPending,
    HiggsfieldNotSubmitted,
    HiggsfieldProvider,
    params_to_args,
)

D = Decimal
HF_LINE = "  higgsfield: {enabled: true, paid: true, monthly_cap_eur: 8, allowed_models: [kling3_0_turbo], eur_per_credit: 0.04}\n"
REQ = {"params": {"prompt": "slow push-in", "duration": 5, "aspect_ratio": "9:16"}, "wait_timeout": "1m"}


SCHEMA = {"params": [{"name": "prompt", "type": "string"}, {"name": "duration", "type": "integer"},
                     {"name": "aspect_ratio", "type": "string"}, {"name": "resolution", "type": "string"},
                     {"name": "start_image", "type": "object|null"}, {"name": "image_references", "type": "array"},
                     {"name": "input_frame", "type": "object"}, {"name": "style", "type": "string"},
                     {"name": "flag", "type": "boolean"}, {"name": "weird", "type": "file"}]}


class FakeCli:
    def __init__(self, credits=7.5, create=None, wait=None, cost_rc=0, create_rc=0, wait_rc=0):
        self.calls: list[list[str]] = []
        self.credits, self.cost_rc, self.create_rc, self.wait_rc = credits, cost_rc, create_rc, wait_rc
        self.create = create if create is not None else ["job-123"]  # live gezien: lijst job-id's
        self.wait = wait if wait is not None else {"id": "job-123", "status": "completed",
                                                  "result": {"url": "https://cdn.example/v.mp4"}}

    def __call__(self, args, timeout_s):
        self.calls.append(args)
        if args[:2] == ["model", "get"]:
            return CliResult(0, json.dumps(SCHEMA), "")
        sub = args[1]
        if sub == "cost":
            return CliResult(self.cost_rc, json.dumps({"credits": self.credits}), "Error: Unknown params: x")
        if sub == "create":
            return CliResult(self.create_rc, json.dumps(self.create), "Error: create failed")
        if sub == "wait":
            return CliResult(self.wait_rc, json.dumps(self.wait), "Error: timeout")
        raise AssertionError(args)

    def subcommands(self):
        return [a[1] for a in self.calls if a[0] == "generate"]


@pytest.fixture
def hf_policy(policy):
    policy.text = policy.text.replace("  mock:", HF_LINE + "  mock:")
    return policy


def gw(engine, guard, policy, cli):
    return PaidCallGateway(engine, guard, policy, {"higgsfield": HiggsfieldProvider(runner=cli)})


def test_params_to_args():
    assert params_to_args({"prompt": "a b", "duration": 5, "x": None, "flag": True}) == [
        "--prompt=a b", "--duration=5", "--flag=true"]
    with pytest.raises(HiggsfieldNotSubmitted):
        params_to_args({"bad name; rm": 1})
    with pytest.raises(HiggsfieldNotSubmitted):
        params_to_args({"workspace": "x"})


def test_success_settles_exact_credits_not_margin(engine, guard, hf_policy):
    hf_policy.set("estimate_safety_margin: 1.0", "estimate_safety_margin: 1.5")
    cli = FakeCli(credits=7.5)
    res = gw(engine, guard, hf_policy, cli).call("higgsfield", "kling3_0_turbo", REQ, agent="video_production",
                                                job_id="j1", purpose="clip")
    assert cli.subcommands() == ["cost", "create", "wait"]
    assert cli.calls[0][:2] == ["model", "get"]
    assert res.output["job_id"] == "job-123" and res.output["urls"] == ["https://cdn.example/v.mp4"]
    assert res.meta["credits"] == "7.5"
    assert guard.status()["month_committed_micros"] == 300_000  # 7,5 × €0,04 exact, zonder marge
    assert recent(engine, 1)[0]["outcome"] == "ok"
    assert all("--json" in c for c in cli.calls)
    assert "--prompt=slow push-in" in cli.calls[1]


@pytest.mark.parametrize("change", [
    ("production_enabled: true", "production_enabled: false"),
    ("allowed_models: [kling3_0_turbo]", "allowed_models: []"),
    ("higgsfield: {enabled: true", "higgsfield: {enabled: false"),
])
def test_blocked_by_policy_sends_nothing_to_higgsfield(engine, guard, hf_policy, change):
    hf_policy.set(*change)
    cli = FakeCli()
    with pytest.raises(BudgetDenied):
        gw(engine, guard, hf_policy, cli).call("higgsfield", "kling3_0_turbo", REQ, agent="a")
    assert cli.calls == []  # zelfs geen gratis kostenquote


def test_stop_file_blocks_before_create(engine, guard, hf_policy, stop_file):
    stop_file.write_text("stop")
    cli = FakeCli()
    with pytest.raises(BudgetDenied) as e:
        gw(engine, guard, hf_policy, cli).call("higgsfield", "kling3_0_turbo", REQ, agent="a")
    assert e.value.reason == DenyReason.STOP_FILE
    assert "create" not in cli.subcommands()


def test_missing_credit_price_refuses(engine, guard, hf_policy):
    hf_policy.set(", eur_per_credit: 0.04", "")
    cli = FakeCli()
    with pytest.raises(HiggsfieldError, match="eur_per_credit"):
        gw(engine, guard, hf_policy, cli).call("higgsfield", "kling3_0_turbo", REQ, agent="a")
    assert cli.calls == [] and guard.status()["month_committed_micros"] == 0


def test_over_per_call_cap_never_creates(engine, guard, hf_policy):
    cli = FakeCli(credits=100)  # 100 × €0,04 = €4 > per-call-plafond €2
    with pytest.raises(BudgetDenied) as e:
        gw(engine, guard, hf_policy, cli).call("higgsfield", "kling3_0_turbo", REQ, agent="a")
    assert e.value.reason == DenyReason.PER_CALL_CAP
    assert cli.subcommands() == ["cost"]


def test_invalid_params_rejected_at_quote(engine, guard, hf_policy):
    cli = FakeCli(cost_rc=4)
    with pytest.raises(HiggsfieldNotSubmitted):
        gw(engine, guard, hf_policy, cli).call("higgsfield", "kling3_0_turbo", REQ, agent="a")
    assert cli.subcommands() == ["cost"] and guard.status()["month_committed_micros"] == 0


def test_create_refused_releases_reservation(engine, guard, hf_policy):
    cli = FakeCli(create_rc=4)
    with pytest.raises(HiggsfieldNotSubmitted):
        gw(engine, guard, hf_policy, cli).call("higgsfield", "kling3_0_turbo", REQ, agent="a")
    s = guard.status()
    assert s["month_committed_micros"] == 0 and s["open_reservations"] == 0


def test_create_unknown_error_keeps_reservation(engine, guard, hf_policy):
    cli = FakeCli(create_rc=1)
    with pytest.raises(HiggsfieldError):
        gw(engine, guard, hf_policy, cli).call("higgsfield", "kling3_0_turbo", REQ, agent="a")
    s = guard.status()
    assert s["open_reservations"] == 1 and s["month_committed_micros"] == 300_000


@pytest.mark.parametrize("wait", [{"id": "job-123", "status": "failed", "fail_reason": "x"},
                                  {"id": "job-123", "status": "nsfw"}])
def test_job_not_completed_keeps_reservation(engine, guard, hf_policy, wait):
    cli = FakeCli(wait=wait)
    with pytest.raises(HiggsfieldJobFailed):
        gw(engine, guard, hf_policy, cli).call("higgsfield", "kling3_0_turbo", REQ, agent="a")
    assert guard.status()["open_reservations"] == 1
    assert recent(engine, 1)[0]["outcome"] == "error"


@pytest.mark.parametrize("cli_kw", [{"wait_rc": 1}, {"wait": {"id": "job-123", "status": "in_progress"}}])
def test_pending_job_settled_at_quote_and_collectable(engine, guard, hf_policy, cli_kw):
    """Aangemaakt maar resultaat niet binnen wachttijd: betaald (exacte quote), job-id bekend, later gratis ophalen."""
    cli = FakeCli(**cli_kw)
    with pytest.raises(HiggsfieldPending) as ei:
        gw(engine, guard, hf_policy, cli).call("higgsfield", "kling3_0_turbo", REQ, agent="a")
    assert ei.value.job_id == "job-123"
    s = guard.status()
    assert s["open_reservations"] == 0 and s["month_committed_micros"] == 300_000
    done = FakeCli(wait={"id": "job-123", "status": "completed", "result_url": "https://cdn/x.png"})
    assert HiggsfieldProvider(runner=done).collect("job-123") == ["https://cdn/x.png"]
    with pytest.raises(HiggsfieldNotSubmitted):
        HiggsfieldProvider(runner=done).collect("../evil")


def test_cli_timeout_becomes_higgsfield_error(monkeypatch):
    import subprocess
    from factory.providers import higgsfield as hfmod

    def boom(*a, **k):
        raise subprocess.TimeoutExpired("hf", 1)
    monkeypatch.setattr(hfmod.subprocess, "run", boom)
    monkeypatch.setattr(hfmod, "find_cli", lambda: "hf")
    with pytest.raises(HiggsfieldError):
        hfmod.subprocess_runner(["generate", "wait", "x"], 1)


def test_execute_without_quote_refuses():
    cli = FakeCli()
    with pytest.raises(HiggsfieldNotSubmitted):
        HiggsfieldProvider(runner=cli).execute("kling3_0_turbo", REQ)
    assert cli.calls == []


def test_create_returning_list_and_urls_list(engine, guard, hf_policy):
    cli = FakeCli(create=[{"id": "job-9"}], wait={"id": "job-9", "status": "completed",
                                                   "urls": ["https://a/1.png", "https://a/2.png"]})
    res = gw(engine, guard, hf_policy, cli).call("higgsfield", "kling3_0_turbo", REQ, agent="a")
    assert res.output["job_id"] == "job-9" and res.output["urls"] == ["https://a/1.png", "https://a/2.png"]
    assert [c for c in cli.calls if c[1] == "wait"][0][:3] == ["generate", "wait", "job-9"]


# ── toolbox-API ───────────────────────────────────────────────────────────────
from fastapi.testclient import TestClient  # noqa: E402

from factory.api import create_app  # noqa: E402
from factory.jobs import create_job  # noqa: E402
from factory.providers.higgsfield import download  # noqa: E402

AG = {"Authorization": "Bearer agent-token", "X-Agent": "video_production"}


@pytest.fixture
def api(engine, hf_policy, stop_file, tmp_path):
    data = tmp_path / "data"
    (data / "img").mkdir(parents=True)
    (data / "img" / "a.png").write_bytes(b"x")
    cli = FakeCli()
    downloads = []

    def fake_download(url, dest, name):
        dest.mkdir(parents=True, exist_ok=True)
        f = (dest / f"{name}.mp4").resolve()
        f.write_bytes(b"mp4")
        downloads.append(url)
        return f

    app = create_app(engine, tokens={"agents": "agent-token", "approval": "approval-token"},
                     policy_loader=hf_policy, stop_file=stop_file, data_dir=data,
                     providers={"higgsfield": HiggsfieldProvider(runner=cli, media_root=data)},
                     downloader=fake_download)
    with TestClient(app) as c:
        c.cli, c.data, c.downloads, c.policy = cli, data, downloads, hf_policy
        c.job = create_job(engine, "Testvideo over iets")
        yield c


def test_api_quote_is_free_and_converts(api):
    r = api.post("/generate/higgsfield/quote", headers=AG, json={"model": "kling3_0_turbo", "params": {"prompt": "x"}})
    assert r.status_code == 200, r.text
    assert r.json() == {"model": "kling3_0_turbo", "credits": "7.5", "eur": "0.300"}
    assert api.cli.subcommands() == ["cost"]


def test_api_generate_downloads_into_job_folder(api, guard):
    body = {"job_id": api.job, "model": "kling3_0_turbo",
            "params": {"prompt": "x", "start_image": "img/a.png", "aspect_ratio": "9:16"}}
    r = api.post("/generate/higgsfield", headers=AG, json=body)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["credits"] == "7.5" and out["files"] == [f"jobs/{api.job}/higgsfield/job-123_0.mp4"]
    create = [c for c in api.cli.calls if c[1] == "create"][0]
    assert f"--start_image={(api.data / 'img' / 'a.png').resolve()}" in create
    assert guard.status()["month_committed_micros"] == 300_000


def test_api_generate_denied_by_policy(api):
    api.policy.set("production_enabled: true", "production_enabled: false")
    r = api.post("/generate/higgsfield", headers=AG,
                 json={"job_id": api.job, "model": "kling3_0_turbo", "params": {"prompt": "x"}})
    assert r.status_code == 403 and r.json()["detail"]["denied"] == "KILL_SWITCH"
    assert api.cli.calls == []


@pytest.mark.parametrize("params", [
    {"start_image": "../../geheim.png"},
    {"start_image": "C:/Windows/win.ini"},
    {"image_references": ["img/a.png", "img/bestaat-niet.png"]},
    {"prompt": {"nested": 1}},
    {"bad-key": 1},
    {"unknown_param": "x"},                         # niet in modelschema
    {"workspace": "abc"},                           # CLI-optie
    {"input_frame": "C:/Users/thimo/geheim.pdf"},   # media volgens schema, naam niet in vaste lijst
    {"style": "C:/Users/thimo/geheim.pdf"},         # pad in gewone tekstparameter
    {"style": "../../geheim.pdf"},
    {"style": "file:///C:/Users/thimo/geheim.pdf"},
    {"style": "file:geheim.pdf"},
    {"weird": "config/policy.yaml"},                # onbekend type → media → alleen uit data/
    {"prompt": __file__},                           # prompt = absoluut pad naar bestaand bestand
    {"prompt": "  C:geheim.txt"},                   # drive-relatief, met spaties ervoor
    {"prompt": "\\\\server\\share\\x"},            # UNC
    {"prompt": "file:geheim.pdf"},
    {"prompt": "https://evil.example/x"},
    {"prompt": "kat\x00"},
    {"style": " C:/Users/thimo/geheim.pdf"},       # spatie ervoor
    {"style": "C:geheim.txt"},
    {"style": "geheim\n"},
])
def test_api_rejects_unsafe_params(api, params):
    r = api.post("/generate/higgsfield/quote", headers=AG, json={"model": "kling3_0_turbo", "params": params})
    assert r.status_code == 400, r.text
    assert api.cli.subcommands() == []  # niets naar generate (dus ook geen upload)


def test_api_requires_token(api):
    r = api.post("/generate/higgsfield/quote", json={"model": "kling3_0_turbo", "params": {}})
    assert r.status_code in (401, 403)


def test_api_unknown_job_404(api):
    r = api.post("/generate/higgsfield", headers=AG, json={"job_id": "nope", "model": "kling3_0_turbo"})
    assert r.status_code == 404 and api.cli.calls == []


def test_list_params_repeat_flag():
    assert params_to_args({"image_references": ["a", "b"]}) == ["--image_references=a", "--image_references=b"]


def test_value_that_looks_like_option_stays_a_value(tmp_path):
    cli = FakeCli()
    HiggsfieldProvider(runner=cli, media_root=tmp_path).quote_credits("kling3_0_turbo", {"prompt": "--json --workspace x"})
    assert "--prompt=--json --workspace x" in cli.calls[1]


def test_media_uuid_and_data_path_allowed(tmp_path):
    (tmp_path / "a.png").write_bytes(b"x")
    cli = FakeCli()
    uid = "7e15cb8d-8691-4002-8a19-e780096d2213"
    HiggsfieldProvider(runner=cli, media_root=tmp_path).quote_credits(
        "kling3_0_turbo", {"prompt": "x", "input_frame": "a.png", "image_references": [uid]})
    assert f"--input_frame={(tmp_path / 'a.png').resolve()}" in cli.calls[1]
    assert f"--image_references={uid}" in cli.calls[1]


def test_unexpected_job_id_not_passed_to_cli(engine, guard, hf_policy):
    cli = FakeCli(create=["--workspace=evil"])
    with pytest.raises(HiggsfieldError):
        gw(engine, guard, hf_policy, cli).call("higgsfield", "kling3_0_turbo", REQ, agent="a")
    assert "wait" not in cli.subcommands()
    assert guard.status()["open_reservations"] == 1  # job bestond mogelijk → telt mee


def test_download_only_https(tmp_path):
    with pytest.raises(HiggsfieldError):
        download("http://x/y.mp4", tmp_path, "a")


def test_download_writes_file(tmp_path):
    import io

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    f = download("https://cdn.example/path/v.mp4?sig=1", tmp_path, "job_0",
                 opener=lambda url, timeout: Resp(b"data"))
    assert f.name == "job_0.mp4" and f.read_bytes() == b"data"


def test_create_object_format_also_accepted(engine, guard, hf_policy):
    cli = FakeCli(create={"id": "job-123", "status": "queued"})
    res = gw(engine, guard, hf_policy, cli).call("higgsfield", "kling3_0_turbo", REQ, agent="a")
    assert res.output["job_id"] == "job-123"


def test_preview_url_not_in_results(engine, guard, hf_policy):
    # Vorm zoals live gezien bij de kalibratierun (2026-12-10).
    cli = FakeCli(wait={"id": "job-123", "status": "completed",
                        "min_result_url": "https://cdn/x_min.webp", "result_url": "https://cdn/x.png"})
    res = gw(engine, guard, hf_policy, cli).call("higgsfield", "kling3_0_turbo", REQ, agent="a")
    assert res.output["urls"] == ["https://cdn/x.png"]


def test_cli_runs_in_empty_dir():
    from factory.providers import higgsfield as hfmod
    d = Path(hfmod._empty_cwd())
    assert d.is_dir() and not any(d.iterdir()) and d.resolve() != Path.cwd().resolve()


def test_unknown_param_type_is_treated_as_media(tmp_path):
    from factory.providers.higgsfield import is_media_param
    assert is_media_param("kling_element_ids", "array")
    assert is_media_param("x", "file")
    assert not is_media_param("prompt", "string") and not is_media_param("duration", "integer")
    assert not is_media_param("generate_audio", "boolean")
    assert is_media_param("start_image", "string")


def test_normal_prompts_still_allowed(tmp_path):
    cli = FakeCli()
    hp = HiggsfieldProvider(runner=cli, media_root=tmp_path)
    for prompt in ["A cat on a roof, 9:16 / vertical, golden hour", "Close-up.\nSlow push-in", "50/50 split screen"]:
        hp.quote_credits("kling3_0_turbo", {"prompt": prompt, "aspect_ratio": "9:16", "style": "cinematic"})
    assert len(cli.subcommands()) == 3
