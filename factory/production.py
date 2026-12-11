"""Productie: van gecontroleerd script (SCRIPT_QA) naar video die op de eigenaar wacht (AWAITING_APPROVAL).

1. SCRIPT_QA → ASSETS.
2. Per scène één beeld via de PaidCallGateway (Budget Guard). Al aanwezige beelden worden niet
   opnieuw gemaakt: een herstart na een fout betaalt nooit dubbel.
3. Voice-over (lokaal), captions, render, media-QA (lokaal, gratis).
4. QA OK → RENDERED → MEDIA_QA → AWAITING_APPROVAL. QA niet OK → terug naar ASSETS (gratis opnieuw
   renderen); na MAX_RENDER_ATTEMPTS → FAILED.
Geld op / geweigerd → BLOCKED_BUDGET; Higgsfield-fout → FAILED_RETRYABLE (hervatten kan).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import Engine

from .agentlog import log_action
from .budget import BudgetDenied
from .gateway import PaidCallGateway
from .jobs import State, get_job, list_jobs, transition
from .providers.higgsfield import HiggsfieldError, HiggsfieldJobFailed, HiggsfieldPending
from .scriptwriter import IMAGE_MODEL, _job_payload, _set_payload

ACTOR = "n8n:producer"
MAX_RENDER_ATTEMPTS = 2
IMAGE_PARAMS = {"aspect_ratio": "9:16", "resolution": "2k"}
_IMG_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}


class ProductionError(Exception):
    pass


@dataclass
class Outcome:
    status: str                      # awaiting_approval | qa_failed | failed | blocked_budget | retryable
    detail: dict[str, Any]


def pick_job(engine: Engine) -> dict | None:
    """Eerst een onderbroken productie (ASSETS), dan het oudste klaarstaande script (SCRIPT_QA)."""
    for state in (State.ASSETS, State.SCRIPT_QA):
        jobs = sorted(list_jobs(engine, state), key=lambda j: j["created_at"])
        if jobs:
            return jobs[0]
    return None


def _existing_image(assets: Path, i: int) -> Path | None:
    for f in sorted(assets.glob(f"scene-{i:02d}.*")):
        if f.suffix.lower() in _IMG_SUFFIXES and f.stat().st_size > 0:
            return f
    return None


def _words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9']+", text))


def _retryable(engine: Engine, job_id: str, note: str, detail: dict) -> Outcome:
    transition(engine, job_id, State.FAILED_RETRYABLE, actor=ACTOR, note=note[:500])
    log_action(engine, "producer", "produce", job_id=job_id, outcome="error", detail={"status": "retryable", **detail})
    return Outcome("retryable", detail)


def produce(engine: Engine, job_id: str, *, gateway: PaidCallGateway, downloader: Callable, render_fn: Callable,
            data_dir: Path, collect: Callable[[str], list[str]] | None = None, voice: str = "af_sarah") -> Outcome:
    job = get_job(engine, job_id)
    if job["state"] == State.SCRIPT_QA:
        transition(engine, job_id, State.ASSETS, actor=ACTOR, note="productie gestart")
    elif job["state"] != State.ASSETS:
        raise ProductionError(f"job staat in {job['state']}, verwacht SCRIPT_QA of ASSETS")

    payload = _job_payload(get_job(engine, job_id))
    script_file = data_dir / "jobs" / job_id / "script" / "script.json"
    if not script_file.is_file():
        transition(engine, job_id, State.FAILED, actor=ACTOR, note="script.json ontbreekt")
        return Outcome("failed", {"error": "script.json ontbreekt"})
    script = json.loads(script_file.read_text(encoding="utf-8"))["script"]
    scenes = script["scenes"]

    # ── beelden (betaald, per scène, idempotent) ──
    assets = data_dir / "jobs" / job_id / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    images: list[Path] = []
    made, reused, collected, spent = 0, 0, 0, []
    pending: dict[str, str] = payload.setdefault("pending_images", {})
    for i, sc in enumerate(scenes, 1):
        have = _existing_image(assets, i)
        if have:
            images.append(have)
            reused += 1
            continue
        if str(i) in pending and collect is not None:  # eerder betaald, resultaat nog niet opgehaald (gratis)
            hf_id = pending[str(i)]
            try:
                urls = collect(hf_id)
                if not urls:
                    raise HiggsfieldPending(hf_id, "geen resultaat-URL")
                f = downloader(urls[0], assets, f"scene-{i:02d}")
            except HiggsfieldJobFailed:
                pending.pop(str(i))       # echt mislukt → hieronder opnieuw maken
                _set_payload(engine, job_id, payload)
            except (HiggsfieldError, OSError) as e:
                return _retryable(engine, job_id, f"scène {i}: resultaat {hf_id} nog niet op te halen: {e}",
                                  {"scene": i, "pending": hf_id, "error": str(e)})
            else:
                pending.pop(str(i))
                _set_payload(engine, job_id, payload)
                images.append(Path(f))
                collected += 1
                continue
        request = {"params": {"prompt": sc["image_prompt"], **IMAGE_PARAMS}, "wait_timeout": "10m"}
        try:
            res = gateway.call("higgsfield", IMAGE_MODEL, request, agent="producer", job_id=job_id,
                               purpose=f"scene {i}/{len(scenes)}")
        except BudgetDenied as e:
            transition(engine, job_id, State.BLOCKED_BUDGET, actor=ACTOR, note=f"scène {i}: {e}"[:500])
            return Outcome("blocked_budget", {"scene": i, "reason": str(e.reason), "message": str(e)})
        except HiggsfieldPending as e:
            pending[str(i)] = e.job_id    # betaald; bij hervatten gratis ophalen i.p.v. opnieuw maken
            _set_payload(engine, job_id, payload)
            return _retryable(engine, job_id, f"scène {i}: {e}", {"scene": i, "pending": e.job_id, "error": str(e)})
        except HiggsfieldError as e:
            return _retryable(engine, job_id, f"scène {i}: {e}", {"scene": i, "error": str(e)})
        spent.append(str(res.actual_cost_eur))
        urls = res.output.get("urls") or []
        try:
            if not urls:
                raise HiggsfieldError("geen resultaat-URL")
            f = downloader(urls[0], assets, f"scene-{i:02d}")
        except (OSError, HiggsfieldError) as e:  # al betaald → onthouden en later gratis opnieuw ophalen
            pending[str(i)] = str(res.output.get("job_id", ""))
            _set_payload(engine, job_id, payload)
            return _retryable(engine, job_id, f"download scène {i}: {e}", {"scene": i, "error": f"download: {e}"})
        images.append(Path(f))
        made += 1

    # ── voice-over + render + QA (lokaal, gratis) ──
    narration = " ".join(s["narration"].strip() for s in scenes)
    weights = [float(max(_words(s["narration"]), 1)) for s in scenes]
    motions = [s.get("motion", "auto") for s in scenes]
    workdir = data_dir / "jobs" / job_id / "render"
    try:
        res = render_fn(narration, images, workdir, voice=voice, weights=weights, motions=motions)
    except Exception as e:  # noqa: BLE001 — lokale render: gratis opnieuw te proberen
        return _retryable(engine, job_id, f"render mislukt: {e!r}", {"error": f"render: {e!r}"})
    video_rel = Path(res.video).resolve().relative_to(data_dir.resolve()).as_posix()
    qa = {"passed": res.qa.passed, "issues": [i.__dict__ for i in res.qa.issues], "info": res.qa.info}
    detail = {"video": video_rel, "images_made": made, "images_reused": reused, "images_collected": collected,
              "image_costs_eur": spent, "qa": qa}

    attempts = int(payload.get("render_attempts", 0)) + 1
    payload.update({"render_attempts": attempts, "video": video_rel, "media_qa": qa})
    _set_payload(engine, job_id, payload)

    transition(engine, job_id, State.RENDERED, actor=ACTOR, note=video_rel)
    transition(engine, job_id, State.MEDIA_QA, actor=ACTOR, note="media-QA")
    if res.qa.passed:
        transition(engine, job_id, State.AWAITING_APPROVAL, actor=ACTOR, note="QA OK; wacht op eigenaar")
        status = "awaiting_approval"
    elif attempts >= MAX_RENDER_ATTEMPTS:
        transition(engine, job_id, State.FAILED, actor=ACTOR,
                   note=f"media-QA na {attempts} renders niet OK: {qa['issues']}"[:500])
        status = "failed"
    else:
        transition(engine, job_id, State.ASSETS, actor=ACTOR, note=f"media-QA niet OK: {qa['issues']}"[:500])
        status = "qa_failed"
    log_action(engine, "producer", "produce", job_id=job_id, outcome="ok" if res.qa.passed else "error",
               detail={"status": status, **detail})
    return Outcome(status, detail)
