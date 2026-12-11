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
import secrets
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import Engine, select

from decimal import Decimal

from . import DATA_DIR, POLICY_PATH, STOP_FILE
from .agentlog import log_action
from .budget import BudgetDenied, BudgetGuard
from .ceo import compute_status, latest_plan, record_plan
from .db import cost_ledger
from .llm_cost import UnknownModel, actual_eur, estimate_eur
from .money import to_micros
from .production import ProductionError, Tools, pick_job, produce
from .scriptwriter import SubmitIn, next_job, submit_script
from .research import (ReportIn, SourcesUnavailable, build_context, claim_sources, load_strategy,
                       process_report, store_sources)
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


class HiggsfieldQuoteIn(BaseModel):
    model: str = Field(pattern=_JOB_TYPE, description="Higgsfield job_type, bijv. kling3_0_turbo")
    params: dict[str, Any] = Field(default_factory=dict,
                                   description="alleen parameters uit `hf model get <model>`; media als pad binnen data/")


class HiggsfieldGenerateIn(HiggsfieldQuoteIn):
    job_id: str
    purpose: str = Field("clip", max_length=64)
    wait_timeout_minutes: int = Field(20, ge=1, le=60)
    download: bool = True


class DagplanIn(BaseModel):
    """Voorstel van de CEO-agent (Claude). De toolbox begrenst videos_today zelf."""
    videos_today: int = Field(ge=0, le=20)
    focus: str = Field("", max_length=500)
    research_brief: str = Field("", max_length=2000)
    escalations: list[str] = Field(default_factory=list, max_length=5)


class LlmReserveIn(BaseModel):
    model: str = Field(pattern=r"^claude-[a-z0-9-]{3,60}$")
    est_input_tokens: int = Field(ge=0, le=500_000)
    max_output_tokens: int = Field(ge=1, le=64_000)
    max_web_searches: int = Field(0, ge=0, le=20)
    purpose: str = Field(max_length=64, pattern=r"^[a-z0-9_:-]+$")
    job_id: str | None = None


class LlmSettleIn(BaseModel):
    reservation_id: str = Field(max_length=36)
    usage: dict[str, Any] | None = None
    http_status: int | None = Field(None, ge=100, le=599)
    content: list[Any] | None = Field(None, max_length=500,
                                      description="content-blokken van het Claude-antwoord; de toolbox haalt er zelf de zoekresultaat-URL's uit")


# ── helpers ───────────────────────────────────────────────────────────────────
def safe_data_path(p: str, base: Path = DATA_DIR) -> Path:
    """Alleen bestanden binnen data/ toestaan (relatief of absoluut)."""
    path = Path(p)
    path = (base / path).resolve() if not path.is_absolute() else path.resolve()
    if not path.is_relative_to(base.resolve()):
        raise HTTPException(400, f"pad buiten data/: {p}")
    return path


