"""FFmpeg/ffprobe vinden en veilig aanroepen (altijd argumentlijsten, nooit shell-strings)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from functools import cache
from pathlib import Path


class FFmpegError(RuntimeError):
    pass


@cache
def find_binary(name: str) -> str:
    """Zoekvolgorde: FACTORY_FFMPEG_DIR → PATH → winget-installatiemap (Gyan.FFmpeg)."""
    exe = f"{name}.exe" if os.name == "nt" else name
    env_dir = os.environ.get("FACTORY_FFMPEG_DIR")
    if env_dir and (Path(env_dir) / exe).is_file():
        return str(Path(env_dir) / exe)
    found = shutil.which(name)
    if found:
        return found
    local = os.environ.get("LOCALAPPDATA")
    if local:
        pkgs = Path(local) / "Microsoft" / "WinGet" / "Packages"
        for cand in sorted(pkgs.glob(f"Gyan.FFmpeg*/*/bin/{exe}"), reverse=True):
            return str(cand)
    raise FFmpegError(f"{name} niet gevonden. Installeer met: winget install Gyan.FFmpeg")


def run_ffmpeg(args: list[str], cwd: Path | None = None, timeout: int = 1800) -> str:
    cmd = [find_binary("ffmpeg"), "-hide_banner", "-nostdin", "-y", *args]
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)
    if proc.returncode != 0:
        raise FFmpegError(f"ffmpeg faalde ({proc.returncode}):\n{proc.stderr[-3000:]}")
    return proc.stderr  # ffmpeg logt naar stderr


@dataclass(frozen=True)
class MediaInfo:
    duration: float
    width: int | None
    height: int | None
    fps: float | None
    video_codec: str | None
    audio_codec: str | None
    audio_sample_rate: int | None
    size_bytes: int

    @property
    def has_video(self) -> bool:
        return self.video_codec is not None

    @property
    def has_audio(self) -> bool:
        return self.audio_codec is not None


def probe(path: Path) -> MediaInfo:
    cmd = [find_binary("ffprobe"), "-v", "error", "-print_format", "json",
           "-show_format", "-show_streams", str(path)]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise FFmpegError(f"ffprobe faalde voor {path}: {proc.stderr.strip()}")
    data = json.loads(proc.stdout)
    v = next((s for s in data["streams"] if s["codec_type"] == "video"), None)
    a = next((s for s in data["streams"] if s["codec_type"] == "audio"), None)
    fps = None
    if v and v.get("avg_frame_rate") not in (None, "0/0"):
        num, den = v["avg_frame_rate"].split("/")
        fps = float(num) / float(den) if float(den) else None
    return MediaInfo(
        duration=float(data["format"].get("duration", 0.0)),
        width=int(v["width"]) if v else None,
        height=int(v["height"]) if v else None,
        fps=fps,
        video_codec=v["codec_name"] if v else None,
        audio_codec=a["codec_name"] if a else None,
        audio_sample_rate=int(a["sample_rate"]) if a else None,
        size_bytes=int(data["format"].get("size", 0)),
    )


def measure_loudness(path: Path, prefilter: str = "") -> dict[str, float]:
    """EBU R128-meting via loudnorm (analysepass). Geeft input_i (LUFS), input_tp, input_lra, input_thresh.
    `prefilter` = filterketen die vóór de meting wordt toegepast (zelfde als in de echte pass)."""
    chain = (prefilter + "," if prefilter else "") + "loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json"
    err = run_ffmpeg(["-i", str(path), "-vn", "-af", chain, "-f", "null", "-"])
    start = err.rfind("{")
    end = err.rfind("}")
    if start < 0 or end < start:
        raise FFmpegError("loudnorm-meting gaf geen JSON")
    raw = json.loads(err[start:end + 1])
    return {k: float(raw[k]) for k in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")}
