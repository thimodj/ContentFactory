"""Toolbox-API voor de n8n-agents.

n8n = het bedrijf (CEO + agents + planning). Deze API = het gereedschap met de veiligheidsregels:
- Budget Guard vóór elke betaalde aanroep; n8n krijgt nooit sleutels van betaalde diensten.
- Twee tokens: `agents` (AI-agents) en `approval` (alleen de goedkeuringsworkflow van de eigenaar).
  Agents kunnen daardoor zichzelf niet goedkeuren.
- Bestanden alleen binnen data/ (geen willekeurige paden op de pc).

Start:  .venv\\Scripts\\python -m factory api
Docs:   http://localhost:8787/docs
"""

# Geen `from __future__ import annotations`: FastAPI moet de lokale dependencies in
# create_app() als echte objecten zien, niet als strings.
import hmac
import json
import re
import secrets
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import Engine

from . import DATA_DIR, POLICY_PATH, STOP_FILE
from .agentlog import log_action
from .budget import BudgetDenied, BudgetGuard
from .gateway import PaidCallGateway
from .jobs import HUMAN, State, TransitionError, create_job, get_job, list_jobs, resume, transition
from .policy import load_policy
from .providers.base import Provider
from .providers.higgsfield import HiggsfieldError, HiggsfieldNotSubmitted, HiggsfieldProvider, download
from .vault import SERVICE

TOKEN_AGENTS = "api_token_agents"
TOKEN_APPROVAL = "api_token_approval"

_bearer = HTTPBearer()


# ── modellen ──────────────────────────────────────────────────────────────────
class JobCreate(BaseModel):
    title: str = Field(min_length=3, max_length=512)
    niche: str | None = None
    kind: str = Field("short", pattern="^(short|long)$")
    payload: dict[str, Any] = Field(default_factory=dict)


class TransitionIn(BaseModel):
    to: State
    note: str | None = None


class DecisionIn(BaseModel):
    note: str | None = None


class RenderIn(BaseModel):
    job_id: str
    script: str = Field(min_length=20, max_length=5000)
    images: list[str] = Field(min_length=1, max_length=20, description="paden binnen data/")
    voice: str = "af_sarah"
    speed: float = Field(1.0, ge=0.7, le=1.4)


_JOB_TYPE = r"^[a-z0-9_]{2,64}$"
_PARAM_KEY = re.compile(r"^[a-z0-9_]{1,64}$")
_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
MEDIA_KEYS = {"image", "video", "audio", "start_image", "end_image",
              "image_references", "video_references", "audio_references"}


class HiggsfieldQuoteIn(BaseModel):
    model: str = Field(pattern=_JOB_TYPE, description="Higgsfield job_type, bijv. kling3_0_turbo")
    params: dict[str, Any] = Field(default_factory=dict)


class HiggsfieldGenerateIn(HiggsfieldQuoteIn):
    job_id: str
    purpose: str = Field("clip", max_length=64)
    wait_timeout_minutes: int = Field(20, ge=1, le=60)
    download: bool = True


# ── helpers ───────────────────────────────────────────────────────────────────
def safe_data_path(p: str, base: Path = DATA_DIR) -> Path:
    """Alleen bestanden binnen data/ toestaan (relatief of absoluut)."""
    path = Path(p)
    path = (base / path).resolve() if not path.is_absolute() else path.resolve()
    if not path.is_relative_to(base.resolve()):
        raise HTTPException(400, f"pad buiten data/: {p}")
    return path


def clean_hf_params(params: dict[str, Any], data_dir: Path) -> dict[str, Any]:
    """Parameters controleren. Media mogen alleen uit data/ komen (de CLI uploadt lokale
    paden automatisch naar Higgsfield) of een Higgsfield-upload-id (UUID) zijn."""
    out: dict[str, Any] = {}
    for key, value in params.items():
        if not _PARAM_KEY.match(key):
            raise HTTPException(400, f"ongeldige parameternaam: {key!r}")
        if key in MEDIA_KEYS:
            values = value if isinstance(value, list) else [value]
            resolved = []
            for v in values:
                if not isinstance(v, str):
                    raise HTTPException(400, f"{key}: verwacht pad binnen data/ of upload-id")
                if _UUID.match(v):
                    resolved.append(v)
                    continue
                path = safe_data_path(v, data_dir)
                if not path.is_file():
                    raise HTTPException(400, f"{key}: bestand niet gevonden: {v}")
                resolved.append(str(path))
            out[key] = resolved if isinstance(value, list) else resolved[0]
        elif isinstance(value, (str, int, float, bool)) or value is None:
            out[key] = value
        else:
            raise HTTPException(400, f"{key}: alleen tekst, getal of ja/nee toegestaan")
    return out


