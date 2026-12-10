"""Karaoke-ondertitels (ASS) uit woord-timestamps.

Per "kaartje" 2–4 woorden; het woord dat op dat moment gesproken wordt licht op.
Positie: midden-onder, boven de UI-zone van TikTok/Reels/Shorts (onderste ~20% vrijhouden).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Word:
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class CaptionStyle:
    font: str = "Arial Black"
    size: int = 84
    base_colour: str = "&H00FFFFFF"       # wit (ASS: &HAABBGGRR)
    highlight_colour: str = "&H0000E5FF"  # geel
    outline_colour: str = "&H00000000"
    outline: int = 6
    shadow: int = 2
    margin_v: int = 560                   # px vanaf onderkant bij 1920 hoog
    max_words: int = 3
    max_chars: int = 18
    uppercase: bool = True
    hold_seconds: float = 0.8             # laatste kaartje blijft max zo lang staan in pauzes


def _ts(seconds: float) -> str:
    seconds = max(0.0, seconds)
    cs = int(round(seconds * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "(").replace("}", ")").replace("\n", " ")


def chunk_words(words: list[Word], max_words: int, max_chars: int) -> list[list[Word]]:
    """Groepeer woorden in kaartjes; breek ook af na zinseinde of lange pauze (>0,6 s)."""
    chunks: list[list[Word]] = []
    cur: list[Word] = []
    for w in words:
        if not w.text.strip():
            continue
        candidate_len = sum(len(x.text.strip()) + 1 for x in cur) + len(w.text.strip())
        gap = (w.start - cur[-1].end) if cur else 0.0
        if cur and (len(cur) >= max_words or candidate_len > max_chars or gap > 0.6):
            chunks.append(cur)
            cur = []
        cur.append(w)
        if w.text.strip()[-1:] in ".!?":
            chunks.append(cur)
            cur = []
    if cur:
        chunks.append(cur)
    return chunks


def build_ass(words: list[Word], width: int = 1080, height: int = 1920,
              style: CaptionStyle = CaptionStyle()) -> str:
    st = style
    header = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {width}\nPlayResY: {height}\nWrapStyle: 2\nScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Cap,{st.font},{st.size},{st.base_colour},{st.highlight_colour},{st.outline_colour},"
        f"&H80000000,-1,0,0,0,100,100,0,0,1,{st.outline},{st.shadow},2,60,60,{st.margin_v},1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    lines: list[str] = []
    chunks = chunk_words(words, st.max_words, st.max_chars)
    for ci, chunk in enumerate(chunks):
        next_start = chunks[ci + 1][0].start if ci + 1 < len(chunks) else None
        # Eén dialogregel per gesproken woord: hele kaartje zichtbaar, actief woord gekleurd.
        for i, active in enumerate(chunk):
            start = active.start
            if i + 1 < len(chunk):
                end = chunk[i + 1].start
            else:  # laatste woord: kort blijven staan tijdens pauze (geen flikkering)
                hold = active.end + st.hold_seconds
                end = min(hold, next_start) if next_start is not None else hold
            if end <= start:
                end = start + 0.05
            parts = []
            for j, w in enumerate(chunk):
                t = _escape(w.text.strip())
                t = t.upper() if st.uppercase else t
                parts.append(f"{{\\c{st.highlight_colour}}}{t}{{\\c{st.base_colour}}}" if j == i else t)
            lines.append(f"Dialogue: 0,{_ts(start)},{_ts(end)},Cap,,0,0,0,,{' '.join(parts)}")
    return header + "\n".join(lines) + "\n"


def write_ass(words: list[Word], path: Path, **kw) -> Path:  # noqa: ANN003
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(build_ass(words, **kw), encoding="utf-8")
    return path
