"""BGSTART (spec 096): how a start opens. A start at sign-in hides its window (the same hardened window), with a
tray or without one, and an update at sign-in shows nothing either (operator, 29 Nov); every other start opens it. A locked keyring never pushes a connected desktop into standalone. A broken sign-in
entry is repaired as the kind it was, after the lock, by a packaged build only.

Stand-in webview, tray and entry writer; nothing here starts the real app."""
from __future__ import annotations

import sys
import types

import pytest

pytest.importorskip("webview.util")                # desktop-only; the server image has no pywebview

import bgstart  # noqa: E402
import config  # noqa: E402
import desktop_agent as da  # noqa: E402
import main  # noqa: E402
from tests.test_change_server import OLD, OLD_KEY, _Icon, _Win, harness, srv  # noqa: E402,F401  (fixtures)
from tests.test_standalone_bridge import START, _Queue, fake_webview  # noqa: E402
from tests.test_standalone_bridge import gate  # noqa: F401  autouse: _open_standalone_window turns the folder rule on; reset it per test


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setattr(main, "_tray_failed", False)
    monkeypatch.setattr(main, "_claim_state", None)
    monkeypatch.setattr(main, "_window", None)
    monkeypatch.setattr(main, "_tray_icon", None)
    monkeypatch.setattr(main, "_tray_always", False)
    monkeypatch.setattr(bgstart, "_tray_cache", True)
    monkeypatch.setattr(sys, "argv", ["PawPoller"])


def _signin(monkeypatch, tray=True):
    monkeypatch.setattr(sys, "argv", ["PawPoller", bgstart.SIGNIN_ARG])
    monkeypatch.setattr(bgstart, "_tray_cache", tray)
    monkeypatch.setattr(main, "_claim_state", "won")                 # main() took the running-copy lock


def test_an_unguarded_signin_start_opens_the_window(monkeypatch):
    """Security review (implement): with no lock, a second start can't show this copy, so it must be seen."""
    _signin(monkeypatch, tray=False)
    monkeypatch.setattr(main, "_claim_state", "unguarded")
    assert main._hidden_start() is False


def _standalone_window(monkeypatch, hidden):
    for name in ("_sa_webview", "_sa_window", "_sa_url", "_helper_sender", "_journal_open"):
        monkeypatch.setattr(main, name, getattr(main, name))
    monkeypatch.setattr(main, "_helper_sender", types.SimpleNamespace(queue=_Queue(), last_message="m"))
    wv = fake_webview()
    w = main._open_standalone_window(wv, START, hidden)
    cw = next(c for c in wv.calls if isinstance(c, tuple) and c[0] == "create_window")
    return wv, w, cw


# ── who hides the window ────────────────────────────────────────────────────────────────────────────────────
def test_a_signin_start_with_a_tray_hides_the_window(monkeypatch):
    _signin(monkeypatch)
    assert main._hidden_start() is True
    _wv, _w, cw = _standalone_window(monkeypatch, main._hidden_start())
    assert cw[1]["hidden"] is True


def test_a_normal_start_opens_the_window(monkeypatch):
    assert main._hidden_start() is False
    _wv, _w, cw = _standalone_window(monkeypatch, main._hidden_start())
    assert cw[1]["hidden"] is False


def test_a_signin_start_with_no_tray_stays_hidden(monkeypatch):
    """Operator, 29 Nov: no window at sign-in wherever possible. Opening PawPoller again shows it (bgstart.claim)."""
    _signin(monkeypatch, tray=False)
    assert main._hidden_start() is True


def test_a_stored_setting_never_hides_the_window(monkeypatch):
    config.save_settings({"minimize_to_tray": True, "run_on_startup": True, "start_hidden": True})
    assert main._hidden_start() is False
    monkeypatch.setattr(sys, "argv", ["PawPoller", "--signin-start-x", "signin-start"])
    assert main._hidden_start() is False                              # exactly the token


def test_the_hidden_window_is_the_hardened_window(monkeypatch):
    _signin(monkeypatch)
    wv, w, cw = _standalone_window(monkeypatch, True)
    assert cw[2] is True                                              # the bridge guard was in place first
    assert cw[1].get("js_api") is None
    exposed = next(c for c in wv.calls if isinstance(c, tuple) and c[0] == "expose")[1]
    assert exposed == tuple(f.__name__ for f in main.STANDALONE_ACTIONS)
    assert w._pp_start_url == START and getattr(wv, "_pp_hardened", False)