def create_app(
    engine: Engine,
    *,
    tokens: dict[str, str],
    policy_loader: Callable = lambda: load_policy(POLICY_PATH),
    stop_file: Path | None = STOP_FILE,
    data_dir: Path = DATA_DIR,
    render_fn: Callable | None = None,
    providers: dict[str, Provider] | None = None,
    downloader: Callable = download,
) -> FastAPI:
    if not tokens.get("agents") or not tokens.get("approval"):
        raise RuntimeError("API-tokens ontbreken. Maak ze aan met: python -m factory api-token init")
    guard = BudgetGuard(engine, policy_loader, stop_file=stop_file)
    providers = providers if providers is not None else {"higgsfield": HiggsfieldProvider()}
    gateway = PaidCallGateway(engine, guard, policy_loader, providers)
    app = FastAPI(title="Content Factory Toolbox", version="0.1.0",
                  description="Gereedschap voor de n8n-agents, met Budget Guard.")

    def _check(creds: HTTPAuthorizationCredentials, *allowed: str) -> str:
        for role in allowed:
            if hmac.compare_digest(creds.credentials, tokens[role]):
                return role
        raise HTTPException(401, "ongeldig token")

    def agent_auth(creds: Annotated[HTTPAuthorizationCredentials, Depends(_bearer)]) -> str:
        return _check(creds, "agents", "approval")

    def approval_auth(creds: Annotated[HTTPAuthorizationCredentials, Depends(_bearer)]) -> str:
        return _check(creds, "approval")

    Agent = Annotated[str, Header(alias="X-Agent", max_length=64)]

    # ── algemeen ──
    @app.get("/health")
    def health() -> dict:
        return {"ok": True}

    @app.get("/budget")
    def budget(_: Annotated[str, Depends(agent_auth)]) -> dict:
        return guard.status()

    @app.get("/policy")
    def policy(_: Annotated[str, Depends(agent_auth)]) -> dict:
        p, h = policy_loader()
        return {"hash": h, **json.loads(p.model_dump_json())}

    # ── jobs ──
    @app.post("/jobs")
    def jobs_create(body: JobCreate, _: Annotated[str, Depends(agent_auth)], x_agent: Agent = "n8n") -> dict:
        jid = create_job(engine, body.title, kind=body.kind, niche=body.niche, payload=body.payload,
                         actor=f"n8n:{x_agent}")
        log_action(engine, x_agent, "job_create", job_id=jid, detail={"title": body.title})
        return {"id": jid, "state": State.IDEA}

    @app.get("/jobs")
    def jobs_list(_: Annotated[str, Depends(agent_auth)], state: State | None = None) -> list[dict]:
        return list_jobs(engine, state)

    @app.get("/jobs/{job_id}")
    def jobs_get(job_id: str, _: Annotated[str, Depends(agent_auth)]) -> dict:
        try:
            return get_job(engine, job_id)
        except KeyError as e:
            raise HTTPException(404, str(e)) from e

    @app.post("/jobs/{job_id}/transition")
    def jobs_transition(job_id: str, body: TransitionIn, _: Annotated[str, Depends(agent_auth)],
                        x_agent: Agent = "n8n") -> dict:
        p, _h = policy_loader()
        try:  # actor is nooit "human" via dit endpoint → menselijke stappen geblokkeerd
            transition(engine, job_id, body.to, actor=f"n8n:{x_agent}", note=body.note,
                       require_human_approval=p.production.require_human_approval)
        except KeyError as e:
            raise HTTPException(404, str(e)) from e
        except TransitionError as e:
            raise HTTPException(409, str(e)) from e
        return get_job(engine, job_id)

    @app.post("/jobs/{job_id}/resume")
    def jobs_resume(job_id: str, _: Annotated[str, Depends(agent_auth)], x_agent: Agent = "n8n") -> dict:
        try:
            state = resume(engine, job_id, actor=f"n8n:{x_agent}")
        except (KeyError, TransitionError) as e:
            raise HTTPException(409, str(e)) from e
        return {"id": job_id, "state": state}

    # ── menselijke goedkeuring (alleen approval-token) ──
    @app.post("/jobs/{job_id}/approve")
    def jobs_approve(job_id: str, body: DecisionIn, _: Annotated[str, Depends(approval_auth)]) -> dict:
        try:
            transition(engine, job_id, State.SCHEDULED, actor=HUMAN, note=body.note or "goedgekeurd via n8n")
        except (KeyError, TransitionError) as e:
            raise HTTPException(409, str(e)) from e
        return get_job(engine, job_id)

    @app.post("/jobs/{job_id}/reject")
    def jobs_reject(job_id: str, body: DecisionIn, _: Annotated[str, Depends(approval_auth)]) -> dict:
        try:
            transition(engine, job_id, State.REJECTED, actor=HUMAN, note=body.note or "afgewezen via n8n")
        except (KeyError, TransitionError) as e:
            raise HTTPException(409, str(e)) from e
        return get_job(engine, job_id)

    # ── media (gratis, lokaal) ──
    @app.post("/render/short")
    def render(body: RenderIn, _: Annotated[str, Depends(agent_auth)], x_agent: Agent = "video_editor") -> dict:
        images = [safe_data_path(i, data_dir) for i in body.images]
        missing = [str(i) for i in images if not i.is_file()]
        if missing:
            raise HTTPException(400, f"beelden niet gevonden: {missing}")
        try:
            get_job(engine, body.job_id)
        except KeyError as e:
            raise HTTPException(404, str(e)) from e
        workdir = data_dir / "jobs" / body.job_id / "render"
        if render_fn is None:
            from .media.pipeline import build_short as fn
        else:
            fn = render_fn
        res = fn(body.script, images, workdir, voice=body.voice, speed=body.speed)
        out = {
            "video": str(res.video.relative_to(data_dir.resolve()) if res.video.is_absolute()
                         else res.video),
            "qa_passed": res.qa.passed,
            "qa_issues": [i.__dict__ for i in res.qa.issues],
            "qa_info": res.qa.info,
        }
        log_action(engine, x_agent, "render_short", job_id=body.job_id,
                   outcome="ok" if res.qa.passed else "error", detail=out)
        return out

    # ── betaalde generatie (alleen via Budget Guard) ──
    @app.post("/generate/higgsfield/quote")
    def hf_quote(body: HiggsfieldQuoteIn, _: Annotated[str, Depends(agent_auth)]) -> dict:
        """Gratis: exacte prijs in credits en euro's, zonder iets aan te maken."""
        hf = providers.get("higgsfield")
        if not isinstance(hf, HiggsfieldProvider):
            raise HTTPException(503, "Higgsfield-adapter niet beschikbaar")
        params = clean_hf_params(body.params, data_dir)
        try:
            credits = hf.quote_credits(body.model, params)
        except HiggsfieldNotSubmitted as e:
            raise HTTPException(400, str(e)) from e
        except HiggsfieldError as e:
            raise HTTPException(502, str(e)) from e
        p, _h = policy_loader()
        rate = p.providers["higgsfield"].eur_per_credit if "higgsfield" in p.providers else None
        return {"model": body.model, "credits": str(credits),
                "eur": str(credits * rate) if rate is not None else None}

    @app.post("/generate/higgsfield")
    def hf_generate(body: HiggsfieldGenerateIn, _: Annotated[str, Depends(agent_auth)],
                    x_agent: Agent = "video_production") -> dict:
        """Betaald. Budget Guard → Higgsfield-job → wachten → resultaat naar data/jobs/<job>/higgsfield/."""
        try:
            get_job(engine, body.job_id)
        except KeyError as e:
            raise HTTPException(404, str(e)) from e
        params = clean_hf_params(body.params, data_dir)
        request = {"params": params, "wait_timeout": f"{body.wait_timeout_minutes}m"}
        try:
            res = gateway.call("higgsfield", body.model, request, agent=x_agent,
                               job_id=body.job_id, purpose=body.purpose)
        except BudgetDenied as e:
            raise HTTPException(403, {"denied": str(e.reason), "message": str(e)}) from e
        except HiggsfieldNotSubmitted as e:
            raise HTTPException(400, str(e)) from e
        except HiggsfieldError as e:
            raise HTTPException(502, str(e)) from e
        out = {k: v for k, v in res.output.items() if k != "raw"}
        out["credits"] = res.meta.get("credits")
        out["eur"] = str(res.actual_cost_eur)
        if body.download:
            dest = data_dir / "jobs" / body.job_id / "higgsfield"
            files = []
            for i, url in enumerate(res.output["urls"]):
                try:
                    f = downloader(url, dest, f"{res.output['job_id']}_{i}")
                    files.append((f.relative_to(data_dir.resolve()) if f.is_absolute() else f).as_posix())
                except (OSError, HiggsfieldError) as e:  # al betaald: niet falen, wel melden
                    out.setdefault("download_errors", []).append(f"{url[:100]}: {e}")
            out["files"] = files
        log_action(engine, x_agent, "higgsfield_result", job_id=body.job_id, detail=out)
        return out

    @app.get("/files/{rel_path:path}")
    def files(rel_path: str, _: Annotated[str, Depends(agent_auth)]) -> FileResponse:
        p = safe_data_path(rel_path, data_dir)
        if not p.is_file():
            raise HTTPException(404, "bestand niet gevonden")
        return FileResponse(p)

    return app


def new_token() -> str:
    return secrets.token_urlsafe(32)


def load_tokens() -> dict[str, str]:
    import keyring

    return {"agents": keyring.get_password(SERVICE, TOKEN_AGENTS) or "",
            "approval": keyring.get_password(SERVICE, TOKEN_APPROVAL) or ""}
