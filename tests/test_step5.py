import json
import re
import subprocess

import pytest
from fastapi.testclient import TestClient

from app import dialogs, main

client = TestClient(main.app)


def test_home_page_is_served():
    r = client.get("/")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert "Video Compressor" in r.text


def test_page_only_calls_api_routes_that_exist():
    html = (main.STATIC_DIR / "index.html").read_text(encoding="utf-8")
    used = set(re.findall(r"/api/[a-z-]+", html))
    known = {re.match(r"/api/[a-z-]+", path).group(0) for path in main.app.openapi()["paths"] if path.startswith("/api/")}
    assert used and used <= known, used - known


def test_pick_files_returns_paths(monkeypatch):
    monkeypatch.setattr(dialogs, "pick_files", lambda: [r"C:\v\a.mp4", r"C:\v\b.mp4"])
    assert client.post("/api/pick-files").json() == {"paths": [r"C:\v\a.mp4", r"C:\v\b.mp4"]}


def test_cancelled_dialogs_return_nothing(monkeypatch):
    monkeypatch.setattr(dialogs, "pick_files", lambda: [])
    monkeypatch.setattr(dialogs, "pick_folder", lambda: None)
    assert client.post("/api/pick-files").json() == {"paths": []}
    assert client.post("/api/pick-folder").json() == {"path": None}


def test_missing_dialog_support_returns_501(monkeypatch):
    def boom():
        raise dialogs.PickerUnavailableError("no tkinter")
    monkeypatch.setattr(dialogs, "pick_files", boom)
    r = client.post("/api/pick-files")
    assert r.status_code == 501 and "no tkinter" in r.json()["detail"]


def fake_run(returncode=0, stdout="", stderr=""):
    return lambda *a, **k: subprocess.CompletedProcess(a, returncode, stdout, stderr)


def test_dialog_helper_parses_and_normalises(monkeypatch):
    monkeypatch.setattr(dialogs.subprocess, "run", fake_run(stdout=json.dumps(["C:/Videos/a.mp4"])))
    assert dialogs.pick_files() == [dialogs.os.path.normpath("C:/Videos/a.mp4")]
    monkeypatch.setattr(dialogs.subprocess, "run", fake_run(stdout="[]"))
    assert dialogs.pick_folder() is None


def test_dialog_helper_reports_failure(monkeypatch):
    monkeypatch.setattr(dialogs.subprocess, "run", fake_run(returncode=1, stderr="ModuleNotFoundError: tkinter"))
    with pytest.raises(dialogs.PickerUnavailableError, match="tkinter"):
        dialogs.pick_files()