class _Window:
    def __init__(self):
        self.shown = self.hidden = self.restored = 0

    def show(self):
        self.shown += 1

    def restore(self):
        self.restored += 1

    def hide(self):
        self.hidden += 1


def test_show_from_the_tray_opens_it(monkeypatch):
    w, icon = _Window(), _Icon()
    icon.visible = True
    monkeypatch.setattr(main, "_window", w)
    monkeypatch.setattr(main, "_tray_icon", icon)
    main._show_window()
    assert w.shown == 1 and icon.visible is False


class _Events:
    class _Ev(list):
        def __iadd__(self, f):
            self.append(f)
            return self

        def fire(self):
            for f in self:
                f()

    def __init__(self):
        self.minimized, self.restored, self.maximized = self._Ev(), self._Ev(), self._Ev()


def test_a_second_start_brings_back_a_minimized_window(monkeypatch):
    """Handback gap pass: show() alone leaves a minimized window down; restore() would un-maximize a hidden one."""
    w = _Window()
    w.events = _Events()
    monkeypatch.setattr(main, "_window", w)
    monkeypatch.setattr(main, "_tray_icon", None)
    monkeypatch.setattr(main, "_minimized", False)
    main._track_minimized(w)
    main._show_window()
    assert (w.restored, w.shown) == (0, 1)                      # hidden in the tray, maybe maximized: show only
    w.events.minimized.fire()
    main._show_window()
    assert (w.restored, w.shown) == (1, 2)                      # minimized: restored, then shown
    w.events.maximized.fire()
    main._show_window()
    assert (w.restored, w.shown) == (1, 3)


def test_closing_quits_when_there_is_no_tray(monkeypatch):
    w, icon = _Window(), _Icon()
    monkeypatch.setattr(main, "_window", w)
    monkeypatch.setattr(main, "_tray_icon", icon)
    config.save_settings({"minimize_to_tray": True})
    assert main._on_closing() is False and w.hidden == 1 and icon.visible is True
    monkeypatch.setattr(bgstart, "_tray_cache", False)
    assert main._on_closing() is True                                 # no tray: closing quits


def test_closing_quits_when_the_tray_failed(monkeypatch):
    config.save_settings({"minimize_to_tray": True})
    monkeypatch.setattr(main, "_tray_failed", True)
    assert main._on_closing() is True


class _BrokenIcon:
    visible = False

    def run(self, **kw):
        raise RuntimeError("no tray host")


def test_a_tray_that_fails_to_start_shows_the_window(monkeypatch):
    w = _Window()
    monkeypatch.setattr(main, "_window", w)
    main._start_tray(_BrokenIcon(), lambda icon: None).join(5)
    assert main._tray_failed is True and w.shown == 1


def test_a_signin_start_stays_hidden_when_the_tray_fails(monkeypatch):
    _signin(monkeypatch)
    w = _Window()
    monkeypatch.setattr(main, "_window", w)
    main._start_tray(_BrokenIcon(), lambda icon: None).join(5)
    assert main._tray_failed is True and w.shown == 0                 # opening PawPoller again shows it


def test_a_signin_start_shows_its_tray_icon(monkeypatch):
    seen = {}

    class Icon:
        visible = False

        def run(self, setup=None):
            setup(self)
            seen["visible"] = self.visible
    main._start_tray(Icon(), lambda icon: setattr(icon, "visible", True)).join(5)
    assert seen["visible"] is True


# ── connected mode ──────────────────────────────────────────────────────────────────────────────────────────
def test_connected_mode_honours_the_argument(harness, monkeypatch):  # noqa: F811  (the imported fixture)
    _signin(monkeypatch)
    harness.main.run_connected(OLD, OLD_KEY)
    assert harness.created[0].kw["hidden"] is True
    monkeypatch.setattr(sys, "argv", ["PawPoller"])
    harness.main.run_connected(OLD, OLD_KEY)
    assert harness.created[-1].kw["hidden"] is False


class _Stop(BaseException):
    pass


