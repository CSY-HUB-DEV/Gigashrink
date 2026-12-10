import json
import shutil
import subprocess
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import compressor as cmp
from app import ffmpeg_utils as ff
from app import main
from app.queue_manager import Job, JobStatus, QueueManager
from app.storage import JobStore
from tests.test_step3 import make_fake, make_video, needs_x265, wait_for


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    path = tmp_path_factory.mktemp("src4") / "sample.mp4"
    make_video(path)
    return str(path)


@pytest.fixture
def managers():
    created = []

    def build(fn, store):
        m = QueueManager(compress_fn=fn, store=store)
        created.append(m)
        return m

    yield build
    for m in created:
        m.shutdown()


def saved_status(store: JobStore) -> dict:
    return {j["id"]: j["status"] for j in store.load()}


# ---------- the store itself ----------

def test_store_roundtrip_is_atomic(tmp_path):
    store = JobStore(tmp_path / "data" / "queue.json")
    assert store.load() == []  # no file yet = empty queue
    store.save([{"id": "a", "status": "queued"}])
    assert store.load() == [{"id": "a", "status": "queued"}]
    assert not list((tmp_path / "data").glob("*.tmp"))


@pytest.mark.parametrize("content", ["{not json", '{"jobs": "nope"}', '{"jobs": [1, 2]}'])
def test_damaged_file_is_backed_up_not_fatal(tmp_path, content):
    path = tmp_path / "queue.json"
    path.write_text(content)
    store = JobStore(path)
    assert store.load() == []
    assert not path.exists()
    assert len(list(tmp_path.glob("queue.json.corrupt-*"))) == 1


def test_from_record_tolerates_missing_and_extra_fields():
    job = Job.from_record({"id": "x", "input_path": "a.mp4", "output_dir": "out", "future_field": 1})
    assert job.status == JobStatus.QUEUED and job.percent == 0.0 and job.restart_count == 0
    with pytest.raises(ValueError):
        Job.from_record({"id": "x", "input_path": "a", "output_dir": "b", "status": "weird"})


# ---------- saving as the queue changes ----------

def test_queue_is_saved_as_it_changes(managers, sample, tmp_path):
    store = JobStore(tmp_path / "queue.json")
    gate = threading.Event()
    m = managers(make_fake(gate=gate), store)
    job = m.add(sample, str(tmp_path))
    assert wait_for(lambda: saved_status(store).get(job.id) == "running")
    gate.set()
    assert wait_for(lambda: saved_status(store).get(job.id) == "completed")


def test_clear_finished_keeps_active_jobs(managers, sample, tmp_path):
    store = JobStore(tmp_path / "queue.json")
    gate = threading.Event()
    m = managers(make_fake(gate=gate), store)
    running = m.add(sample, str(tmp_path))
    waiting = m.add(sample, str(tmp_path))
    done = m.add(sample, str(tmp_path))
    assert wait_for(lambda: running.status == JobStatus.RUNNING)
    m.cancel(done.id)
    assert m.clear_finished() == 1
    assert [j.id for j in m.list_jobs()] == [running.id, waiting.id]
    assert set(saved_status(store)) == {running.id, waiting.id}


# ---------- recovery ----------

