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


_ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
_ORD = {"one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth", "nine": "ninth",
        "twelve": "twelfth"}


def _say(n: int) -> list[str]:
    """Getal (0..9999) als Engelse woorden: 3200 → three thousand two hundred."""
    if n < 20:
        return [_ONES[n]]
    if n < 100:
        return [_TENS[n // 10]] + (_say(n % 10) if n % 10 else [])
    if n < 1000:
        return _say(n // 100) + ["hundred"] + (_say(n % 100) if n % 100 else [])
    return _say(n // 1000) + ["thousand"] + (_say(n % 1000) if n % 1000 else [])


def _ordinal(words: list[str]) -> list[str]:
    last = words[-1]
    if last in _ORD:
        last = _ORD[last]
    elif last.endswith("y"):
        last = last[:-1] + "ieth"
    else:
        last += "th"
    return words[:-1] + [last]


def _norm(text: str) -> list[str]:
    """Woorden voor vergelijking; getallen als woorden (13th = thirteenth, 20 = twenty)."""
    out: list[str] = []
    for tok in re.findall(r"[a-z0-9']+", text.lower().replace(",", "")):
        m = re.fullmatch(r"(\d{1,4})(st|nd|rd|th)?", tok)
        if m:
            words = _say(int(m.group(1)))
            out += _ordinal(words) if m.group(2) else words
        else:
            out.append(tok)
    return out


def glossary_prompt(script: str, limit: int = 30) -> str | None:
    """Hulp voor de spraakherkenning: alleen namen/bijzondere woorden, nooit de scripttekst zelf
    (dan slaat Whisper het begin over, alsof het al gezegd is)."""
    names: list[str] = []
    for m in re.finditer(r"(?<![.!?]\s)(?<!^)\b([A-Z][a-zA-Z]{2,})\b", script):
        if m.group(1) not in names:
            names.append(m.group(1))
    return ("Glossary: " + ", ".join(names[:limit]) + ".") if names else None


def script_match_ratio(script: str, words: list[Word]) -> float:
    """0..1 — hoe goed de transcriptie overeenkomt met het script (woordniveau)."""
    a, b = _norm(script), _norm(" ".join(w.text for w in words))
    if not a and not b:
        return 1.0
    return difflib.SequenceMatcher(a=a, b=b, autojunk=False).ratio()


def scene_spans(scene_texts: list[str], words: list[Word], total: float) -> list[float]:
    """Duur per scène (seconden, som = total) uit de woord-timestamps van de voice-over.
    Scènegrens = starttijd van het eerste herkende woord van de volgende scène; niet herkend →
    evenredig naar aantal woorden."""
    if not scene_texts:
        return []
    script_tok: list[int] = []
    for k, t in enumerate(scene_texts):
        script_tok += [k] * len(_norm(t))
    heard: list[str] = []
    times: list[float] = []
    for w in words:
        for tok in _norm(w.text):
            heard.append(tok)
            times.append(float(w.start))
    flat = [tok for t in scene_texts for tok in _norm(t)]
    start_of: dict[int, float] = {}
    for blk in difflib.SequenceMatcher(a=flat, b=heard, autojunk=False).get_matching_blocks():
        for j in range(blk.size):
            k = script_tok[blk.a + j]
            start_of.setdefault(k, times[blk.b + j])
    counts = [max(len(_norm(t)), 1) for t in scene_texts]
    bounds = [0.0]
    for k in range(1, len(scene_texts)):
        prop = total * sum(counts[:k]) / sum(counts)
        b = start_of.get(k, prop)
        bounds.append(min(max(b, bounds[-1] + 0.5), total - 0.5 * (len(scene_texts) - k)))
    bounds.append(total)
    return [round(bounds[i + 1] - bounds[i], 3) for i in range(len(scene_texts))]
