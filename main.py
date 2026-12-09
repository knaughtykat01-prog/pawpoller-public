"""Unified entry point — server + poller + native desktop window.

Architecture overview
---------------------
PawPoller runs as a single process with a handful of daemon threads plus the
main thread:

  Uvicorn web server    -- serves the FastAPI dashboard
  One poller per platform -- started by polling.desktop_pollers.start_all(),
                             which is driven by the poll-cycle REGISTRY. Until
                             4.3.2 this file hand-wrote sixteen near-identical
                             poller functions and the list stopped at `ig`, so
                             e621, FurryNetwork, Furbooru and Telegram polled
                             on the server and never here.
  Telegram digest       -- periodic cross-platform stats digest
  Telegram bot listener -- responds to /poll and friends
  Posting scheduler     -- fires queued/scheduled posts
  pystray tray icon     -- system tray menu/icon

  Main thread:          -- pywebview window, the native desktop GUI wrapper

All background threads are **daemon threads** so they are killed automatically
when the main thread (pywebview) exits.  This avoids zombie processes and
means we do not need explicit shutdown signalling for the pollers or server.

Each poller thread creates its own asyncio event loop because asyncio loops
are not thread-safe.  A dedicated loop per thread lets each poller use
async/await for non-blocking HTTP calls without interfering with the others.

Usage:
    python main.py          # dev mode
    PawPoller.exe   # frozen build
"""

import copy
import functools
import logging
import socket
import sys
import threading
import time
from datetime import datetime

import uvicorn

import config
import desktop_gate
from database.db import init_db


# ── Logging ───────────────────────────────────────────────────
# Dual-output logging: stdout for dev console visibility, plus a persistent
# log file under the APPDATA (frozen) or project (dev) logs directory.

from logging.handlers import RotatingFileHandler

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        # The windowed build starts with no stdout. A handler made on None fails on every record, and once
        # --reset-password opens a console, Python prints each failure into it (4.92.4, RESETLOGERR).
        *([logging.StreamHandler(sys.stdout)] if sys.stdout else []),
        RotatingFileHandler(
            str(config.LOGS_DIR / "app.log"),
            maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8",
        ),
    ],
)
# Log times are UTC on every install (spec 016): the line format stays exactly as update.sh's
# startup-log gate expects (date time [LEVEL]); only the clock behind it is fixed.
logging.Formatter.converter = __import__('time').gmtime

# Strip credentials from every record before any handler sees it (2.193.1) —
# httpx logs full request URLs, several platforms put tokens in them. Desktop
# app.log is as exposed as the server's: users attach it to bug reports.
import log_redaction
log_redaction.install()
config.refresh_log_secrets()   # seed the secret list; config pushes on every save

logger = logging.getLogger("main")

_LINK_SCHEMES = ("http", "https", "mailto")


def _guard_external_links() -> None:
    """SEC072 (4): pywebview hands a page's new-window links to webbrowser.open, which on Windows is
    os.startfile with no scheme check (file:, search-ms:, any protocol handler). Only web and mail
    links reach the system; open_new / open_new_tab go through open, so they're covered too."""
    import urllib.parse
    import webbrowser
    if getattr(webbrowser.open, "_pp_guarded", False):
        return
    real = webbrowser.open

    def guarded(url, *a, **k):
        if urllib.parse.urlsplit(str(url)).scheme.lower() not in _LINK_SCHEMES:
            logger.warning("Blocked a link that isn't a web or mail address")
            return False
        return real(url, *a, **k)

    guarded._pp_guarded = True
    webbrowser.open = guarded


# ── 6-Hourly Telegram Digest ─────────────────────────────────
# Sends a cross-platform stats digest every 6 hours via Telegram.
# Uses its own asyncio event loop like the pollers.

def _start_digest_scheduler():
    """Run periodic Telegram digest in its own daemon thread."""
    import asyncio
    from datetime import timezone
    from polling.telegram import send_digest_report

    def _get_digest_interval() -> int:
        """Read digest interval from settings (in seconds)."""
        hours = config.get_settings().get("telegram_digest_interval_hours", 6)
        return max(int(hours), 1) * 60 * 60

    def _seconds_until_next_digest() -> float:
        """Calculate seconds until next digest is due, respecting last sent time."""
        digest_interval = _get_digest_interval()
        MIN_STARTUP_DELAY = 300         # 5 minutes minimum after startup
        last = config.get_settings().get("last_digest_sent_at")
        if last:
            try:
                last_dt = datetime.fromisoformat(last)
                if last_dt.tzinfo is None:
                    last_dt = last_dt.replace(tzinfo=timezone.utc)
                elapsed = (datetime.now(timezone.utc) - last_dt).total_seconds()
                remaining = digest_interval - elapsed
                if remaining > MIN_STARTUP_DELAY:
                    return remaining
                return MIN_STARTUP_DELAY
            except (ValueError, TypeError):
                pass
        return MIN_STARTUP_DELAY  # First ever digest — wait 5 min for pollers

    async def _run():
        initial_delay = _seconds_until_next_digest()
        logger.info("Telegram digest scheduler started (next digest in %.0f min)", initial_delay / 60)
        await asyncio.sleep(initial_delay)
        while True:
            try:
                await send_digest_report()
            except Exception as e:
                logger.error("Digest report failed: %s", e)
            await asyncio.sleep(_get_digest_interval())

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(_run())
    except Exception as e:
        logger.debug("Digest scheduler thread exiting: %s", e)  # Daemon teardown


# ── Telegram Bot Command Listener ─────────────────────────────
# Long-polls Telegram for incoming commands and dispatches them.

def _start_telegram_bot():
    """Run Telegram bot command listener in its own daemon thread."""
    import asyncio
    from polling.telegram_bot import run_bot
    from polling.golive import run_loop as run_golive   # spec 045: go-live checks share the bot's loop

    async def _both():
        await asyncio.gather(run_bot(), run_golive())

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(_both())
    except Exception as e:
        logger.debug("Telegram bot thread exiting: %s", e)  # Daemon teardown


# ── Background web server (uvicorn) ──────────────────────────
# The FastAPI dashboard is served by uvicorn in a daemon thread.
# pywebview (the native window) points its embedded browser at this
# local server, so the entire UI is just a web app rendered natively.
# Running as a daemon thread means it dies automatically when main exits.

