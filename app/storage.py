"""Saves the job list to a JSON file so the queue survives restarts and crashes."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

FORMAT_VERSION = 1


class JobStore:
    def __init__(self, path: Path):
        self.path = Path(path)

    def load(self) -> list[dict]:
        """Return the saved job records. A missing file means an empty queue.

        A damaged file is renamed to "<name>.corrupt-<timestamp>" (never deleted)
        and an empty queue is returned, so the app can still start.
        """
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            jobs = data["jobs"]
            if not isinstance(jobs, list) or not all(isinstance(j, dict) for j in jobs):
                raise ValueError("jobs must be a list of objects")
            return jobs
        except (OSError, ValueError, KeyError, TypeError):
            backup = self.path.with_name(f"{self.path.name}.corrupt-{int(time.time())}")
            try:
                os.replace(self.path, backup)
            except OSError:
                pass
            return []

    def save(self, records: list[dict]) -> None:
        """Write atomically: a crash mid-write can never leave a half-written queue file."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"version": FORMAT_VERSION, "jobs": records}, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        last_error = None
        for _ in range(10):  # Windows may briefly lock the file (antivirus, indexer)
            try:
                os.replace(tmp, self.path)
                return
            except PermissionError as e:
                last_error = e
                time.sleep(0.1)
        raise last_error
