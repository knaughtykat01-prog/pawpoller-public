"""BGSTART (spec 096): the once-only "keep running in the background" question and its two switches.

The entry functions are stand-ins (test_autostart_entry.py covers the real ones); the routes run on the real app.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import bgstart
import config

ROOT = Path(__file__).resolve().parent.parent
SAME = {"Sec-Fetch-Site": "same-origin"}


class _Entry:
    """The sign-in entry as the stand-in sees it."""

    def __init__(self):
        self.state, self.fail, self.writes = "off", False, []

    def set(self, enabled):
        self.writes.append(enabled)
        if self.fail:
            return False
        self.state = "background" if enabled else "off"
        return True


@pytest.fixture
def desktop(monkeypatch):
    entry = _Entry()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(ROOT), raising=False)   # a packaged build finds its files here
    monkeypatch.delenv("PAWPOLLER_APPDATA_DIR", raising=False)
    monkeypatch.setattr(bgstart, "is_desktop_runtime", lambda: True)
    monkeypatch.setattr(bgstart, "_tray_cache", True)
    monkeypatch.setattr(config, "startup_command", lambda: '"C:\\PawPoller\\PawPoller.exe" --signin-start')
    monkeypatch.setattr(config, "startup_entry_state", lambda: entry.state)
    monkeypatch.setattr(config, "set_run_on_startup", entry.set)
    config.replace_settings({"setup_complete": True})
    return entry


@pytest.fixture
def client():
    import dashboard
    return TestClient(dashboard.app, client=("127.0.0.1", 50000))


def _ask(client) -> dict:
    r = client.get("/api/desktop/background")
    assert r.status_code == 200
    return r.json()


def _answer(client, body, headers=SAME):
    return client.post("/api/desktop/background", json=body, headers=headers)


def test_asked_once_then_never_again(desktop, client, monkeypatch):
    st = _ask(client)
    assert st["ask"] is True and st["tray"] is True and st["autostart"] is True
    assert _answer(client, {"action": "save", "keep_running": True, "open_at_signin": True}).status_code == 200
    assert _ask(client)["ask"] is False
    marker = config.get_settings()["bgstart_asked"]
    assert marker["how"] == "saved" and marker["version"] == config.APP_VERSION
    monkeypatch.setattr(config, "APP_VERSION", "9.9.9")             # a later update never asks again
    assert _ask(client)["ask"] is False


def test_closing_it_is_an_answer_too(desktop, client):
    assert _answer(client, {"action": "close"}).status_code == 200
    assert _ask(client)["ask"] is False
    assert config.get_settings()["bgstart_asked"]["how"] == "closed"


def test_save_sets_both_switches(desktop, client):
    out = _answer(client, {"action": "save", "keep_running": True, "open_at_signin": True}).json()
    assert out == {"ok": True, "keep_running": True, "open_at_signin": True, "signin_error": ""}
    assert config.get_settings()["minimize_to_tray"] is True and desktop.state == "background"


def test_unticking_both_clears_both(desktop, client):
    config.save_settings({"minimize_to_tray": True})
    desktop.state = "window"                                         # an older version's entry
    out = _answer(client, {"action": "save", "keep_running": False, "open_at_signin": False}).json()
    assert out["keep_running"] is False and out["open_at_signin"] is False
    assert desktop.writes == [False]


def test_close_changes_nothing(desktop, client):
    desktop.state = "window"
    _answer(client, {"action": "close"})
    assert desktop.writes == [] and desktop.state == "window"
    assert "minimize_to_tray" not in config.get_settings()


@pytest.mark.parametrize("where", ["server", "hosted", "source", "moved"])
def test_not_asked_on_a_server_hosted_seat_source_or_moved_folder(desktop, client, monkeypatch, where):
    import legal
    if where == "server":
        monkeypatch.setattr(bgstart, "is_desktop_runtime", lambda: False)
    elif where == "hosted":
        monkeypatch.setattr(bgstart, "is_desktop_runtime", lambda: not legal.hosted())
        monkeypatch.setattr(legal, "hosted", lambda: True)
    elif where == "source":
        monkeypatch.setattr(sys, "frozen", False)
    else:
        monkeypatch.setenv("PAWPOLLER_APPDATA_DIR", "D:\\elsewhere")
    assert _ask(client)["ask"] is False
    r = _answer(client, {"action": "save", "keep_running": True, "open_at_signin": True})
    assert r.status_code == 400                                       # never asked, never written
    assert desktop.writes == [] and "bgstart_asked" not in config.get_settings()


def test_a_server_refuses_the_save(desktop, client, monkeypatch):
    monkeypatch.setattr(bgstart, "is_desktop_runtime", lambda: False)
    for body in ({"action": "save", "keep_running": True, "open_at_signin": True}, {"action": "close"}):
        assert _answer(client, body).status_code == 400
    assert desktop.writes == [] and "bgstart_asked" not in config.get_settings()


@pytest.mark.parametrize("why", ["source", "moved"])
def test_never_asked_or_written_from_source_or_a_moved_folder(desktop, client, monkeypatch, why):
    if why == "source":
        monkeypatch.setattr(sys, "frozen", False)
    else:
        monkeypatch.setenv("PAWPOLLER_APPDATA_DIR", "D:\elsewhere")
    assert _ask(client)["ask"] is False
    assert _answer(client, {"action": "save", "keep_running": True, "open_at_signin": True}).status_code == 400
    assert desktop.writes == [] and "minimize_to_tray" not in config.get_settings()


def test_not_asked_before_setup_is_finished(desktop, client):
    config.replace_settings({})
    assert _ask(client)["ask"] is False


def test_not_asked_when_keep_running_is_on_and_the_entry_is_background(desktop, client):
    config.save_settings({"minimize_to_tray": True})
    desktop.state = "background"
    assert _ask(client)["ask"] is False
    desktop.state = "window"                                         # an older entry opens the window: still asked
    assert _ask(client)["ask"] is True


def test_no_tray_still_asks_about_signin(desktop, client, monkeypatch):
    monkeypatch.setattr(bgstart, "_tray_cache", False)
    st = _ask(client)
    assert st["ask"] is True and st["tray"] is False
    _answer(client, {"action": "save", "keep_running": True, "open_at_signin": True})
    assert "minimize_to_tray" not in config.get_settings()          # a choice it couldn't offer is ignored
    assert desktop.state == "background"


@pytest.mark.parametrize("body", [
    {"action": "save", "keep_running": "false", "open_at_signin": True},
    {"action": "save", "keep_running": True, "open_at_signin": 0},
    {"action": "save", "keep_running": None, "open_at_signin": True},
    {"action": "save", "keep_running": True},
    {"action": "maybe"},
    {},
])
def test_non_boolean_answers_are_refused(desktop, client, body):
    assert _answer(client, body).status_code == 400
    assert desktop.writes == [] and "bgstart_asked" not in config.get_settings()
    assert "minimize_to_tray" not in config.get_settings()


@pytest.mark.parametrize("headers", [{}, {"Sec-Fetch-Site": "same-site"}, {"Origin": "http://localhost:9999"},
                                     {"Sec-Fetch-Site": "cross-site"}])
def test_a_post_from_another_page_is_refused(desktop, client, headers):
    r = _answer(client, {"action": "save", "keep_running": True, "open_at_signin": True}, headers=headers)
    assert r.status_code == 403
    assert desktop.writes == [] and "bgstart_asked" not in config.get_settings()


def test_a_failed_signin_write_still_saves_keep_running(desktop, client):
    desktop.fail = True
    out = _answer(client, {"action": "save", "keep_running": True, "open_at_signin": True}).json()
    assert out["signin_error"] == config.STARTUP_WRITE_FAILED and out["open_at_signin"] is False
    assert config.get_settings()["minimize_to_tray"] is True
    assert "bgstart_asked" in config.get_settings()


# ── Settings → General's two switches ───────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("body", [{"run_on_startup": "false"}, {"minimize_to_tray": "false"},
                                  {"run_on_startup": 1}, {"minimize_to_tray": None}])
def test_preferences_refuse_text_for_the_two_switches(desktop, client, body):
    assert client.post("/api/settings/preferences", json=body).status_code == 400
    assert desktop.writes == [] and "minimize_to_tray" not in config.get_settings()


def test_a_failed_entry_write_is_a_400_with_the_fixed_sentence(desktop, client):
    desktop.fail = True
    r = client.post("/api/settings/preferences", json={"run_on_startup": True, "minimize_to_tray": True})
    assert r.status_code == 400 and r.json()["detail"] == config.STARTUP_WRITE_FAILED
    assert config.get_settings()["minimize_to_tray"] is True          # the other choice is kept


@pytest.mark.parametrize("why", ["source", "moved"])
@pytest.mark.parametrize("on", [True, False])
def test_a_source_run_or_moved_folder_never_touches_the_entry(desktop, client, monkeypatch, why, on):
    """Security review (implement): a demo run from source turning it off would delete the installed copy's entry."""
    desktop.state = "background"
    if why == "source":
        monkeypatch.setattr(sys, "frozen", False)
    else:
        monkeypatch.setenv("PAWPOLLER_APPDATA_DIR", "D:\\elsewhere")
    assert client.post("/api/settings/preferences", json={"run_on_startup": on}).status_code == 400
    assert desktop.writes == [] and desktop.state == "background"
    assert client.get("/api/settings/preferences").json()["run_on_startup"] is False


