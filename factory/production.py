"""Productie: van gecontroleerd script (SCRIPT_QA) naar video die op de eigenaar wacht (AWAITING_APPROVAL).

Twee standen (config/strategy.yaml → production.mode):

video (standaard sinds 2026-12-11) — elke scène een AI-clip (Seedance 2.5):
  1. SCRIPT_QA → ASSETS.
  2. Voice-over + woord-timestamps (lokaal, gratis) → duur per scène. Klopt de stem niet met het
     script, dan stopt het hier, vóórdat er iets betaald is. Het plan wordt bewaard, zodat clipduren
     bij hervatten gelijk blijven.
  3. Saldocheck: zijn er niet genoeg Higgsfield-credits voor álle nog te maken clips, dan begint
     de video niet (BLOCKED_BUDGET) — nooit een half betaalde video.
  4. Per scène één clip van precies de benodigde lengte via de PaidCallGateway (Budget Guard).
  5. Montage op de voice-over, ondertitels, media-QA.

images — per scène één stilstaand beeld met zoom/pan (oude stand, goedkoop).

Altijd: bestaande media worden niet opnieuw betaald; een aangemaakte maar niet opgehaalde job wordt
bij hervatten gratis opgehaald. Budget → BLOCKED_BUDGET; Higgsfield/download/render → FAILED_RETRYABLE;
media-QA niet OK → één gratis hermontage, daarna FAILED.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import Engine

from .agentlog import log_action
from .budget import BudgetDenied
from .gateway import PaidCallGateway
from .jobs import State, get_job, list_jobs, transition
from .providers.higgsfield import HiggsfieldError, HiggsfieldJobFailed, HiggsfieldPending
from .research import ProductionSettings
from .scriptwriter import IMAGE_MODEL, _job_payload, _set_payload

ACTOR = "n8n:producer"
MAX_RENDER_ATTEMPTS = 2
MIN_VOICE_MATCH = 0.85
IMAGE_PARAMS = {"aspect_ratio": "9:16", "resolution": "2k"}
_IMG_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
_VID_SUFFIXES = {".mp4", ".mov", ".webm", ".m4v"}
CAMERA = {"zoom_in": "slow camera push-in", "zoom_out": "slow camera pull-back",
          "pan_left": "slow camera pan to the left", "pan_right": "slow camera pan to the right",
          "auto": "slow cinematic camera movement"}


class ProductionError(Exception):
    pass


@dataclass
class Outcome:
    status: str                      # awaiting_approval | qa_failed | failed | blocked_budget | retryable
    detail: dict[str, Any]


@dataclass
class Tools:
    """Alles wat de productie van buiten nodig heeft (in tests te vervangen)."""
    gateway: PaidCallGateway
    downloader: Callable
    render_fn: Callable | None = None              # stand images: build_short
    plan_voice: Callable | None = None             # stand video: pipeline.plan_voice
    assemble: Callable | None = None               # stand video: pipeline.assemble
    collect: Callable[[str], list[str]] | None = None
    balance: Callable[[], Decimal] | None = None   # None = saldocheck overslaan (bv. kill-switch dicht)
    quote: Callable[[str, dict], Decimal] | None = None


def pick_job(engine: Engine) -> dict | None:
    """Eerst een onderbroken productie (ASSETS), dan het oudste klaarstaande script (SCRIPT_QA)."""
    for state in (State.ASSETS, State.SCRIPT_QA):
        jobs = sorted(list_jobs(engine, state), key=lambda j: j["created_at"])
        if jobs:
            return jobs[0]
    return None


def _existing(assets: Path, i: int, suffixes: set[str]) -> Path | None:
    for f in sorted(assets.glob(f"scene-{i:02d}.*")):
        if f.suffix.lower() in suffixes and f.stat().st_size > 0:
            return f
    return None


def _words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9']+", text))


def _retryable(engine: Engine, job_id: str, note: str, detail: dict) -> Outcome:
    transition(engine, job_id, State.FAILED_RETRYABLE, actor=ACTOR, note=note[:500])
    log_action(engine, "producer", "produce", job_id=job_id, outcome="error", detail={"status": "retryable", **detail})
    return Outcome("retryable", detail)


def _blocked(engine: Engine, job_id: str, note: str, detail: dict) -> Outcome:
    transition(engine, job_id, State.BLOCKED_BUDGET, actor=ACTOR, note=note[:500])
    log_action(engine, "producer", "produce", job_id=job_id, outcome="denied",
               detail={"status": "blocked_budget", **detail})
    return Outcome("blocked_budget", detail)


def video_prompt(scene: dict, style: str) -> str:
    cam = CAMERA.get(scene.get("motion", "auto"), CAMERA["auto"])
    base = scene["image_prompt"].strip().rstrip(".")
    norm = lambda t: " ".join(t.lower().split())  # noqa: E731
    tail = "" if style and norm(style)[:40] in norm(base) else f" {style}"  # stijl niet dubbel
    return f"{base}. {cam}. Vertical 9:16 shot.{tail}".strip()[:1500]


def clip_seconds(span: float, s: ProductionSettings) -> int:
    return int(min(max(math.ceil(span - 0.05), s.min_clip_seconds), s.max_clip_seconds))


def _media_requests(scenes: list[dict], settings: ProductionSettings, spans: list[float] | None
                    ) -> list[tuple[str, dict]]:
    """(model, params) per scène."""
    if settings.mode == "images":
        return [(IMAGE_MODEL, {"prompt": sc["image_prompt"], **IMAGE_PARAMS}) for sc in scenes]
    assert spans is not None
    return [(settings.video_model, {"prompt": video_prompt(sc, settings.style), "duration": clip_seconds(sp, settings),
                                    "aspect_ratio": "9:16", "resolution": settings.resolution,
                                    "generate_audio": False, "mode": "t2v"})
            for sc, sp in zip(scenes, spans, strict=True)]


def _load_or_plan_voice(engine: Engine, job_id: str, scenes: list[dict], workdir: Path, tools: Tools,
                        voice: str, payload: dict) -> Any:
    """Voice-plan hergebruiken (clipduren moeten bij hervatten gelijk blijven) of lokaal maken."""
    from .media.captions import Word
    from .media.pipeline import VoicePlan

    plan_file = workdir / "voice_plan.json"
    if plan_file.is_file() and (workdir / "voiceover.wav").is_file() and (workdir / "words.json").is_file():
        d = json.loads(plan_file.read_text(encoding="utf-8"))
        words = [Word(**w) for w in json.loads((workdir / "words.json").read_text(encoding="utf-8"))]
        return VoicePlan(workdir / "voiceover.wav", words, d["match"], d["duration"], d["spans"])
    plan = tools.plan_voice([s["narration"] for s in scenes], workdir, voice=voice)
    plan_file.write_text(json.dumps({"match": plan.match, "duration": plan.duration, "spans": plan.spans}),
                         encoding="utf-8")
    return plan


def produce(engine: Engine, job_id: str, *, tools: Tools, data_dir: Path,
            settings: ProductionSettings = ProductionSettings(), voice: str = "af_sarah") -> Outcome:
    job = get_job(engine, job_id)
    if job["state"] == State.SCRIPT_QA:
        transition(engine, job_id, State.ASSETS, actor=ACTOR, note=f"productie gestart ({settings.mode})")
    elif job["state"] != State.ASSETS:
        raise ProductionError(f"job staat in {job['state']}, verwacht SCRIPT_QA of ASSETS")

    payload = _job_payload(get_job(engine, job_id))
    script_file = data_dir / "jobs" / job_id / "script" / "script.json"
    if not script_file.is_file():
        transition(engine, job_id, State.FAILED, actor=ACTOR, note="script.json ontbreekt")
        return Outcome("failed", {"error": "script.json ontbreekt"})
    scenes = json.loads(script_file.read_text(encoding="utf-8"))["script"]["scenes"]
    workdir = data_dir / "jobs" / job_id / "render"
    mode = payload.setdefault("production_mode", settings.mode)  # stand ligt vast per video
    if mode != settings.mode:
        settings = settings.model_copy(update={"mode": mode})

    # ── stap 1 (video): voice-over eerst, lokaal en gratis ──
    plan = None
    if mode == "video":
        try:
            plan = _load_or_plan_voice(engine, job_id, scenes, workdir, tools, voice, payload)
        except Exception as e:  # noqa: BLE001 — lokaal, gratis opnieuw te proberen
            return _retryable(engine, job_id, f"voice-over mislukt: {e!r}", {"error": f"voice: {e!r}"})
        if plan.match < MIN_VOICE_MATCH:
            transition(engine, job_id, State.FAILED, actor=ACTOR,
                       note=f"voice-over wijkt af van script ({plan.match:.0%}); niets betaald")
            return Outcome("failed", {"error": "voice-over wijkt af", "match": plan.match})

    requests = _media_requests(scenes, settings, plan.spans if plan else None)
    suffixes = _VID_SUFFIXES if mode == "video" else _IMG_SUFFIXES
    assets = data_dir / "jobs" / job_id / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    pending: dict[str, str] = payload.setdefault("pending_images", {})
    _set_payload(engine, job_id, payload)

    # ── stap 2: saldocheck vóór de eerste betaalde clip ──
    todo = [i for i in range(1, len(scenes) + 1) if not _existing(assets, i, suffixes) and str(i) not in pending]
    if todo and tools.balance is not None and tools.quote is not None:
        try:
            need = sum((tools.quote(*requests[i - 1]) for i in todo), Decimal(0))
            have = tools.balance()
        except HiggsfieldError as e:
            return _retryable(engine, job_id, f"saldo/prijs opvragen mislukt: {e}", {"error": str(e)})
        if have < need:
            return _blocked(engine, job_id, f"Higgsfield-credits op: nodig {need}, saldo {have}",
                            {"credits_needed": str(need), "credits_balance": str(have)})

    # ── stap 3: media per scène (betaald, idempotent) ──
    media: list[Path] = []
    made, reused, collected, spent = 0, 0, 0, []
    for i, (model, params) in enumerate(requests, 1):
        have_file = _existing(assets, i, suffixes)
        if have_file:
            media.append(have_file)
            reused += 1
            continue
        if str(i) in pending and tools.collect is not None:  # eerder betaald, nog niet opgehaald (gratis)
            hf_id = pending[str(i)]
            try:
                urls = tools.collect(hf_id, "15m" if mode == "video" else "2m")
                if not urls:
                    raise HiggsfieldPending(hf_id, "geen resultaat-URL")
                f = tools.downloader(urls[0], assets, f"scene-{i:02d}")
            except HiggsfieldJobFailed:
                pending.pop(str(i))       # echt mislukt → hieronder opnieuw maken
                _set_payload(engine, job_id, payload)
            except (HiggsfieldError, OSError) as e:
                return _retryable(engine, job_id, f"scène {i}: resultaat {hf_id} nog niet op te halen: {e}",
                                  {"scene": i, "pending": hf_id, "error": str(e)})
            else:
                pending.pop(str(i))
                _set_payload(engine, job_id, payload)
                media.append(Path(f))
                collected += 1
                continue
        request = {"params": params, "wait_timeout": "20m" if mode == "video" else "10m"}
        try:
            res = tools.gateway.call("higgsfield", model, request, agent="producer", job_id=job_id,
                                     purpose=f"scene {i}/{len(requests)}")
        except BudgetDenied as e:
            return _blocked(engine, job_id, f"scène {i}: {e}", {"scene": i, "reason": str(e.reason), "message": str(e)})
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
            f = tools.downloader(urls[0], assets, f"scene-{i:02d}")
        except (OSError, HiggsfieldError) as e:  # al betaald → onthouden en later gratis opnieuw ophalen
            pending[str(i)] = str(res.output.get("job_id", ""))
            _set_payload(engine, job_id, payload)
            return _retryable(engine, job_id, f"download scène {i}: {e}", {"scene": i, "error": f"download: {e}"})
        media.append(Path(f))
        made += 1

    # ── stap 4: montage + QA (lokaal, gratis) ──
    motions = [s.get("motion", "auto") for s in scenes]
    try:
        if mode == "video":
            res = tools.assemble(plan, media, workdir, motions=motions)
        else:
            narration = " ".join(s["narration"].strip() for s in scenes)
            weights = [float(max(_words(s["narration"]), 1)) for s in scenes]
            res = tools.render_fn(narration, media, workdir, voice=voice, weights=weights, motions=motions)
    except Exception as e:  # noqa: BLE001 — lokale render: gratis opnieuw te proberen
        return _retryable(engine, job_id, f"render mislukt: {e!r}", {"error": f"render: {e!r}"})
    video_rel = Path(res.video).resolve().relative_to(data_dir.resolve()).as_posix()
    qa = {"passed": res.qa.passed, "issues": [asdict(i) if hasattr(i, "__dataclass_fields__") else i.__dict__
                                              for i in res.qa.issues], "info": res.qa.info}
    detail = {"mode": mode, "video": video_rel, "media_made": made, "media_reused": reused,
              "media_collected": collected, "media_costs_eur": spent, "qa": qa}
    if plan is not None:
        detail["clip_seconds"] = [p["duration"] for _m, p in requests]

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