def _start_server():
    """Run uvicorn in a daemon thread."""
    logger.info("Uvicorn thread starting...")
    try:
        # Import here (not at top-level) to avoid circular imports --
        # dashboard module may import config, and config is still
        # being initialised when top-level imports run.
        import dashboard
        from dashboard import app as dash_app
        dashboard.SIGNUP_GATES = True   # 4.67.0 (spec 033): the account + Terms gates
        uvicorn.run(
            dash_app,
            host=config.DASHBOARD_HOST,
            port=config.DASHBOARD_PORT,
            log_level="info",
        )
    except Exception as e:
        logger.error("Uvicorn failed to start: %s", e, exc_info=True)


# ── System tray (pystray) ────────────────────────────────────
# The tray icon provides a "minimize to tray" experience: when the user
# closes the window with tray mode enabled, the window hides instead of
# destroying, and the tray icon becomes visible so they can restore it.
#
# Lifecycle:
#   1. Tray icon is CREATED and its thread is STARTED during main(), but
#      it begins with visible=False (via a no-op setup callback) so the
#      icon does not appear in the system tray until the user minimises.
#   2. When the user closes the window and minimize_to_tray is on,
#      _on_closing() hides the window and sets tray visible=True.
#   3. Clicking "Show" in the tray menu restores the window and hides
#      the tray icon again.
#   4. Clicking "Quit" in the tray menu destroys both the window and the
#      tray icon, which unblocks webview.start() and lets main() exit.

_tray_icon = None   # pystray.Icon instance, set in main()
_window = None      # pywebview window instance, set in main()
_tray_always = False   # 072: connected mode keeps its tray icon (Change server… lives there)
_conn = None           # 072: desktop_agent.Connection in connected mode
_form_window = None    # 072: the Change server window, at most one
_tray_failed = False   # BGSTART: the tray icon's thread raised, so nothing may hide the window
_claim_state = None    # BGSTART: bgstart.claim()'s answer in main(); only "won" lets a sign-in start hide
_minimized = False     # BGSTART: show() doesn't bring back a minimized window; restore() would un-maximize a hidden one


def _hidden_start() -> bool:
    """BGSTART (R4, FR-SEC-008): only the sign-in entry's argument hides the window, and only once this copy holds
    the running-copy lock. With no tray, or a tray that failed, it stays hidden too (operator, 29 Nov): opening
    PawPoller again shows it (bgstart.claim/watch_show). Without the lock ("unguarded") a second start can't reach
    it and would run a second copy beside it, so the window opens (security review, implement stage)."""
    import bgstart
    return bgstart.SIGNIN_ARG in sys.argv[1:] and _claim_state == "won"


def _start_tray(icon, setup) -> threading.Thread:
    """Run the tray icon on its own thread. If it fails, closing quits (FR-SEC-007); a start at sign-in stays
    hidden, since opening PawPoller again shows it, and any other start shows its window."""
    def _run():
        global _tray_failed
        try:
            icon.run(**({"setup": setup} if setup is not None else {}))
        except Exception as e:  # noqa: BLE001
            _tray_failed = True
            if _hidden_start():
                logger.error("The tray icon couldn't start (%s). PawPoller keeps running with no window; open "
                             "PawPoller again to show it.", type(e).__name__)
            else:
                logger.error("The tray icon couldn't start (%s), so the window stays open.", type(e).__name__)
                _show_window()
    t = threading.Thread(target=_run, daemon=True, name="Tray icon")
    t.start()
    return t


def _webview_start_kwargs():
    """Base kwargs for webview.start().

    private_mode=False + a stable storage_path make the embedded browser keep its
    cookie jar between runs, under %APPDATA%\\PawPoller/webview (which survives app
    updates). pywebview defaults to private_mode=True, which drops all cookies on
    exit — so the 30-day dashboard session cookie was discarded on every restart,
    and because the app lives in the tray the only restart is an update. That made
    an update look like it logged you out (4.31.1).

    On Linux force the Qt backend (GTK+WebKit2GTK is brittle to bundle).
    The embedded browser (WebView2 / QtWebEngine) creates storage_path itself.
    """
    kw = {"private_mode": False, "storage_path": str(config.APPDATA_DIR / "webview")}
    if sys.platform.startswith("linux"):
        kw["gui"] = "qt"
    return kw


def _load_tray_image():
    """Load the tray icon image via Pillow."""
    from PIL import Image
    icon_path = config.resource_path("assets/tray_icon.png")
    try:
        return Image.open(str(icon_path))
    except Exception:
        # Fallback: procedurally generate a simple bar-chart icon if the
        # asset file is missing (e.g. during early dev or broken build)
        from PIL import ImageDraw
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.ellipse([2, 2, 62, 62], fill=(34, 37, 47, 255), outline=(108, 140, 255, 255), width=2)
        draw.rectangle([14, 38, 22, 50], fill=(108, 140, 255, 255))
        draw.rectangle([26, 28, 34, 50], fill=(108, 140, 255, 255))
        draw.rectangle([38, 18, 46, 50], fill=(108, 140, 255, 255))
        return img


def _show_window(icon=None, item=None):
    """Restore the pywebview window from tray.

    Called when the user clicks "Show" in the tray context menu (or
    double-clicks the tray icon, since Show is marked as default=True).
    """
    global _window
    if _window is not None:
        if _minimized:
            _window.restore()    # a second start brings back a minimized window too (BGSTART)
        _window.show()           # Make the hidden pywebview window visible again
    if _tray_icon is not None and not _tray_always:
        _tray_icon.visible = False  # Hide the tray icon until next minimize


def _track_minimized(w) -> None:
    """BGSTART: remember whether the window is minimized, so _show_window restores only then."""
    def _set(value):
        global _minimized
        _minimized = value
    w.events.minimized += lambda: _set(True)
    w.events.restored += lambda: _set(False)
    w.events.maximized += lambda: _set(False)


def _open_signin_helper(icon=None, item=None):
    """Tray → "Sign in for a server…" (spec 059): show the window on the desktop's helper screen."""
    _show_window()
    if _window is not None:
        try:
            _window.evaluate_js("window.SigninHelper && SigninHelper.openDesktop()")
        except Exception as e:
            logger.debug("could not open the sign-in helper: %s", e)


