import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)
needs_ffmpeg = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
    reason="ffmpeg/ffprobe not installed",
)


def test_health():
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_probe_missing_file_returns_404():
    r = client.post("/api/probe", json={"path": "C:/definitely/not/here.mp4"})
    assert r.status_code in (404, 503)  # 503 if ffmpeg missing


@needs_ffmpeg
def test_ffmpeg_status():
    r = client.get("/api/ffmpeg")
    assert r.status_code == 200
    assert "ffmpeg version" in r.json()["ffmpeg"]


@needs_ffmpeg
def test_probe_real_video(tmp_path):
    video = tmp_path / "sample.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=duration=2:size=320x240:rate=25",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
         "-c:v", "libx264", "-c:a", "aac", "-shortest", str(video)],
        check=True, capture_output=True,
    )
    # quoted path, like Windows "Copy as path"
    r = client.post("/api/probe", json={"path": f'"{video}"'})
    assert r.status_code == 200
    info = r.json()
    assert info["width"] == 320 and info["height"] == 240
    assert info["video_codec"] == "h264"
    assert info["audio_codec"] == "aac"
    assert 1.5 < info["duration_seconds"] < 2.5


@needs_ffmpeg
def test_probe_non_video_returns_422(tmp_path):
    fake = tmp_path / "notes.txt"
    fake.write_text("not a video")
    r = client.post("/api/probe", json={"path": str(fake)})
    assert r.status_code == 422
