"""Self-contained update module for checking and applying updates from GitHub releases."""

from __future__ import annotations
import logging
import os
import sys
import tempfile
import zipfile
from pathlib import Path

import httpx

from config import APP_VERSION
import config

logger = logging.getLogger(__name__)
# Set to "owner/repo" (e.g. "user/PawPoller") to enable update checks.
# Left empty to disable update checks.
#
# ⚠ This must be a PUBLIC repo. The check is unauthenticated, so a private repo
# answers 404 — and the 404 is swallowed as "no releases available", meaning
# every user is silently told they are up to date forever. It pointed at the
# private development repo until the public distribution existed.
GITHUB_REPO = "knaughtykat01-prog/pawpoller-public"

# UPDALLOW (4.40.1): the ONLY place an update may come from. The old check was
# "any github.com / *.githubusercontent.com URL", and anyone can host a file
# there (github.com/<anyone>/<repo>/releases/download/..., codeload, raw) — so it
# checked the host, not the publisher. Pinned to this repo's release assets.
OFFICIAL_ASSET_PREFIX = f"https://github.com/{GITHUB_REPO}/releases/download/"


def is_official_asset(url: str) -> bool:
    """True only for a release asset of GITHUB_REPO. No '..' (a path that
    normalises out of the prefix), no percent-escapes (an encoded '..'), no
    query or fragment. Release asset names never need any of those."""
    if not isinstance(url, str) or not url.startswith(OFFICIAL_ASSET_PREFIX):
        return False
    from urllib.parse import urlparse
    p = urlparse(url)
    return (p.scheme == "https" and p.hostname == "github.com"
            and ".." not in p.path and "%" not in p.path
            and not p.query and not p.fragment)


# What the last check found, for the notification bell (4.45.4, routes/api.py
# get_notifications). The bell polls every minute and GitHub allows 60 unauthenticated
# calls an hour, so it reads this instead of asking. {"latest", "seen_at"} while a newer
# release is out; empty otherwise. seen_at is when THIS process first saw that version.
LATEST: dict = {}


def _remember(latest: str, available: bool) -> None:
    if not available:
        LATEST.clear()
    elif LATEST.get("latest") != latest:
        from datetime import datetime, timezone
        LATEST.clear()
        LATEST.update(latest=latest, seen_at=datetime.now(timezone.utc).isoformat())


# The last answer and when it may be asked again. GitHub gives 60 anonymous calls
# an hour PER IP, and every hosted seat on one box shares that IP: a seat's page
# load fired four checks in the same second and they all came back 403 "rate limit
# exceeded". A good answer is reused for CHECK_TTL; a refusal waits out GitHub's
# own reset time (X-RateLimit-Reset) instead of spending more of the budget.
CHECK_TTL = 900.0
_CACHE: dict = {}   # {"info": dict, "until": epoch seconds}


def check_for_update() -> dict:
    """Check GitHub releases for a newer version (cached; see CHECK_TTL).

    Returns dict with keys: available, current, latest, download_url, release_notes
    """
    import time
    now = time.time()
    if _CACHE and now < _CACHE["until"]:
        return dict(_CACHE["info"])
    info = _check_github()
    if "error" not in info:
        _CACHE.update(info=info, until=now + CHECK_TTL)
    elif info.get("retry_at"):
        _CACHE.update(info=info, until=min(info["retry_at"], now + 3600))
    return dict(info)


