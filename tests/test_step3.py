import subprocess
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import compressor as cmp
from app import ffmpeg_utils as ff
from app import main
from app.queue_manager import (
    InvalidJobStateError, JobNotFoundError, JobStatus, QueueManager,
)


def _has_x265() -> bool:
    try:
        return ff.has_encoder("libx265")
    except ff.FFmpegNotFoundError:
        return False


needs_x265 = pytest.mark.skipif(not _has_x265(), reason="ffmpeg with libx265 not available")


def make_video(path: Path, seconds=1, size="160x120"):
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size={size}:rate=25",
         "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
         "-c:v", "libx264", "-c:a", "aac", "-shortest", str(path)],
        check=True, capture_output=True,
    )


def wait_for(cond, timeout=15.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def make_fake(gate=None, fail_inputs=(), log=None):
    """A fast stand-in for compress_video so queue logic can be tested without encoding."""
    active = {"now": 0, "max": 0}

    def fake(input_path, output_dir, on_progress=None, cancel_event=None,
             limit_seconds=None, on_process_start=None, on_output_path=None):
        active["now"] += 1
        active["max"] = max(active["max"], active["now"])
        try:
            if log is not None:
                log.append(input_path)
            if input_path in fail_inputs:
                raise cmp.CompressionError("boom")
            for i in range(1, 6):
                while gate is not None and not gate.is_set():
                    if cancel_event.is_set():
                        raise cmp.CompressionCancelled()
                    time.sleep(0.01)
                if cancel_event.is_set():
                    raise cmp.CompressionCancelled()
                on_progress(cmp.Progress(percent=i * 20.0, processed_seconds=float(i), total_seconds=5.0,
                                         speed=1.0, fps=25.0, eta_seconds=5.0 - i,
                                         output_size_bytes=i * 10, finished=(i == 5)))
                time.sleep(0.01)
            return cmp.CompressionResult(input_path, str(Path(output_dir) / "x.mp4"), 100, 10, 0.1)
        finally:
            active["now"] -= 1

    fake.active = active
    return fake


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    path = tmp_path_factory.mktemp("src") / "sample.mp4"
    make_video(path)
    return str(path)


@pytest.fixture
def managers():
    created = []

    def build(fn):
        m = QueueManager(compress_fn=fn)
        created.append(m)
        return m

    yield build
    for m in created:
        m.shutdown()


# ---------- queue behaviour (fake compressor) ----------

def test_jobs_run_in_order_one_at_a_time(managers, sample, tmp_path):
    log = []
    fake = make_fake(log=log)
    m = managers(fake)
    jobs = [m.add(sample, str(tmp_path)) for _ in range(3)]
    assert wait_for(lambda: all(j.status == JobStatus.COMPLETED for j in jobs))
    assert fake.active["max"] == 1
    assert len(log) == 3
    assert all(j.percent == 100.0 and j.output_path for j in jobs)


def test_failed_job_does_not_block_the_queue(managers, sample, tmp_path):
    bad = str(tmp_path / "bad.mp4")
    make_video(Path(bad))
    m = managers(make_fake(fail_inputs={bad}))
    first = m.add(bad, str(tmp_path))
    second = m.add(sample, str(tmp_path))
    assert wait_for(lambda: second.status == JobStatus.COMPLETED)
    assert first.status == JobStatus.FAILED and "boom" in first.error


def test_cancel_queued_job_never_runs(managers, sample, tmp_path):
    gate, log = threading.Event(), []
    m = managers(make_fake(gate=gate, log=log))
    running = m.add(sample, str(tmp_path))
    waiting = m.add(sample, str(tmp_path))
    assert wait_for(lambda: running.status == JobStatus.RUNNING)
    m.cancel(waiting.id)
    assert waiting.status == JobStatus.CANCELLED
    gate.set()
    assert wait_for(lambda: running.status == JobStatus.COMPLETED)
    assert len(log) == 1  # the cancelled job was skipped


def test_cancel_running_job(managers, sample, tmp_path):
    gate = threading.Event()
    m = managers(make_fake(gate=gate))
    job = m.add(sample, str(tmp_path))
    assert wait_for(lambda: job.status == JobStatus.RUNNING)
    m.cancel(job.id)
    assert wait_for(lambda: job.status == JobStatus.CANCELLED)
    assert job.cancel_requested


def test_invalid_actions_are_rejected(managers, sample, tmp_path):
    gate = threading.Event()
    m = managers(make_fake(gate=gate))
    running = m.add(sample, str(tmp_path))
    waiting = m.add(sample, str(tmp_path))
    assert wait_for(lambda: running.status == JobStatus.RUNNING)
    with pytest.raises(InvalidJobStateError):
        m.pause(waiting.id)       # queued jobs cannot be paused
    with pytest.raises(InvalidJobStateError):
        m.resume(running.id)      # not paused
    with pytest.raises(JobNotFoundError):
        m.cancel("nope")
    gate.set()
    assert wait_for(lambda: waiting.status == JobStatus.COMPLETED)
    with pytest.raises(InvalidJobStateError):
        m.cancel(waiting.id)      # already finished


def test_unwritable_output_folder_is_rejected_when_adding(managers, sample, tmp_path):
    blocker = tmp_path / "not_a_folder"
    blocker.write_text("this is a file, so it cannot be used as a folder")
    m = managers(make_fake())
    with pytest.raises(cmp.OutputFolderError, match="Cannot write to"):
        m.add(sample, str(blocker))
    assert m.list_jobs() == []


def test_add_missing_file_is_rejected(managers, tmp_path):
    m = managers(make_fake())
    with pytest.raises(FileNotFoundError):
        m.add(str(tmp_path / "missing.mp4"), str(tmp_path))
    assert m.list_jobs() == []


# ---------- HTTP API (fake compressor) ----------

@pytest.fixture
def client(managers, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(main, "manager", managers(make_fake(gate=gate)))
    c = TestClient(main.app)
    c.gate = gate
    return c


def test_api_add_list_get_cancel(client, sample, tmp_path):
    r = client.post("/api/jobs", json={"input_path": f'"{sample}"', "output_dir": str(tmp_path)})
    assert r.status_code == 201
    job = r.json()
    assert job["status"] in ("queued", "running") and job["id"]

    assert [j["id"] for j in client.get("/api/jobs").json()] == [job["id"]]
    assert client.get(f"/api/jobs/{job['id']}").json()["id"] == job["id"]

    assert client.post(f"/api/jobs/{job['id']}/pause").status_code in (200, 409)
    assert client.post(f"/api/jobs/{job['id']}/cancel").status_code == 200


def test_api_error_codes(client, sample, tmp_path):
    assert client.get("/api/jobs/unknown").status_code == 404
    assert client.post("/api/jobs/unknown/cancel").status_code == 404
    missing = client.post("/api/jobs", json={"input_path": str(tmp_path / "no.mp4"), "output_dir": str(tmp_path)})
    assert missing.status_code == 404
    empty_dir = client.post("/api/jobs", json={"input_path": sample, "output_dir": "  "})
    assert empty_dir.status_code == 422
    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    bad_dir = client.post("/api/jobs", json={"input_path": sample, "output_dir": str(blocker)})
    assert bad_dir.status_code == 422 and "Cannot write to" in bad_dir.json()["detail"]
    not_video = tmp_path / "notes.txt"
    not_video.write_text("hello")
    assert client.post("/api/jobs", json={"input_path": str(not_video), "output_dir": str(tmp_path)}).status_code == 422
    job = client.post("/api/jobs", json={"input_path": sample, "output_dir": str(tmp_path)}).json()
    assert client.post(f"/api/jobs/{job['id']}/resume").status_code == 409  # not paused


# ---------- real FFmpeg: pause, resume, cancel ----------

@needs_x265
def test_real_pause_resume_cancel(tmp_path):
    src = tmp_path / "long.mp4"
    make_video(src, seconds=40, size="1280x720")
    out_dir = tmp_path / "out"
    m = QueueManager()
    try:
        job = m.add(str(src), str(out_dir))
        assert wait_for(lambda: job.status == JobStatus.RUNNING and job.percent > 0, timeout=30)

        # pause: status flips and progress stops moving
        assert wait_for(lambda: job._proc is not None)
        m.pause(job.id)
        assert job.status == JobStatus.PAUSED
        time.sleep(0.8)  # let any in-flight progress line arrive
        frozen = job.processed_seconds
        time.sleep(1.5)
        assert job.processed_seconds == frozen

        # resume: progress moves again
        m.resume(job.id)
        assert job.status == JobStatus.RUNNING
        assert wait_for(lambda: job.processed_seconds > frozen, timeout=30)

        # cancel: ends as cancelled and leaves no files behind
        m.cancel(job.id)
        assert wait_for(lambda: job.status == JobStatus.CANCELLED, timeout=15)
        assert not list(out_dir.iterdir())
    finally:
        m.shutdown()


@needs_x265
def test_real_cancel_while_paused(tmp_path):
    src = tmp_path / "long.mp4"
    make_video(src, seconds=40, size="1280x720")
    out_dir = tmp_path / "out"
    m = QueueManager()
    try:
        job = m.add(str(src), str(out_dir))
        assert wait_for(lambda: job.status == JobStatus.RUNNING and job._proc is not None, timeout=30)
        m.pause(job.id)
        m.cancel(job.id)
        assert wait_for(lambda: job.status == JobStatus.CANCELLED, timeout=15)
        assert not list(out_dir.iterdir())
    finally:
        m.shutdown()