def _main_until_mode(monkeypatch, *, unavailable=False, locked=None, packaged=True, settings=None):
    """main.main() with everything before the mode stubbed; returns what ran, in order."""
    import update_gate
    ran = []
    monkeypatch.setattr(bgstart, "claim", lambda argv, data_dir, wait=10.0: ran.append("claim") or "won")
    monkeypatch.setattr(config, "start_keyring_ask", lambda: None)
    monkeypatch.setattr(update_gate, "run", lambda *a, **k: "ok")
    monkeypatch.setattr(config, "wait_for_vault", lambda t: not unavailable)
    monkeypatch.setattr(config, "vault_unavailable", lambda: unavailable)
    monkeypatch.setattr(config, "vault_locked", lambda: unavailable if locked is None else locked)
    monkeypatch.setattr(bgstart, "packaged_normal_folder", lambda: packaged)
    monkeypatch.setattr(config, "repair_startup_entry", lambda: ran.append("repair") or "")
    monkeypatch.setattr(config, "get_settings", lambda: dict(settings or {}))
    monkeypatch.setattr(main, "run_standalone", lambda: ran.append("standalone"))
    monkeypatch.setattr(main, "run_connected", lambda url, key, locked=False: ran.append(("connected", url, key, locked)))
    main.main()
    return ran


def test_a_locked_connected_desktop_never_falls_back_to_standalone(monkeypatch):
    ran = _main_until_mode(monkeypatch, unavailable=True,
                           settings={"setup_mode": config.SETUP_MODE_CONNECTED, "posting_server_url": OLD})
    assert ("connected", "", "", True) in ran and "standalone" not in ran


def test_an_unreadable_connected_desktop_offers_change_server_not_a_wait(monkeypatch):
    """Lean review: unreadable never clears, so waiting for it would last for ever (no standalone either)."""
    ran = _main_until_mode(monkeypatch, unavailable=True, locked=False,
                           settings={"setup_mode": config.SETUP_MODE_CONNECTED, "posting_server_url": OLD})
    assert ("connected", "", "", False) in ran and "standalone" not in ran


def test_the_locked_page_offers_change_server_once_the_vault_is_unreadable(monkeypatch):
    made, loaded = [], []
    conn = da.Connection(None, queue=da.Queue(config.DATA_DIR / "q-test4.json"), current_url="",
                         load_url=loaded.append, load_html=lambda h: loaded.append(h),
                         make_agent=lambda url, key, q: made.append((url, key)))
    monkeypatch.setattr(config, "_get_settings_state", lambda: ({}, True))
    monkeypatch.setattr(config, "vault_locked", lambda: False)          # the keyring answered; nothing opens it
    main._open_server_once_unlocked(conn, interval=0, sleep=lambda s: None)
    assert made == [] and "Connect this app" in loaded[-1]


def test_the_locked_page_switches_to_the_server_once_unlocked(monkeypatch):
    loaded, made = [], []

    class Agent:
        def __init__(self, url, key):
            self.url, self.key = url, key

        def start(self):
            pass

        def server_reachable(self):
            return True

    conn = da.Connection(None, queue=da.Queue(config.DATA_DIR / "q-test.json"), current_url="",
                         load_url=loaded.append, load_html=lambda h: loaded.append("html"),
                         make_agent=lambda url, key, q: made.append(Agent(url, key)) or made[-1])
    assert "keyring" in conn.locked_html() and "Change server" not in conn.locked_html()
    states = iter([({}, True), ({}, True),
                   ({"posting_server_url": OLD, "posting_server_api_key": OLD_KEY}, False)])
    monkeypatch.setattr(config, "_get_settings_state", lambda: next(states))
    monkeypatch.setattr(config, "vault_locked", lambda: True)
    main._open_server_once_unlocked(conn, interval=0, sleep=lambda s: None)
    assert [(a.url, a.key) for a in made] == [(OLD, OLD_KEY)] and loaded == [OLD]
    assert conn.agent is made[0]


def test_an_override_address_never_gets_the_saved_key_on_unlock(monkeypatch):
    made, loaded = [], []
    conn = da.Connection(None, queue=da.Queue(config.DATA_DIR / "q-test2.json"), current_url="",
                         load_url=loaded.append, load_html=lambda h: loaded.append(h),
                         make_agent=lambda url, key, q: made.append((url, key)))
    monkeypatch.setattr(sys, "argv", ["PawPoller", "--connect", "https://other.example"])
    monkeypatch.setattr(config, "_get_settings_state",
                        lambda: ({"posting_server_url": OLD, "posting_server_api_key": OLD_KEY}, False))
    main._open_server_once_unlocked(conn, interval=0, sleep=lambda s: None)
    assert made == [] and "Connect this app" in loaded[-1]