def test_a_server_refuses_the_signin_switch(desktop, client, monkeypatch):
    monkeypatch.setattr(bgstart, "is_desktop_runtime", lambda: False)
    assert client.post("/api/settings/preferences", json={"run_on_startup": True}).status_code == 400
    assert desktop.writes == []


# ── this computer's, and said plainly ───────────────────────────────────────────────────────────────────────
def test_the_marker_and_switch_stay_on_this_computer():
    import techcentre
    from routes import backup_api, move_api
    for key in ("bgstart_asked", "minimize_to_tray"):
        assert key in config.SYNC_EXCLUDE and key in move_api.KEEP_HERE
        assert key in backup_api._KEEP_ON_RESTORE
        assert key not in techcentre.CHECKIN_FIELDS


def test_the_question_names_every_effect():
    js = (ROOT / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
    start = js.index("_showBgStartModal(st) {")
    q = js[start:js.index("_showTechPromptModal(p) {", start)]
    for words in ("when I sign in to this computer", "checks your sites and sends scheduled posts",
                  "any that came due go out", "only its icon showing", "<b>Quit</b>", "Settings",
                  "behind the small ^ arrow"):
        assert words in q, words
    assert "confirm(" not in q and "alert(" not in q
    assert 'data-bg="save"' in q and "Enter never saves" in q


# ── a new install (US3) ─────────────────────────────────────────────────────────────────────────────────────
def test_a_new_install_is_asked_only_after_setup(desktop, client):
    config.replace_settings({})
    assert _ask(client)["ask"] is False                               # the set-up wizard hasn't finished
    config.save_settings({"setup_complete": True})
    assert _ask(client)["ask"] is True
    _answer(client, {"action": "close"})
    assert _ask(client)["ask"] is False


def test_the_question_never_shows_on_setup_or_signup_routes():
    js = (ROOT / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
    gate = "if (!['dashboard-login', 'dashboard-setup', 'setup', 'signup', 'login', 'loading'].includes(parts[0])) {"
    block = js[js.index(gate):js.index("}", js.index(gate))]
    assert "this._maybeShowTechPrompt();" in block and "this._maybeShowBgStart();" in block
    fn = js[js.index("async _maybeShowBgStart() {"):js.index("_showBgStartModal(st) {")]
    assert "this._noOtherDialog()" in fn                              # which also refuses the auth-gate routes


def test_the_question_waits_for_whats_new():
    """Handback gap pass: both fetch on the first page; the question must not open underneath What's new."""
    src = (Path(__file__).resolve().parents[1] / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
    assert "this._whatsNewDone = this._maybeShowWhatsNew();" in src
    body = src[src.index("async _maybeShowBgStart() {"):src.index("_showBgStartModal(st) {")]
    assert body.index("await this._whatsNewDone") < body.index("this._noOtherDialog()")
