"""Renderer: beelden + voice-over (+ ondertitels) → verticale short (1080×1920, H.264/AAC).

- Elke scène krijgt beweging (zoom/pan, "Ken Burns") zodat stilstaande AI-beelden levend ogen.
- Scèneduur wordt evenredig verdeeld over de lengte van de voice-over.
- Geluid: two-pass EBU R128-normalisatie naar −14 LUFS, true peak −1,5 dBTP.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .ff import measure_loudness, probe, run_ffmpeg

MOTIONS = ("zoom_in", "zoom_out", "pan_left", "pan_right")
VIDEO_SUFFIXES = {".mp4", ".mov", ".webm", ".m4v", ".mkv"}


def is_video(path: Path) -> bool:
    return Path(path).suffix.lower() in VIDEO_SUFFIXES


@dataclass(frozen=True)
class Scene:
    image: Path                  # stilstaand beeld óf videoclip (op extensie herkend)
    weight: float = 1.0          # relatieve duur
    motion: str = "auto"         # zoom_in | zoom_out | pan_left | pan_right | auto


@dataclass(frozen=True)
class RenderSpec:
    width: int = 1080
    height: int = 1920
    fps: int = 30
    crf: int = 20
    preset: str = "medium"
    target_lufs: float = -14.0
    true_peak: float = -1.5
    tail_seconds: float = 0.4    # stilte na laatste woord
    zoom_amount: float = 0.12


def _motion_expr(motion: str, frames: int, zoom: float) -> str:
    n = max(frames - 1, 1)
    center_x = "iw/2-(iw/zoom/2)"
    center_y = "ih/2-(ih/zoom/2)"
    if motion == "zoom_in":
        z, x, y = f"1+{zoom}*on/{n}", center_x, center_y
    elif motion == "zoom_out":
        z, x, y = f"{1 + zoom}-{zoom}*on/{n}", center_x, center_y
    elif motion == "pan_left":
        z, x, y = f"{1 + zoom}", f"(iw-iw/zoom)*(1-on/{n})", center_y
    elif motion == "pan_right":
        z, x, y = f"{1 + zoom}", f"(iw-iw/zoom)*on/{n}", center_y
    else:
        raise ValueError(f"onbekende motion: {motion}")
    return f"z='{z}':x='{x}':y='{y}'"


# Spraakbewerking vóór normalisatie: rommel onder 70 Hz weg, compressie zodat de stem
# "vol" klinkt en de normalisatie niet door pieken wordt tegengehouden.
VOICE_CHAIN = "highpass=f=70,acompressor=threshold=0.1:ratio=4:attack=5:release=100:makeup=2"


def prepare_voice(voiceover: Path, out_wav: Path, spec: RenderSpec = RenderSpec()) -> Path:
    """Two-pass: meten (met dezelfde keten) → compressie + lineaire loudnorm → 48 kHz WAV."""
    m = measure_loudness(voiceover, prefilter=VOICE_CHAIN)
    chain = (
        f"{VOICE_CHAIN},loudnorm=I={spec.target_lufs}:TP={spec.true_peak}:LRA=11:"
        f"measured_I={m['input_i']}:measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}:"
        f"measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true,aresample=48000"
    )
    run_ffmpeg(["-i", str(voiceover), "-af", chain, "-c:a", "pcm_s16le", str(out_wav)])
    return Path(out_wav)


def split_durations(weights: list[float], total: float, fps: int) -> list[int]:
    """Verdeel totale duur in hele frames per scène (som is exact total*fps)."""
    if not weights or any(w <= 0 for w in weights):
        raise ValueError("gewichten moeten positief zijn")
    total_frames = max(int(round(total * fps)), len(weights))
    s = sum(weights)
    frames = [max(1, int(total_frames * w / s)) for w in weights]
    frames[-1] += total_frames - sum(frames)
    if frames[-1] < 1:
        raise ValueError("te veel scènes voor deze duur")
    return frames


def render_short(scenes: list[Scene], voiceover: Path, out: Path, *,
                 captions_ass: Path | None = None, spec: RenderSpec = RenderSpec()) -> Path:
    if not scenes:
        raise ValueError("minstens één scène nodig")
    for sc in scenes:
        if not Path(sc.image).is_file():
            raise FileNotFoundError(sc.image)
    voice = probe(voiceover)
    if not voice.has_audio:
        raise ValueError(f"voice-over {voiceover} bevat geen audio")
    total = voice.duration + spec.tail_seconds
    frames = split_durations([s.weight for s in scenes], total, spec.fps)

    W, H = spec.width, spec.height
    args: list[str] = []
    parts: list[str] = []
    for i, (sc, nf) in enumerate(zip(scenes, frames, strict=True)):
        args += ["-i", str(Path(sc.image).resolve())]
        if is_video(sc.image):
            # Clip: eigen geluid weg (niet gemapt), naar fps/formaat, te kort → laatste frame vasthouden,
            # dan exact op scèneduur afknippen.
            parts.append(
                f"[{i}:v]fps={spec.fps},scale={W}:{H}:force_original_aspect_ratio=increase,"
                f"crop={W}:{H},setsar=1,tpad=stop_mode=clone:stop_duration={nf / spec.fps + 1:.2f},"
                f"trim=end_frame={nf},setpts=PTS-STARTPTS,format=yuv420p[v{i}]"
            )
            continue
        motion = MOTIONS[i % len(MOTIONS)] if sc.motion == "auto" else sc.motion
        parts.append(
            f"[{i}:v]scale={W * 2}:{H * 2}:force_original_aspect_ratio=increase,"
            f"crop={W * 2}:{H * 2},setsar=1,"
            f"zoompan={_motion_expr(motion, nf, spec.zoom_amount)}:d={nf}:s={W}x{H}:fps={spec.fps},"
            f"format=yuv420p[v{i}]"
        )
    n = len(scenes)
    parts.append("".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[vc]")

    cwd = None
    if captions_ass is not None:
        # ass-filter met relatief pad + cwd: voorkomt Windows-escaping van "C:".
        cwd = Path(captions_ass).resolve().parent
        parts.append(f"[vc]ass={Path(captions_ass).name}[vout]")
    else:
        parts.append("[vc]null[vout]")

    out = Path(out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    voice_ready = prepare_voice(voiceover, out.with_name(out.stem + "_voice_norm.wav"), spec)
    args += ["-i", str(voice_ready)]
    parts.append(f"[{n}:a]apad[aout]")

    args += [
        "-filter_complex", ";".join(parts),
        "-map", "[vout]", "-map", "[aout]",
        "-c:v", "libx264", "-preset", spec.preset, "-crf", str(spec.crf), "-pix_fmt", "yuv420p",
        "-r", str(spec.fps),
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
        "-t", f"{total:.3f}", "-movflags", "+faststart",
        str(out),
    ]
    run_ffmpeg(args, cwd=cwd)
    return out
