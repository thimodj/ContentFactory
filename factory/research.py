"""Research-agent: context voor Claude, en controle + opslag van het rapport dat terugkomt.

Claude (via n8n, met web search) levert een JSON-rapport. De toolbox vertrouwt dat niet blind:
- elk idee moet minstens één bron hebben die echt in de zoekresultaten van die run zat;
- titels die al bestaan worden overgeslagen;
- maximaal `ideas_per_run` nieuwe IDEA-jobs.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine

from . import PROJECT_ROOT
from .agentlog import log_action
from .jobs import create_job, list_jobs

STRATEGY_PATH = PROJECT_ROOT / "config" / "strategy.yaml"
# Liggen er al zoveel onbehandelde ideeën, dan slaat research de run over (bespaart kosten).
MAX_OPEN_IDEAS = 10


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ResearchSettings(_Frozen):
    ideas_per_run: int = Field(ge=1, le=10)
    max_web_searches: int = Field(ge=1, le=10)
    model: str
    avoid: tuple[str, ...] = ()


class LengthTarget(_Frozen):
    min: int = Field(ge=10, le=120)
    max: int = Field(ge=10, le=120)


class ProductionSettings(_Frozen):
    mode: Literal["video", "images"] = "images"
    video_model: str = "seedance_2_5"
    resolution: Literal["480p", "720p", "1080p"] = "720p"
    min_clip_seconds: int = Field(4, ge=2, le=15)
    max_clip_seconds: int = Field(10, ge=2, le=15)
    target_seconds: LengthTarget = LengthTarget(min=25, max=60)
    style: str = Field("", max_length=600)


class Strategy(_Frozen):
    version: int
    market: str
    language: str
    niche: str | None = None
    niche_candidates: tuple[str, ...] = ()
    research: ResearchSettings
    production: ProductionSettings = ProductionSettings()


def load_strategy(path: Path = STRATEGY_PATH) -> Strategy:
    return Strategy.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


# ── rapport van Claude ────────────────────────────────────────────────────────
class NicheScore(BaseModel):
    niche: str = Field(min_length=2, max_length=120)
    demand: int = Field(ge=1, le=5)
    competition_gap: int = Field(ge=1, le=5)
    cost_fit: int = Field(ge=1, le=5)
    safety: int = Field(ge=1, le=5)
    evidence: str = Field("", max_length=1500)
    sources: list[str] = Field(default_factory=list, max_length=10)


class Idea(BaseModel):
    title: str = Field(min_length=5, max_length=200)
    hook: str = Field(min_length=5, max_length=400)
    angle: str = Field("", max_length=800)
    why_now: str = Field("", max_length=800)
    sources: list[str] = Field(default_factory=list, max_length=10)


class ResearchReport(BaseModel):
    market_notes: str = Field("", max_length=3000)
    niche_comparison: list[NicheScore] = Field(default_factory=list, max_length=5)
    recommended_niche: str | None = Field(None, max_length=120)
    recommendation_reason: str = Field("", max_length=2000)
    ideas: list[Idea] = Field(default_factory=list, max_length=10)


class ReportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")  # bv. een eigen URL-lijst meesturen kan niet
    report: ResearchReport
    reservation_id: str = Field(max_length=36, description="afgerekende Claude-reservering van deze research-run")


class SourcesUnavailable(Exception):
    pass


def extract_result_urls(content: list[Any]) -> list[str]:
    """URL's uit geslaagde web_search-/web_fetch-resultaten en citaties van een Claude-antwoord."""
    urls: list[str] = []
    for b in content:
        if not isinstance(b, dict):
            continue
        if b.get("type") == "web_search_tool_result" and isinstance(b.get("content"), list):
            urls += [r["url"] for r in b["content"] if isinstance(r, dict) and isinstance(r.get("url"), str)]
        if b.get("type") == "web_fetch_tool_result" and isinstance(b.get("content"), dict):
            r = b["content"]
            if r.get("type") == "web_fetch_result" and isinstance(r.get("url"), str):
                urls.append(r["url"])
        if b.get("type") == "text":
            urls += [c["url"] for c in b.get("citations") or [] if isinstance(c, dict) and isinstance(c.get("url"), str)]
    return list(dict.fromkeys(urls))[:500]


def store_sources(dir_: Path, reservation_id: str, purpose: str, content: list[Any]) -> int:
    """Bij het afrekenen: zoekresultaat-URL's vastleggen bij de reservering (toolbox-kant)."""
    urls = extract_result_urls(content)
    dir_.mkdir(parents=True, exist_ok=True)
    (dir_ / f"{reservation_id}.json").write_text(json.dumps(
        {"purpose": purpose, "urls": urls, "used": False}), encoding="utf-8")
    return len(urls)


