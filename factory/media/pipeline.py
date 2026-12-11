"""Video Editor-pijplijn (deterministisch, gratis): script → stem → woord-timestamps → ondertitels
→ render → QA. Beelden komen later van de Video Production-agent (Higgsfield) via de gateway."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from .captions import write_ass
from .qa import QAReport, QASpec, check_short
from .render import RenderSpec, Scene, render_short
from .transcribe import glossary_prompt, script_match_ratio, transcribe_words
from .tts import DEFAULT_VOICE, KokoroTTS


@dataclass
class ShortResult:
    video: Path
    voiceover: Path
    captions: Path
    qa: QAReport


def build_short(script: str, images: list[Path], workdir: Path, *, voice: str = DEFAULT_VOICE,
                speed: float = 1.0, weights: list[float] | None = None, motions: list[str] | None = None,
                tts: KokoroTTS | None = None,
                render_spec: RenderSpec = RenderSpec(), qa_spec: QASpec = QASpec()) -> ShortResult:
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    tts = tts or KokoroTTS()

    voice_path = tts.synthesize(script, workdir / "voiceover.wav", voice=voice, speed=speed)
    words = transcribe_words(voice_path, initial_prompt=glossary_prompt(script))
    match = script_match_ratio(script, words)
    (workdir / "words.json").write_text(
        json.dumps([asdict(w) for w in words], ensure_ascii=False, indent=1), encoding="utf-8")

    ass = write_ass(words, workdir / "captions.ass", width=render_spec.width, height=render_spec.height)
    weights = weights or [1.0] * len(images)
    motions = motions or ["auto"] * len(images)
    if len(weights) != len(images) or len(motions) != len(images):
        raise ValueError("weights/motions moeten even lang zijn als images")
    scenes = [Scene(Path(i), weight=w, motion=m) for i, w, m in zip(images, weights, motions)]
    video = render_short(scenes, voice_path, workdir / "short.mp4",
                         captions_ass=ass, spec=render_spec)
    report = check_short(video, qa_spec, script_match=match)
    (workdir / "qa.json").write_text(json.dumps(
        {"passed": report.passed, "issues": [asdict(i) for i in report.issues], "info": report.info},
        ensure_ascii=False, indent=1), encoding="utf-8")
    return ShortResult(video=video, voiceover=voice_path, captions=ass, qa=report)