def create_app(
    engine: Engine,
    *,
    tokens: dict[str, str],
    policy_loader: Callable = lambda: load_policy(POLICY_PATH),
    stop_file: Path | None = STOP_FILE,
    data_dir: Path = DATA_DIR,
    render_fn: Callable | None = None,
    plan_voice_fn: Callable | None = None,
    assemble_fn: Callable | None = None,
    providers: dict[str, Provider] | None = None,
    downloader: Callable = download,
) -> FastAPI:
    if not tokens.get("agents") or not tokens.get("approval"):
        raise RuntimeError("API-tokens ontbreken. Maak ze aan met: python -m factory api-token init")
    guard = BudgetGuard(engine, policy_loader, stop_file=stop_file)
    # Media-uploads naar Higgsfield alleen uit data_dir (controle zit in de adapter zelf).
    providers = providers if providers is not None else {"higgsfield": HiggsfieldProvider(media_root=data_dir)}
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

    # ── Claude-aanroepen uit n8n: reserveren → aanroepen → afrekenen ──
    @app.post("/llm/reserve")
    def llm_reserve(body: LlmReserveIn, _: Annotated[str, Depends(agent_auth)], x_agent: Agent = "n8n") -> dict:
        p, _h = policy_loader()
        try:
            est = estimate_eur(body.model, body.est_input_tokens, body.max_output_tokens,
                               body.max_web_searches, p.fx.usd_to_eur)
        except UnknownModel as e:
            raise HTTPException(400, str(e)) from e
        try:
            res = guard.reserve("anthropic", body.model, est, job_id=body.job_id, purpose=body.purpose)
        except BudgetDenied as e:
            log_action(engine, x_agent, f"llm_reserve:{body.purpose}", outcome="denied", provider="anthropic",
                       model=body.model, detail={"reason": str(e.reason), "message": str(e)})
            raise HTTPException(403, {"denied": str(e.reason), "message": str(e)}) from e
        return {"reservation_id": res.id, "estimate_eur": str(est.quantize(Decimal("0.0001")))}

    @app.post("/llm/settle")
    def llm_settle(body: LlmSettleIn, _: Annotated[str, Depends(agent_auth)], x_agent: Agent = "n8n") -> dict:
        with engine.connect() as conn:
            row = conn.execute(select(cost_ledger).where(cost_ledger.c.id == body.reservation_id)).mappings().first()
        if row is None or row["provider"] != "anthropic":
            raise HTTPException(404, "onbekende Claude-reservering")
        if row["status"] != "reserved":
            raise HTTPException(409, f"reservering is al '{row['status']}'")
        p, _h = policy_loader()
        if body.usage is not None:
            try:
                cost = actual_eur(row["model"], body.usage, p.fx.usd_to_eur)
            except (UnknownModel, ValueError) as e:
                raise HTTPException(400, str(e)) from e
            guard.settle(body.reservation_id, cost, note="afgerekend op usage van de API")
            n_urls = store_sources(data_dir / "llm", body.reservation_id, row["purpose"], body.content or [])
            log_action(engine, x_agent, f"llm_call:{row['purpose']}", provider="anthropic", model=row["model"],
                       job_id=row["job_id"], input_tokens=body.usage.get("input_tokens"),
                       output_tokens=body.usage.get("output_tokens"), cost_micros=to_micros(cost),
                       detail={"reservation": body.reservation_id, "usage": body.usage})
            return {"status": "settled", "eur": str(cost.quantize(Decimal("0.0001"))), "source_urls": n_urls}
        if body.http_status is not None and body.http_status >= 400:
            # Anthropic factureert geen mislukte requests (foutstatus).
            guard.release(body.reservation_id, note=f"Claude-aanroep mislukt (HTTP {body.http_status})")
            log_action(engine, x_agent, f"llm_call:{row['purpose']}", outcome="error", provider="anthropic",
                       model=row["model"], detail={"http_status": body.http_status})
            return {"status": "released"}
        # Geen usage en geen foutstatus (time-out/onbekend) → blijft staan en telt mee.
        return {"status": "kept", "note": "kosten onbekend; reservering telt mee tot reconciliatie"}

    # ── research ──
    @app.get("/research/context")
    def research_context(_: Annotated[str, Depends(agent_auth)]) -> dict:
        return build_context(engine, load_strategy(), latest_plan(engine))

    @app.post("/research/report")
    def research_report(body: ReportIn, _: Annotated[str, Depends(agent_auth)]) -> dict:
        with engine.connect() as conn:
            st = conn.execute(select(cost_ledger.c.status, cost_ledger.c.provider)
                              .where(cost_ledger.c.id == body.reservation_id)).first()
        if st is None or st.provider != "anthropic" or st.status != "settled":
            raise HTTPException(409, "rapport hoort bij een afgerekende Claude-reservering")
        try:
            found = claim_sources(data_dir / "llm", body.reservation_id, "research")
        except SourcesUnavailable as e:
            raise HTTPException(409, str(e)) from e
        return process_report(engine, load_strategy(), body, data_dir / "research", found)

    # ── scriptwriter ──
    def _length_bounds() -> tuple[int, int]:
        """Videolengte: doel uit strategy.yaml, binnen de grenzen van policy.yaml."""
        p, _h = policy_loader()
        v = p.learning.video_length_seconds
        t = load_strategy().production.target_seconds
        lo, hi = max(v.min, t.min), min(v.max, t.max)
        return (lo, hi) if lo <= hi else (v.min, v.max)

    @app.post("/script/next")
    def script_next(_: Annotated[str, Depends(agent_auth)], job_id: str | None = None) -> dict:
        lo, hi = _length_bounds()
        try:
            job = next_job(engine, load_strategy(), min_s=lo, max_s=hi, job_id=job_id)
        except KeyError as e:
            raise HTTPException(404, str(e)) from e
        return {"job": job}

    @app.post("/script/submit")
    def script_submit(body: SubmitIn, _: Annotated[str, Depends(agent_auth)]) -> dict:
        with engine.connect() as conn:
            row = conn.execute(select(cost_ledger).where(cost_ledger.c.id == body.reservation_id)).mappings().first()
        if (row is None or row["provider"] != "anthropic" or row["status"] != "settled"
                or row["job_id"] != body.job_id):
            raise HTTPException(409, "script hoort bij een afgerekende Claude-reservering voor deze job")
        try:
            fetched = claim_sources(data_dir / "llm", body.reservation_id, "script")
        except SourcesUnavailable as e:
            raise HTTPException(409, str(e)) from e
        p, _h = policy_loader()
        lo, hi = _length_bounds()
        hf = p.providers.get("higgsfield")
        try:
            return submit_script(engine, body, fetched=fetched, out_dir=data_dir / "jobs" / body.job_id / "script",
                                 min_s=lo, max_s=hi, eur_per_credit=hf.eur_per_credit if hf else None,
                                 per_job_cap_eur=p.budget.per_job_cap_eur, model=row["model"],
                                 video=prod if (prod := load_strategy().production).mode == "video" else None)
        except (KeyError, TransitionError) as e:
            raise HTTPException(409, str(e)) from e

    # ── productie (betaalde beelden + lokale render), één tegelijk ──
    produce_lock = threading.Lock()

    @app.post("/produce/next")
    def produce_next(_: Annotated[str, Depends(agent_auth)], job_id: str | None = None) -> dict:
        if not produce_lock.acquire(blocking=False):
            raise HTTPException(409, "er loopt al een productie")
        try:
            if job_id:
                try:
                    job = get_job(engine, job_id)
                except KeyError as e:
                    raise HTTPException(404, str(e)) from e
            else:
                job = pick_job(engine)
            if job is None:
                return {"job_id": None, "status": "nothing_to_do"}
            from .media import pipeline

            strategy = load_strategy()
            hf = providers.get("higgsfield")
            p, _h = policy_loader()
            hfp = p.providers.get("higgsfield")
            model = strategy.production.video_model if strategy.production.mode == "video" else "nano_banana_3"
            paid_ok = (p.production_enabled and not (stop_file is not None and stop_file.exists())
                       and hfp is not None and hfp.enabled
                       and model in hfp.allowed_models)
            tools = Tools(gateway=gateway, downloader=downloader,
                          render_fn=render_fn or pipeline.build_short,
                          plan_voice=plan_voice_fn or pipeline.plan_voice,
                          assemble=assemble_fn or pipeline.assemble,
                          collect=getattr(hf, "collect", None),
                          # Saldo/prijs alleen opvragen als betaalde calls echt mogen (anders niets naar Higgsfield).
                          balance=getattr(hf, "balance", None) if paid_ok else None,
                          quote=getattr(hf, "quote_credits", None) if paid_ok else None)
            try:
                out = produce(engine, job["id"], tools=tools, data_dir=data_dir, settings=strategy.production)
            except (ProductionError, TransitionError) as e:
                raise HTTPException(409, str(e)) from e
            return {"job_id": job["id"], "title": job["title"], "status": out.status, **out.detail}
        finally:
            produce_lock.release()

    # ── CEO ──
    def _ceo_status() -> dict:
        p, _h = policy_loader()
        return compute_status(p, guard.status(), list_jobs(engine))

    @app.get("/ceo/status")
    def ceo_status(_: Annotated[str, Depends(agent_auth)]) -> dict:
        """Deterministisch: mag er vandaag geproduceerd worden, en hoeveel video's maximaal."""
        return _ceo_status()

    @app.post("/ceo/dagplan")
    def ceo_dagplan(body: DagplanIn, _: Annotated[str, Depends(agent_auth)]) -> dict:
        if any(len(e) > 500 for e in body.escalations):
            raise HTTPException(422, "escalatie te lang (max 500 tekens)")
        return record_plan(engine, _ceo_status(), body.model_dump())

    @app.get("/ceo/dagplan")
    def ceo_dagplan_latest(_: Annotated[str, Depends(agent_auth)]) -> dict:
        plan = latest_plan(engine)
        if plan is None:
            raise HTTPException(404, "nog geen dagplan")
        return plan

    # ── betaalde generatie (alleen via Budget Guard) ──
    @app.post("/generate/higgsfield/quote")
    def hf_quote(body: HiggsfieldQuoteIn, _: Annotated[str, Depends(agent_auth)]) -> dict:
        """Gratis: exacte prijs in credits en euro's, zonder iets aan te maken."""
        hf = providers.get("higgsfield")
        if not isinstance(hf, HiggsfieldProvider):
            raise HTTPException(503, "Higgsfield-adapter niet beschikbaar")
        try:
            credits = hf.quote_credits(body.model, body.params)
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
        request = {"params": body.params, "wait_timeout": f"{body.wait_timeout_minutes}m"}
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
