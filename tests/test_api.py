from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from factory.api import create_app, safe_data_path
from factory.media.qa import QAReport
from factory.media.pipeline import ShortResult

AG = {"Authorization": "Bearer agent-token", "X-Agent": "scriptwriter"}
AP = {"Authorization": "Bearer approval-token"}


@pytest.fixture
def data_dir(tmp_path) -> Path:
    d = tmp_path / "data"
    (d / "img").mkdir(parents=True)
    (d / "img" / "a.png").write_bytes(b"x")
    return d


@pytest.fixture
def client(engine, policy, stop_file, data_dir):
    calls = []

    def fake_render(script, images, workdir, **kw):
        calls.append((script, images, workdir, kw))
        workdir.mkdir(parents=True, exist_ok=True)
        video = (workdir / "short.mp4").resolve()
        video.write_bytes(b"mp4")
        return ShortResult(video=video, voiceover=workdir / "v.wav", captions=workdir / "c.ass", qa=QAReport())

    app = create_app(engine, tokens={"agents": "agent-token", "approval": "approval-token"},
                     policy_loader=policy, stop_file=stop_file, data_dir=data_dir, render_fn=fake_render)
    with TestClient(app) as c:
        c.render_calls = calls
        yield c


def advance(client, jid):
    for st in ["IDEA_APPROVED", "SCRIPTED", "SCRIPT_QA", "ASSETS", "RENDERED", "MEDIA_QA", "AWAITING_APPROVAL"]:
        r = client.post(f"/jobs/{jid}/transition", json={"to": st}, headers=AG)
        assert r.status_code == 200, r.text


def test_requires_token(client):
    assert client.get("/budget").status_code in (401, 403)
    assert client.get("/budget", headers={"Authorization": "Bearer fout"}).status_code == 401
    assert client.get("/budget", headers=AG).status_code == 200
    assert client.get("/health").json() == {"ok": True}


def test_agent_cannot_approve_but_approval_token_can(client):
    jid = client.post("/jobs", json={"title": "Octopus facts", "niche": "science"}, headers=AG).json()["id"]
    advance(client, jid)
    # agent probeert via transition → geblokkeerd
    r = client.post(f"/jobs/{jid}/transition", json={"to": "SCHEDULED"}, headers=AG)
    assert r.status_code == 409 and "menselijke goedkeuring" in r.text
    # agent-token op approve-endpoint → geweigerd
    assert client.post(f"/jobs/{jid}/approve", json={}, headers=AG).status_code == 401
    # approval-token (eigenaar via n8n-formulier) → ok
    r = client.post(f"/jobs/{jid}/approve", json={"note": "top"}, headers=AP)
    assert r.status_code == 200 and r.json()["state"] == "SCHEDULED"


def test_invalid_transition_returns_409(client):
    jid = client.post("/jobs", json={"title": "Test job"}, headers=AG).json()["id"]
    r = client.post(f"/jobs/{jid}/transition", json={"to": "PUBLISHED"}, headers=AG)
    assert r.status_code == 409


def test_render_validates_paths_and_runs(client, data_dir):
    jid = client.post("/jobs", json={"title": "Render job"}, headers=AG).json()["id"]
    body = {"job_id": jid, "script": "This is a long enough test script.", "images": ["img/a.png"]}
    r = client.post("/render/short", json=body, headers=AG)
    assert r.status_code == 200, r.text
    assert r.json()["qa_passed"] is True
    assert r.json()["video"].replace("\\", "/") == f"jobs/{jid}/render/short.mp4"
    # pad buiten data/ → geweigerd
    bad = dict(body, images=["../../Windows/win.ini"])
    assert client.post("/render/short", json=bad, headers=AG).status_code == 400
    # niet-bestaande job → 404
    assert client.post("/render/short", json=dict(body, job_id="nope"), headers=AG).status_code == 404


def test_files_endpoint_stays_inside_data(client, data_dir):
    assert client.get("/files/img/a.png", headers=AG).status_code == 200
    assert client.get("/files/../secret.txt", headers=AG).status_code in (400, 404)


def test_safe_data_path(tmp_path):
    from fastapi import HTTPException

    base = tmp_path / "data"
    base.mkdir()
    assert safe_data_path("x/y.png", base) == (base / "x" / "y.png").resolve()
    with pytest.raises(HTTPException):
        safe_data_path(str(tmp_path / "elders.png"), base)
