"""Lokale tekst-naar-spraak met Kokoro (kokoro-onnx, MIT; model Apache-2.0). Kost niets.

Modelbestanden in data/models/kokoro:
  kokoro-v1.0.onnx, voices-v1.0.bin
  bron: https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.1
"""

from __future__ import annotations

from pathlib import Path

from .. import DATA_DIR

MODEL_DIR = DATA_DIR / "models" / "kokoro"
DEFAULT_VOICE = "af_sarah"


class KokoroTTS:
    def __init__(self, model_dir: Path = MODEL_DIR):
        self.model_path = model_dir / "kokoro-v1.0.onnx"
        self.voices_path = model_dir / "voices-v1.0.bin"
        self._engine = None

    @property
    def available(self) -> bool:
        return self.model_path.is_file() and self.voices_path.is_file()

    def _load(self):  # noqa: ANN202
        if self._engine is None:
            if not self.available:
                raise FileNotFoundError(f"Kokoro-modellen ontbreken in {self.model_path.parent}")
            from kokoro_onnx import Kokoro  # lazy: zware import

            self._engine = Kokoro(str(self.model_path), str(self.voices_path))
        return self._engine

    def voices(self) -> list[str]:
        return sorted(self._load().get_voices())

    def synthesize(self, text: str, out_wav: Path, *, voice: str = DEFAULT_VOICE,
                   speed: float = 1.0, lang: str = "en-us") -> Path:
        import soundfile as sf

        if not text.strip():
            raise ValueError("lege tekst")
        samples, sample_rate = self._load().create(text, voice=voice, speed=speed, lang=lang)
        out_wav = Path(out_wav)
        out_wav.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(out_wav), samples, sample_rate)
        return out_wav
