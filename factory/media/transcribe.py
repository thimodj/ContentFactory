"""Woord-timestamps met faster-whisper (MIT), lokaal op CPU.

Gebruikt voor (1) karaoke-ondertitels en (2) QA: klopt de gesproken tekst met het script?
Het model wordt bij eerste gebruik gedownload naar data/models/whisper.
"""

from __future__ import annotations

import difflib
import os
import re
import subprocess
from functools import cache
from pathlib import Path

from .. import DATA_DIR
from .captions import Word
from .ff import FFmpegError, find_binary

MODEL_DIR = DATA_DIR / "models" / "whisper"
DEFAULT_MODEL = "base.en"
SAMPLE_RATE = 16000

# Windows zonder Developer Mode ondersteunt geen symlinks; cache werkt dan nog steeds.
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")


def decode_audio(path: Path):  # noqa: ANN201
    """Decodeer met FFmpeg naar 16 kHz mono float32 (numpy).
    Bewust niet via PyAV: faster-whisper 1.2.1 is incompatibel met PyAV ≥ 19 (metadata_errors)."""
    import numpy as np

    cmd = [find_binary("ffmpeg"), "-nostdin", "-v", "error", "-i", str(path),
           "-f", "f32le", "-acodec", "pcm_f32le", "-ac", "1", "-ar", str(SAMPLE_RATE), "-"]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        raise FFmpegError(f"audio decoderen faalde: {proc.stderr.decode(errors='replace')[-1000:]}")
    return np.frombuffer(proc.stdout, dtype=np.float32)


@cache
def _model(size: str):  # noqa: ANN202
    from faster_whisper import WhisperModel  # lazy: zware import

    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    return WhisperModel(size, device="cpu", compute_type="int8", download_root=str(MODEL_DIR))


def transcribe_words(audio: Path, *, model_size: str = DEFAULT_MODEL, language: str = "en",
                     initial_prompt: str | None = None) -> list[Word]:
    segments, _info = _model(model_size).transcribe(
        decode_audio(audio), language=language, word_timestamps=True, initial_prompt=initial_prompt,
        vad_filter=False,
    )
    words: list[Word] = []
    for seg in segments:
        for w in seg.words or []:
            if w.word.strip():
                words.append(Word(start=float(w.start), end=float(w.end), text=w.word.strip()))
    return words


def _norm(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def script_match_ratio(script: str, words: list[Word]) -> float:
    """0..1 — hoe goed de transcriptie overeenkomt met het script (woordniveau)."""
    a, b = _norm(script), _norm(" ".join(w.text for w in words))
    if not a and not b:
        return 1.0
    return difflib.SequenceMatcher(a=a, b=b, autojunk=False).ratio()