def _check_github() -> dict:
    """One real call to GitHub's /releases/latest."""
    # Early exit when no repo is configured — returns a "no update" response
    # so callers don't need to know whether update checking is enabled.
    if not GITHUB_REPO:
        return {"available": False, "current": APP_VERSION, "latest": APP_VERSION, "download_url": None, "release_notes": ""}

    try:
        # GitHub Releases API — the /releases/latest endpoint returns the most
        # recent non-prerelease, non-draft release. No token: the repo is public,
        # and a stored `github_pat` has no business travelling with an update
        # check (4.40.2 — it used to be sent here and on the download).
        headers = {"Accept": "application/vnd.github+json"}

        with httpx.Client(timeout=15.0) as client:
            resp = client.get(
                f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest",
                headers=headers,
            )
            # 404 from /releases/latest is the legitimate "this repo has no
            # published releases yet" case — log it once at INFO and return a
            # clean no-update response. WARN-logging it on every dashboard
            # load (BUG-009 in 2.14.6) flooded server.log with noise during
            # the window between code release and tag publication.
            if resp.status_code == 404:
                if not getattr(check_for_update, "_logged_no_releases", False):
                    logger.info(
                        "GitHub repo %s has no published releases yet — "
                        "update checks will keep returning no-update.",
                        GITHUB_REPO,
                    )
                    check_for_update._logged_no_releases = True  # type: ignore[attr-defined]
                return {
                    "available": False,
                    "current": APP_VERSION,
                    "latest": APP_VERSION,
                    "download_url": None,
                    "release_notes": "",
                }
            if resp.status_code in (403, 429) and resp.headers.get("x-ratelimit-remaining") == "0":
                reset = resp.headers.get("x-ratelimit-reset", "")
                logger.warning("Update check: GitHub's hourly limit for this IP is used up; "
                               "not asking again until it resets")
                return {"available": False, "current": APP_VERSION, "latest": APP_VERSION,
                        "download_url": None, "error": "GitHub rate limit",
                        "retry_at": float(reset) if reset.isdigit() else 0}
            resp.raise_for_status()
            data = resp.json()

        # Strip leading "v" prefix (e.g. "v1.2.0" -> "1.2.0") so both sides
        # are plain numeric semver strings for comparison.
        latest_tag = data.get("tag_name", "").lstrip("v")
        current = APP_VERSION.lstrip("v")

        # Semantic version comparison — splits on "." and compares tuples
        # numerically (see _version_newer below).
        available = _version_newer(latest_tag, current)

        # Pick the right release asset for this OS. Each tagged release
        # attaches the Windows zip, the Windows installer .exe, and the
        # Linux AppImage. The auto-updater here prefers the *upgradable*
        # asset for the current OS (zip on Windows since it slot-replaces
        # the install dir; AppImage on Linux since it replaces in place).
        # The Windows .exe installer ships for fresh installs and shows
        # up on the website, but isn't what the in-app updater pulls.
        download_url = _pick_update_asset(data.get("assets", []))
        _remember(latest_tag, available)

        return {
            "available": available,
            "current": APP_VERSION,
            "latest": latest_tag or APP_VERSION,
            "download_url": download_url,
            "release_notes": data.get("body", ""),
        }
    except Exception as e:
        logger.warning("Update check failed: %s", e)
        return {"available": False, "current": APP_VERSION, "latest": APP_VERSION, "download_url": None, "error": str(e)}


def _expected_sha256(download_url: str, client) -> str:
    """The published checksum for an asset: ``<asset>.sha256`` beside it in the
    same release (CI writes one per desktop asset since 4.40.2, as it already did
    for the server packages). No checksum -> no update: fail closed."""
    import re as _re
    sha_url = download_url + ".sha256"
    if not is_official_asset(sha_url):
        raise ValueError("Refusing a checksum from outside the official releases")
    resp = client.get(sha_url)
    if resp.status_code == 404:
        raise RuntimeError("This release has no checksum, so it can't be verified. "
                           "Download it from the Releases page instead.")
    resp.raise_for_status()
    m = _re.search(r"\b([0-9a-fA-F]{64})\b", resp.text)
    if not m:
        raise RuntimeError("The release's checksum file is unreadable")
    return m.group(1).lower()


def download_update(download_url: str) -> Path:
    """Download the update asset to a temp dir. Returns path to downloaded file.

    Verified against the release's published SHA-256 before it is returned —
    a download that does not match is deleted and raises (4.40.2).

    The asset shape differs by OS — a .zip on Windows, an .AppImage on
    Linux. The downloaded filename uses the URL's basename so the
    extension is preserved (apply_update branches on sys.platform, not
    on filename, but a sensible name helps log triage).
    """
    # Defence in depth: the route already derives the URL itself (UPDALLOW).
    if not is_official_asset(download_url):
        raise ValueError("Refusing to download an update from outside the official releases")
    temp_dir = Path(tempfile.mkdtemp(prefix="iba_update_"))
    # Best-effort filename from URL; fall back to "update.bin" for opaque URLs.
    from urllib.parse import urlparse
    url_name = Path(urlparse(download_url).path).name or "update.bin"
    zip_path = temp_dir / url_name

    # No Authorization header: public repo (see check_for_update).
    headers = {"Accept": "application/octet-stream"}
    import hashlib
    digest = hashlib.sha256()

    # Streaming download pattern — instead of loading the entire ZIP into memory
    # (which could be tens of MB), we stream it in 8KB chunks and write directly
    # to disk. follow_redirects=True is needed because GitHub asset URLs redirect
    # through their CDN. The generous 120s timeout accommodates slow connections.
    try:
        with httpx.Client(timeout=120.0, follow_redirects=True) as client:
            expected = _expected_sha256(download_url, client)
            with client.stream("GET", download_url, headers=headers) as resp:
                resp.raise_for_status()
                with open(zip_path, "wb") as f:
                    for chunk in resp.iter_bytes(chunk_size=8192):
                        digest.update(chunk)
                        f.write(chunk)
        if digest.hexdigest() != expected:
            raise RuntimeError(f"Checksum mismatch for {url_name}: the download is not the published "
                               "release. Nothing was installed.")
    except Exception:
        # Clean up temp directory on download failure
        import shutil
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise

    logger.info("Update downloaded to %s", zip_path)
    return zip_path


