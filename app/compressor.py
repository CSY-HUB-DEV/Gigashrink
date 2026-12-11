"""Core compression: one video in, one H.265 video out, with live progress.

Design notes
- Originals are only ever read. Output goes to a folder the caller chooses.
- FFmpeg writes to "<name>.mp4.part" and the file is renamed only on success,
  so a crash or cancel never leaves a half-written file that looks finished.
- Progress comes from FFmpeg's machine-readable "-progress pipe:1" output.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from . import ffmpeg_utils as ff

# The "one-click preset": best quality per size, balanced speed.
PRESET = {
    "crf": 23,               # lower = better quality, bigger file
    "x265_preset": "medium",  # balanced speed vs compression
    "audio_bitrate": "128k",  # light audio compression, still clearly audible
}
MIN_FREE_RATIO = 0.5  # require free disk space >= 50% of the input size


class CompressionError(RuntimeError):
    """FFmpeg failed or the job could not start."""


class InsufficientDiskSpaceError(CompressionError):
    """Not enough free space in the output folder."""


class OutputFolderError(CompressionError):
    """The output folder cannot be created or written to."""


class CompressionCancelled(Exception):
    """The job was cancelled by the caller."""


@dataclass
class Progress:
    percent: float
    processed_seconds: float
    total_seconds: float
    speed: float                      # multiples of real time, e.g. 0.8 = slower than playback
    fps: float
    eta_seconds: Optional[float]
    output_size_bytes: int
    finished: bool = False


@dataclass
class CompressionResult:
    input_path: str
    output_path: str
    input_size_bytes: int
    output_size_bytes: int
    elapsed_seconds: float

    @property
    def ratio(self) -> float:
        """Output size as a fraction of input size (0.35 = 35% of original)."""
        return self.output_size_bytes / self.input_size_bytes if self.input_size_bytes else 0.0


def _num(value: Optional[str], cast=float, default=0):
    try:
        return cast(value)
    except (TypeError, ValueError):
        return default


class ProgressParser:
    """Turns FFmpeg's `-progress` key=value lines into Progress objects.

    FFmpeg prints a block of lines (out_time_us=..., speed=..., ...) every
    ~0.5s, and each block ends with `progress=continue` or `progress=end`.
    """

    def __init__(self, total_seconds: float):
        self.total = total_seconds
        self._block: dict[str, str] = {}

    def feed(self, line: str) -> Optional[Progress]:
        line = line.strip()
        if "=" not in line:
            return None
        key, _, value = line.partition("=")
        self._block[key] = value.strip()
        if key != "progress":
            return None
        block, self._block = self._block, {}
        return self._build(block)

    def _build(self, b: dict[str, str]) -> Progress:
        # Despite its name, out_time_ms is in microseconds too.
        micros = _num(b.get("out_time_us"), int, None)
        if micros is None:
            micros = _num(b.get("out_time_ms"), int, 0)
        processed = max(micros, 0) / 1_000_000
        speed = _num((b.get("speed") or "").rstrip("x"), float, 0.0)
        finished = b.get("progress") == "end"

        if finished:
            percent, eta = 100.0, 0.0
        else:
            percent = min(99.9, processed / self.total * 100) if self.total > 0 else 0.0
            eta = (self.total - processed) / speed if speed > 0 and self.total > 0 else None
            if eta is not None:
                eta = max(eta, 0.0)

        return Progress(
            percent=round(percent, 1),
            processed_seconds=round(processed, 2),
            total_seconds=self.total,
            speed=speed,
            fps=_num(b.get("fps"), float, 0.0),
            eta_seconds=None if eta is None else round(eta, 1),
            output_size_bytes=_num(b.get("total_size"), int, 0),
            finished=finished,
        )


def build_command(src: Path, part_path: Path, limit_seconds: Optional[float] = None) -> list[str]:
    cmd = [ff.find_binary("ffmpeg"), "-hide_banner", "-nostdin", "-y", "-i", str(src)]
    if limit_seconds:
        cmd += ["-t", str(limit_seconds)]  # only used for quick test runs
    cmd += [
        "-map", "0:v:0", "-map", "0:a?",           # first video + all audio tracks
        "-c:v", "libx265", "-crf", str(PRESET["crf"]),
        "-preset", PRESET["x265_preset"],
        "-tag:v", "hvc1",                           # plays on Apple devices and modern TVs
        "-x265-params", "log-level=error",
        "-c:a", "aac", "-b:a", PRESET["audio_bitrate"],
        "-map_metadata", "0",
        "-movflags", "+faststart",
        "-f", "mp4",
        "-progress", "pipe:1", "-nostats",
        str(part_path),
    ]
    return cmd


def unique_output_path(output_dir: Path, stem: str) -> Path:
    """<stem>_compressed.mp4, or "<stem>_compressed (1).mp4" etc. Never overwrites."""
    candidate = output_dir / f"{stem}_compressed.mp4"
    n = 1
    while candidate.exists() or Path(str(candidate) + ".part").exists():
        candidate = output_dir / f"{stem}_compressed ({n}).mp4"
        n += 1
    return candidate


def check_output_dir(output_dir: str) -> Path:
    """Create the output folder if needed and make sure we can really write to it."""
    out = Path(output_dir)
    try:
        out.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=out, prefix=".write-test-"):
            pass
    except OSError as e:
        raise OutputFolderError(
            f"Cannot write to '{out}': {e.strerror or e}. Choose a folder you own, such as a folder "
            "inside Videos or Documents. The root of a drive (like C:\\) is usually protected on Windows."
        ) from e
    return out


def _safe_unlink(path: Path, tries: int = 10) -> None:
    """Delete a file, retrying briefly. Windows can hold a file for a moment after FFmpeg exits."""
    for _ in range(tries):
        try:
            path.unlink(missing_ok=True)
            return
        except OSError:
            time.sleep(0.3)


def compress_video(
    input_path: str,
    output_dir: str,
    on_progress: Optional[Callable[[Progress], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    limit_seconds: Optional[float] = None,
    on_process_start: Optional[Callable[[subprocess.Popen], None]] = None,
    on_output_path: Optional[Callable[[str], None]] = None,
) -> CompressionResult:
    src = Path(input_path)
    info = ff.probe(str(src))  # raises FileNotFoundError / ProbeError for bad input

    out_dir = check_output_dir(output_dir)

    free = shutil.disk_usage(out_dir).free
    if free < info["size_bytes"] * MIN_FREE_RATIO:
        raise InsufficientDiskSpaceError(
            f"Only {free / 1e9:.1f} GB free in '{out_dir}', but at least "
            f"{info['size_bytes'] * MIN_FREE_RATIO / 1e9:.1f} GB is recommended."
        )

    dest = unique_output_path(out_dir, src.stem)
    if dest.resolve() == src.resolve():  # should be impossible, but never risk the original
        raise CompressionError("Output path would overwrite the original file.")
    part = Path(str(dest) + ".part")
    if on_output_path:
        on_output_path(str(dest))  # lets the queue find and clean up the .part file after a crash

    total = info["duration_seconds"]
    if limit_seconds:
        total = min(total, limit_seconds)

    parser = ProgressParser(total)
    cmd = build_command(src, part, limit_seconds)
    started = time.monotonic()
    stderr_tail: deque[str] = deque(maxlen=40)

    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    )

    def drain_stderr():
        for line in proc.stderr:
            stderr_tail.append(line.rstrip())

    t = threading.Thread(target=drain_stderr, daemon=True)
    t.start()

    cancelled = threading.Event()  # set by the watcher below when a cancel was requested

    def watch_for_cancel():
        while proc.poll() is None:
            if cancel_event.wait(0.2):
                if proc.poll() is None:
                    cancelled.set()
                    proc.terminate()
                return

    if cancel_event is not None:
        threading.Thread(target=watch_for_cancel, daemon=True).start()

    try:
        if on_process_start:
            on_process_start(proc)  # lets the queue pause/resume the FFmpeg process
        for line in proc.stdout:
            progress = parser.feed(line)
            if progress and on_progress:
                on_progress(progress)
        returncode = proc.wait()
        t.join(timeout=5)
    except BaseException:
        proc.kill()
        proc.wait()
        _safe_unlink(part)
        raise

    if cancelled.is_set():
        _safe_unlink(part)
        raise CompressionCancelled("Compression cancelled.")
    if returncode != 0:
        _safe_unlink(part)
        raise CompressionError("FFmpeg failed:\n" + "\n".join(stderr_tail))

    os.replace(part, dest)
    return CompressionResult(
        input_path=str(src),
        output_path=str(dest),
        input_size_bytes=info["size_bytes"],
        output_size_bytes=dest.stat().st_size,
        elapsed_seconds=round(time.monotonic() - started, 1),
    )


def _fmt_eta(seconds: Optional[float]) -> str:
    if seconds is None:
        return "--:--:--"
    s = int(seconds)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def main() -> None:
    ap = argparse.ArgumentParser(description="Compress one video to H.265 (Step 2 test runner).")
    ap.add_argument("input", help="path to the video file")
    ap.add_argument("output_dir", help="folder to save the compressed video in")
    ap.add_argument("--seconds", type=float, default=None,
                    help="only compress the first N seconds (for quick tests)")
    args = ap.parse_args()

    def show(p: Progress):
        print(f"\r{p.percent:5.1f}%  speed {p.speed:4.2f}x  ETA {_fmt_eta(p.eta_seconds)}   ",
              end="", flush=True)

    try:
        r = compress_video(args.input.strip('"'), args.output_dir.strip('"'),
                           on_progress=show, limit_seconds=args.seconds)
    except KeyboardInterrupt:
        print("\nCancelled. A leftover .mp4.part file may remain in the output folder; it is safe to delete.")
        return
    print(f"\nDone: {r.output_path}")
    print(f"Size: {r.input_size_bytes / 1e6:.1f} MB -> {r.output_size_bytes / 1e6:.1f} MB "
          f"({r.ratio * 100:.0f}% of original) in {_fmt_eta(r.elapsed_seconds)}")


if __name__ == "__main__":
    main()