def test_restore_requeues_interrupted_jobs_in_order(managers, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    part = out / "a_compressed.mp4.part"
    part.write_text("half-written")

    def job(id_, status, **kw):
        j = Job(id=id_, input_path=f"{id_}.mp4", output_dir=str(out), status=status, **kw)
        return j.to_record()

    store = JobStore(tmp_path / "queue.json")
    store.save([
        job("a", JobStatus.RUNNING, percent=60.0, pending_output=str(out / "a_compressed.mp4")),
        job("b", JobStatus.QUEUED),
        job("c", JobStatus.COMPLETED, output_path="done.mp4"),
        job("d", JobStatus.PAUSED, percent=10.0),
    ])

    log = []
    m = managers(make_fake(log=log), store)
    m.start()
    jobs = {j.id: j for j in m.list_jobs()}
    assert wait_for(lambda: all(jobs[i].status == JobStatus.COMPLETED for i in "abd"))

    assert log == ["a.mp4", "b.mp4", "d.mp4"]       # original order, finished job not re-run
    assert jobs["a"].restart_count == 1 and jobs["d"].restart_count == 1
    assert jobs["b"].restart_count == 0
    assert jobs["c"].output_path == "done.mp4"
    assert not part.exists()                         # half-written file cleaned up
    assert saved_status(store) == {i: "completed" for i in "abcd"}


def test_bad_record_is_skipped_not_fatal(managers, tmp_path):
    store = JobStore(tmp_path / "queue.json")
    good = Job(id="ok", input_path="ok.mp4", output_dir=str(tmp_path)).to_record()
    store.save([{"id": "bad", "input_path": "x", "output_dir": "y", "status": "weird"}, good])
    log = []
    m = managers(make_fake(log=log), store)
    m.start()
    assert wait_for(lambda: [j.status for j in m.list_jobs()] == [JobStatus.COMPLETED])
    assert [j.id for j in m.list_jobs()] == ["ok"]


def test_graceful_shutdown_keeps_job_for_next_start(managers, sample, tmp_path):
    store = JobStore(tmp_path / "queue.json")
    first = managers(make_fake(gate=threading.Event()), store)
    job = first.add(sample, str(tmp_path))
    assert wait_for(lambda: job.status == JobStatus.RUNNING)
    first.shutdown()
    assert saved_status(store) == {job.id: "running"}   # not "cancelled"

    second = managers(make_fake(), store)
    second.start()
    restored = second.get(job.id)
    assert wait_for(lambda: restored.status == JobStatus.COMPLETED)
    assert restored.restart_count == 1


def test_user_cancelled_job_is_not_rerun_after_restart(managers, sample, tmp_path):
    store = JobStore(tmp_path / "queue.json")
    first = managers(make_fake(gate=threading.Event()), store)
    job = first.add(sample, str(tmp_path))
    assert wait_for(lambda: job.status == JobStatus.RUNNING)
    first.cancel(job.id)
    assert wait_for(lambda: job.status == JobStatus.CANCELLED)
    first.shutdown()

    log = []
    second = managers(make_fake(log=log), store)
    second.start()
    assert second.get(job.id).status == JobStatus.CANCELLED
    assert log == []


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_orphaned_ffmpeg_from_a_crash_is_stopped(managers, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    dest = out / "big_compressed.mp4"
    part = Path(str(dest) + ".part")
    orphan = subprocess.Popen(  # stands in for an FFmpeg left running by a crashed server
        ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-f", "lavfi",
         "-i", "testsrc=duration=300:size=320x240:rate=25", "-c:v", "libx264",
         "-preset", "veryslow", "-f", "mp4", str(part)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        assert wait_for(part.exists, timeout=10)
        store = JobStore(tmp_path / "queue.json")
        store.save([Job(id="a", input_path="big.mp4", output_dir=str(out), status=JobStatus.RUNNING,
                        pending_output=str(dest)).to_record()])
        m = managers(make_fake(), store)
        m.start()
        assert wait_for(lambda: orphan.poll() is not None, timeout=15)
        assert wait_for(lambda: not part.exists(), timeout=10)
    finally:
        if orphan.poll() is None:
            orphan.kill()


@needs_x265
def test_real_recovery_end_to_end(managers, sample, tmp_path):
    out = tmp_path / "out"
    store = JobStore(tmp_path / "queue.json")
    info = ff.probe(sample)
    store.save([Job(id="real", input_path=sample, output_dir=str(out), status=JobStatus.RUNNING,
                    total_seconds=info["duration_seconds"]).to_record()])
    m = managers(cmp.compress_video, store)  # the real compressor, no fake
    m.start()
    job = m.get("real")
    assert wait_for(lambda: job.status == JobStatus.COMPLETED, timeout=60)
    assert job.restart_count == 1 and job.pending_output is None
    assert ff.probe(job.output_path)["video_codec"] == "hevc"
    assert json.loads((tmp_path / "queue.json").read_text())["jobs"][0]["status"] == "completed"


# ---------- API ----------

def test_api_clear_finished(managers, sample, tmp_path, monkeypatch):
    store = JobStore(tmp_path / "queue.json")
    m = managers(make_fake(), store)
    monkeypatch.setattr(main, "manager", m)
    client = TestClient(main.app)
    job = client.post("/api/jobs", json={"input_path": sample, "output_dir": str(tmp_path)}).json()
    assert wait_for(lambda: client.get(f"/api/jobs/{job['id']}").json()["status"] == "completed")
    assert client.delete("/api/jobs/finished").json() == {"removed": 1}
    assert client.get("/api/jobs").json() == []