def _open_change_server(icon=None, item=None):
    """Tray → "Change server…" (spec 072). A local window of its own: never scripts the main
    window, whose page belongs to the server (FR-SEC-002)."""
    _open_change_server_window()


def _open_change_server_window():
    global _form_window
    conn = _conn
    if conn is None:
        return
    import webview
    with conn._form_lock:
        if _form_window is not None:
            try:
                _form_window.show()
                return
            except Exception:
                _form_window = None
        w = webview.create_window("Change server — PawPoller", html=conn.form_html(),
                                  width=560, height=680, min_size=(420, 480))
        w.expose(*conn.form_functions())     # no js_api: exact names only (072 R1)

        def _closed():
            global _form_window
            if _form_window is w:               # a late event from an older form leaves a newer one be
                _form_window = None
                conn.form_closed()
        w.events.closed += _closed
        _form_window = w


def _close_change_server_window():
    w = _form_window
    if w is not None:
        try:
            w.destroy()
        except Exception as e:
            logger.debug("closing the Change server window: %s", type(e).__name__)


def _quit_app(icon=None, item=None):
    """Full exit -- destroy window and stop tray icon.

    Stopping the tray icon ends its thread, and destroying the window
    unblocks webview.start() in main(), allowing the process to exit.
    """
    global _tray_icon, _window
    logger.info("Quit requested from tray — shutting down.")
    _close_change_server_window()
    if _tray_icon is not None:
        _tray_icon.stop()
        _tray_icon = None
    if _window is not None:
        _window.destroy()  # Unblocks webview.start() in main()


def _create_tray_icon(helper: bool = False, connected: bool = False):
    """Create the pystray system tray icon (not yet started).

    The icon is created here but NOT run -- main() starts it in a separate
    daemon thread with a no-op setup callback to keep it initially hidden.
    """
    import pystray
    from pystray import MenuItem

    image = _load_tray_image()
    menu = pystray.Menu(
        MenuItem("Show", _show_window, default=True),  # default=True: double-click action
        # 059: the standalone desktop only (a connected window shows the server's page, no helper).
        *([MenuItem("Sign in for a server…", _open_signin_helper)] if helper else []),
        *([MenuItem("Change server…", _open_change_server)] if connected else []),  # 072
        MenuItem("Quit", _quit_app),
    )
    icon = pystray.Icon("PawPoller", image, "PawPoller", menu)
    return icon


def _minimize_to_tray_enabled() -> bool:
    """Check whether 'minimize to tray' is enabled in settings.

    When disabled (default), closing the window exits the app normally.
    When enabled, closing hides to tray instead.
    """
    settings = config.get_settings()
    return settings.get("minimize_to_tray", False)


def _on_closing():
    """pywebview closing callback -- intercepts the window close event.

    pywebview calls this before destroying the window.  The return value
    controls behaviour:
      - return False: CANCEL the close, keeping the window alive (hidden).
        Used when minimize_to_tray is on -- we hide the window and show
        the tray icon instead of exiting.
      - return True: ALLOW the close, which destroys the window and
        unblocks webview.start(), letting main() proceed to shutdown.
    """
    global _tray_icon, _window
    import bgstart
    # BGSTART (FR-010): hiding needs a tray to come back from. With none (some Linux desktops), closing quits.
    if _minimize_to_tray_enabled() and bgstart.tray_available() and not _tray_failed:
        logger.info("Minimising to system tray instead of closing.")
        if _window is not None:
            _window.hide()        # Hide window but keep process running
        if _tray_icon is not None:
            _tray_icon.visible = True  # Show tray icon so user can restore
        return False  # Cancel the close -- window stays alive but hidden
    return True  # Allow normal close -- app will exit


# ── Main ──────────────────────────────────────────────────────
# Startup sequence:
#   1. Initialise the SQLite database (create tables if first run)
#   2. Launch 4 daemon threads: web server + 3 platform pollers
#   3. Launch the system tray icon in a 5th daemon thread (hidden)
#   4. Block until the uvicorn server is accepting TCP connections
#   5. Open the pywebview native window pointing at the local server
#   6. webview.start() blocks the main thread until the window is destroyed
#   7. On exit, clean up the tray icon and let daemon threads die

def _sync_settings_on_startup():
    """Pull settings from the paired server at startup, if syncing is on.

    Gated on auto_sync_enabled (default true) — the same switch as the
    background auto-sync loops. Used to be gated on credential_mode, but
    the vault went always-on in 2.101.0 and storage mode was never really
    the right proxy for "do I want my paired server's settings".
    """
    import httpx

    settings = config.get_settings()
    if not settings.get("auto_sync_enabled", True):
        logger.info("Settings sync: auto-sync disabled, skipping startup pull")
        return

    server_url = settings.get("posting_server_url", "").rstrip("/")
    api_key = settings.get("posting_server_api_key", "")
    if not server_url or not api_key:
        logger.debug("Settings sync: no server URL or API key configured, skipping")
        return
    ok, why = config.is_trusted_transport(server_url)    # SEC4889: never the key over plain http
    if not ok:
        logger.warning("Settings sync: skipped, server address refused (%s)", why)
        return

    try:
        resp = httpx.post(
            f"{server_url}/api/settings/sync",
            json={"mode": "pull"},
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=10,
        )
        if resp.status_code != 200:
            logger.warning("Settings sync pull failed: HTTP %d", resp.status_code)
            return
        data = resp.json()
        if data.get("ok") and data.get("settings"):
            pulled = data["settings"]
            config.merge_synced_settings(pulled)
            logger.info("Settings sync: pulled %d keys from server", len(pulled))
        else:
            logger.warning("Settings sync: server returned ok=false")
    except Exception as e:
        logger.warning("Settings sync: pull failed (server unreachable?): %s", e)


def _console_open(name: str, mode: str):
    return open(name, mode, encoding="utf-8", errors="replace")


