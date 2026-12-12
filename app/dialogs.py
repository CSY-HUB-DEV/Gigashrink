"""Native file and folder pickers.

The server runs on your own PC, so it can open normal Windows dialogs. A browser
cannot hand a web page the full path of a file, and 5 to 20 GB videos must be
read by path anyway (never uploaded), so the page asks the server to open them.

The dialog runs in a separate process because tkinter needs its own main thread.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
VIDEO_TYPES = "*.mp4 *.mkv *.mov *.avi *.webm *.m4v *.wmv *.flv *.ts *.mts *.m2ts"


class PickerUnavailableError(RuntimeError):
    """The file dialog could not be opened (for example tkinter is not installed)."""


def _run(mode: str) -> list[str]:
    try:
        r = subprocess.run(
            [sys.executable, "-m", "app.dialogs", mode],
            capture_output=True, text=True, timeout=900, cwd=PROJECT_ROOT,
        )
    except subprocess.TimeoutExpired:
        return []  # nobody answered the dialog; treat it as cancelled
    if r.returncode != 0:
        raise PickerUnavailableError(
            "Could not open the file window on this computer. Paste the path instead. "
            + (r.stderr.strip().splitlines() or [""])[-1]
        )
    try:
        return [os.path.normpath(p) for p in json.loads(r.stdout or "[]")]
    except ValueError:
        raise PickerUnavailableError("The file window returned an unreadable answer. Paste the path instead.")


def pick_files() -> list[str]:
    return _run("files")


def pick_folder() -> Optional[str]:
    paths = _run("folder")
    return paths[0] if paths else None


def _main(mode: str) -> None:
    import tkinter
    from tkinter import filedialog

    try:  # sharp dialogs on high-DPI Windows screens
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    root = tkinter.Tk()
    root.withdraw()
    root.attributes("-topmost", True)  # open in front of the browser
    if mode == "files":
        chosen = list(filedialog.askopenfilenames(
            title="Choose videos to compress",
            filetypes=[("Video files", VIDEO_TYPES), ("All files", "*.*")],
        ))
    else:
        folder = filedialog.askdirectory(title="Choose where to save compressed videos")
        chosen = [folder] if folder else []
    root.destroy()
    print(json.dumps(chosen))


if __name__ == "__main__":
    _main(sys.argv[1] if len(sys.argv) > 1 else "files")