def test_change_server_refuses_while_locked(monkeypatch):
    conn = da.Connection(None, queue=da.Queue(config.DATA_DIR / "q-test3.json"), current_url=OLD)
    conn.form_html()
    monkeypatch.setattr(config, "vault_unavailable", lambda: True)
    monkeypatch.setattr(config, "vault_locked", lambda: True)
    assert conn.cs_check(conn.form_nonce, OLD)["message"] == da.MSG_CS_LOCKED
    assert conn.cs_connect(conn.form_nonce, OLD_KEY)["message"] == da.MSG_CS_LOCKED


def test_change_server_is_the_way_back_from_an_unreadable_vault(monkeypatch):
    conn = da.Connection(None, queue=da.Queue(config.DATA_DIR / "q-test5.json"), current_url=OLD)
    conn.form_html()
    monkeypatch.setattr(config, "vault_unavailable", lambda: True)
    monkeypatch.setattr(config, "vault_locked", lambda: False)
    monkeypatch.setattr(conn, "_busy", types.SimpleNamespace(acquire=lambda blocking=False: False))
    assert conn.cs_check(conn.form_nonce, OLD)["message"] == da.MSG_CS_BUSY      # past the vault check
    assert conn.cs_connect(conn.form_nonce, OLD_KEY)["message"] == da.MSG_CS_BUSY


def test_an_inferred_paired_desktop_starts_no_pollers_while_locked(monkeypatch):
    monkeypatch.setattr(config, "_get_settings_state", lambda: ({}, True))
    assert config.get_polling_owner("desktop") == "server"
    started = []
    monkeypatch.setattr(main, "_start_local_polling", lambda mode: started.append(mode))
    states = iter([({}, True), ({"posting_server_url": OLD}, False)])
    monkeypatch.setattr(config, "_get_settings_state", lambda: next(states))
    monkeypatch.setattr(config, "get_polling_owner", lambda runtime: "server")
    main._poll_once_unlocked(interval=0, sleep=lambda s: None)
    assert started == []                                              # it was a paired desktop after all
    monkeypatch.setattr(config, "_get_settings_state", lambda: ({}, False))
    monkeypatch.setattr(config, "get_polling_owner", lambda runtime: "local")
    main._poll_once_unlocked(interval=0, sleep=lambda s: None)
    assert len(started) == 1


# ── repairing a broken entry at start ───────────────────────────────────────────────────────────────────────
def test_a_broken_entry_is_repaired_at_start(monkeypatch):
    ran = _main_until_mode(monkeypatch)
    assert ran.index("claim") < ran.index("repair") < ran.index("standalone")


@pytest.mark.parametrize("why", ["source", "moved"])
def test_no_repair_from_source_or_a_moved_folder(monkeypatch, why):
    assert "repair" not in _main_until_mode(monkeypatch, packaged=False)


def test_no_repair_before_the_lock(monkeypatch):
    import update_gate
    repaired = []
    monkeypatch.setattr(bgstart, "claim", lambda argv, data_dir, wait=10.0: "held")
    monkeypatch.setattr(update_gate, "run", lambda *a, **k: "ok")
    monkeypatch.setattr(config, "repair_startup_entry", lambda: repaired.append(1))
    with pytest.raises(SystemExit):
        main.main()
    assert repaired == []


class _Writer:
    """The entry as config sees it, with writes recorded instead of made."""

    def __init__(self, monkeypatch, state, args):
        self.state, self.writes, self.removed = state, [], 0
        monkeypatch.setattr(config, "startup_entry_state", lambda: self.state)
        monkeypatch.setattr(config, "_read_entry", lambda: {"program": "x", "args": args, "spaced": False,
                                                            "disabled": state == "off"})
        monkeypatch.setattr(config, "_write_entry", self.writes.append)
        monkeypatch.setattr(config, "_remove_entry", self._remove)
        monkeypatch.setattr(config, "_startup_command",
                            lambda signin=True: ('"P"' + (" --signin-start" if signin else ""), ""))

    def _remove(self):
        self.removed += 1


@pytest.mark.parametrize("args, value", [([], '"P"'), ([bgstart.SIGNIN_ARG], '"P" --signin-start')])
def test_repair_keeps_the_kind(monkeypatch, args, value):
    w = _Writer(monkeypatch, "broken", args)
    assert config.repair_startup_entry() == "repaired" and w.writes == [value]