def _open_reset_console(kernel32=None, frozen_windows=None) -> bool:
    """Give `--reset-password` a window on the Windows desktop build (spec 058 FR-SEC-001).

    The build has no console (pawpoller.spec console=False), so the prompts went nowhere. Always
    a NEW console: attaching to the Command Prompt that started us would share its keyboard (a
    windowed program doesn't make the shell wait), splitting the password between the two.
    Only stdout/stderr are pointed at it. stdin stays as it is: getpass reads the console
    directly only while `sys.stdin is sys.__stdin__`, and otherwise shows what's typed.
    """
    if frozen_windows is None:
        frozen_windows = sys.platform == "win32" and getattr(sys, "frozen", False)
    if not frozen_windows:
        return False
    if kernel32 is None:
        import ctypes
        kernel32 = ctypes.windll.kernel32
    if not kernel32.AllocConsole():
        return False
    sys.stdout = _console_open("CONOUT$", "w")
    sys.stderr = _console_open("CONOUT$", "w")
    return True


RESET_SHORTCUT = "Reset PawPoller password.lnk"   # installer/PawPoller.iss [Icons] makes the same one


def _repair_start_menu(exe, start_menus, run=None, tried=None):
    """Put back the Start menu's "Reset PawPoller password" on a Setup install that lacks it (4.92.4, RESETSHORTCUT).

    Updates inside the app replace the program files and never re-run the installer, so a copy installed
    before 4.88.0 never got that item, and the sign-in page's steps pointed at nothing. Made only beside
    the installer's own PawPoller shortcut, and only when that shortcut opens this copy (PowerShell reads
    its target), so a portable copy or someone who removed every item is left alone. Not keyed on Inno's
    unins000.exe: until 4.92.5 every update deleted it (UPDUNINS), so the copies this is for had none.
    The paths reach PowerShell as environment variables, never as command text.
    `tried` (SEC4924 (2)(3)): a set of "copy|menu" already asked once. A menu PowerShell can't write (an all-users
    install's), or a PawPoller item that opens another copy, is asked once, not on every launch. It also means an
    item the person deletes is not made again.
    Returns the shortcut made, or None.
    """
    from pathlib import Path
    exe = Path(exe)
    for folder in start_menus:
        folder = Path(folder)
        main_lnk, lnk = folder / "PawPoller.lnk", folder / RESET_SHORTCUT
        if not main_lnk.exists() or lnk.exists():
            continue
        if tried is not None:
            if f"{exe}|{folder}" in tried:
                continue
            tried.add(f"{exe}|{folder}")
        import os
        if run is None:
            import subprocess
            run = functools.partial(subprocess.run, creationflags=subprocess.CREATE_NO_WINDOW, cwd=str(exe.parent),
                                    capture_output=True, timeout=60, check=True)
        # By full path: a bare name is looked up in the current folder before System32. ntpath: always a
        # Windows path, so the test reads the same on the Linux image.
        import ntpath
        ps = ntpath.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "WindowsPowerShell", "v1.0",
                         "powershell.exe")
        run([ps, "-NoProfile", "-NonInteractive", "-Command",
             "$w = New-Object -ComObject WScript.Shell; if ($w.CreateShortcut($env:PP_MAIN).TargetPath -eq $env:PP_EXE) { "
             "$s = $w.CreateShortcut($env:PP_LNK); $s.TargetPath = $env:PP_EXE; "
             "$s.Arguments = '--reset-password'; $s.WorkingDirectory = $env:PP_DIR; $s.Save() }"],
            env={**os.environ, "PP_MAIN": str(main_lnk), "PP_LNK": str(lnk), "PP_EXE": str(exe),
                 "PP_DIR": str(exe.parent)})
        if lnk.exists():
            return str(lnk)
    return None


def _repair_start_menu_quietly() -> None:
    import os
    path = os.path.join(config.DATA_DIR, "start_menu_tried.txt")
    try:
        with open(path, encoding="utf-8") as f:
            tried = set(f.read().splitlines())
    except OSError:
        tried = set()
    before = set(tried)
    try:
        made = _repair_start_menu(sys.executable, [os.path.join(os.environ.get(v, ""), "Microsoft", "Windows",
                                                                "Start Menu", "Programs")
                                                   for v in ("APPDATA", "PROGRAMDATA") if os.environ.get(v)],
                                  tried=tried)
        if made:
            logger.info("Start menu: added the Reset PawPoller password item")
    except Exception as e:
        logger.warning("Start menu: couldn't add the Reset PawPoller password item: %s", e)
    if tried != before:
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write("\n".join(sorted(tried)) + "\n")
        except OSError as e:
            logger.warning("Start menu: couldn't note the try: %s", e)


def _wait_for_enter() -> None:
    """Keep the reset's window open until it has been read."""
    import msvcrt
    print("Press Enter to close.", flush=True)
    while msvcrt.getwch() not in ("\r", "\n"):
        pass