def _resolve_source_dir(extract_dir: Path, exe_name: str) -> Path:
    """The tree that robocopy /MIR should mirror onto the install dir.

    Must be the folder that directly holds ``exe_name`` (+ ``_internal/``). A
    release zip may wrap those in ONE top-level folder (the PyInstaller onedir
    name, e.g. ``PawPoller/``); a flat zip has them at the root. Descend into a
    lone wrapper dir so the mirror lands ON the install dir instead of nesting the
    build under ``app_dir\\PawPoller\\`` while /MIR purges the real ``_internal`` —
    the corruption that shipped a schema.sql-less install in ≤2.162.0.

    Raises if the resolved tree has no executable — better to abort than let /MIR
    purge a working install from a malformed payload.
    """
    source = extract_dir
    entries = list(extract_dir.iterdir())
    if len(entries) == 1 and entries[0].is_dir():
        source = entries[0]
    if not (source / exe_name).is_file():
        raise RuntimeError(
            f"Update payload missing {exe_name} at its root ({source}); "
            f"aborting to avoid corrupting the install.")
    if not (source / "_internal").is_dir():     # UPDMIRSCOPE: the mirror is of _internal; a new exe alone breaks it
        raise RuntimeError(
            f"Update payload missing _internal beside {exe_name} ({source}); "
            f"aborting to avoid corrupting the install.")
    return source


# Seconds the update .bat waits before mirroring the new build in — long enough
# for this process to exit and release the lock on its own .exe/DLLs. The caller
# (routes/api.py::apply_update) schedules os._exit shortly after it responds, so
# 5s leaves a comfortable margin. robocopy /MIR against a still-locked exe only
# partial-copies (new _internal, stale exe) — the 3.0.0 incident.
_UPDATE_EXIT_GRACE_SECONDS = 5


# UPDTIMEOUTPATH: by full path. On a PATH with Git's tools ahead of System32, a bare `timeout` is GNU's, which fails
# at once, and robocopy then meets the still-running exe (the 3.0.0 incident). cmd expands %SystemRoot% as it runs.
BAT_WAIT = r'"%SystemRoot%\System32\timeout.exe" /t {} /nobreak > nul'


def bat_path(p) -> str:
    """A path for a .bat line: cmd expands `%NAME%` even inside quotes, and `%` is legal in a folder name (SEC096 (3))."""
    return str(p).replace("%", "%%")


def _build_update_bat(source_dir, app_dir, exe_name: str, signin: bool = False) -> str:
    """The self-update batch script (Windows). The running .exe can't overwrite
    itself, so this detached script:
      1. `timeout` — waits _UPDATE_EXIT_GRACE_SECONDS for this process to exit
         and release the file locks on its own .exe and DLLs.
      2. `robocopy /MIR` of `_internal` only — PawPoller's own folder is made identical to the release (files
         a release dropped are purged there). UPDMIRSCOPE (4.93.0): it used to /MIR the whole install folder,
         and the zip is flat, so a copy unzipped straight into a busy folder (Downloads) had every other file
         there deleted by its first update.
      3. A plain copy of the rest of the release (`PawPoller.exe`; `/E` for any other folder a release adds):
         nothing is deleted. `/XD data logs` — SAFETY: never touches the user's database/config/logs. A Setup
         copy's Inno uninstaller (`unins000.*`, not in the zip) is left alone because nothing is mirrored
         there any more (UPDUNINS, 4.92.5).
      4. `start` — relaunches the updated .exe (with `--signin-start` after a start at sign-in: BGSTART, so the
         new build opens unseen too).
      5. `del "%~f0"` — the script deletes itself.
    /R:2 /W:2 bounds robocopy's retries (its default is /R:1000000 /W:30, which
    would hang the updater forever on a single AV-locked file)."""
    source_dir, app_dir, exe_name = bat_path(source_dir), bat_path(app_dir), bat_path(exe_name)
    return f"""@echo off
{BAT_WAIT.format(_UPDATE_EXIT_GRACE_SECONDS)}
robocopy "{source_dir}\\_internal" "{app_dir}\\_internal" /MIR /R:2 /W:2 /NP
robocopy "{source_dir}" "{app_dir}" /E /XD _internal data logs /R:2 /W:2 /NP
start "" "{app_dir}\\{exe_name}"{" " + config.SIGNIN_ARG if signin else ""}
del "%~f0"
"""


