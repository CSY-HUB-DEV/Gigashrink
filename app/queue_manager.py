"""Job queue: runs compression jobs one at a time, with pause / resume / cancel.

- One background worker thread runs jobs in the order they were added.
- Pause freezes the FFmpeg process (psutil suspend); resume unfreezes it.
  Because only one job runs at a time, a paused job holds the rest of the queue.
- With a JobStore, the queue is saved to disk. After a crash or restart, queued
  jobs run again, and jobs that were running or paused start over from the
  beginning (FFmpeg cannot continue a half-written file).
"""
from __future__ import annotations

import logging
import queue
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Callable, Optional

import psutil

from . import compressor as cmp
from . import ffmpeg_utils as ff
from .storage import JobStore

log = logging.getLogger(__name__)
PROGRESS_SAVE_INTERVAL = 5.0  # seconds between progress saves while a job runs


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


FINISHED = {JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED}


class JobNotFoundError(KeyError):
    """No job with that id."""


class InvalidJobStateError(RuntimeError):
    """The action is not allowed in the job's current state."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Job:
    id: str
    input_path: str
    output_dir: str
    limit_seconds: Optional[float] = None
    status: JobStatus = JobStatus.QUEUED
    percent: float = 0.0
    processed_seconds: float = 0.0
    total_seconds: float = 0.0
    speed: float = 0.0
    eta_seconds: Optional[float] = None
    input_size_bytes: int = 0
    output_size_bytes: int = 0
    output_path: Optional[str] = None
    error: Optional[str] = None
    cancel_requested: bool = False
    restart_count: int = 0  # times the job was re-queued after a crash or restart
    created_at: str = field(default_factory=_now)
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    pending_output: Optional[str] = None  # planned output file while running (saved, not shown in the API)

    # runtime-only state (never saved)
    _cancel: threading.Event = field(default_factory=threading.Event, init=False, repr=False)
    _proc: Optional[psutil.Process] = field(default=None, init=False, repr=False)
    _started_mono: float = field(default=0.0, init=False, repr=False)
    _paused_mono: float = field(default=0.0, init=False, repr=False)
    _paused_total: float = field(default=0.0, init=False, repr=False)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "status": self.status.value,
            "input_path": self.input_path,
            "output_dir": self.output_dir,
            "limit_seconds": self.limit_seconds,
            "percent": self.percent,
            "processed_seconds": self.processed_seconds,
            "total_seconds": self.total_seconds,
            "speed": self.speed,
            "eta_seconds": self.eta_seconds,
            "input_size_bytes": self.input_size_bytes,
            "output_size_bytes": self.output_size_bytes,
            "output_path": self.output_path,
            "error": self.error,
            "cancel_requested": self.cancel_requested,
            "restart_count": self.restart_count,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }

    def to_record(self) -> dict:
        """What gets saved to disk: the API view plus the pending output file."""
        record = self.to_dict()
        record["pending_output"] = self.pending_output
        return record

    @classmethod
    def from_record(cls, r: dict) -> "Job":
        """Rebuild a job from a saved record. Missing fields get defaults."""
        return cls(
            id=str(r["id"]),
            input_path=r["input_path"],
            output_dir=r["output_dir"],
            limit_seconds=r.get("limit_seconds"),
            status=JobStatus(r.get("status", "queued")),
            percent=float(r.get("percent") or 0.0),
            processed_seconds=float(r.get("processed_seconds") or 0.0),
            total_seconds=float(r.get("total_seconds") or 0.0),
            speed=float(r.get("speed") or 0.0),
            eta_seconds=r.get("eta_seconds"),
            input_size_bytes=int(r.get("input_size_bytes") or 0),
            output_size_bytes=int(r.get("output_size_bytes") or 0),
            output_path=r.get("output_path"),
            error=r.get("error"),
            cancel_requested=bool(r.get("cancel_requested", False)),
            restart_count=int(r.get("restart_count") or 0),
            created_at=r.get("created_at") or _now(),
            started_at=r.get("started_at"),
            finished_at=r.get("finished_at"),
            pending_output=r.get("pending_output"),
        )


def stop_orphaned_ffmpeg(part_path: str) -> None:
    """Stop any FFmpeg still writing to part_path (it can outlive a crashed server)."""
    for proc in psutil.process_iter(["cmdline"]):
        try:
            if part_path in (proc.info.get("cmdline") or []):
                proc.resume()  # a frozen process cannot react to terminate
                proc.terminate()
                try:
                    proc.wait(5)
                except psutil.TimeoutExpired:
                    proc.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue


class QueueManager:
    def __init__(self, compress_fn: Callable = cmp.compress_video, store: Optional[JobStore] = None):
        self._compress = compress_fn  # injectable so tests can use a fast fake
        self._store = store
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []
        self._queue: "queue.Queue[Optional[str]]" = queue.Queue()
        self._lock = threading.RLock()
        self._worker: Optional[threading.Thread] = None
        self._started = False
        self._stopping = False
        self._last_persist = 0.0

    # ---------- public API ----------

    def start(self) -> None:
        """Load the saved queue (if any) and begin processing it. Safe to call twice."""
        with self._lock:
            if self._started:
                return
            self._started = True
            self._restore()

    def add(self, input_path: str, output_dir: str, limit_seconds: Optional[float] = None) -> Job:
        """Validate the video and put it at the end of the queue.

        Raises FileNotFoundError, ProbeError, FFmpegNotFoundError or OutputFolderError
        immediately, so bad input is reported when it is added, not hours later.
        """
        info = ff.probe(input_path)
        cmp.check_output_dir(output_dir)  # fail now, not when the job starts
        total = info["duration_seconds"]
        if limit_seconds:
            total = min(total, limit_seconds)
        job = Job(
            id=uuid.uuid4().hex[:8],
            input_path=input_path,
            output_dir=output_dir,
            limit_seconds=limit_seconds,
            input_size_bytes=info["size_bytes"],
            total_seconds=total,
        )
        with self._lock:
            self._jobs[job.id] = job
            self._order.append(job.id)
            self._persist()
            self._ensure_worker()
        self._queue.put(job.id)
        return job

    def list_jobs(self) -> list[Job]:
        with self._lock:
            return [self._jobs[i] for i in self._order]

    def get(self, job_id: str) -> Job:
        with self._lock:
            return self._get(job_id)

    def snapshot(self, job: Job) -> dict:
        with self._lock:
            return job.to_dict()

    def pause(self, job_id: str) -> Job:
        with self._lock:
            job = self._get(job_id)
            if job.status != JobStatus.RUNNING or job.cancel_requested:
                raise InvalidJobStateError(f"Only a running job can be paused (this one is {job.status.value}).")
            if job._proc is None:
                raise InvalidJobStateError("The job is still starting. Try again in a moment.")
            try:
                job._proc.suspend()
            except psutil.NoSuchProcess:
                raise InvalidJobStateError("The job has just finished.")
            job.status = JobStatus.PAUSED
            job._paused_mono = time.monotonic()
            self._persist()
            return job

    def resume(self, job_id: str) -> Job:
        with self._lock:
            job = self._get(job_id)
            if job.status != JobStatus.PAUSED:
                raise InvalidJobStateError(f"Only a paused job can be resumed (this one is {job.status.value}).")
            self._unfreeze(job)
            self._persist()
            return job

    def cancel(self, job_id: str) -> Job:
        with self._lock:
            job = self._get(job_id)
            if job.status == JobStatus.QUEUED:
                self._finish(job, JobStatus.CANCELLED)
            elif job.status in (JobStatus.RUNNING, JobStatus.PAUSED):
                job.cancel_requested = True
                job._cancel.set()
                if job.status == JobStatus.PAUSED:
                    self._unfreeze(job)  # a frozen process cannot react to the stop signal
                self._persist()
            else:
                raise InvalidJobStateError(f"The job is already {job.status.value}.")
            return job

    def clear_finished(self) -> int:
        """Remove completed, failed, and cancelled jobs from the list. Returns how many."""
        with self._lock:
            done = [i for i in self._order if self._jobs[i].status in FINISHED]
            for i in done:
                del self._jobs[i]
            self._order = [i for i in self._order if i not in done]
            self._persist()
            return len(done)

    def shutdown(self) -> None:
        """Stop the worker and the running FFmpeg process.

        With a store, the interrupted job is NOT marked cancelled: it stays saved
        as running and starts over the next time the app starts.
        """
        with self._lock:
            self._stopping = True
            for job in self._jobs.values():
                if job.status in (JobStatus.RUNNING, JobStatus.PAUSED):
                    job._cancel.set()
                    if job.status == JobStatus.PAUSED:
                        self._unfreeze(job)
            worker = self._worker
        self._queue.put(None)
        if worker is not None:
            worker.join(timeout=15)

    # ---------- internals ----------

    def _get(self, job_id: str) -> Job:
        try:
            return self._jobs[job_id]
        except KeyError:
            raise JobNotFoundError(job_id)

    def _persist(self) -> None:
        """Save the job list. Must be called with the lock held. Never raises."""
        if self._store is None:
            return
        try:
            self._store.save([self._jobs[i].to_record() for i in self._order])
        except Exception:
            log.warning("Could not save the queue to disk.", exc_info=True)
        self._last_persist = time.monotonic()

    def _restore(self) -> None:
        if self._store is None:
            return
        for record in self._store.load():
            try:
                job = Job.from_record(record)
            except (KeyError, ValueError, TypeError):
                log.warning("Skipping an unreadable job record: %r", record)
                continue
            if job.status in (JobStatus.RUNNING, JobStatus.PAUSED):
                # The app stopped mid-job. FFmpeg can't continue a half-written file,
                # so clean up and put the job back in line to start over.
                if job.pending_output:
                    part = job.pending_output + ".part"
                    stop_orphaned_ffmpeg(part)
                    cmp._safe_unlink(Path(part))
                job.status = JobStatus.QUEUED
                job.restart_count += 1
                job.percent = job.processed_seconds = job.speed = 0.0
                job.eta_seconds = None
                job.output_size_bytes = 0
                job.started_at = None
                job.cancel_requested = False
                job.pending_output = None
            self._jobs[job.id] = job
            self._order.append(job.id)
            if job.status == JobStatus.QUEUED:
                self._queue.put(job.id)
        self._persist()
        if any(j.status == JobStatus.QUEUED for j in self._jobs.values()):
            self._ensure_worker()

    def _ensure_worker(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._run_worker, name="compress-worker", daemon=True)
            self._worker.start()

    def _unfreeze(self, job: Job) -> None:
        try:
            if job._proc is not None:
                job._proc.resume()
        except psutil.NoSuchProcess:
            pass
        job._paused_total += time.monotonic() - job._paused_mono
        job.status = JobStatus.RUNNING

    def _finish(self, job: Job, status: JobStatus, error: Optional[str] = None) -> None:
        job.status = status
        job.error = error
        job.finished_at = _now()
        job._proc = None
        job.eta_seconds = None
        job.pending_output = None
        self._persist()

    def _on_process_start(self, job: Job, popen) -> None:
        with self._lock:
            job._proc = psutil.Process(popen.pid)

    def _on_output_path(self, job: Job, dest: str) -> None:
        with self._lock:
            job.pending_output = dest
            self._persist()

    def _on_progress(self, job: Job, p: cmp.Progress) -> None:
        with self._lock:
            job.percent = p.percent
            job.processed_seconds = p.processed_seconds
            job.output_size_bytes = p.output_size_bytes
            # FFmpeg's own "speed" counts time spent paused, which would make the ETA wrong
            # after a pause. Recompute it from time the job was actually running.
            active = time.monotonic() - job._started_mono - job._paused_total
            if active > 0 and p.processed_seconds > 0:
                job.speed = round(p.processed_seconds / active, 2)
                remaining = max(job.total_seconds - p.processed_seconds, 0.0)
                job.eta_seconds = round(remaining / job.speed, 1) if job.speed > 0 else None
            if p.finished:
                job.eta_seconds = 0.0
            if time.monotonic() - self._last_persist >= PROGRESS_SAVE_INTERVAL:
                self._persist()

    def _run_worker(self) -> None:
        while True:
            job_id = self._queue.get()
            if job_id is None or self._stopping:
                return
            with self._lock:
                job = self._jobs.get(job_id)
                if job is None or job.status != JobStatus.QUEUED:  # cancelled or cleared while waiting
                    continue
                job.status = JobStatus.RUNNING
                job.started_at = _now()
                job._started_mono = time.monotonic()
                job._paused_total = 0.0
                self._persist()
            try:
                result = self._compress(
                    job.input_path,
                    job.output_dir,
                    on_progress=lambda p, j=job: self._on_progress(j, p),
                    cancel_event=job._cancel,
                    limit_seconds=job.limit_seconds,
                    on_process_start=lambda popen, j=job: self._on_process_start(j, popen),
                    on_output_path=lambda dest, j=job: self._on_output_path(j, dest),
                )
            except cmp.CompressionCancelled:
                with self._lock:
                    if self._stopping and not job.cancel_requested and self._store is not None:
                        self._persist()  # app is closing: keep the job saved as running so it restarts later
                    else:
                        self._finish(job, JobStatus.CANCELLED)
            except Exception as e:  # a failed job must never stop the queue
                with self._lock:
                    self._finish(job, JobStatus.FAILED, error=str(e))
            else:
                with self._lock:
                    job.output_path = result.output_path
                    job.output_size_bytes = result.output_size_bytes
                    job.percent = 100.0
                    self._finish(job, JobStatus.COMPLETED)