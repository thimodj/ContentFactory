"""Beoordeling door de eigenaar: overzichtspagina per video (lokaal HTML-bestand) + beslissing in de terminal."""

from __future__ import annotations

import html
import json
import re
import shutil
from datetime import date
from pathlib import Path

from sqlalchemy import Engine

from .jobs import State, list_jobs
from .research import norm_url


def _e(s: object) -> str:
    return html.escape(str(s), quote=True)


def _link(u: str) -> str:
    n = norm_url(u)
    return f'<a href="{_e(n)}" target="_blank" rel="noopener noreferrer">{_e(n)}</a>' if n else _e(u)


def _make_poster(video: Path, out: Path) -> None:
    """Stilstaand beeld uit de video (na 1,5 s) als voorbeeld in het speelvak."""
    from .media.ff import FFmpegError, run_ffmpeg

    out.parent.mkdir(parents=True, exist_ok=True)
    if not video.is_file():
        return
    try:
        run_ffmpeg(["-y", "-ss", "1.5", "-i", str(video), "-frames:v", "1", "-vf", "scale=540:-1", str(out)])
    except FFmpegError:
        pass


def build_page(data_dir: Path, job: dict) -> Path:
    jid = job["id"]
    payload = json.loads(job["payload"] or "{}")
    rec = json.loads((data_dir / "jobs" / jid / "script" / "script.json").read_text(encoding="utf-8"))
    s = rec["script"]
    video = f"../jobs/{jid}/render/short.mp4"
    poster = f"{jid}.jpg"
    _make_poster(data_dir / "jobs" / jid / "render" / "short.mp4", data_dir / "review" / poster)
    scenes = "".join(f"<li><p>{_e(sc['narration'])}</p><p class=m>beeld: {_e(sc['image_prompt'])}</p></li>"
                     for sc in s["scenes"])
    claims = "".join(f"<li>{_e(c['text'])}<br><span class=m>{_link(c['source'])}</span></li>" for c in s["claims"])
    qa = payload.get("media_qa", {})
    issues = "".join(f"<li>[{_e(i.get('severity'))}] {_e(i.get('code'))}: {_e(i.get('message'))}</li>"
                     for i in qa.get("issues", [])) or "<li>geen</li>"
    tags = " ".join(("#" + t.lstrip("#")) for t in s.get("hashtags", []))
    page = f"""<!DOCTYPE html><html lang="nl"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; media-src 'self' file:; img-src 'self' file:; style-src 'unsafe-inline'">
<title>Beoordelen: {_e(job['title'])}</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:1100px;margin:24px auto;padding:0 16px;color:#1a1a1a}}
.g{{display:grid;grid-template-columns:360px 1fr;gap:32px}}video{{width:360px;border-radius:12px;background:#000}}
.m{{color:#666;font-size:13px}}pre{{white-space:pre-wrap;background:#f4f4f4;padding:12px;border-radius:8px}}
h2{{font-size:18px;margin-top:28px}}.btn{{display:inline-block;background:#1a1a1a;color:#fff;padding:10px 16px;border-radius:8px;text-decoration:none}}</style></head><body>
<h1>{_e(s['title'])}</h1><p class=m>job {_e(jid)} · geschreven door {_e(rec.get('writer'))} · niche {_e(job['niche'])}</p>
<div class=g><div><video src="{_e(video)}" poster="{_e(poster)}" controls playsinline preload="auto"></video>
<p><a class=btn href="{_e(video)}">&#9654; Open in videospeler</a></p>
<p class=m>Druk op &#9654; in het beeld om af te spelen.<br>Bestand: data/jobs/{_e(jid)}/render/short.mp4</p></div><div>
<h2>Post-tekst (kopiëren)</h2><pre>{_e(s.get('caption', ''))}\n\n{_e(tags)}</pre>
<h2>Beweringen en bronnen</h2><ol>{claims}</ol>
<h2>Automatische media-QA</h2><ul>{issues}</ul></div></div>
<h2>Scènes</h2><ol>{scenes}</ol>
<p class=m>Beslis in de terminal: ja = goedkeuren, nee = afwijzen (met reden).</p></body></html>"""
    out = data_dir / "review" / f"{jid}.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    return out


def pending(engine: Engine) -> list[dict]:
    return sorted(list_jobs(engine, State.AWAITING_APPROVAL), key=lambda j: j["created_at"])


UPLOAD_DIR = Path.home() / "Videos" / "ContentFactory"


def _safe_name(title: str) -> str:
    name = re.sub(r"[^A-Za-z0-9 _-]+", "", title).strip()
    return re.sub(r"\s+", " ", name)[:80] or "video"


def export_for_upload(data_dir: Path, job: dict, dest: Path = UPLOAD_DIR) -> Path:
    """Goedgekeurde video + post-tekst naar een makkelijke map voor handmatig uploaden."""
    jid = job["id"]
    video = data_dir / "jobs" / jid / "render" / "short.mp4"
    if not video.is_file():
        raise FileNotFoundError(video)
    s = json.loads((data_dir / "jobs" / jid / "script" / "script.json").read_text(encoding="utf-8"))["script"]
    dest.mkdir(parents=True, exist_ok=True)
    stem = f"{date.today().isoformat()} {_safe_name(s.get('title') or job['title'])}"
    out = dest / f"{stem}.mp4"
    shutil.copy2(video, out)
    tags = " ".join(("#" + t.lstrip("#")) for t in s.get("hashtags", []))
    sources = "\n".join(f"- {c['text']} ({c['source']})" for c in s.get("claims", []))
    (dest / f"{stem}.txt").write_text(
        f"TITEL\n{s.get('title', '')}\n\nPOST-TEKST (kopiëren)\n{s.get('caption', '')}\n\n{tags}\n\n"
        f"BRONNEN (voor jezelf)\n{sources}\n", encoding="utf-8")
    return out


def export_approved(engine: Engine, data_dir: Path, dest: Path = UPLOAD_DIR) -> list[Path]:
    """Alle goedgekeurde (SCHEDULED) video's die nog niet in de uploadmap staan, alsnog kopiëren."""
    from .scriptwriter import _job_payload, _set_payload

    out = []
    for job in sorted(list_jobs(engine, State.SCHEDULED), key=lambda j: j["created_at"]):
        payload = _job_payload(job)
        done = payload.get("exported_to")
        if done and Path(done).is_file():
            continue
        try:
            f = export_for_upload(data_dir, job, dest)
        except FileNotFoundError:
            continue
        payload["exported_to"] = str(f)
        _set_payload(engine, job["id"], payload)
        out.append(f)
    return out