@pytest.mark.parametrize("state", ["background", "window"])
def test_a_working_entry_is_never_rewritten_by_a_start(monkeypatch, state):
    w = _Writer(monkeypatch, state, [])
    assert config.repair_startup_entry() == "" and w.writes == [] and w.removed == 0


def test_a_switched_off_entry_is_left_alone(monkeypatch):
    w = _Writer(monkeypatch, "off", [])
    assert config.repair_startup_entry() == "" and w.writes == [] and w.removed == 0


def test_a_broken_entry_this_copy_cant_write_is_removed(monkeypatch):
    w = _Writer(monkeypatch, "broken", [])
    monkeypatch.setattr(config, "_startup_command", lambda signin=True: (None, "a program in a temporary folder"))
    assert config.repair_startup_entry() == "removed" and w.writes == [] and w.removed == 1


# ── an update at sign-in shows nothing either (operator, 29 Nov) ────────────────────────────────────────────
def test_a_signin_update_has_no_splash_and_relaunches_as_a_signin_start(monkeypatch):
    import tests.test_update_gate as tug
    import update_gate
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(update_gate, "_with_splash", lambda *a, **k: pytest.fail("a splash at sign-in"))
    applied = []
    out = update_gate.run({}, checker=lambda: dict(tug.TestRun.INFO), downloader=lambda url: "x.zip",
                          applier=lambda p, **kw: applied.append(kw), exit_fn=lambda code: None, signin=True)
    assert out == "applied" and applied == [{"signin": True}]


def test_main_tells_the_gate_about_a_signin_start(monkeypatch):
    import update_gate
    seen = []

    class Stop(BaseException):
        pass

    def gate_run(*a, **k):
        seen.append(k.get("signin"))
        raise Stop()
    monkeypatch.setattr(bgstart, "claim", lambda argv, data_dir, wait=10.0: "won")
    monkeypatch.setattr(config, "start_keyring_ask", lambda: None)
    monkeypatch.setattr(update_gate, "run", gate_run)
    for argv, want in ((["PawPoller", bgstart.SIGNIN_ARG], True), (["PawPoller"], False)):
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(Stop):
            main.main()
        assert seen[-1] is want


def test_the_windows_swap_script_relaunches_a_signin_start_as_one():
    import updater
    plain = updater._build_update_bat("C:\\src", "C:\\app", "PawPoller.exe")
    signin = updater._build_update_bat("C:\\src", "C:\\app", "PawPoller.exe", signin=True)
    assert 'start "" "C:\\app\\PawPoller.exe"\n' in plain
    assert 'start "" "C:\\app\\PawPoller.exe" --signin-start\n' in signin
    assert signin.replace(" --signin-start", "") == plain               # nothing else differs


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows swap script")
def test_a_signin_update_runs_its_swap_script_hidden(monkeypatch, tmp_path):
    import os
    import zipfile
    import updater
    app, dl = tmp_path / "app", tmp_path / "dl"
    app.mkdir()
    dl.mkdir()
    (app / "PawPoller.exe").write_bytes(b"")
    with zipfile.ZipFile(dl / "u.zip", "w") as z:
        z.writestr("PawPoller.exe", b"")
        z.writestr("_internal/x.dll", b"")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(app / "PawPoller.exe"))
    started = []
    monkeypatch.setattr(os, "startfile", lambda path, **kw: started.append(kw.get("show_cmd")))
    updater.apply_update(dl / "u.zip", signin=True)
    assert started == [0]                                               # SW_HIDE: still a console, so timeout waits
    assert "--signin-start" in (dl / "_update.bat").read_text(encoding="utf-8")
    updater.apply_update(dl / "u.zip")
    assert started == [0, 1]                                            # a normal update looks as it always did


def test_the_linux_swap_script_relaunches_a_signin_start_as_one(monkeypatch, tmp_path):
    import subprocess
    import updater
    cur, new = tmp_path / "PawPoller.AppImage", tmp_path / "dl" / "new.AppImage"
    new.parent.mkdir()
    monkeypatch.setattr(config, "appimage_path", lambda: str(cur))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: None)
    updater._apply_update_linux(new, signin=True)
    last = (new.parent / "_update.sh").read_text(encoding="utf-8").strip().splitlines()[-1]
    assert last.startswith("exec ") and last.endswith(" --signin-start")
    updater._apply_update_linux(new)
    assert not (new.parent / "_update.sh").read_text(encoding="utf-8").strip().endswith("--signin-start")