def main():
    """Entry: the update gate first, then whichever mode this install is in."""
    # Locked out of your own install? (4.34.1, PWRESET) There was no way back from a
    # forgotten dashboard password on a packaged build — the old guides pointed at a
    # function that does not exist and at a .env value that is ignored once a hash is
    # set. Checked before the update gate so it works even when an update is failing.
    # Same reasoning as the server flag: it needs a shell on this machine, and anyone
    # with that already has the vault and the database sitting in the data directory.
    if "--reset-password" in sys.argv[1:]:
        import server
        own = _open_reset_console()
        if not own and sys.platform == "win32" and getattr(sys, "frozen", False):
            raise SystemExit(1)   # no window to ask in: getpass would wait unseen
        rc = server._reset_password()
        if own:
            _wait_for_enter()
        raise SystemExit(rc)
    # BGSTART (FR-SEC-004): one running copy per data folder, decided before the update gate, the database or
    # anything else. A second start asks the running copy to show its window (a start at sign-in just exits).
    import bgstart
    global _claim_state
    _claim_state = bgstart.claim(sys.argv[1:], config.DATA_DIR)
    if _claim_state == "held":
        logger.info("PawPoller is already running on this computer, so this start exits%s.",
                    "" if bgstart.SIGNIN_ARG in sys.argv[1:] else " (the running copy was asked to show its window)")
        raise SystemExit(0)
    # FR-SEC-003: the vault key from the keyring, asked on a worker thread while the update gate runs; waited for
    # (at most 15 s) before anything reads a login.
    config.start_keyring_ask()
    try:
        import update_gate
        _gate = update_gate.run(signin=_hidden_start())   # a hidden sign-in start updates unseen
        logger.info("Startup update gate: %s", _gate)
        if str(_gate).startswith("failed:"):
            import techcentre
            techcentre.report("update", "update_gate.run", "UpdateFailed", str(_gate))
    except Exception as e:
        logger.warning("Startup update gate skipped: %s", e)
    if not config.wait_for_vault(15) and config.vault_locked():
        logger.warning("The keyring hasn't given the vault key yet; saved logins wait until it does.")
    if bgstart.packaged_normal_folder():
        try:
            config.repair_startup_entry()   # FR-SEC-001: only a broken entry, as the same kind; after the lock
        except Exception as e:  # noqa: BLE001 — never stops a start
            logger.warning("Checking the open-at-sign-in entry failed: %s", type(e).__name__)
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        threading.Thread(target=_repair_start_menu_quietly, daemon=True, name="Start menu repair").start()
    from desktop_agent import connect_target, decide_mode
    settings = config.get_settings()
    if decide_mode(sys.argv[1:], settings) == "connected":
        if config.vault_unavailable():
            # BGSTART: the server's key is in the vault. Never fall back to standalone (it would start its own
            # pollers beside the server). Locked: wait in the connected window. Unreadable (no key here will ever
            # open it): the window's Change server… takes the address and key again; saving sets the old vault aside.
            if config.vault_locked():
                logger.warning("connected mode: the saved logins are locked, so the server waits for the keyring")
                return run_connected("", "", locked=True)
            logger.warning("connected mode: the saved logins can't be read here, so Change server… asks again")
            return run_connected("", "")
        url, key = connect_target(sys.argv[1:], settings)
        if url and key:
            return run_connected(url, key)
        if url and settings.get("posting_server_api_key"):
            # 072 (FR-SEC-006): an address override the saved key doesn't belong to. Nothing is sent;
            # the window offers Change server… instead.
            logger.warning("connected mode: the address given isn't the saved one, so its key isn't sent")
            return run_connected(url, "")
        logger.warning("connected mode without a server URL/key — falling back to standalone")
    return run_standalone()


# ── 074 STANDALONEBRIDGE: the standalone window's five desktop actions ──────────────────────────────────────
# No js_api object: pywebview resolves any dotted name a page sends on one, private names included, so a script
# on a dashboard page could walk from it to the app's insides (spec 074, research R1). These five are exposed by
# name (connected mode has its own, 072). Each answers only the app's own page (R2), checks its inputs before any
# request, window or dialog (R6), and turns any failure into a fixed refusal: no error text reaches the page.
_sa_webview = None              # the webview module the window was opened with (a stand-in in tests)
_sa_window = None
_sa_url = ""
_helper_sender = None           # desktop_agent.HelperSender, set by run_standalone
_journal_lock = threading.Lock()
_journal_open = False           # one FA journal window at a time

_REFUSALS: dict = {
    "open_image_dialog": [],
    "fa_journal": {"ok": False, "message": desktop_gate.MSG_FAILED},
    "helper_signin": {"ok": False, "message": desktop_gate.MSG_FAILED},
    "helper_http_ok": {"ok": False},
    "helper_status": {"pending": 0, "message": ""},
}


class _Refused(Exception):
    def __init__(self, value):
        super().__init__("refused")
        self.value = value


def _on_own_page() -> bool:
    try:
        return _sa_window is not None and desktop_gate.own_page(_sa_window.get_current_url(), _sa_url)
    except Exception:
        return False


def _still_own(name: str) -> None:
    """Re-checked right before each effect: the page can change while a dialog or picker is open."""
    if not _on_own_page():
        raise _Refused(copy.deepcopy(_REFUSALS[name]))


def _action(fn):
    name = fn.__name__

    @functools.wraps(fn)              # expose() registers by __name__
    def action(*args):
        refusal = copy.deepcopy(_REFUSALS[name])
        try:
            # WebView2 and Qt are the backends the permission patches cover (R7: mshtml/gtk fallbacks get nothing).
            if getattr(_sa_webview, "renderer", None) not in ("edgechromium", "qtwebengine") or not _on_own_page():
                return refusal
            return fn(*args)          # a wrong number of arguments lands in the except: a plain refusal
        except _Refused as r:
            return r.value
        except Exception as e:
            logger.warning("Desktop action %s refused: %s", name, type(e).__name__)
            return refusal
    return action


@_action
def open_image_dialog():
    """The Artwork hub picks a local image by path; the path is remembered so add-from-file takes it (once)."""
    result = _sa_window.create_file_dialog(
        _sa_webview.OPEN_DIALOG, allow_multiple=False,
        file_types=("Image files (*.png;*.jpg;*.jpeg;*.gif;*.webp)", "All files (*.*)"))
    paths = [p for p in (result or ()) if isinstance(p, str)]
    _still_own("open_image_dialog")
    for p in paths:
        desktop_gate.remember_pick(p)
    return paths


def _journal_closed() -> None:
    global _journal_open
    with _journal_lock:
        _journal_open = False


@_action
def fa_journal(post_id, title, message, rating):
    """Spec 027: FA's journal page, filled in (the person does the CAPTCHA and presses Post)."""
    global _journal_open
    if not ((post_id is None or (type(post_id) is int and post_id >= 1)) and isinstance(title, str) and len(title) <= 1024
            and isinstance(message, str) and len(message) <= 65_536 and rating in ("0", "1", "2")):
        return {"ok": False, "message": desktop_gate.MSG_FAILED}
    with _journal_lock:
        if _journal_open:
            return {"ok": False, "message": desktop_gate.MSG_JOURNAL_OPEN}
        _journal_open = True
    opened = False
    try:
        from auth.fa_journal_window import open_fa_journal
        from posting import journals

        def _posted(jid, link):
            if post_id:
                journals.record_manual(post_id, "fa", jid, link)
        _still_own("fa_journal")
        res = open_fa_journal(title, message, rating, _posted, on_closed=_journal_closed)
        opened = isinstance(res, dict) and res.get("ok") is True
        if opened:
            return {"ok": True}
        msg = res.get("message") if isinstance(res, dict) else None
        return {"ok": False, "message": msg if isinstance(msg, str) else desktop_gate.MSG_FAILED}
    finally:
        if not opened:
            _journal_closed()


