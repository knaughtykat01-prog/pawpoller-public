"""BGSTART (spec 096): starting quietly at sign-in, and one running copy per data folder.

- ``SIGNIN_ARG``: the only thing that makes a start hide its window. The sign-in entry passes it; a stored setting
  never hides the window (FR-SEC-008).
- ``claim()``: an OS lock on ``.instance.lock`` in the data folder, taken before the update gate and before the
  database is opened (FR-SEC-004). A second start asks the running copy to show its window (``.show-window``) and
  exits; a second start at sign-in just exits. The OS drops the lock when a copy dies, so a crash never blocks
  the next start. A relaunch after an update keeps trying for a few seconds while the old copy exits.
- ``watch_show()``: the running copy's side of that request. The file's content is ignored: it can only show the
  window, nothing else.
- ``tray_available()``: whether a tray icon will actually show (Windows always; Linux only with the AppIndicator
  backend and a StatusNotifier host). With no tray, nothing hides the window and closing it quits.
- ``should_ask()``: whether this copy asks the background question once (research R8).

No ``import config`` at module level: ``claim()`` runs on a data folder passed in, before anything else loads.
"""
from __future__ import annotations

import errno
import logging
import os
import sys
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

SIGNIN_ARG = "--signin-start"
LOCK_NAME = ".instance.lock"
SHOW_NAME = ".show-window"

_lock_fd: int | None = None          # held for the life of the process; the OS releases it on exit or a crash

if sys.platform == "win32":
    _HELD_ERRNOS = {errno.EACCES, errno.EDEADLK}
else:
    _HELD_ERRNOS = {errno.EWOULDBLOCK, errno.EAGAIN}


def _try_lock(fd: int) -> None:
    """Lock byte 0 of *fd* without waiting; raises OSError when it can't."""
    if sys.platform == "win32":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def instance_lock(data_dir) -> str:
    """Take the running-copy lock for *data_dir*: "won", "held" (another copy has it) or "unguarded" (the lock
    couldn't be tried at all, e.g. a read-only folder: start anyway rather than not start)."""
    global _lock_fd
    if _lock_fd is not None:
        return "won"
    path = Path(data_dir) / LOCK_NAME
    try:
        Path(data_dir).mkdir(parents=True, exist_ok=True)
        fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)   # never truncated
    except OSError as e:
        logger.warning("Couldn't open the running-copy lock (%s); starting without it.", type(e).__name__)
        return "unguarded"
    try:
        _try_lock(fd)
    except OSError as e:
        os.close(fd)
        if e.errno in _HELD_ERRNOS:
            return "held"
        logger.warning("Couldn't take the running-copy lock (%s); starting without it.", type(e).__name__)
        return "unguarded"
    _lock_fd = fd
    return "won"


def _release() -> None:
    """Drop the lock (tests; the OS does this when the process ends)."""
    global _lock_fd
    if _lock_fd is not None:
        try:
            os.close(_lock_fd)
        finally:
            _lock_fd = None


def _request_show(data_dir) -> None:
    try:
        fd = os.open(str(Path(data_dir) / SHOW_NAME), os.O_WRONLY | os.O_CREAT, 0o600)
        os.close(fd)
    except OSError as e:
        logger.debug("Couldn't ask the running copy to show its window: %s", type(e).__name__)


def _clear_show(data_dir) -> bool:
    try:
        os.unlink(str(Path(data_dir) / SHOW_NAME))
        return True
    except OSError:              # not there (the usual case) or not removable: no request
        return False


def claim(argv, data_dir, wait: float = 10.0) -> str:
    """Before anything else loads: one running copy per data folder. Returns instance_lock()'s answer after up to
    *wait* seconds of retrying (an update's relaunch while the old copy exits). A losing normal start asks the
    running copy to show its window first; a losing start at sign-in asks nothing."""
    state = instance_lock(data_dir)
    if state == "held":
        if SIGNIN_ARG not in argv:
            _request_show(data_dir)
        deadline = time.monotonic() + max(0.0, wait)
        while state == "held" and time.monotonic() < deadline:
            time.sleep(0.5)
            state = instance_lock(data_dir)
    if state == "won":
        _clear_show(data_dir)        # an old request, or our own after the old copy exited: this copy opens anyway
    return state


def watch_show(data_dir, on_show, interval: float = 1.0) -> threading.Thread:
    """Call *on_show()* once for each show request another start leaves. Nothing else is done with the file."""
    def _loop():
        while True:
            time.sleep(interval)
            if _clear_show(data_dir):
                try:
                    on_show()
                except Exception as e:  # noqa: BLE001 — a failed show never stops the watcher
                    logger.debug("Showing the window failed: %s", type(e).__name__)
    t = threading.Thread(target=_loop, name="show-window watcher", daemon=True)
    t.start()
    return t


# ── Is there a tray? ─────────────────────────────────────────────────────────────────────────────────────────
_tray_cache: bool | None = None


def _status_notifier_host() -> bool:
    """True when something on the session bus shows AppIndicator icons (org.kde.StatusNotifierWatcher)."""
    from gi.repository import Gio, GLib  # pyright: ignore[reportMissingImports]  (Linux only)
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    reply = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                          "NameHasOwner", GLib.Variant("(s)", ("org.kde.StatusNotifierWatcher",)),
                          GLib.VariantType.new("(b)"), Gio.DBusCallFlags.NONE, 1000, None)
    return bool(reply.unpack()[0])


def _probe_tray(platform: str) -> bool:
    if platform == "win32":
        return True
    if not platform.startswith("linux"):
        return False
    try:
        import pystray
        if pystray.Icon.__module__ != "pystray._appindicator":
            return False             # GTK/XEmbed icons don't show on most current desktops: pystray can't tell
        return _status_notifier_host()
    except Exception:  # noqa: BLE001 — no pystray backend, no D-Bus, no GLib: no tray
        return False


def tray_available() -> bool:
    """Whether a tray icon will actually be shown on this computer (cached for the process)."""
    global _tray_cache
    if _tray_cache is None:
        _tray_cache = _probe_tray(sys.platform)
    return _tray_cache


# ── Ask once? ────────────────────────────────────────────────────────────────────────────────────────────────
def packaged_normal_folder() -> bool:
    """A packaged build on its normal data folder: the only copy that may write a sign-in entry (FR-SEC-005)."""
    return bool(getattr(sys, "frozen", False)) and not os.environ.get("PAWPOLLER_APPDATA_DIR", "").strip()


def is_desktop_runtime() -> bool:
    import legal
    from posting.scheduler import detect_runtime_mode
    return detect_runtime_mode() == "desktop" and not legal.hosted()


def offers() -> tuple[bool, bool]:
    """(keep running offerable, open at sign-in offerable) on this computer."""
    import config
    return tray_available(), config.startup_command() is not None


def should_ask(settings: dict) -> bool:
    """R8: once, on a packaged desktop copy on its normal data folder, after first-run set-up, while at least one
    choice can be offered and the person hasn't already got both."""
    if not (is_desktop_runtime() and packaged_normal_folder()):
        return False
    if not settings.get("setup_complete") or settings.get("bgstart_asked"):
        return False
    tray, signin = offers()
    if not (tray or signin):
        return False
    import config
    has_keep = not tray or bool(settings.get("minimize_to_tray"))
    has_signin = not signin or config.startup_entry_state() == "background"
    return not (has_keep and has_signin)   # FR-006: nothing left to offer
