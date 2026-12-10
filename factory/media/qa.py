"""Technische kwaliteitscontrole van een gerenderde short — vóór menselijke goedkeuring."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .ff import measure_loudness, probe, run_ffmpeg


@dataclass(frozen=True)
class QAIssue:
    code: str
    message: str
    severity: str  # error | warning


@dataclass
class QAReport:
    issues: list[QAIssue] = field(default_factory=list)
    info: dict = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return not any(i.severity == "error" for i in self.issues)

    def add(self, code: str, message: str, severity: str = "error") -> None:
        self.issues.append(QAIssue(code, message, severity))

    def summary(self) -> str:
        head = "QA GESLAAGD" if self.passed else "QA AFGEKEURD"
        lines = [head] + [f"  [{i.severity}] {i.code}: {i.message}" for i in self.issues]
        return "\n".join(lines)


@dataclass(frozen=True)
class QASpec:
    width: int = 1080
    height: int = 1920
    fps: float = 30.0
    min_seconds: float = 25.0
    max_seconds: float = 60.0
    target_lufs: float = -14.0
    lufs_tolerance: float = 1.5
    max_true_peak: float = -1.0
    max_bytes: int = 250 * 1024 * 1024  # conservatief; platformlimieten per adapter checken
    max_black_seconds: float = 1.0
    min_script_match: float = 0.85


def black_seconds(path: Path) -> float:
    err = run_ffmpeg(["-i", str(path), "-vf", "blackdetect=d=0.2:pix_th=0.10", "-an", "-f", "null", "-"])
    return sum(float(d) for d in re.findall(r"black_duration:([\d.]+)", err))


def check_short(path: Path, spec: QASpec = QASpec(), *, script_match: float | None = None) -> QAReport:
    r = QAReport()
    path = Path(path)
    if not path.is_file():
        r.add("MISSING", f"bestand bestaat niet: {path}")
        return r
    info = probe(path)
    r.info.update(duration=info.duration, width=info.width, height=info.height, fps=info.fps,
                  size_bytes=info.size_bytes, video_codec=info.video_codec, audio_codec=info.audio_codec)

    if not info.has_video:
        r.add("NO_VIDEO", "geen videostream")
    elif (info.width, info.height) != (spec.width, spec.height):
        r.add("RESOLUTION", f"{info.width}x{info.height}, verwacht {spec.width}x{spec.height}")
    if info.fps is not None and abs(info.fps - spec.fps) > 0.5:
        r.add("FPS", f"{info.fps:.2f} fps, verwacht {spec.fps}")
    if info.video_codec not in (None, "h264"):
        r.add("VCODEC", f"videocodec {info.video_codec}, verwacht h264")
    if not (spec.min_seconds <= info.duration <= spec.max_seconds):
        r.add("DURATION", f"{info.duration:.1f}s buiten {spec.min_seconds}-{spec.max_seconds}s")
    if info.size_bytes > spec.max_bytes:
        r.add("SIZE", f"{info.size_bytes / 1e6:.0f} MB > limiet")

    if not info.has_audio:
        r.add("NO_AUDIO", "geen audiostream")
    else:
        loud = measure_loudness(path)
        r.info.update(lufs=loud["input_i"], true_peak=loud["input_tp"])
        if abs(loud["input_i"] - spec.target_lufs) > spec.lufs_tolerance:
            r.add("LOUDNESS", f"{loud['input_i']:.1f} LUFS, doel {spec.target_lufs}±{spec.lufs_tolerance}")
        if loud["input_tp"] > spec.max_true_peak:
            r.add("TRUE_PEAK", f"true peak {loud['input_tp']:.1f} dBTP > {spec.max_true_peak}", "warning")

    if info.has_video:
        blk = black_seconds(path)
        r.info["black_seconds"] = blk
        if blk > spec.max_black_seconds:
            r.add("BLACK_FRAMES", f"{blk:.1f}s zwart beeld", "warning")

    if script_match is not None:
        r.info["script_match"] = script_match
        if script_match < spec.min_script_match:
            r.add("SCRIPT_MISMATCH", f"gesproken tekst wijkt af van script (match {script_match:.0%})")
    return r
