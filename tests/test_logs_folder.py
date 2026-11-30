"""Logs (spec 083's walk fixes on alpha, brought to master in 4.93.0).

Each install writes one log, polling included: app.log in the desktop app, server.log on a server or seat. polling.log
was offered but never written, so it showed an empty page. The logs screen opens on this install's own log, and the
desktop app can show the logs folder in the computer's file browser, for attaching a log to a bug report.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import config

_OWN_PAGE = {"sec-fetch-site": "same-origin"}       # the dashboard's own page, as the browser marks it


@pytest.fixture
def logs(tmp_path, monkeypatch):
    from routes.api import router
    d = tmp_path / "logs"
    d.mkdir()
    monkeypatch.setattr(config, "LOGS_DIR", d)
    app = FastAPI()
    app.include_router(router)
    return TestClient(app, client=("127.0.0.1", 50000)), d     # the desktop app's own browser


def test_logs_open_on_the_one_this_install_writes(logs):
    c, d = logs
    (d / "server.log").write_text("", encoding="utf-8")                  # empty: not offered
    (d / "app.log").write_text("one\ntwo\n", encoding="utf-8")
    r = c.get("/api/logs").json()
    assert (r["file"], r["files"], r["lines"]) == ("app", ["app"], ["one", "two"])
    (d / "server.log").write_text("s\n", encoding="utf-8")
    old = time.time() - 60
    os.utime(d / "app.log", (old, old))
    r = c.get("/api/logs").json()
    assert (r["file"], r["files"]) == ("server", ["server", "app"])     # the one written to last comes first
    assert c.get("/api/logs", params={"file": "app"}).json()["lines"] == ["one", "two"]


def test_no_log_yet_says_which_it_would_be(logs, monkeypatch):
    c, _ = logs
    import posting.scheduler as sch
    monkeypatch.setattr(sch, "detect_runtime_mode", lambda: "server")
    assert c.get("/api/logs").json() == {"lines": [], "file": "server", "files": [], "total_lines": 0}


def test_polling_log_is_gone_and_no_path_reaches_the_disk(logs):
    c, _ = logs
    for bad in ("polling", "../settings", "app.log"):
        assert c.get("/api/logs", params={"file": bad}).status_code == 400, bad
    assert c.get("/api/logs/stream", params={"file": "polling"}).status_code == 400


def test_open_logs_folder_only_in_the_desktop_app_from_its_own_page(logs, monkeypatch):
    c, d = logs
    import posting.scheduler as sch
    opened = []
    if hasattr(os, "startfile"):
        monkeypatch.setattr(os, "startfile", opened.append)
    else:
        monkeypatch.setattr(subprocess, "Popen", lambda args, **k: opened.append(args[-1]))
    monkeypatch.setattr(sch, "detect_runtime_mode", lambda: "server")
    assert c.post("/api/logs/open-folder", json={}, headers=_OWN_PAGE).status_code == 403
    monkeypatch.setattr(sch, "detect_runtime_mode", lambda: "desktop")
    r = c.post("/api/logs/open-folder", json={}, headers=_OWN_PAGE)
    assert r.status_code == 200 and opened == [str(d)] and r.json() == {"ok": True}
    away = TestClient(c.app, client=("192.168.1.20", 50000))       # another machine on the network, even in desktop mode
    assert away.post("/api/logs/open-folder", json={}, headers=_OWN_PAGE).status_code == 403
    # Another website open in the same browser: a desktop app with no password lets any loopback caller in.
    assert c.post("/api/logs/open-folder", json={}, headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert c.post("/api/logs/open-folder", content=b"{}", headers={**_OWN_PAGE, "content-type": "text/plain"}).status_code == 403
    assert opened == [str(d)]

    def refuse(*a, **k):
        raise OSError("no file browser")
    monkeypatch.setattr(os, "startfile", refuse, raising=False)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    r = c.post("/api/logs/open-folder", json={}, headers=_OWN_PAGE)
    assert r.status_code == 409 and str(d) in r.json()["detail"]       # says where the logs are instead


def test_the_settings_logs_screen_has_no_polling_log_and_a_folder_button_off_servers():
    src = (Path(__file__).resolve().parents[1] / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
    assert "polling.log" not in src
    assert "${_isServer ? '' : '<button class=\"btn btn-secondary\" id=\"log-folder-btn\"" in src
    panel = (Path(__file__).resolve().parents[1] / "frontend" / "js" / "logs_panel.js").read_text(encoding="utf-8")
    assert "const FILES = ['app', 'server'];" in panel