def self_update_blocker(app_dir: Path | None = None) -> str | None:
    """Why this Windows copy must not replace its own files, in words for the person, or None (4.93.0).

    The update replaces PawPoller's files in its folder (before 4.93.0 it mirrored the whole folder, which
    deleted whatever else was in it; now only `_internal` is mirrored, UPDMIRSCOPE). Still refused:
      - DRIVEROOTUPD: at a drive root (`E:\\`) that is the drive's other files. Today the line happens to fail
        (robocopy reads `"E:\\"` as an escaped quote, exit 16), so don't "fix" the quoting: refuse here.
      - ALLUSERSUPD: an all-users copy lives in Program Files, which the person can't write. robocopy then gets
        "Access is denied", changes nothing, still exits 0, and the old version relaunches as if updated.
    With no `app_dir`, it checks the running copy, and only on frozen Windows (elsewhere this doesn't apply)."""
    if app_dir is None:
        if sys.platform != "win32" or not getattr(sys, "frozen", False):
            return None
        app_dir = Path(sys.executable).parent
    app_dir = Path(app_dir)
    if app_dir.parent == app_dir:
        return (f"PawPoller is at the top of a drive ({app_dir}), and an update replaces everything in its folder, "
                "so it would delete that drive's other files. Move PawPoller into a folder of its own, then update.")
    probe = app_dir / f".pp_update_probe_{os.getpid()}"
    try:
        probe.write_bytes(b"")
        probe.unlink()
    except OSError:
        return ("PawPoller can't change its own files here (it was probably installed for all users), so it "
                "can't update itself. Get the latest Setup from https://pawpoller.com/download and run it: "
                "your data is kept.")
    return None


def apply_update(zip_path: Path, signin: bool = False) -> None:
    """Apply the downloaded update.

    Windows: extract the zip + write a batch script that mirrors the
    extracted tree into the install dir and restarts.
    Linux: hand off to _apply_update_linux (in-place AppImage replace).
    *signin* (BGSTART): this is a start at sign-in, so the script runs with its console hidden and relaunches the
    new build with ``--signin-start``.
    """
    # Auto-update only works in frozen (PyInstaller) builds because:
    # 1. In dev, files are spread across source directories and venvs — robocopy
    #    would clobber the dev environment.
    # 2. sys.executable points to the .exe in frozen builds, but to the Python
    #    interpreter in dev — so the restart command would be wrong.
    # 3. Developers should update via git pull, not self-update.
    if not getattr(sys, "frozen", False):
        raise RuntimeError("Auto-update is only supported in frozen builds")

    # Linux: the "zip_path" is actually the AppImage file (download_update
    # writes whatever the asset is — see _pick_update_asset).
    if sys.platform.startswith("linux"):
        _apply_update_linux(zip_path, signin)
        return

    app_dir = Path(sys.executable).parent
    reason = self_update_blocker(app_dir)
    if reason:
        raise RuntimeError(reason)

    # Extract the downloaded ZIP into a sibling "extracted" folder inside temp.
    # Validate all paths before extraction to prevent Zip Slip attacks
    # (malicious entries with "../" that write outside the target directory).
    extract_dir = zip_path.parent / "extracted"
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.namelist():
            member_path = (extract_dir / member).resolve()
            if not str(member_path).startswith(str(extract_dir.resolve())):
                raise RuntimeError(f"Zip Slip detected: {member} escapes extract directory")
        zf.extractall(extract_dir)

    exe_name = Path(sys.executable).name

    source_dir = _resolve_source_dir(extract_dir, exe_name)

    bat_path = zip_path.parent / "_update.bat"
    bat_path.write_text(_build_update_bat(source_dir, app_dir, exe_name, signin), encoding="utf-8")
    logger.info("Update script written to %s", bat_path)

    # os.startfile launches the .bat asynchronously (detached from this process).
    # The .bat waits _UPDATE_EXIT_GRACE_SECONDS, so the CALLER MUST exit the app
    # within that window to release the lock on its own .exe/DLLs — otherwise
    # robocopy hits the running, locked exe and only partial-copies (the 3.0.0
    # in-app-update incident). routes/api.py::apply_update schedules that exit.
    # BGSTART: hidden (0 = SW_HIDE) after a start at sign-in. Still a console, just not shown, so `timeout` waits
    # as before (a CREATE_NO_WINDOW or detached launch was not tried: no console input can end the wait early).
    os.startfile(str(bat_path), show_cmd=0 if signin else 1)   # 1 = SW_SHOWNORMAL, os.startfile's default


