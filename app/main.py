import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import dialogs
from . import ffmpeg_utils as ff
from .compressor import OutputFolderError
from .queue_manager import InvalidJobStateError, JobNotFoundError, QueueManager
from .storage import JobStore

# The saved queue lives here. Override with the VIDEO_COMPRESSOR_DATA_DIR environment variable.
DATA_DIR = Path(os.environ.get("VIDEO_COMPRESSOR_DATA_DIR", Path(__file__).resolve().parent.parent / "data"))

manager = QueueManager(store=JobStore(DATA_DIR / "queue.json"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    manager.start()     # reload the saved queue and carry on where it stopped
    yield
    manager.shutdown()  # stop any running FFmpeg process; the interrupted job restarts next time


app = FastAPI(title="Local Video Compressor", lifespan=lifespan)

STATIC_DIR = Path(__file__).resolve().parent / "static"


class ProbeRequest(BaseModel):
    path: str


class JobRequest(BaseModel):
    input_path: str
    output_dir: str
    limit_seconds: Optional[float] = None  # only for quick test runs


def _clean(path: str) -> str:
    # People often paste Windows paths wrapped in quotes ("Copy as path").
    return path.strip().strip('"').strip("'")


def _guard(fn, *args, **kwargs):
    """Run fn and translate known errors into HTTP errors."""
    try:
        return fn(*args, **kwargs)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=f"File not found: {e}")
    except JobNotFoundError:
        raise HTTPException(status_code=404, detail="Job not found.")
    except InvalidJobStateError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ff.FFmpegNotFoundError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except (ff.ProbeError, OutputFolderError) as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/ffmpeg")
def ffmpeg_status():
    try:
        return {
            "ffmpeg": ff.ffmpeg_version(),
            "ffprobe": ff.find_binary("ffprobe"),
            "libx265": ff.has_encoder("libx265"),
        }
    except ff.FFmpegNotFoundError as e:
        raise HTTPException(status_code=503, detail=str(e))


@app.post("/api/probe")
def probe_video(req: ProbeRequest):
    return _guard(ff.probe, _clean(req.path))


# ---------- job queue ----------

@app.post("/api/jobs", status_code=201)
def add_job(req: JobRequest):
    out_dir = _clean(req.output_dir)
    if not out_dir:
        raise HTTPException(status_code=422, detail="output_dir is required.")
    job = _guard(manager.add, _clean(req.input_path), out_dir, req.limit_seconds)
    return manager.snapshot(job)


@app.get("/api/jobs")
def list_jobs():
    return [manager.snapshot(j) for j in manager.list_jobs()]


@app.delete("/api/jobs/finished")
def clear_finished_jobs():
    return {"removed": manager.clear_finished()}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    return manager.snapshot(_guard(manager.get, job_id))


@app.post("/api/jobs/{job_id}/pause")
def pause_job(job_id: str):
    return manager.snapshot(_guard(manager.pause, job_id))


@app.post("/api/jobs/{job_id}/resume")
def resume_job(job_id: str):
    return manager.snapshot(_guard(manager.resume, job_id))


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    return manager.snapshot(_guard(manager.cancel, job_id))


# ---------- native file / folder windows (opened on this computer) ----------

@app.post("/api/pick-files")
def pick_files():
    try:
        return {"paths": dialogs.pick_files()}
    except dialogs.PickerUnavailableError as e:
        raise HTTPException(status_code=501, detail=str(e))


@app.post("/api/pick-folder")
def pick_folder():
    try:
        return {"path": dialogs.pick_folder()}
    except dialogs.PickerUnavailableError as e:
        raise HTTPException(status_code=501, detail=str(e))