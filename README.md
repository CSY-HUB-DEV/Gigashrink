# Local Video Compressor

A local tool that shrinks very large videos (5 to 20 GB and beyond) while keeping as much visual quality as possible. It runs entirely on your own computer: your videos are never uploaded anywhere.

> **Project status:** complete. All six build steps are done. See the [Roadmap](#roadmap) for ideas that were left out on purpose.

---

## Table of contents

1. [What it does](#what-it-does)
2. [How it works](#how-it-works)
3. [Requirements](#requirements)
4. [Installation (Windows)](#installation-windows)
5. [Starting the app](#starting-the-app)
6. [How to use it](#how-to-use-it)
7. [API reference](#api-reference)
8. [Project structure](#project-structure)
9. [Dependencies and libraries](#dependencies-and-libraries)
10. [Important details](#important-details)
11. [Running the tests](#running-the-tests)
12. [Troubleshooting](#troubleshooting)
13. [Roadmap](#roadmap)

---

## What it does

- Compresses large videos to a much smaller file using the **H.265 (HEVC)** codec, which gives the best quality per file size on modern devices.
- Uses a **one-click preset** tuned for "best quality per size", so there are no technical settings to tweak.
- Lets you add **several videos to a queue**, processed one at a time.
- Reports **live progress with ETA** for each job (the visual progress bar comes with the web UI).
- Lets you **pause, resume, or cancel** a job.
- **Saves the queue to disk** and carries on after a crash or restart (see [Crash and restart recovery](#crash-and-restart-recovery)).
- **Never modifies or deletes your original files.** Compressed videos are saved to a folder you choose each time.

What is already working today: checking that FFmpeg is installed correctly, reading a video's details (size, duration, resolution, codecs, number of audio and subtitle tracks), and compressing one video to H.265 from the command line with a live progress bar and ETA.

## How it works

```
   Browser (local web UI)
          |
          v
   FastAPI backend  (Python, runs on your PC at 127.0.0.1:8000)
          |
          v
   FFmpeg / FFprobe  (does the real video work)
          |
          v
   Compressed file saved to the folder you pick
```

1. **You give the tool a file path.** Large videos are read directly from your disk by path. They are not uploaded through the browser, which is what makes 5 to 20 GB files practical.
2. **FFprobe inspects the file** (duration, codecs, resolution, audio and subtitle tracks).
3. **FFmpeg re-encodes it** (planned settings below).
4. **Progress is read from FFmpeg's output** and exposed through the API (and shown in the UI once it exists).
5. **The result is written to your chosen folder.** The original is left untouched.

### How the queue works

- Each video you add becomes a **job**. Jobs run **one at a time**, in the order they were added, on a single background worker.
- A job moves through these states: `queued`, `running`, `paused`, `completed`, `failed`, or `cancelled`.
- **Pause** freezes the FFmpeg process, and **resume** unfreezes it. Because only one job runs at a time, a paused job holds up the jobs behind it.
- **Cancel** works on queued, running, and paused jobs. A queued job is simply skipped. A running job has its FFmpeg process stopped and its unfinished `.part` file removed.
- A **failed job never stops the queue.** The error is recorded on that job and the next one starts.
- Bad input is rejected when you add it (missing file, not a video), not hours later.
- ETA is calculated from the time a job was actually running, so time spent paused does not distort it.
- The queue is saved to disk, so it survives a crash, a restart, or closing the server.

### Crash and restart recovery

The job list is saved to `data/queue.json` (inside the project folder, created automatically and ignored by Git) every time something changes, and every few seconds while a job is encoding. Each save is atomic, so a crash in the middle of saving cannot damage the file.

When the server starts, it reloads that file and continues:

| Job was... | After a restart |
|------------|-----------------|
| `queued` | Stays queued, in the same order |
| `running` or `paused` | Goes back to the front of the queue and **starts over from the beginning**. Its `restart_count` goes up by one |
| `completed`, `failed`, or `cancelled` | Kept in the list as history, never re-run |

Things that are cleaned up automatically on restart:

- The unfinished `*.mp4.part` file of an interrupted job is deleted.
- If FFmpeg is still running after a hard crash (for example the window was killed or the PC lost power and a process survived), the leftover FFmpeg process is stopped before the job starts again.
- If `queue.json` is damaged, it is renamed to `queue.json.corrupt-<timestamp>` (never deleted) and the app starts with an empty queue.

A normal shutdown (`Ctrl + C` on the server) is safe: the running job is stopped and saved as interrupted, and it starts over the next time you start the app. A job you **cancelled yourself** is not restarted.

Important limit: FFmpeg cannot continue a half-written video, so an interrupted job restarts from 0%, not from where it stopped. For a multi-hour encode, avoid stopping the server mid-job unless you have to.

### Planned encoding settings

| Part | Planned setting | Why |
|------|-----------------|-----|
| Video codec | `libx265` (H.265 / HEVC) | Smallest file at the same visual quality |
| Quality mode | CRF (constant quality), around 22 to 23 | Keeps quality steady; file size varies with the content |
| Speed preset | `medium` ("balanced") | Good compression without extreme encode times |
| Audio | AAC at a moderate bitrate (for example 128 kbps) | A small saving while staying clearly understandable |
| Container | MP4 with the `hvc1` tag | Plays on modern phones, Macs, and TVs |

These values may be tuned during development as the tool is tested on real files.

## Requirements

- **Windows 10 or 11** (no dedicated GPU needed)
- **Python 3.10 or newer**
- **FFmpeg** (includes FFprobe) with the `libx265` encoder
- **Free disk space** roughly equal to the size of the output file, plus a safety margin. As a rule of thumb, keep at least 50 percent of the input size free.

## Installation (Windows)

Open **PowerShell** in the project folder.

**1. Install FFmpeg**

```powershell
winget install Gyan.FFmpeg
```

Close and reopen PowerShell afterwards so that `ffmpeg` is available on your PATH. Verify with:

```powershell
ffmpeg -version
ffprobe -version
```

If PowerShell says `ffmpeg` is not recognized even after reopening the terminal, that is expected in this setup: follow the per-session steps in [Starting the app](#starting-the-app). For other causes, see [FFmpeg is installed but not found](#ffmpeg-is-installed-but-not-found-windows) in Troubleshooting.

**2. Create a virtual environment**

```powershell
python -m venv .venv
.venv\Scripts\activate
```

If PowerShell blocks the activation script, run this once and try again:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

**3. Install the Python packages**

```powershell
pip install -r requirements.txt
```

## Starting the app

FFmpeg is not added to your Windows PATH permanently in this setup. Instead, you add it to the **current PowerShell window only** each time you start the app. Nothing is changed on your system, and closing the window discards the change.

### Quick start (Windows)

Double-click **`start.bat`** in the project folder. It:

1. Activates the virtual environment.
2. Finds FFmpeg and adds it to PATH **for that window only**. It uses `ffmpeg` if it is already available, otherwise it looks inside the folder where `winget` installs programs, so it keeps working when FFmpeg updates to a new version number. Nothing on your system is changed permanently.
3. Starts the server and opens **http://127.0.0.1:8000** in your browser after a few seconds.

Keep the black window open while videos are compressing. Press `Ctrl + C` in it (or close it) to stop the app; the queue is saved and carries on next time.

You need the one-time setup from [Installation](#installation-windows) first (Python, FFmpeg, and the virtual environment with its packages). If something is missing, `start.bat` says what and waits so you can read the message.

### Starting manually (without start.bat)

These are the same steps `start.bat` performs, for when you want to run them yourself.

**Steps, every time you start the app:**

**1. Open PowerShell and go to the project folder**

```powershell
cd "<path to the video-compressor folder>"
```

**2. Activate the virtual environment**

```powershell
.venv\Scripts\activate
```

You should see `(.venv)` at the start of the prompt.

**3. Add FFmpeg to PATH for this window only**

Set the folder once as a variable, then append it. Replace `<you>` and `<version>` with your own values (see [Finding your FFmpeg folder](#finding-your-ffmpeg-folder) if you are not sure). Keep the `$` signs.

```powershell
$ffmpegBin = "C:\Users\<you>\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-<version>-full_build\bin"
$env:Path += ";$ffmpegBin"
```

**4. Check that FFmpeg is found**

```powershell
ffmpeg -version
```

You should see a line starting with `ffmpeg version`. If you get "not recognized", the folder in step 3 is wrong; see below.

**5. Start the server (in the same window)**

```powershell
uvicorn app.main:app --reload
```

The server starts at **http://127.0.0.1:8000**.

**6. Confirm everything is ready**

Open **http://127.0.0.1:8000**. The page shows your FFmpeg version under the title, and a red notice appears if FFmpeg or its H.265 encoder is missing. (For developers, **http://127.0.0.1:8000/docs** is the API test page, where **GET /api/ffmpeg** should show `"libx265": true`.)

**7. Stop the app**

Press `Ctrl + C` in the PowerShell window. Closing the window also discards the temporary PATH change.

### Quick copy-paste version

After the first time, this is all you need (edit the two path placeholders):

```powershell
cd "<path to the video-compressor folder>"
.venv\Scripts\activate
$env:Path += ";C:\Users\<you>\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-<version>-full_build\bin"
ffmpeg -version
uvicorn app.main:app --reload
```

### Finding your FFmpeg folder

Run this once to locate `ffmpeg.exe`:

```powershell
Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet" -Recurse -Filter ffmpeg.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty FullName
```

Use the path it prints, without the trailing `\ffmpeg.exe`. That is your `bin` folder.

### Rules to remember

- **Order matters.** Activate the virtual environment first, then add FFmpeg to PATH, then start `uvicorn`.
- **Start `uvicorn` from the same window** where you added FFmpeg to PATH. A server started in another window will not see it and returns "ffmpeg was not found on PATH".
- **Append, never replace.** Use `$env:Path += ";..."`. Replacing the whole PATH removes the virtual environment's commands (see [Troubleshooting](#troubleshooting)).
- **A new window means repeating steps 2 and 3.** The PATH change lives only in the window where you made it.
- **For real compression jobs, start the server without `--reload`:** `uvicorn app.main:app`. With `--reload`, saving any code file restarts the server, which interrupts the running job and sends it back to 0%. `--reload` is only for development.
- **If FFmpeg is updated** (for example by `winget upgrade`), the version number in the folder name changes. Run the "Finding your FFmpeg folder" command again and update step 3.

## How to use it

### The web page (recommended)

Start the server, then open **http://127.0.0.1:8000** in your browser.

1. **Choose the output folder.** Click **Choose folder** and pick where compressed videos should go (use a folder you own, not the root of a drive). The folder is remembered for next time.
2. **Choose videos.** Click **Choose videos** and select one or more files in the window that opens. Each one is added to the queue. Videos are read straight from your disk, never uploaded.
3. **Watch the queue.** Each video shows a progress bar, percentage, speed, time left, and size written so far. When it finishes you see the original size, the new size, and how much smaller it is, plus where the file was saved.
4. **Pause, resume, or cancel** any video with the buttons on its row. Cancelling a running video asks for confirmation.
5. **Clear finished** removes completed, failed, and cancelled videos from the list.

If the file window will not open on your computer, use **Paste file paths instead** and enter one full path per line (quotes from "Copy as path" are fine).

The page refreshes every second, and the queue is saved, so you can close the browser tab and come back later. The encoding keeps running as long as the server window stays open.

The sections below describe the underlying API pages, which are useful for testing and development.

### Step 1: inspect a video (API page)

There is no custom UI yet. Use the interactive API page that FastAPI provides automatically:

1. Start the app, then open **http://127.0.0.1:8000/docs**.
2. Expand **GET /api/ffmpeg** and click **Try it out** then **Execute**. You should see your FFmpeg version and `"libx265": true`.
3. Expand **POST /api/probe**, click **Try it out**, and enter the path to a video:
   ```json
   { "path": "D:\\Videos\\my_big_video.mp4" }
   ```
   You can also paste a path copied with "Copy as path" (the surrounding quotes are handled for you).
4. Click **Execute** to see the video's size, duration, resolution, frame rate, codecs, and track counts.

### Step 2: compress a video from the command line

The web UI does not exist yet, so Step 2 is tested with a small command-line runner. Run it from the same PowerShell window where you added FFmpeg to PATH (steps 2 and 3 of [Starting the app](#starting-the-app)). You do not need to start the server for this.

**First, do a quick test on a short piece of a video.** Full encodes can take hours, so try the first 30 seconds before committing to a big file:

```powershell
python -m app.compressor "D:\Videos\my_big_video.mp4" "D:\Videos\compressed" --seconds 30
```

You will see a live line like `42.0%  speed 1.35x  ETA 00:00:21`, then a summary with the original and compressed sizes. Open the result in your video player and check that the quality looks right.

**Then compress the whole video:**

```powershell
python -m app.compressor "D:\Videos\my_big_video.mp4" "D:\Videos\compressed"
```

Notes:

- The output is named `<original name>_compressed.mp4`. If that name already exists in the folder, a number is added (`_compressed (1).mp4`), so nothing is ever overwritten.
- While encoding, the file is named `*.mp4.part`. It is renamed to `.mp4` only when the job finishes successfully.
- Press `Ctrl + C` to cancel. On Windows the unfinished `*.mp4.part` file may be left in the output folder. It is not a usable video and is safe to delete manually.
- The output folder is created if it does not exist.
- The job is refused if the output drive has less free space than 50 percent of the input size.

### Step 3: use the queue (API page)

Start the server (without `--reload` if you will run real jobs), then open **http://127.0.0.1:8000/docs**.

1. **POST /api/jobs** adds a video to the queue. Run it once per video:
   ```json
   {
     "input_path": "D:\\Videos\\my_big_video.mp4",
     "output_dir": "D:\\Videos\\compressed"
   }
   ```
   For a quick test, add `"limit_seconds": 30` to compress only the first 30 seconds. The response includes the job's `id`.
2. **GET /api/jobs** lists all jobs with their status, percent, speed, and ETA. Run it repeatedly to watch progress.
3. **GET /api/jobs/{job_id}** shows one job.
4. **POST /api/jobs/{job_id}/pause** freezes a running job, and **/resume** continues it.
5. **POST /api/jobs/{job_id}/cancel** stops a running or paused job, or removes a queued one from the queue.

When a job is `completed`, its `output_path` field shows where the compressed file was saved.

### Step 4: stop and restart the server

1. Add one or two videos with **POST /api/jobs** and let the first start encoding.
2. Stop the server with `Ctrl + C` (or close the window). Start it again the usual way.
3. Open **GET /api/jobs**. The job that was running is back in the list, `restart_count` is `1`, and it starts over from the beginning. Queued jobs are still waiting in the same order.
4. Cancelled, failed, and completed jobs stay in the list as history. To tidy them up, run **DELETE /api/jobs/finished**. Queued, running, and paused jobs are never removed by this.

### Planned (later steps)

1. Open the web page and add one or more video file paths to the queue.
2. Choose an output folder.
3. Start the queue and watch each video's progress and ETA.
4. Pause or cancel a job if needed. If the app or your PC restarts, resume the queue where it stopped.
5. Collect the compressed files from your chosen folder. Your originals are unchanged.

## API reference

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/` | The web page |
| GET | `/api/health` | Returns `{"status": "ok"}` if the server is running |
| GET | `/api/ffmpeg` | Reports the FFmpeg version, the FFprobe location, and whether `libx265` is available. Returns 503 if FFmpeg is missing |
| POST | `/api/probe` | Body: `{"path": "..."}`. Returns video details. 404 if the file does not exist, 422 if it is not a readable video, 503 if FFmpeg is missing |
| POST | `/api/jobs` | Body: `{"input_path": "...", "output_dir": "...", "limit_seconds": 30}` (`limit_seconds` is optional, for test runs). Adds a job and returns it (201). 404 if the file does not exist, 422 if it is not a readable video, or `output_dir` is empty or cannot be written to |
| GET | `/api/jobs` | Lists all jobs in queue order |
| GET | `/api/jobs/{job_id}` | Returns one job. 404 if unknown |
| POST | `/api/jobs/{job_id}/pause` | Pauses a running job. 409 if the job is not running |
| POST | `/api/jobs/{job_id}/resume` | Resumes a paused job. 409 if the job is not paused |
| POST | `/api/jobs/{job_id}/cancel` | Cancels a queued, running, or paused job. 409 if it has already finished |
| POST | `/api/pick-files` | Opens a file window on this computer. Returns `{"paths": [...]}` (empty if cancelled). 501 if the window cannot be opened |
| POST | `/api/pick-folder` | Opens a folder window on this computer. Returns `{"path": "..."}` or `null`. 501 if the window cannot be opened |
| DELETE | `/api/jobs/finished` | Removes completed, failed, and cancelled jobs from the list. Returns `{"removed": N}` |

Job fields returned by the `/api/jobs` endpoints:

| Field | Meaning |
|-------|---------|
| `id` | Short job identifier used in the URLs |
| `status` | `queued`, `running`, `paused`, `completed`, `failed`, or `cancelled` |
| `percent` | Progress from 0 to 100 |
| `processed_seconds`, `total_seconds` | How much of the video has been encoded, and its total length |
| `speed` | Encoding speed as a multiple of playback speed (0.5 means half real time) |
| `eta_seconds` | Estimated time left, excluding time spent paused |
| `input_size_bytes`, `output_size_bytes` | Sizes of the original and the output so far |
| `output_path` | Where the compressed file was saved (when completed) |
| `error` | The error message (when failed) |
| `cancel_requested` | `true` while a cancel is being carried out |
| `restart_count` | How many times the job was put back in line after a crash or restart |
| `limit_seconds` | The test limit the job was added with, if any |
| `created_at`, `started_at`, `finished_at` | UTC timestamps |

Example response from `/api/probe`:

```json
{
  "path": "D:\\Videos\\my_big_video.mp4",
  "size_bytes": 12884901888,
  "duration_seconds": 5400.0,
  "video_codec": "h264",
  "width": 1920,
  "height": 1080,
  "fps": 29.97,
  "audio_codec": "aac",
  "audio_streams": 1,
  "subtitle_streams": 0
}
```

## Project structure

```
video-compressor/
├── app/
│   ├── __init__.py
│   ├── main.py            # FastAPI app and API endpoints
│   ├── ffmpeg_utils.py    # FFmpeg / FFprobe helpers (detection, probing)
│   ├── compressor.py      # Core H.265 compression with progress and cancel support
│   ├── queue_manager.py   # Job queue: one at a time, pause / resume / cancel, recovery
│   ├── storage.py         # Saves and loads the queue file (atomic writes)
│   ├── dialogs.py         # Opens the native file / folder windows
│   └── static/
│       └── index.html     # The web page (HTML, CSS, and JavaScript in one file)
├── tests/
│   ├── __init__.py
│   ├── test_step1.py      # Automated tests for Step 1
│   ├── test_step2.py      # Automated tests for Step 2 (compression)
│   ├── test_step3.py      # Automated tests for Step 3 (queue, pause, cancel, API)
│   ├── test_step4.py      # Automated tests for Step 4 (saving and recovery)
│   └── test_step5.py      # Automated tests for Step 5 (web page and pickers)
├── start.bat              # Double-click to start the app (Windows)
├── data/                  # Created automatically: queue.json (the saved queue). Ignored by Git
├── requirements.txt       # Python dependencies
├── .gitignore
└── README.md
```

## Dependencies and libraries

### Python packages (listed in `requirements.txt`)

| Package | Purpose |
|---------|---------|
| [FastAPI](https://fastapi.tiangolo.com/) | Web framework for the backend API; also provides the `/docs` test page |
| [Uvicorn](https://www.uvicorn.org/) | Server that runs the FastAPI app |
| [Pydantic](https://docs.pydantic.dev/) | Request validation (installed automatically with FastAPI) |
| [pytest](https://docs.pytest.org/) | Test runner |
| [httpx](https://www.python-httpx.org/) | Needed by FastAPI's test client |
| [psutil](https://psutil.readthedocs.io/) | Pauses and resumes the FFmpeg process (works on Windows and Linux) |

### External programs

| Program | Purpose |
|---------|---------|
| [FFmpeg](https://ffmpeg.org/) | Video and audio encoding (uses the `libx265` encoder) |
| FFprobe | Reads video details; installed together with FFmpeg |

### Python standard library only

`subprocess`, `shutil`, `json`, `pathlib`, `threading`, and `queue` are used for calling FFmpeg, handling files, and running the job queue. No extra packages are needed for these.

## Important details

- **This tool is local only.** Video compression is heavy CPU work and the files are huge, so it cannot run on serverless hosts such as Vercel. A desktop app version is a possible later step.
- **Expect long encode times.** Without a dedicated GPU, encoding runs on the CPU. A 5 to 20 GB video can take several hours. Do not let your PC go to sleep during a job; the pause and resume feature is planned to help with interruptions.
- **Your originals are never touched.** The tool only reads them.
- **What is kept in the output.** The first video stream, all audio tracks (re-encoded to AAC at 128 kbps), and the file's metadata. Subtitle tracks and other extra streams are intentionally dropped (not needed for this tool's purpose).
- **Partial files.** Output is written to a `.part` file and renamed only on success, so a crash or cancel never leaves something that looks like a finished video. After a cancel with `Ctrl + C` on Windows, the `.part` file may remain and can be deleted manually.
- **Check the size result.** Already highly compressed videos may not shrink much, and the tool reports the result without deleting anything.
- **Quality is not mathematically lossless.** H.265 at a high-quality setting is visually very close to the original, but it is still lossy compression. Keep your originals until you have checked the result.
- **Playback support.** H.265 plays on modern devices and players (recent phones, Macs, Windows 11 with the right codec, current TVs). Older devices may not play it.
- **Paths with spaces or quotes** are fine. Quotes around pasted Windows paths are stripped automatically.
- **File and folder windows open on the computer running the server.** That is what you want here, since the server is on your own PC. They use tkinter, which is included with the standard Python installer for Windows. If it is missing, the page falls back to pasting paths.
- **Security.** The server only listens on your own computer (`127.0.0.1`). Do not expose it to a network, because it can read any file path you give it.

## Running the tests

```powershell
python -m pytest -v
```

Run the tests from the same PowerShell window where you added FFmpeg to PATH (steps 2 and 3 of [Starting the app](#starting-the-app)). Tests that need FFmpeg are skipped automatically if it is not found, so a result with skipped tests usually means the PATH step was missed. The full suite includes tests that encode real video clips (including pause, resume, cancel, and crash recovery), so expect it to take a minute or two, possibly longer on a CPU-only machine.

## Troubleshooting

### Quick fixes

| Problem | Fix |
|---------|-----|
| `'ffmpeg' was not found on PATH` from `/api/ffmpeg` or `/api/probe` | See [FFmpeg is installed but not found](#ffmpeg-is-installed-but-not-found-windows) below |
| `/api/ffmpeg` shows `"libx265": false` | Your FFmpeg build lacks the H.265 encoder. Use the full build from the `Gyan.FFmpeg` winget package, not a minimal or bundled copy |
| `uvicorn` is not recognized | Activate the virtual environment first: `.venv\Scripts\activate` |
| `fastapi` is not recognized | The `fastapi` command only exists if you install `fastapi[standard]`. Use `uvicorn app.main:app --reload` instead (see note below) |
| `/api/probe` returns 404 | Check the file path. Use double backslashes (`\\`) or forward slashes (`/`) in JSON |
| `/api/probe` or `/api/jobs` returns 422 | The file is not a readable video, or it is corrupted |
| `/api/jobs` returns 422 "Cannot write to ...", or a job fails with "Permission denied" on the output file | The output folder is protected or not writable. On Windows the root of a drive (such as `C:\`) is usually protected. Use a folder you own, for example `C:\Users\<you>\Videos\compressed`. The folder is created automatically if it does not exist |
| **Choose videos** or **Choose folder** shows "Could not open the file window" | tkinter is not available in your Python install. Use **Paste file paths instead** and type the folder path into the folder box, or reinstall Python with the "tcl/tk" option ticked |
| The page says "Can't reach the app" | The server stopped or the terminal was closed. Start it again; the saved queue reloads automatically |
| `start.bat` says the virtual environment was not found | Do the one-time setup first: `python -m venv .venv`, activate it, then `pip install -r requirements.txt` |
| `start.bat` says FFmpeg was not found | Install it with `winget install Gyan.FFmpeg`, then run `start.bat` again. If you installed FFmpeg somewhere else, add its `bin` folder to PATH as described above |
| `start.bat` ends with "address already in use" | The app is already running in another window. Use that one, or close it first |
| Pause, resume, or cancel returns 409 | The job is not in a state that allows it (for example resuming a job that is not paused). Check its `status` with `GET /api/jobs/{job_id}` |
| A job went back to 0% after a restart | Expected. FFmpeg cannot continue a half-written file, so interrupted jobs start over. Avoid `--reload` and unnecessary restarts during real jobs |
| A `queue.json.corrupt-...` file appeared in `data/` | The saved queue was damaged and was set aside. The app started with an empty queue. Re-add your videos; delete the file when you no longer need it |
| Jobs from a previous session reappear | That is the saved queue. Run **DELETE /api/jobs/finished** to clear finished ones, or cancel the rest |

### FFmpeg is installed but not found (Windows)

**Symptom:** `winget install Gyan.FFmpeg` says the package is already installed and no upgrade is available, but `ffmpeg -version` says "not recognized", and the app returns:

```json
{ "detail": "'ffmpeg' was not found on PATH. ..." }
```

**Cause:** FFmpeg is installed, but its `bin` folder is not on the PATH of the terminal (or of the running server). Windows only gives PATH changes to programs started *after* the change, and some winget installs never add the folder to PATH at all.

**Fix:**

1. **Stop the server** with `Ctrl + C`. A running server keeps the old PATH, so it must be restarted at the end.

2. **Find where FFmpeg is installed:**
   ```powershell
   Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet","C:\Program Files","C:\ffmpeg" -Recurse -Filter ffmpeg.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty FullName
   ```
   This can take a minute. Use the path from the winget package, which looks like:
   ```
   C:\Users\<you>\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg_...\ffmpeg-<version>-full_build\bin\ffmpeg.exe
   ```
   Other copies may show up, such as ones bundled inside laptop vendor software or an old manual install. Ignore those; use the winget one (the "full build" includes `libx265`).

3. **Add its `bin` folder to PATH for the current terminal.** Remove `\ffmpeg.exe` from the end of the path you found, then run (keep the `$` at the start):
   ```powershell
   $env:Path += ";C:\Users\<you>\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg_...\ffmpeg-<version>-full_build\bin"
   ffmpeg -version
   ```
   You should now see a version line.

4. **Restart the server from the same terminal:**
   ```powershell
   uvicorn app.main:app --reload
   ```

5. **Optional: make it permanent.** This project's default is the per-session approach in [Starting the app](#starting-the-app), which changes nothing on your system. If you would rather not repeat the steps, open Start, search "Edit environment variables for your account", select **Path**, click **Edit**, then **New**, and paste the same `bin` folder. Close and reopen your terminal or editor afterwards. If FFmpeg updates and the version number in the folder name changes, update this entry.

### Common mistakes while debugging PATH

- **Missing `$`.** In PowerShell the variable is `$env:Path`. Typing `env:Path = ...` fails with "The term 'env:Path' is not recognized".
- **Do not replace PATH wholesale in an activated virtual environment.** This command overwrites the whole PATH with the system PATH, which removes the `.venv\Scripts` folder, even though `(.venv)` still shows in the prompt:
  ```powershell
  $env:Path = [System.Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path","User")
  ```
  Afterwards, `uvicorn` and `pytest` can stop working. If that happens, run `.venv\Scripts\activate` again. Prefer appending with `$env:Path += ";<folder>"`.
- **Forgetting to restart the server.** After any PATH change, stop and restart `uvicorn`.

### `uvicorn` vs the `fastapi` command

The README uses `uvicorn app.main:app --reload` because Uvicorn is already in `requirements.txt` and it loads the app as the `app` package (required because `main.py` uses a relative import). The newer `fastapi dev app/main.py` command only exists if you install `fastapi[standard]` instead of plain `fastapi`. Running `python app/main.py` directly will not work.

## Roadmap

- [x] **Step 1:** Project setup, FFmpeg detection, video probing, tests
- [x] **Step 2:** Core compression function (one video to H.265) with live progress parsing
- [x] **Step 3:** Job queue (one at a time), pause and cancel
- [x] **Step 4:** Persistent queue so jobs resume after a crash or restart
- [x] **Step 5:** Local web UI (add files, choose output folder, progress and ETA)
- [x] **Step 6:** Start script (`start.bat`), final polish, and README update

### Ideas left out on purpose

- **Resume from the middle of a video.** Today an interrupted job restarts from 0%. Splitting long videos into chunks would limit the loss to one chunk, at the cost of more complexity and a tiny quality risk at the joins.
- **Standalone .exe or desktop window.** Not needed for personal use on one PC.
- **Before and after preview.** Side-by-side frames to judge quality at a glance.
- **GPU encoding** for PCs with a supported graphics card. Faster, but usually slightly larger files at the same quality.

## License

To be decided before the first public release.