def spawn_relauncher() -> None:
    """Restart this app WITHOUT changing any files (3.18.0).

    The mirror stages its database snapshot as `pawpoller.db.pending` and
    `init_db()` applies it on the way up, because SQLite cannot be replaced
    under a live app on Windows. That constraint is real and stays — but until
    now it surfaced to the user as an instruction ("pull, quit, relaunch")
    rather than a button.

    This is `apply_update`'s relaunch shorn of the update: no zip, no robocopy,
    no file replacement — just wait for this process to die and start it again.
    It lives HERE, beside `_build_update_bat` and `_apply_update_linux`, because
    this module is already where "how to relaunch this app on this platform"
    is written down, and a second copy elsewhere is how the two drift.

    The CALLER must exit within the grace window; the helper only waits.
    """
    if not getattr(sys, "frozen", False):
        # In dev, sys.executable is the interpreter, so "start it again" would
        # launch a bare Python REPL and the app would simply be gone.
        raise RuntimeError("Restart is only supported in frozen builds")

    exe = Path(sys.executable)
    if sys.platform.startswith("linux"):
        # shlex.quote for the same reason `_apply_update_linux` does it below:
        # the install path is the user's choice and may legally contain quotes,
        # backticks or `$`. Inside a bash double-quoted string `$(…)`, backticks
        # and `$VAR` still expand, so an unquoted path is executed rather than
        # run. This function was written as that one's relaunch half and had
        # dropped the hardening — diverging silently from a convention the file
        # documents is how the next author concludes it was never needed.
        import shlex
        # An AppImage runs from a READ-ONLY squashfs mount (4.34.1, RESTARTAPPIMG).
        # `build-appimage.sh`'s AppRun execs `${HERE}/usr/bin/PawPoller/PawPoller`, so
        # `sys.executable` — and therefore `exe.parent` — is inside the mount, and
        # writing the relaunch script there raised OSError: Read-only file system. The
        # Restart button simply could not work on a Linux AppImage.
        #
        # Two things have to change together. `$APPIMAGE` is the path to the .AppImage
        # FILE, which is what must be re-executed — relaunching the inner binary would
        # start it outside its own mount, without the runtime that put it there. And the
        # script goes somewhere writable, since the install directory is not.
        _appimage = config.appimage_path()   # BGSTART (R10): never an $APPIMAGE inherited from another app
        _target = Path(_appimage) if _appimage else exe
        _dir = exe.parent
        if _appimage or not os.access(_dir, os.W_OK):
            # ⚠ NOT the shared temp dir (4.34.4). This script is written, chmod'd
            # 0755 and executed, and /tmp/_relaunch.sh is a predictable name any
            # local user can pre-create as a symlink — write_text follows one, so
            # we would overwrite and mark executable whatever it points at.
            # fs.protected_symlinks defaults to 1 on current kernels, but relying
            # on a sysctl we never set is not a defence. APPDATA_DIR is
            # user-owned and always writable, which is why the fallback exists.
            _dir = Path(config.APPDATA_DIR)
            _dir.mkdir(parents=True, exist_ok=True)
        _exe = shlex.quote(str(_target))
        script = _dir / "_relaunch.sh"
        script.write_text(f"""#!/usr/bin/env bash
# PawPoller relaunch — generated by updater.spawn_relauncher
sleep {_UPDATE_EXIT_GRACE_SECONDS}
exec {_exe}
""", encoding="utf-8")
        script.chmod(0o755)
        import subprocess
        subprocess.Popen(["bash", str(script)],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return

    # `%` is legal in an NTFS filename and cmd expands `%VAR%` even INSIDE
    # double quotes, so quoting alone does not protect the Windows branch —
    # doubling is what escapes a literal percent in a batch file.
    bat = exe.parent / "_relaunch.bat"
    _exe = bat_path(exe)
    bat.write_text(f"""@echo off
{BAT_WAIT.format(_UPDATE_EXIT_GRACE_SECONDS)}
start "" "{_exe}"
del "%~f0"
""", encoding="utf-8")
    logger.info("Relaunch script written to %s", bat)
    os.startfile(str(bat))


_LINUX_ASSET_SUFFIX = "-x86_64.AppImage"
_WINDOWS_ASSET_SUFFIX = ".zip"


def _pick_update_asset(assets: list) -> str | None:
    """Return the browser_download_url for the right asset on this OS.

    Per-OS preference:
      Linux   -> *-x86_64.AppImage (one file, in-place replace)
      Windows -> *.zip             (extract + robocopy mirror)

    The Windows installer .exe is intentionally NOT chosen here — the
    in-app updater is for incremental upgrades of an already-installed
    app, and running the installer would either UAC-prompt or no-op
    (it's already installed). Fresh-install users grab the .exe from
    the website / Releases page directly.
    """
    suffix = _LINUX_ASSET_SUFFIX if sys.platform.startswith("linux") else _WINDOWS_ASSET_SUFFIX
    for asset in assets:
        name = asset.get("name", "")
        # 4.12.0: the release also carries PawPoller-Server-* archives (the headless build).
        # On Windows both end in .zip — picking the server build would replace the desktop
        # app with a console server and there would be no window to notice it.
        if name.startswith("PawPoller-Server-"):
            continue
        if name.endswith(suffix):
            # Skip the Windows installer (.exe) — handled by the suffix
            # match above (the suffix is .zip on Windows, so .exe assets
            # are naturally excluded). Defensive check anyway.
            if sys.platform == "win32" and name.endswith("-Setup.exe"):
                continue
            return asset.get("browser_download_url")
    return None


def _apply_update_linux(appimage_path: Path, signin: bool = False) -> None:
    """In-place replace the running AppImage with the downloaded one.

    AppImage's standard `APPIMAGE` env var carries the absolute path of
    the .AppImage file currently executing. We replace that file with
    the freshly downloaded one and re-exec.

    Spawns a detached shell script so the running process can exit
    cleanly before the move; the script then runs the new AppImage.
    """
    current = config.appimage_path()   # BGSTART (R10): only the AppImage this copy runs from
    if not current:
        raise RuntimeError(
            "Cannot find APPIMAGE env var — auto-update only works when "
            "running as an AppImage. Re-download manually from Releases."
        )
    current_path = Path(current)

    # shlex.quote both paths: $APPIMAGE is the user's chosen filename and
    # may legally contain quotes/backticks/$ — unquoted they'd break out of
    # the mv/exec lines in the generated script.
    import shlex
    _new = shlex.quote(str(appimage_path))
    _cur = shlex.quote(str(current_path))

    # tempdir is created by download_update one level up from appimage_path.
    script_path = appimage_path.parent / "_update.sh"
    script_content = f"""#!/usr/bin/env bash
# PawPoller AppImage self-update — generated by updater.py
set -e
sleep 2
mv -f -- {_new} {_cur}
chmod +x -- {_cur}
exec {_cur}{" " + config.SIGNIN_ARG if signin else ""}
"""
    script_path.write_text(script_content, encoding="utf-8")
    script_path.chmod(0o755)
    logger.info("Update script written to %s", script_path)

    # Detach: spawn the script with stdin/stdout/stderr closed and
    # setsid so it survives the parent exiting.
    import subprocess
    subprocess.Popen(
        ["bash", str(script_path)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _version_newer(latest: str, current: str) -> bool:
    """Compare semantic version strings. Returns True if latest > current."""
    try:
        # Split "1.2.3" into (1, 2, 3) tuples. Python's tuple comparison is
        # lexicographic over elements, which matches semver ordering:
        #   (1, 2, 3) > (1, 2, 2)  -> True  (patch bump)
        #   (2, 0, 0) > (1, 9, 9)  -> True  (major bump)
        # Falls back to False on malformed version strings (non-numeric parts).
        lat = tuple(int(x) for x in latest.split("."))
        cur = tuple(int(x) for x in current.split("."))
        return lat > cur
    except (ValueError, AttributeError):
        return False