def _login_via_browser(platform):
    from auth.browser_login import login_via_browser
    return login_via_browser(platform, account_id=None, save=False)


class _CheckedQueue:
    """The hand-over queue, re-checking the page before anything is queued."""

    def __init__(self, q):
        self._q = q

    def add(self, kind, payload):
        _still_own("helper_signin")
        return self._q.add(kind, payload)


@_action
def helper_signin(server, code):
    """Spec 059: sign in for a server. The yes is a desktop dialog raised here, so a script can't give it."""
    import desktop_agent
    s, c = desktop_agent.check_server(server), desktop_agent.check_code(code)
    if s is None:
        return {"ok": False, "message": desktop_gate.MSG_BAD_SERVER}
    if c is None:
        return {"ok": False, "message": desktop_gate.MSG_BAD_CODE}

    def _confirm(title, text):
        answer = desktop_gate.ask("signin", title, text)
        if answer == "busy":
            raise _Refused({"ok": False, "message": desktop_gate.MSG_BUSY})
        return answer == "yes" and _on_own_page()

    def _login(platform):
        _still_own("helper_signin")
        return _login_via_browser(platform)
    return desktop_agent.helper_signin(s, c, confirm=_confirm, login_fn=_login,
                                       queue=_CheckedQueue(_helper_sender.queue))  # pyright: ignore[reportArgumentType]  (duck-typed: only .add is used)


@_action
def helper_http_ok(server, yes=True):
    """This computer's own yes to plain http for a server (SEC059). Answers only whether it worked (FR-005)."""
    import desktop_agent
    s = desktop_agent.check_server(server)
    if s is None or not isinstance(yes, bool):
        return {"ok": False}
    if yes:
        host = desktop_agent.clean_label(desktop_agent.ascii_host(s), 253)
        if desktop_gate.ask("http_ok", "Allow plain http?",
                            f"Allow sign-ins without encryption for {host}? Only say yes for a server in your "
                            f"own home.") != "yes":
            return {"ok": False}
    _still_own("helper_http_ok")
    desktop_agent.set_http_ok(s, yes)
    return {"ok": True}


@_action
def helper_status():
    return {"pending": _helper_sender.queue.pending_count(), "message": _helper_sender.last_message}


STANDALONE_ACTIONS = (open_image_dialog, fa_journal, helper_signin, helper_http_ok, helper_status)


def _desktop_confirm(title, text):
    w = _sa_window
    return w.create_confirmation_dialog(title, text) if w is not None else None


def _open_standalone_window(webview, url, hidden: bool = False):
    """The standalone window's whole setup in one place, so the tests drive what ships (074 R1, R5). *hidden*: a
    start at sign-in with a tray (BGSTART); the same hardened window, just not shown yet."""
    global _sa_webview, _sa_window, _sa_url
    desktop_gate.harden(webview)                 # before any window: transport guard + permissions
    _sa_webview, _sa_url = webview, url
    desktop_gate.set_confirm(_desktop_confirm)   # turns on the folder rule (FR-SEC-008)
    w = webview.create_window("PawPoller", url=url, width=1200, height=800, min_size=(800, 500), hidden=hidden)
    desktop_gate.mark_standalone(w, url)
    _sa_window = w
    w.expose(*STANDALONE_ACTIONS)
    return w


def run_connected(server_url: str, api_key: str, locked: bool = False):
    """A window onto the server + the local agent (SYNCTRUTH, 4.13.0).

    No init_db, no pollers, no scheduler, no Telegram bot, no auto-sync, no mirror
    watcher: everything lives on the server. This process keeps only the update gate
    (already run), the tray, the agent's write-behind queue, and the pywebview window.
    """
    global _tray_icon, _window, _conn, _tray_always
    import webview
    webview.settings["ALLOW_DOWNLOADS"] = True   # 4.71.0: moving files and backups save to Downloads
    _guard_external_links()
    desktop_gate.harden(webview)                 # 074: transport guard + permissions, before any window
    import desktop_agent

    # A desktop that just migrated from paired mode still has the old copy on disk (4.14.0).
    desktop_agent.retire_local_database(config.DATA_DIR)
    settings = config.get_settings()
    queue = desktop_agent.Queue()
    agent = desktop_agent.Agent(server_url, api_key, queue=queue) if (api_key and not locked) else None

    def _load_url(u):
        if _window is not None:
            _window.load_url(u)

    def _load_html(h):
        if _window is not None:
            _window.load_html(h)

    def _wait_loaded():
        if _window is not None:
            _window.events.loaded.wait(3)

    # 072: the saved address, not an override, is what the form names as "now".
    current = server_url if api_key else (settings.get("posting_server_url") or "")
    _conn = desktop_agent.Connection(
        agent, queue=queue, current_url=current, saved_key=settings.get("posting_server_api_key") or "",
        load_url=_load_url, load_html=_load_html, wait_loaded=_wait_loaded,
        open_form=_open_change_server_window, close_form=_close_change_server_window)
    if agent is not None:
        agent.start()
        logger.info("Connected mode: window onto the server (agent queue: %d pending)", queue.pending_count())
    else:
        logger.info("Connected mode: no key for this address, so nothing is sent until Change server…")

    _tray_always = True
    _tray_icon = _create_tray_icon(connected=True)
    _start_tray(_tray_icon, None)   # default setup: visible

    # 072 R1: no js_api. pywebview resolves any dotted attribute path a page sends on a js_api
    # object, so a server page could walk from it to the key; exposed names are looked up exactly.
    kwargs: dict = dict(width=1200, height=800, min_size=(800, 500), hidden=_hidden_start())
    if locked:
        _window = webview.create_window("PawPoller", html=_conn.locked_html(), **kwargs)
        threading.Thread(target=_open_server_once_unlocked, args=(_conn,), daemon=True,
                         name="Wait for the keyring").start()
    elif agent is None:
        _window = webview.create_window("PawPoller", html=_conn.unbound_html(), **kwargs)
    elif agent.server_reachable():
        _window = webview.create_window("PawPoller", url=server_url, **kwargs)
    else:
        _window = webview.create_window("PawPoller", html=_conn.offline_html(), **kwargs)
        agent.when_reachable(lambda: _conn.reach_callback(agent))
    _window.expose(*_conn.main_functions())
    _window.events.closing += _on_closing
    _window.events.closed += _close_change_server_window
    _track_minimized(_window)
    import bgstart
    bgstart.watch_show(config.DATA_DIR, _show_window)   # a second start asks this copy to show its window
    webview.start(**_webview_start_kwargs())
    if _tray_icon is not None:
        _tray_icon.stop()
    if _conn.agent is not None:
        _conn.agent.stop()
    logger.info("Window closed — shutting down (connected).")


