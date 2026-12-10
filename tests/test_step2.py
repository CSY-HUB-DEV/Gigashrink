import shutil
import subprocess
import threading
from collections import namedtuple
from pathlib import Path

import pytest

from app import compressor as c
from app import ffmpeg_utils as ff


def _has_x265() -> bool:
    try:
        return ff.has_encoder("libx265")
    except ff.FFmpegNotFoundError:
        return False


needs_x265 = pytest.mark.skipif(not _has_x265(), reason="ffmpeg with libx265 not available")


def make_video(path: Path, seconds=3, size="320x240"):
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size={size}:rate=25",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
         "-c:v", "libx264", "-c:a", "aac", "-shortest", str(path)],
        check=True, capture_output=True,
    )


# ---- pure logic (no FFmpeg needed) ----

def test_progress_parser_builds_progress_at_block_end():
    p = c.ProgressParser(total_seconds=100)
    lines = ["fps=24.0", "total_size=1000", "out_time_us=25000000", "speed=2.5x", "progress=continue"]
    result = None
    for line in lines:
        result = p.feed(line) or result
    assert result.percent == 25.0
    assert result.speed == 2.5
    assert result.eta_seconds == 30.0  # 75s left at 2.5x
    assert result.output_size_bytes == 1000
    assert not result.finished


def test_progress_parser_handles_na_and_end():
    p = c.ProgressParser(total_seconds=10)
    assert p.feed("out_time_us=N/A") is None
    assert p.feed("speed=N/A") is None
    first = p.feed("progress=continue")
    assert first.percent == 0.0 and first.eta_seconds is None
    done = p.feed("progress=end")
    assert done.finished and done.percent == 100.0 and done.eta_seconds == 0.0


def test_build_command_uses_h265_and_never_targets_input(tmp_path):
    cmd = c.build_command(tmp_path / "in.mkv", tmp_path / "out.mp4.part")
    assert "libx265" in cmd and "hvc1" in cmd
    assert cmd[cmd.index("-crf") + 1] == str(c.PRESET["crf"])
    assert cmd[-1].endswith("out.mp4.part")


def test_unique_output_path_never_overwrites(tmp_path):
    first = c.unique_output_path(tmp_path, "clip")
    first.write_text("x")
    second = c.unique_output_path(tmp_path, "clip")
    assert first.name == "clip_compressed.mp4"
    assert second.name == "clip_compressed (1).mp4"


# ---- real compression ----

@needs_x265
def test_compress_creates_hevc_file_and_keeps_original(tmp_path):
    src = tmp_path / "in" / "sample.mp4"
    src.parent.mkdir()
    make_video(src)
    original_bytes = src.read_bytes()

    updates = []
    result = c.compress_video(str(src), str(tmp_path / "out"), on_progress=updates.append)

    out = Path(result.output_path)
    assert out.name == "sample_compressed.mp4" and out.exists()
    assert not list((tmp_path / "out").glob("*.part"))
    assert src.read_bytes() == original_bytes  # original untouched
    info = ff.probe(str(out))
    assert info["video_codec"] == "hevc" and info["audio_codec"] == "aac"
    assert updates and updates[-1].finished and updates[-1].percent == 100.0
    pcts = [u.percent for u in updates]
    assert pcts == sorted(pcts)


@needs_x265
def test_cancel_leaves_no_partial_file(tmp_path):
    src = tmp_path / "long.mp4"
    make_video(src, seconds=20, size="1280x720")
    cancel = threading.Event()
    out_dir = tmp_path / "out"

    with pytest.raises(c.CompressionCancelled):
        c.compress_video(str(src), str(out_dir), on_progress=lambda p: cancel.set(), cancel_event=cancel)

    assert not list(out_dir.iterdir())  # no output, no .part


@needs_x265
def test_not_enough_disk_space_is_refused(tmp_path, monkeypatch):
    src = tmp_path / "sample.mp4"
    make_video(src)
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(c.shutil, "disk_usage", lambda p: usage(100, 100, 0))
    with pytest.raises(c.InsufficientDiskSpaceError):
        c.compress_video(str(src), str(tmp_path / "out"))


def test_missing_input_raises(tmp_path):
    with pytest.raises((FileNotFoundError, ff.FFmpegNotFoundError)):
        c.compress_video(str(tmp_path / "nope.mp4"), str(tmp_path / "out"))
