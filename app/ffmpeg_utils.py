"""Thin wrappers around the ffmpeg / ffprobe command-line tools."""
import json
import shutil
import subprocess
from pathlib import Path


class FFmpegNotFoundError(RuntimeError):
    """ffmpeg or ffprobe is not installed / not on PATH."""


class ProbeError(RuntimeError):
    """ffprobe could not read the file as a video."""


def find_binary(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise FFmpegNotFoundError(
            f"'{name}' was not found on PATH. On Windows, run: "
            "winget install Gyan.FFmpeg  (then open a NEW terminal)."
        )
    return path


def ffmpeg_version() -> str:
    out = subprocess.run(
        [find_binary("ffmpeg"), "-version"],
        capture_output=True, text=True, check=True,
    ).stdout
    return out.splitlines()[0]


def has_encoder(name: str) -> bool:
    out = subprocess.run(
        [find_binary("ffmpeg"), "-hide_banner", "-encoders"],
        capture_output=True, text=True, check=True,
    ).stdout
    return f" {name} " in out


def _parse_fps(rate: str) -> float:
    try:
        num, den = rate.split("/")
        return round(float(num) / float(den), 3) if float(den) else 0.0
    except (ValueError, AttributeError):
        return 0.0


def probe(path: str) -> dict:
    """Return basic info about a video file (size, duration, codecs...)."""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(path)

    cmd = [
        find_binary("ffprobe"), "-v", "error",
        "-print_format", "json", "-show_format", "-show_streams", str(p),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise ProbeError(result.stderr.strip() or "ffprobe failed")

    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if video is None:
        raise ProbeError("No video stream found in this file.")

    fmt = data.get("format", {})
    return {
        "path": str(p),
        "size_bytes": int(fmt.get("size", p.stat().st_size)),
        "duration_seconds": float(fmt.get("duration", 0) or 0),
        "video_codec": video.get("codec_name"),
        "width": video.get("width"),
        "height": video.get("height"),
        "fps": _parse_fps(video.get("avg_frame_rate", "0/1")),
        "audio_codec": audio.get("codec_name") if audio else None,
        "audio_streams": sum(1 for s in streams if s.get("codec_type") == "audio"),
        "subtitle_streams": sum(1 for s in streams if s.get("codec_type") == "subtitle"),
    }