def _open_server_once_unlocked(conn, interval: float = 30.0, sleep=time.sleep) -> None:
    """BGSTART: a connected desktop that started locked re-reads every *interval* seconds; once the vault opens,
    the address and key are worked out again (an override address never gets the saved key) and the server opens."""
    from desktop_agent import connect_target
    while True:
        sleep(interval)
        fresh, unavailable = config._get_settings_state()
        if unavailable and config.vault_locked():
            continue
        # Opened: work the target out again. Unreadable (the keyring answered, nothing opens it): no address or
        # key, so the window offers Change server… instead of waiting for ever.
        url, key = connect_target(sys.argv[1:], fresh) if not unavailable else ("", "")
        logger.info("The vault %s: connected mode stops waiting.", "opened" if not unavailable else "can't be read")
        conn.unlocked(url, key)
        return


def _start_local_polling(setup_mode: str) -> None:
    # One thread per platform in the poll-cycle registry (4.3.2). The
    # sixteen hand-written starts this replaced stopped at `ig`; the count
    # in this log line was hard-coded at 11 and had been wrong for longer.
    from polling.desktop_pollers import start_all
    started = start_all()
    logger.info("Polling owner: local desktop (mode=%s) — started %d poller threads: %s",
                setup_mode, len(started), ", ".join(started))

    logger.info("Starting Telegram digest scheduler...")
    digest_thread = threading.Thread(target=_start_digest_scheduler, daemon=True)
    digest_thread.start()


def _poll_once_unlocked(interval: float = 30.0, sleep=time.sleep) -> None:
    """BGSTART: an older install with no saved mode is told apart by a key in the vault. Started locked, it waits
    for the vault, then polls only if it turns out to be standalone (never beside its server)."""
    while True:
        sleep(interval)
        _s, unavailable = config._get_settings_state()
        if not unavailable:
            if config.get_polling_owner("desktop") == "local":
                _start_local_polling("(inferred, after the vault opened)")
            return