def claim_sources(dir_: Path, reservation_id: str, purpose: str) -> set[str]:
    """Eenmalig de bij het afrekenen vastgelegde URL's ophalen."""
    if not re.fullmatch(r"[0-9a-f-]{36}", reservation_id):
        raise SourcesUnavailable("ongeldige reservation_id")
    f = dir_ / f"{reservation_id}.json"
    if not f.is_file():
        raise SourcesUnavailable("geen afgerekende Claude-aanroep met zoekresultaten voor deze reservering")
    data = json.loads(f.read_text(encoding="utf-8"))
    if data.get("purpose") != purpose:
        raise SourcesUnavailable(f"reservering is voor '{data.get('purpose')}', niet '{purpose}'")
    if data.get("used"):
        raise SourcesUnavailable("de zoekresultaten van deze reservering zijn al gebruikt")
    data["used"] = True
    f.write_text(json.dumps(data), encoding="utf-8")
    return {n for u in data["urls"] if (n := norm_url(u))}


# ── helpers ───────────────────────────────────────────────────────────────────
def norm_url(u: str) -> str | None:
    """https-URL genormaliseerd (host klein, zonder fragment en slash aan het eind), anders None."""
    try:
        p = urllib.parse.urlsplit(u.strip())
    except ValueError:
        return None
    if p.scheme != "https" or not p.netloc:
        return None
    path = p.path.rstrip("/")
    return urllib.parse.urlunsplit(("https", p.netloc.lower(), path, p.query, ""))


def norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()


def build_context(engine: Engine, strategy: Strategy, latest_plan: dict | None) -> dict:
    jobs = list_jobs(engine)
    titles = [j["title"] for j in jobs][:100]
    open_ideas = sum(1 for j in jobs if j["state"] == "IDEA")
    return {
        "skip": open_ideas >= MAX_OPEN_IDEAS,
        "skip_reason": f"{open_ideas} onbehandelde ideeën (max {MAX_OPEN_IDEAS})" if open_ideas >= MAX_OPEN_IDEAS else "",
        "open_ideas": open_ideas,
        "market": strategy.market,
        "language": strategy.language,
        "niche": strategy.niche,
        "niche_candidates": list(strategy.niche_candidates),
        "ideas_per_run": strategy.research.ideas_per_run,
        "max_web_searches": strategy.research.max_web_searches,
        "model": strategy.research.model,
        "avoid": list(strategy.research.avoid),
        "research_brief": (latest_plan or {}).get("research_brief", ""),
        "existing_titles": titles,
        "today": datetime.now().date().isoformat(),
    }


def process_report(engine: Engine, strategy: Strategy, body: ReportIn, out_dir: Path, found: set[str]) -> dict:
    """`found` = zoekresultaat-URL's die de toolbox zelf bij het afrekenen heeft vastgelegd."""
    existing = {norm_title(j["title"]) for j in list_jobs(engine)}
    niche = strategy.niche or body.report.recommended_niche

    created, skipped = [], []
    for idea in body.report.ideas:
        verified = [u for u in idea.sources if norm_url(u) in found]
        key = norm_title(idea.title)
        if not verified:
            skipped.append({"title": idea.title, "reason": "geen bron uit de zoekresultaten van deze run"})
        elif key in existing:
            skipped.append({"title": idea.title, "reason": "bestaat al"})
        elif len(created) >= strategy.research.ideas_per_run:
            skipped.append({"title": idea.title, "reason": f"maximum {strategy.research.ideas_per_run} per run"})
        else:
            jid = create_job(engine, idea.title, kind="short", niche=niche, actor="n8n:research", payload={
                "hook": idea.hook, "angle": idea.angle, "why_now": idea.why_now,
                "sources": verified, "language": strategy.language, "market": strategy.market,
            })
            existing.add(key)
            created.append({"id": jid, "title": idea.title})

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    report_file = out_dir / f"research-{stamp}.json"
    report_file.write_text(json.dumps({
        "report": body.report.model_dump(), "search_result_urls": sorted(found),  # uit de toolbox, niet van n8n
        "created": created, "skipped": skipped, "reservation_id": body.reservation_id,
    }, indent=2, ensure_ascii=False), encoding="utf-8")

    summary = {"report_file": report_file.name, "recommended_niche": body.report.recommended_niche,
               "created": created, "skipped": skipped}
    log_action(engine, "research", "research_report", detail=summary)
    return summary
