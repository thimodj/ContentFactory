"""Integratietests met echte FFmpeg en synthetische testmedia (geen downloads)."""

from pathlib import Path

import pytest

from factory.media.captions import Word, write_ass
from factory.media.ff import FFmpegError, find_binary, probe, run_ffmpeg
from factory.media.qa import QASpec, check_short
from factory.media.render import RenderSpec, Scene, render_short, split_durations

try:
    find_binary("ffmpeg")
    HAVE_FFMPEG = True
except FFmpegError:
    HAVE_FFMPEG = False

needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg niet geïnstalleerd")
FAST = RenderSpec(width=360, height=640, fps=30, preset="ultrafast", crf=30)


@pytest.fixture(scope="module")
def assets(tmp_path_factory):
    d = tmp_path_factory.mktemp("assets")
    imgs = []
    for i, src in enumerate(["testsrc2=s=800x600", "color=c=steelblue:s=1024x1024", "mandelbrot=s=640x960"]):
        p = d / f"img{i}.png"
        run_ffmpeg(["-f", "lavfi", "-i", src, "-frames:v", "1", str(p)])
        imgs.append(p)
    voice = d / "voice.wav"
    # 3 s toon op laag volume → test dat normalisatie omhoog trekt naar −14 LUFS
    run_ffmpeg(["-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-af", "volume=0.05", str(voice)])
    return d, imgs, voice


def test_split_durations_exact():
    frames = split_durations([1, 2, 1], total=4.0, fps=30)
    assert sum(frames) == 120 and frames[1] > frames[0]
    with pytest.raises(ValueError):
        split_durations([1, 0], 4.0, 30)


@needs_ffmpeg
def test_render_without_captions(assets, tmp_path):
    _, imgs, voice = assets
    out = render_short([Scene(p) for p in imgs], voice, tmp_path / "out.mp4", spec=FAST)
    info = probe(out)
    assert (info.width, info.height) == (360, 640)
    assert info.video_codec == "h264" and info.audio_codec == "aac"
    assert abs(info.duration - 3.4) < 0.15
    assert abs(info.fps - 30) < 0.5


@needs_ffmpeg
def test_render_with_captions_and_qa_passes(assets, tmp_path):
    _, imgs, voice = assets
    ass = write_ass([Word(0.1, 0.8, "Hello"), Word(0.8, 1.6, "world."), Word(1.8, 2.8, "Again")],
                    tmp_path / "subs folder" / "c.ass", width=360, height=640)  # spatie in pad testen
    out = render_short([Scene(p) for p in imgs], voice, tmp_path / "with_caps.mp4", captions_ass=ass, spec=FAST)
    spec = QASpec(width=360, height=640, min_seconds=2, max_seconds=10)
    report = check_short(out, spec, script_match=0.95)
    assert report.passed, report.summary()
    assert abs(report.info["lufs"] - (-14.0)) <= 1.5


@needs_ffmpeg
def test_qa_catches_problems(assets, tmp_path):
    _, imgs, voice = assets
    out = render_short([Scene(imgs[0])], voice, tmp_path / "bad.mp4", spec=FAST)
    report = check_short(out, QASpec(), script_match=0.5)  # verwacht 1080x1920, 25-60 s
    codes = {i.code for i in report.issues}
    assert not report.passed
    assert {"RESOLUTION", "DURATION", "SCRIPT_MISMATCH"} <= codes


@needs_ffmpeg
def test_qa_missing_file(tmp_path):
    report = check_short(tmp_path / "bestaat-niet.mp4")
    assert not report.passed and report.issues[0].code == "MISSING"


@needs_ffmpeg
def test_render_rejects_missing_image(assets, tmp_path):
    _, _, voice = assets
    with pytest.raises(FileNotFoundError):
        render_short([Scene(Path("nope.png"))], voice, tmp_path / "x.mp4", spec=FAST)