def run_standalone():
    global _tray_icon, _window, _helper_sender

    # --- Step 0: Update before anything loads (4.9.0) --- (now in main(); kept as a no-op marker)
    # Packaged builds only, timeboxed, fails open. When a newer release exists
    # this downloads it under a small splash, applies it and exits so the swap
    # script relaunches the new build — the window the user sees is the new
    # version, never "get in, then restart". SystemExit passes straight through
    # the except below on purpose.
    # --- Step 1: Database initialisation ---
    logger.info("Initialising database...")
    init_db()  # Creates tables/schema if the DB file does not exist yet
    # Posts cut off by the last shutdown show as "not sent" in the bell (055).
    from posting.manager import mark_restart_leftovers
    mark_restart_leftovers()
    # Cleaned picture copies a crash left behind (spec 071); never stops start-up.
    try:
        from posting import metadata_strip
        metadata_strip.sweep_stale()
    except Exception:  # noqa: BLE001
        pass

    # --- Step 1b: Sync settings from server (cloud mode) ---
    _sync_settings_on_startup()

    # --- Step 1c: Start the recurring background pull thread so settings
    # changed on another device flow back into this desktop install
    # without requiring a restart.
    try:
        import auto_sync
        auto_sync.start_pull_thread()
        logger.info("Auto-sync pull thread started (every %ds)",
                    auto_sync.AUTO_SYNC_PULL_INTERVAL_SECONDS)
    except Exception as e:
        logger.warning("Auto-sync pull thread failed to start: %s", e)

    # --- Step 2: Launch daemon threads ---
    # All threads are daemon=True so they terminate automatically when
    # the main thread (pywebview) exits.  No explicit shutdown is needed.

    logger.info("Starting web server on http://%s:%d", config.DASHBOARD_HOST, config.DASHBOARD_PORT)
    server_thread = threading.Thread(target=_start_server, daemon=True)
    server_thread.start()

    # --- Polling ownership gate ---
    # If this desktop install is paired with a remote server, the server
    # owns the poll loop. Starting our own pollers would duplicate every
    # request and double-fire "all polls complete" notifications.
    polling_owner = config.get_polling_owner("desktop")
    _saved_mode = config.get_settings().get("setup_mode")
    setup_mode = _saved_mode or "(inferred)"
    if polling_owner == "local":
        _start_local_polling(setup_mode)
    elif not _saved_mode and config.vault_unavailable():
        logger.info("Polling owner: unknown until the vault opens (no saved mode) — waiting before polling")
        threading.Thread(target=_poll_once_unlocked, daemon=True, name="Poll once unlocked").start()
    else:
        logger.info("Polling owner: remote server (mode=%s) — local pollers + digest skipped",
                    setup_mode)

    # The Telegram bot, posting scheduler, and uvicorn server run regardless
    # of polling ownership. The bot listens for /poll commands the user might
    # send manually, and posting is a desktop-side action even when paired.
    logger.info("Starting Telegram bot command listener...")
    bot_thread = threading.Thread(target=_start_telegram_bot, daemon=True)
    bot_thread.start()

    logger.info("Starting posting scheduler...")
    from posting.scheduler import start_posting_scheduler
    posting_thread = threading.Thread(target=start_posting_scheduler, daemon=True, name="Posting scheduler")
    posting_thread.start()

    # Auto-backup (gap G7) — runs regardless of polling ownership; the local
    # instance's own data (DB + settings + media) is worth protecting even when
    # paired. Self-throttles on the enabled flag + last_auto_backup_at.
    logger.info("Starting auto-backup scheduler...")
    from routes.backup_api import run_auto_backup_scheduler
    autobackup_thread = threading.Thread(target=run_auto_backup_scheduler, daemon=True, name="Auto-backup")
    autobackup_thread.start()

    # Trello board mirror (spec 006): a read thread and an outbox (write) thread.
    # Both self-gate on credentials and on THIS instance owning the connection --
    # two instances each driving Trello from their own mirror would fight over
    # every field. Must match server.py's thread table (the 4.36.1 lesson).
    logger.info("Starting Trello mirror...")
    from polling.trello_mirror import run_trello_mirror, run_trello_outbox
    for _name, _target in (("Trello mirror", run_trello_mirror),
                           ("Trello outbox", run_trello_outbox)):
        threading.Thread(target=_target, daemon=True, name=_name).start()

    # --- Step 3: System tray icon (hidden, unless this is a start at sign-in) ---
    _tray_icon = _create_tray_icon(helper=True)
    # pystray's default setup callback sets visible=True. A normal start passes a no-op so the icon stays
    # HIDDEN until minimise-to-tray (_on_closing). BGSTART: a start at sign-in opens to the tray, so its icon is
    # the only thing shown (where there is a tray; with none it runs with nothing shown).
    import bgstart
    if _hidden_start() and bgstart.tray_available():
        _start_tray(_tray_icon, lambda icon: setattr(icon, "visible", True))
    else:
        _start_tray(_tray_icon, lambda icon: None)
    logger.info("System tray icon ready.")

    # --- Step 4: Wait for the server to accept connections ---
    # The uvicorn server runs in a daemon thread and takes a moment to bind
    # the port.  We poll with TCP connect attempts (socket handshake only,
    # no HTTP request) until the port is open, or the wait below gives up.
    # This prevents pywebview from opening a window to a server that is
    # not yet ready, which would show a blank or error page.
    url = f"http://{config.DASHBOARD_HOST}:{config.DASHBOARD_PORT}"
    logger.info("Waiting for server at %s:%d ...", config.DASHBOARD_HOST, config.DASHBOARD_PORT)
    # 4.34.1 (LOGSWEEP): a tester's log had this time out TWICE — "SERVER DID NOT START
    # within 15s after 13 attempts!" — and then start fine. Three things were wrong.
    #
    # 1. **13 attempts, not 75.** The 200ms sleep suggests the loop polls ~75 times in
    #    15s; it does not. A refused connection is instant, but on a machine where the
    #    port is not yet bound the connect BLOCKS, so each attempt costs up to its 1.0s
    #    timeout. 15s bought thirteen tries. The timeout is now 0.35s, so the deadline
    #    means roughly what it reads as.
    # 2. **15s is not long enough for a cold start.** Before the port binds, boot reads
    #    ~20 schema files, runs the migration chain and opens the vault — on a slow disk
    #    that is most of the budget on its own.
    # 3. **The failure was the wrong shape.** Exiting because the server is SLOW kills a
    #    working app; exiting because the server thread DIED is correct and should be
    #    immediate rather than after a fixed wait. Those are now told apart.
    started = time.time()
    deadline = started + 60
    attempts = 0
    ready = False
    while time.time() < deadline:
        attempts += 1
        try:
            # A successful TCP connection means uvicorn is listening
            with socket.create_connection((config.DASHBOARD_HOST, config.DASHBOARD_PORT),
                                          timeout=0.35):
                logger.info("Server ready after %d attempts (%.1fs)",
                            attempts, time.time() - started)
                ready = True
                break
        except OSError as e:
            # The thread dying is the REAL failure, and waiting out the deadline for it
            # only delays a message the user needs now.
            if not server_thread.is_alive():
                logger.error("The server thread stopped before the port opened "
                             "(after %.1fs, %d attempts): %s",
                             time.time() - started, attempts, e)
                sys.exit(1)
            if attempts % 10 == 0:
                logger.info("Still waiting for server... attempt %d, %.1fs elapsed (%s)",
                            attempts, time.time() - started, e)
            time.sleep(0.2)
    if not ready:
        logger.error("SERVER DID NOT START within %ds (%d attempts). Server thread "
                     "alive: %s", int(deadline - started), attempts,
                     server_thread.is_alive())
        sys.exit(1)

    # --- Step 5: Open the native desktop window ---
    # pywebview creates a native OS window with an embedded browser that
    # loads the local dashboard URL.  This gives PawPoller the look and
    # feel of a native desktop app while the UI is actually a web app.
    import webview
    webview.settings["ALLOW_DOWNLOADS"] = True   # 4.71.0: moving files and backups save to Downloads
    _guard_external_links()

    import desktop_agent as _da
    _helper_sender = _da.HelperSender()
    _helper_sender.start()

    hidden = _hidden_start()
    logger.info("Opening native window at %s%s", url, " (hidden: started at sign-in)" if hidden else "")
    _window = _open_standalone_window(webview, url, hidden)   # 074: five named actions, no js_api object
    import bgstart
    bgstart.watch_show(config.DATA_DIR, _show_window)   # a second start asks this copy to show its window

    # Register the closing callback so we can intercept the close event
    # and redirect to tray instead of exiting (when that setting is on).
    # pywebview uses += to add event handlers (observer pattern).
    _window.events.closing += _on_closing
    _track_minimized(_window)

    # --- Step 6: Block until the window is destroyed ---
    # webview.start() runs the native event loop on the main thread.
    # It blocks here until the window is DESTROYED (not just hidden).
    # When minimize-to-tray is active, _on_closing returns False to
    # prevent destruction, so this only unblocks on a true exit.
    #
    # On Linux force the Qt backend explicitly. pywebview's default
    # GTK backend needs PyGObject + WebKit2GTK system bindings that
    # are brittle to bundle via PyInstaller (and AppImage); Qt with
    # QtWebEngine is pip-installable, ships its own native libs, and
    # bundles cleanly. Windows and macOS use their native backend.
    webview.start(**_webview_start_kwargs())

    # --- Step 7: Cleanup ---
    # Stop the tray icon thread if it is still running (e.g. the user
    # closed the window normally without going through tray "Quit").
    if _tray_icon is not None:
        _tray_icon.stop()

    # All daemon threads die automatically now that the main thread is exiting.
    logger.info("Window closed — shutting down.")


if __name__ == "__main__":
    main()
