"""Settings sync API routes (Phase 7a).

Provides a single sync endpoint for desktop ↔ server credential sharing.
Auth is handled by the dashboard middleware (session cookie or API key).
"""
from __future__ import annotations

import logging
import re

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import config

logger = logging.getLogger(__name__)

settings_router = APIRouter(prefix="/api/settings", tags=["settings"])


class SyncRequest(BaseModel):
    settings: dict = {}
    timestamp: float | None = None
    mode: str = "pull"  # "pull" | "push"


class SyncResponse(BaseModel):
    ok: bool
    settings: dict
    timestamp: float
    mode: str
    keys_merged: int = 0


@settings_router.post("/sync")
async def sync_settings(req: SyncRequest) -> SyncResponse:
    """Sync settings between desktop and server.

    - **pull**: Returns current server settings + timestamp.
    - **push**: Merges incoming settings into server, returns merged result.

    Auth: Requires valid session cookie or API key (enforced by middleware).
    SYNC_EXCLUDE keys are filtered on both directions.
    """
    if req.mode not in ("pull", "push"):
        raise HTTPException(status_code=400, detail=f"Unknown mode: {req.mode}")

    if req.mode == "pull":
        data, mtime = config.get_settings_for_sync()
        logger.info("Settings sync pull: %d keys", len(data))
        return SyncResponse(
            ok=True,
            settings=data,
            timestamp=mtime,
            mode="pull",
        )

    # Push mode
    if not req.settings:
        raise HTTPException(status_code=400, detail="Push requires non-empty settings")

    incoming_keys = set(req.settings.keys()) - config.SYNC_EXCLUDE
    config.merge_synced_settings(req.settings, req.timestamp)
    data, mtime = config.get_settings_for_sync()
    logger.info("Settings sync push: %d keys merged", len(incoming_keys))

    return SyncResponse(
        ok=True,
        settings=data,
        timestamp=mtime,
        mode="push",
        keys_merged=len(incoming_keys),
    )


def _require_paired() -> None:
    """Settings sync needs a paired (mirror-copy) install. 4.24.1: connected mode saves the
    same URL + key but switches sync off on purpose, and used to answer "not paired" here —
    which read as "the setup did not take" (it had; the app just had not been restarted)."""
    import auto_sync
    if config.get_settings().get("setup_mode") == config.SETUP_MODE_CONNECTED:
        raise HTTPException(400, "This install is in connected mode: it keeps nothing of its own to sync. "
                                 "Close and reopen PawPoller to open onto the server "
                                 "(Settings → Setup Mode → Restart now).")
    if auto_sync._sync_target() is None:
        raise HTTPException(
            400, "Not paired with a server. Set the server URL + API key in Setup → pairing first.")


@settings_router.post("/sync/pull-now")
async def sync_pull_now():
    """Manually pull settings from the PAIRED SERVER — the real remote pull.

    The Settings "Pull from server" button used to POST the *local* /sync
    endpoint (a relative URL), which only echoes this device's own settings and
    saves nothing — it never contacted the server. This runs the same path the
    5-min background loop uses (auto_sync), fetching the remote server's settings
    over the pairing URL + key and merging them, with ``force=True`` so an
    explicit click always applies the server's copy (bypassing the background
    loop's last-writer-wins mtime guard)."""
    _require_paired()
    import auto_sync
    try:
        applied = auto_sync.pull_once(force=True)
    except Exception as e:
        raise HTTPException(502, f"Pull failed: {e}")
    return {"ok": True, "applied": bool(applied), "total_keys": len(config.get_settings())}


@settings_router.post("/sync/push-now")
async def sync_push_now():
    """Manually push local settings to the PAIRED SERVER — the real remote push.
    (Companion to /sync/pull-now; the old button pushed local→local.)"""
    _require_paired()
    import auto_sync
    try:
        merged = auto_sync.push_now()
    except Exception as e:
        raise HTTPException(502, f"Push failed: {e}")
    if merged < 0:
        raise HTTPException(502, "Server unreachable — check the pairing URL and that the server is up.")
    return {"ok": True, "keys_merged": merged}


@settings_router.get("/sync/status")
async def sync_status():
    """Check sync readiness — returns server version and settings timestamp."""
    mtime = config.SETTINGS_PATH.stat().st_mtime if config.SETTINGS_PATH.exists() else 0
    settings = config.get_settings()
    return {
        "ok": True,
        "version": config.APP_VERSION,
        "timestamp": mtime,
        "credential_mode": config.get_credential_mode(),  # always 'local' (vault always-on)
        "total_keys": len(settings),
    }


# ── Credential vault ───────────────────────────────────────────
# Always-on as of 2.101.0 — the enable/disable endpoints are gone. There is
# no plaintext mode to switch to; ensure_vault() migrates stragglers at
# startup. (Break-glass decrypt for key-store emergencies lives in
# config.migrate_to_cloud(), console-only by design.)

@settings_router.get("/vault/status")
async def vault_status():
    """Vault status — always-on; reports which key store holds the key."""
    return {
        "mode": "local",
        "vault_exists": config.VAULT_PATH.exists(),
        "key_source": config.vault_key_source(),
        "locked": config._get_settings_state()[1] and config.vault_locked(),   # BGSTART (R7.8)
    }


# ── Setup wizard status (first-run detection) ────────────────

@settings_router.get("/setup-status")
async def setup_status():
    """Check first-run setup wizard state.

    Returns whether initial setup has been completed, plus a summary of
    what has been configured so the wizard can pre-populate or skip steps.
    Also reports ``runtime_mode`` (desktop vs server) so the frontend can
    skip the local-vs-server question on the headless container — there
    the answer is always "server".
    """
    settings = config.get_settings()
    from auth.browser_login import is_browser_login_available
    runtime_mode = "desktop" if is_browser_login_available() else "server"
    return {
        "setup_complete": settings.get("setup_complete", False),
        "setup_mode": settings.get("setup_mode"),
        "progress": _setup_progress(settings),
        # Testing tools on Logs (Re-run setup on a server). Set from the box only: no route writes it.
        "operator_tools": bool(settings.get("operator_tools")),
        "runtime_mode": runtime_mode,
        "polling_owner": config.get_polling_owner(runtime_mode),
        "has_archive_path": bool(settings.get("posting_story_archive_path")),
        "platforms_connected": sum(
            1 for key in (
                "username", "fa_cookie_a", "sf_api_token", "ws_api_key",
                "ao3_username", "sqw_username", "bsky_identifier",
                "da_refresh_token", "wp_username", "ik_token", "tw_api_key",
                "mast_access_token", "tum_api_key", "pix_refresh_token", "thr_access_token",
                "ig_access_token", "e621_api_key",
            )
            if settings.get(key)
        ),
    }


# 056: where setup got to, kept on the server so a new tab, a reload or a browser sign-in window agrees.
_SLUG = re.compile(r"^[a-z0-9_]{1,32}$")
_PATHS = ("full", "server", "connected")
_NEVER_SKIPPED = ("welcome", "timezone", "age")
# Every step renderSetupWizard() has (app.js stepOrder). A step outside it is refused, not stored.
_STEPS = frozenset({"welcome", "timezone", "age", "mode", "pairing", "make", "archive", "sites", "platforms",
                    "interval", "posting", "hear", "persona", "fun", "tech", "done"})


def _setup_progress(settings: dict) -> dict:
    p = settings.get("setup_progress")
    p = dict(p) if isinstance(p, dict) else {}
    p.setdefault("skipped", [])
    p.setdefault("return_to", None)
    return p


def _clean_progress(body: dict) -> dict:
    """The fields of *body* that may be stored; 400 on anything malformed (unknown keys dropped)."""
    bad = "`step` and `skipped` must be setup steps (at most 20); `site` a short slug"
    out: dict = {}
    if "step" in body:
        if body["step"] not in _STEPS:
            raise HTTPException(400, detail=bad)
        out["step"] = body["step"]
    if "path" in body:
        if body["path"] not in _PATHS:
            raise HTTPException(400, detail=f"`path` must be one of {', '.join(_PATHS)}")
        out["path"] = body["path"]
    if "skipped" in body:
        sk = body["skipped"]
        if (not isinstance(sk, list) or len(sk) > 20
                or not all(isinstance(s, str) and s in _STEPS for s in sk)):
            raise HTTPException(400, detail=bad)
        out["skipped"] = [s for s in dict.fromkeys(sk) if s not in _NEVER_SKIPPED]
    if "return_to" in body:
        rt = body["return_to"]
        if rt is not None:
            if (not isinstance(rt, dict) or rt.get("step") not in _STEPS
                    or not (isinstance(rt.get("site"), str) and _SLUG.match(rt["site"]))):
                raise HTTPException(400, detail=bad)
            rt = {"step": rt["step"], "site": rt["site"]}
        out["return_to"] = rt
    return out


@settings_router.post("/setup-progress")
async def save_setup_progress(body: dict):
    """Merge any of ``{step, path, skipped, return_to}`` into ``setup_progress`` (056)."""
    if not isinstance(body, dict):
        raise HTTPException(400, detail="expected an object")
    merged = {**_setup_progress(config.get_settings()), **_clean_progress(body)}
    config.save_settings({"setup_progress": merged})
    return merged


@settings_router.post("/setup-reset")
async def reset_setup():
    """Clear ``setup_complete`` so the user goes back through the wizard.

    Doesn't touch credentials, the chosen mode, or pairing config — just
    flips the "first-run done" flag. Used by the Settings page's
    "Re-run setup wizard" button.
    """
    fresh = dict(step="welcome", skipped=[], return_to=None)
    config.save_settings({"setup_complete": False, "setup_progress": fresh})
    return {"ok": True}


@settings_router.post("/setup-complete")
async def mark_setup_complete(body: dict | None = None):
    """Mark the first-run setup wizard as completed.

    Writes setup_complete=true into settings.json so the wizard is not
    shown again on subsequent launches. An optional ``{"skipped": [...]}`` (056, Finish later)
    keeps the steps left to their defaults, for Settings → General to offer again.
    """
    skipped = _clean_progress({"skipped": (body or {}).get("skipped") or []})["skipped"]
    progress = dict(skipped=skipped, return_to=None)
    config.save_settings({"setup_complete": True, "setup_progress": progress})
    return {"ok": True}


class SetupModeRequest(BaseModel):
    mode: str  # standalone | paired_desktop | server
    posting_server_url: str | None = None
    posting_server_api_key: str | None = None


@settings_router.post("/setup-mode")
async def set_setup_mode(req: SetupModeRequest):
    """Persist the chosen setup mode (and pairing creds, if paired_desktop).

    Validates the mode is one of the known values. For ``paired_desktop``,
    requires ``posting_server_url`` + ``posting_server_api_key``. The
    polling-owner gate in main.py reads ``setup_mode`` on startup, so the
    user must restart for the gate to take effect — but auto-sync picks
    up the new server URL immediately.
    """
    if req.mode not in config.VALID_SETUP_MODES:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown setup_mode: {req.mode}. "
                   f"Valid: {', '.join(sorted(config.VALID_SETUP_MODES))}",
        )

    update: dict = {"setup_mode": req.mode}
    if req.mode == config.SETUP_MODE_CONNECTED:
        # 4.13.0: same credentials as pairing, but nothing syncs — the desktop restarts as a
        # window onto the server (main.run_connected) and keeps no settings of its own to push.
        url = (req.posting_server_url or "").strip().rstrip("/")
        api_key = (req.posting_server_api_key or "").strip()
        if not url or not api_key:
            raise HTTPException(status_code=400,
                                detail="connected mode requires posting_server_url and posting_server_api_key")
        ok, why = config.is_trusted_transport(url)
        if not ok:
            raise HTTPException(status_code=400, detail=f"Server URL: {why}")
        update["posting_server_url"] = url
        update["posting_server_api_key"] = api_key
        update["auto_sync_enabled"] = False
    elif req.mode == config.SETUP_MODE_PAIRED:
        url = (req.posting_server_url or "").strip().rstrip("/")
        api_key = (req.posting_server_api_key or "").strip()
        if not url or not api_key:
            raise HTTPException(
                status_code=400,
                detail="paired_desktop mode requires posting_server_url and posting_server_api_key",
            )
        ok, why = config.is_trusted_transport(url)
        if not ok:
            raise HTTPException(status_code=400, detail=f"Server URL: {why}")
        update["posting_server_url"] = url
        update["posting_server_api_key"] = api_key
        update["auto_sync_enabled"] = True
    elif req.mode == config.SETUP_MODE_STANDALONE:
        # Pure standalone — explicitly clear any stale pairing config so
        # auto-sync stops trying to talk to a server the user no longer
        # wants paired. We deliberately leave the API key alone (the user
        # may have minted it for another purpose).
        update["posting_server_url"] = ""
        update["auto_sync_enabled"] = False

    config.save_settings(update)
    logger.info("setup_mode set to %r (paired_url=%r)",
                req.mode, update.get("posting_server_url"))

    # Immediate first-pull on paired-desktop so the user sees the server's
    # settings right away instead of waiting for the 5-minute pull cadence.
    pulled_keys = 0
    if req.mode == config.SETUP_MODE_PAIRED:
        try:
            import auto_sync
            if auto_sync.pull_once():
                # pull_once doesn't surface a count, so re-read settings to
                # tell the user how much actually arrived. Approximate but
                # informative.
                pulled_keys = len(config.get_settings())
        except Exception as e:
            logger.warning("Initial pairing pull failed: %s", e)

    return {
        "ok": True,
        "setup_mode": req.mode,
        "pulled_keys": pulled_keys,
    }


class PairingTestRequest(BaseModel):
    posting_server_url: str
    posting_server_api_key: str


def tailscale_state(url: str, which=None, run=None) -> dict | None:
    """For a *.ts.net / 100.x target: the local Tailscale CLI's view, or why it has none (4.14.0).

    Returns None for non-Tailscale targets. Otherwise ``{"present": bool, "state": str, "self": str}`` —
    state is Tailscale's BackendState ("Running", "Stopped", "NeedsLogin"…) or "not installed".
    """
    import json as _json
    import shutil as _shutil
    import subprocess as _sp
    ok, reason = config.is_trusted_transport(url)
    if not (ok and reason.startswith("tailscale")):
        return None
    which = which or _shutil.which
    exe = which("tailscale") or which("/usr/bin/tailscale") or which("/Applications/Tailscale.app/Contents/MacOS/Tailscale")
    if not exe:
        return {"present": False, "state": "not installed", "self": ""}
    run = run or (lambda cmd: _sp.run(cmd, capture_output=True, text=True, timeout=3))
    try:
        proc = run([exe, "status", "--json"])
        data = _json.loads(proc.stdout or "{}")
        return {"present": True, "state": str(data.get("BackendState") or "unknown"),
                "self": str((data.get("Self") or {}).get("DNSName") or "").rstrip(".")}
    except Exception as e:  # noqa: BLE001
        return {"present": True, "state": f"error: {type(e).__name__}", "self": ""}


def tailscale_hint(state: dict | None) -> str:
    """The sentence appended to a failed Connect when the URL is a Tailscale one and the
    tunnel on THIS machine is the likely reason. Empty when Tailscale is running or irrelevant."""
    if not state:
        return ""
    if not state.get("present"):
        return " Tailscale is not installed on this machine: install it, sign in, then try again."
    st = str(state.get("state") or "")
    if st == "Running":
        return ""
    return f" Tailscale on this machine is {st or 'not running'}: open Tailscale and sign in, then try again."


class BrowserLoginResult(BaseModel):
    platform: str
    cookies: dict
    account_id: int | None = None
    extra_fields: dict | None = None


@settings_router.post("/browser-login/result")
async def browser_login_result(req: BrowserLoginResult):
    """The connected desktop's agent hands over cookies it harvested locally (4.13.0).

    Same storage path as the local popup route (`auth.browser_login._save_browser_creds`), so
    the server ends up holding exactly what a desktop login would have stored on the desktop.
    Auth: the ordinary API-key bearer check in dashboard.py (the pairing key).
    """
    from auth import browser_login as _bl
    platform = (req.platform or "").strip().lower()
    if platform not in _bl.PLATFORM_LOGIN:
        raise HTTPException(status_code=400, detail=f"unknown platform: {platform}")
    creds = dict(req.cookies or {})
    if req.extra_fields:
        creds.update({k: v for k, v in req.extra_fields.items() if isinstance(v, str)})
    if not creds:
        raise HTTPException(status_code=400, detail="no credentials in the result")
    why = await _bl.whose_session_problem(platform, creds, req.account_id)
    if why:
        raise HTTPException(status_code=400, detail=why)
    try:
        written = _bl._save_browser_creds(platform, creds, req.account_id)
    except (ValueError, LookupError) as e:
        # e.g. "Account 5 is not a da account" — the desktop must drop this one, not retry it forever
        raise HTTPException(status_code=400, detail=str(e))
    logger.info("Browser login result received from a connected desktop for %s (account %s): %s",
                platform, req.account_id if req.account_id is not None else "default", list(written.keys()))
    return {"ok": True, "saved": sorted(written.keys())}


@settings_router.post("/connect-migrate")
async def connect_migrate(body: dict | None = None):
    """A paired desktop → connected mode (SYNCTRUTH §3.1, 4.14.0).

    1. Push whatever only this install originated (the SHR tables) to the server, so nothing is
       lost when this copy stops being used. 2. Flip ``setup_mode`` to ``connected`` and stop
       auto-sync. The database itself is retired (renamed, kept) on the next start, by
       ``desktop_agent.retire_local_database`` — it cannot be moved while open.
    Refused on a server (nothing to migrate) and on a standalone install (it has no server).
    """
    body = body or {}
    from posting.scheduler import detect_runtime_mode
    if detect_runtime_mode() == "server":
        raise HTTPException(status_code=409, detail="This is the server; there is nothing to migrate here.")
    settings = config.get_settings()
    url = (settings.get("posting_server_url") or "").rstrip("/")
    key = settings.get("posting_server_api_key") or ""
    if not url or not key:
        raise HTTPException(status_code=400, detail="No paired server: set the server URL and API key first.")
    ok, why = config.is_trusted_transport(url)
    if not ok:
        raise HTTPException(status_code=400, detail=f"Server URL: {why}")
    from routes import mirror_api as _mirror
    pushed: dict = {}
    if not body.get("skip_push"):
        try:
            pushed = await _mirror._run_shr_push(url, key, confirm_deletes=body.get("confirm_deletes") or (), dry_run=False)
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Could not push this install's changes to the server first: {e}")
    config.save_settings({"setup_mode": config.SETUP_MODE_CONNECTED, "auto_sync_enabled": False})
    logger.info("Migrated to connected mode (pushed=%s)", bool(pushed))
    return {"ok": True, "setup_mode": config.SETUP_MODE_CONNECTED, "pushed": pushed,
            "next": "Close and reopen PawPoller. It will open onto the server; the local database is kept as a .retired file."}


@settings_router.post("/pair-test")
async def pair_test(req: PairingTestRequest):
    """Validate pairing credentials by probing the remote server.

    Calls ``GET /api/settings/sync/status`` on the target. Used by the
    setup wizard to give immediate feedback before the user commits to
    the pairing. Returns the remote ``version`` and ``timestamp`` on
    success so the wizard can warn about version mismatches.

    Requires HTTPS for non-localhost targets — same rule as auto_sync's
    push path, since this endpoint asks the user to send their bearer
    token to a URL we're about to validate.
    """
    import httpx

    url = req.posting_server_url.strip().rstrip("/")
    api_key = req.posting_server_api_key.strip()
    if not url or not api_key:
        return {"ok": False, "error": "URL and API key are required"}

    tailscale = tailscale_state(url)          # 4.14.0: HOSTFREE §4 — say whether the tunnel is up
    # 4.11.0: same rule as auto_sync, now shared — https, loopback, or Tailscale.
    ok, why = config.is_trusted_transport(url)
    if not ok:
        return {"ok": False, "error": "Server URL: %s (the API key is sent as a bearer token)." % why}

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                f"{url}/api/settings/sync/status",
                headers={"Authorization": f"Bearer {api_key}"},
            )
    except Exception as e:
        return {"ok": False, "error": f"Could not reach server: {e}.{tailscale_hint(tailscale)}"}

    if resp.status_code == 401:
        return {"ok": False, "error": "API key rejected (HTTP 401). Check the key on the server."}
    if resp.status_code != 200:
        return {"ok": False, "error": f"Server returned HTTP {resp.status_code}"}

    try:
        body = resp.json()
    except Exception:
        return {"ok": False, "error": "Server returned non-JSON response"}

    return {
        "ok": True,
        "remote_version": body.get("version"),
        "remote_timestamp": body.get("timestamp"),
        "local_version": config.APP_VERSION,
        "tailscale": tailscale,
        "version_match": body.get("version") == config.APP_VERSION,
    }


# ── Browser login (embedded pywebview popup) ──────────────────

class BrowserLoginRequest(BaseModel):
    extra_fields: dict = {}
    # 4.6.3: which account row the captured cookies belong to. None = the
    # platform's default slot (the bare keys), as every version before.
    account_id: int | None = None


@settings_router.get("/browser-login/platforms")
async def browser_login_platforms():
    """List platforms that support embedded browser login.

    Returns availability status (True only in desktop mode where pywebview
    is installed) and the per-platform config including any extra fields
    the user needs to fill in before launching the login window.
    """
    from auth.browser_login import get_supported_platforms, is_browser_login_available
    return {
        "available": is_browser_login_available(),
        "platforms": get_supported_platforms(),
    }


@settings_router.post("/browser-login/{platform}")
async def browser_login(platform: str, req: BrowserLoginRequest | None = None):
    """Launch an embedded browser window for platform authentication.

    Only works in desktop mode (pywebview must be installed).  Opens the
    platform's login page in a native popup window.  The user logs in
    normally, and cookies/tokens are captured automatically on success.

    The endpoint runs the login in a background thread and blocks until
    the user completes login or closes the window (up to 5 minutes).

    NOTE: This is a long-running request -- the response arrives only
    after the login window closes.  The frontend should show a spinner.
    """
    from auth.browser_login import login_via_browser, is_browser_login_available, PLATFORM_LOGIN

    if not is_browser_login_available():
        raise HTTPException(
            status_code=400,
            detail="Browser login is only available in desktop mode (pywebview required).",
        )

    if platform not in PLATFORM_LOGIN:
        raise HTTPException(
            status_code=404,
            detail=f"Platform '{platform}' does not support browser login. "
                   f"Supported: {', '.join(PLATFORM_LOGIN.keys())}",
        )

    extra_fields = req.extra_fields if req else {}

    # Run the blocking login in a thread so we don't block the event loop
    import asyncio
    loop = asyncio.get_event_loop()
    try:
        account_id = req.account_id if req else None
        creds = await loop.run_in_executor(
            None, lambda: login_via_browser(platform, extra_fields, account_id=account_id)
        )
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if creds is None:
        return {"ok": False, "message": "Sign-in cancelled or not finished, so nothing was saved. Try again, or use Other ways to connect."}

    return {
        "ok": True,
        "message": f"Successfully logged in to {PLATFORM_LOGIN[platform]['name']}.",
        "keys_saved": list(creds.keys()),
        "account_id": req.account_id if req else None,
    }


# ── Uninstall ────────────────────────────────────────────────────────
# In-app uninstall flow (Settings → General → Danger zone). See
# uninstall.py for the per-OS detection + cleanup scripts.

class UninstallRequest(BaseModel):
    remove_data: bool = True
    remove_autostart: bool = True
    remove_app: bool = True
    confirm: str = ""   # must equal "UNINSTALL" to proceed — typed by user


@settings_router.get("/uninstall/plan")
async def get_uninstall_plan() -> dict:
    """Return what an uninstall would touch — for the confirm dialog.

    Pure / no side effects. Frontend renders the resulting paths +
    install-type so the user can sanity-check before confirming.
    """
    import uninstall  # lazy import — keeps server.py startup snappy
    plan = uninstall.detect()
    return {
        "install_type": plan.install_type.value,
        "app_path": plan.app_path,
        "data_dir": plan.data_dir,
        "autostart_target": plan.autostart_target,
        "has_keyring_key": plan.has_keyring_key,
    }


@settings_router.post("/uninstall")
async def do_uninstall(req: UninstallRequest) -> dict:
    """Kick off the uninstall.

    Requires `confirm: "UNINSTALL"` in the body — typed by the user in the
    dialog to prevent accidental fires (and to make scripted/curl calls
    explicit about intent).

    Spawns a detached cleanup script and returns immediately. The frontend
    is responsible for showing a "goodbye" screen; the server shuts itself
    down via os._exit shortly after.
    """
    if req.confirm != "UNINSTALL":
        raise HTTPException(
            status_code=400,
            detail='Set "confirm": "UNINSTALL" in the request body to proceed.',
        )
    # Spec 096 security review: a server or hosted seat would delete its whole data folder, and a copy run from
    # source (a demo) shares the account's keyring and sign-in entry with the installed app.
    import sys
    import bgstart
    if not (bgstart.is_desktop_runtime() and getattr(sys, "frozen", False)):
        raise HTTPException(status_code=400, detail="Uninstall is only for the installed desktop app.")

    import uninstall
    result = uninstall.execute(
        remove_data=req.remove_data,
        remove_autostart=req.remove_autostart,
        remove_app=req.remove_app,
    )

    # Schedule app shutdown after the response is sent. asyncio.get_event_loop
    # + call_later gives the response time to flush before we yank the process.
    import asyncio
    import os as _os
    asyncio.get_event_loop().call_later(2.0, lambda: _os._exit(0))

    result["shutdown_in_seconds"] = 2
    return result


# ── Accounts CRUD (multi-account) ─────────────────────────────────────
# Manages the per-platform account registry. The default account keeps the
# legacy flat credential keys; extra accounts store credentials under
# acct_<id>_<field> keys (config.account_setting_key / get_account_credentials).

accounts_router = APIRouter(prefix="/api/accounts", tags=["accounts"])


class AccountCreate(BaseModel):
    platform: str
    label: str = ""
    handle: str = ""
    enabled: bool = True
    credentials: dict = {}   # {canonical_field: value}


class AccountUpdate(BaseModel):
    label: str | None = None
    handle: str | None = None
    enabled: bool | None = None
    credentials: dict | None = None
    never_post: bool | None = None       # FRIENDGUARD (4.45.4)


def _accounts_conn():
    from database import db
    return db.get_connection()


def _platform_fields_meta() -> dict:
    """Per-platform credential field list + secret flags, for the UI form."""
    return {
        plat: [{"field": f, "secret": config.is_credential_key(f)} for f in fields]
        for plat, fields in config.PLATFORM_CREDENTIAL_FIELDS.items()
    }


async def _checked_credentials(platform: str, creds: dict | None, account: dict | None = None) -> dict | None:
    """SEC067 (1): a Mastodon address typed here gets the same public-https rule as Connect.
    Spec 084: a Patreon cookie is checked against the page name (the account's saved one, else the typed one)
    before anything is written, so a refused create leaves no account row behind."""
    if platform == "pat" and creds and creds.get("pat_cookie"):
        from clients.pat import account as pat_account
        from routes import signin_helper_api as sh
        saved = sh._stored_name(account) if account else ""
        ok, _who, why = await pat_account.check_session(str(creds["pat_cookie"]), saved or str(creds.get("pat_username") or ""))
        if not ok:
            raise HTTPException(status_code=409, detail=why)
        return {**creds, "pat_username": saved} if saved and "pat_username" in creds else creds
    if platform != "mast" or not creds or not creds.get("mast_instance_url"):
        return creds
    from routes.mast_api import _public_instance
    return {**creds, "mast_instance_url": await _public_instance(str(creds["mast_instance_url"]).strip())}


def _save_account_credentials(account: dict, creds: dict | None) -> None:
    """Persist provided credential fields under the account's settings keys."""
    if not creds:
        return
    platform = account["platform"]
    is_default = bool(account["is_default"])
    allowed = set(config.PLATFORM_CREDENTIAL_FIELDS.get(platform, []))
    payload = {}
    for field, value in creds.items():
        if field in allowed:
            payload[config.account_setting_key(account["account_id"], field, is_default)] = value
    if payload:
        config.save_settings(payload)
    if platform == "pat" and creds.get("pat_cookie"):     # the checked page's id, 18+ flag and tiers (spec 084)
        from clients.pat import account as pat_account
        pat_account.record_checked(int(account["account_id"]), str(creds["pat_cookie"]))


@accounts_router.get("")
async def list_accounts_endpoint(platform: str | None = None):
    """List accounts (optionally for one platform) + field metadata for forms."""
    from database import accounts as adb
    conn = _accounts_conn()
    try:
        # Ensure any platform that has credentials but no account row yet gets
        # its default account before we list — so freshly connected platforms
        # (e.g. X / Bluesky) show up immediately instead of after the next poll
        # cycle or restart. Idempotent; get_default_account_id self-commits.
        adb.seed_default_accounts(conn, config.get_settings())
        rows = adb.list_accounts(conn, platform=platform)
        # Attach per-account stat rollups so the UI can show numbers side by side.
        never = adb.never_post_ids()
        for r in rows:
            r["stats"] = adb.account_stats(conn, r["account_id"], r["platform"])
            r["never_post"] = r["account_id"] in never
            if r["platform"] == "fa":                      # FAREHOME: pieces an earlier account with this name left
                from database import fa_queries
                r["fa_rehome"] = len(fa_queries.rehome_pieces(conn, r["account_id"], never))
    finally:
        conn.close()
    return {
        "accounts": rows,
        "platform_names": adb.PLATFORM_NAMES,
        "platform_fields": _platform_fields_meta(),
    }


@accounts_router.get("/{account_id:int}/fa-rehome")
async def fa_rehome_list(account_id: int):
    """FAREHOME: the pieces "Move them here" would move, listed for the operator's OK first."""
    from database import accounts as adb
    from database import fa_queries
    conn = _accounts_conn()
    try:
        pieces = fa_queries.rehome_pieces(conn, account_id, adb.never_post_ids())
    finally:
        conn.close()
    return {"pieces": [{k: p[k] for k in ("submission_id", "title", "posted_at")} for p in pieces]}


class RehomeBody(BaseModel):
    ids: list[int] = Field(default_factory=list, max_length=100_000)


@accounts_router.post("/{account_id:int}/fa-rehome")
async def fa_rehome_move(account_id: int, body: RehomeBody):
    """FAREHOME: move the listed pieces the operator OK'd. Anything no longer listed is left where it is."""
    from database import accounts as adb
    from database import fa_queries
    conn = _accounts_conn()
    try:
        moved = fa_queries.rehome(conn, account_id, body.ids, adb.never_post_ids())
    finally:
        conn.close()
    logger.info("FA account #%s: moved %d pieces from a removed account with the same name", account_id, moved)
    return {"moved": moved}


@accounts_router.post("/{account_id}/test-login")
async def test_account_login(account_id: int):
    """Check whether ONE account's stored credentials still work (3.20.0).

    Exists because expiry was invisible per-account: the session checks are
    platform-level, so "FA session expired" never said WHICH account — and the
    live failure this grew from involved fresh cookies pasted into the default
    account while account 15 kept the dead ones and kept failing.

    Returns {status: "ok" | "invalid" | "unsupported" | "unconfigured"}.
    Platforms gain support as they expose a validator; FA is first because its
    cookie expiry is the one that recurs.
    """
    from database import accounts as adb
    conn = _accounts_conn()
    try:
        account = adb.get_account(conn, account_id)
    finally:
        conn.close()
    if not account:
        raise HTTPException(status_code=404, detail="No such account")

    platform = account["platform"]
    creds = config.resolve_account_credentials(
        platform, account_id, bool(account["is_default"]))

    if platform == "fa":
        ca, cb = creds.get("fa_cookie_a", ""), creds.get("fa_cookie_b", "")
        if not ca or not cb:
            return {"status": "unconfigured",
                    "detail": "No cookies stored for this account."}
        from clients.fa.client import FAClient
        client = FAClient(username=creds.get("fa_username", ""),
                          cookie_a=ca, cookie_b=cb)
        from clients.fa.client import FAChallenged
        try:
            res = await client.validate_session()
        except FAChallenged as e:
            # Not a login answer at all (spec 040): FA's bot check stood in front of it.
            return {"status": "blocked", "detail": str(e)}
        finally:
            await client.close()
        if res["ok"]:
            return {"status": "ok", "detail": res.get("detail", ""),
                    "username": res.get("username", "")}
        # A session that IS logged in, just as somebody else, is its own
        # diagnosis and needs its own answer. Reporting it as "invalid" sends
        # the user back to re-copy the same cookies from the same browser,
        # which is what happened: three renewals, no change, no explanation.
        if res["logged_in"] and not res["matches"]:
            return {"status": "wrong_account", "detail": res["detail"],
                    "username": res.get("username", ""),
                    "expected": res.get("expected", "")}
        return {"status": "invalid",
                "detail": res.get("detail") or
                "Not logged in — re-copy cookies a and b from a signed-in "
                "browser into THIS account's credentials."}

    if platform == "da":
        # ⚠ Unlike FA, this SPENDS a credential: DeviantArt issues single-use
        # refresh tokens, so obtaining a posting token rotates the stored one.
        # It goes through the poster's `_ensure_client`, the single path that
        # persists the rotation to the right per-account key — testing any
        # other way would burn the token and leave the account unable to post.
        if not creds.get("da_refresh_token"):
            return {"status": "unconfigured",
                    "detail": "No posting authorisation stored for this account — "
                              "use Authorise posting."}
        from posting import manager as _mgr
        poster = _mgr._get_poster("da", account_id)
        res = await poster.validate_session()
        if res["ok"]:
            # Posting works; descriptions also need the browser cookie (4.77.2). Without
            # this a sync looked fine and quietly left every description alone.
            from clients.da.client import DAClient
            probe = DAClient(cookie=creds.get("da_cookie", ""))
            try:
                cookie_ok, code = await probe.check_cookie()
            finally:
                await probe.close()
            if not cookie_ok:
                if code == DAClient.ERR_COOKIE_UNCHECKED:
                    return {"status": "partial", "code": code, "username": res.get("username", ""),
                            "detail": f"[{code}] Posting works. The da_cookie couldn't be checked: "
                                      "DeviantArt didn't answer. Try again later."}
                why = ("no da_cookie is stored" if code == DAClient.ERR_COOKIE_MISSING
                       else "the da_cookie has expired")
                return {"status": "partial", "code": code, "username": res.get("username", ""),
                        "detail": f"[{code}] Posting works, but descriptions won't sync: {why}. "
                                  "Paste a fresh one in Credentials."}
            return {"status": "ok", "detail": res.get("detail", ""),
                    "username": res.get("username", "")}
        if res["logged_in"] and not res["matches"]:
            return {"status": "wrong_account", "detail": res["detail"],
                    "username": res.get("username", ""),
                    "expected": res.get("expected", "")}
        return {"status": "invalid", "detail": res.get("detail", "")}

    if platform == "tw":
        # 4.6.3 — the check FA got in 3.31.0: not "is somebody logged in" but
        # "is it THIS account". Three rows held one session; the post went out
        # as the wrong one. The Accounts page renders wrong_account by name.
        tok, ct0 = creds.get("tw_auth_token", ""), creds.get("tw_ct0", "")
        if not tok or not ct0:
            return {"status": "unconfigured", "detail": "No X cookies stored for this account."}
        from clients.tw.client import TWClient
        client = TWClient(auth_token=tok, ct0=ct0, target_user=creds.get("tw_target_user", ""))
        try:
            owners = await client.session_owner()
        finally:
            await client.close()
        handle = str(account.get("handle") or "").strip().lstrip("@")
        if not owners:
            return {"status": "invalid",
                    "detail": "X did not recognise these cookies — log in again and paste a fresh auth_token + ct0."}
        if handle and handle.lower() not in {o.lower() for o in owners}:
            return {"status": "wrong_account", "username": owners[0],
                    "detail": (f"These cookies belong to @{owners[0]}, not @{handle}. A post from this "
                               f"account would go out as @{owners[0]} — paste @{handle}'s own session.")}
        return {"status": "ok", "username": owners[0], "detail": "Logged in as @" + owners[0]}

    # Every other platform routes to its existing validator via a fresh throwaway client
    # (never the poller singleton, which would clobber a live poll). Only tg (its own Settings
    # test) and pod (no login) have no per-account credential to test.
    from polling import account_probe
    verdict = await account_probe.probe_account(
        platform, creds, account_id, bool(account["is_default"]), config.get_settings())
    if verdict is not None:
        return verdict

    return {"status": "unsupported",
            "detail": f"No per-account login test for {platform} yet."}


@accounts_router.post("")
async def create_account_endpoint(req: AccountCreate):
    """Create a new account on a platform and store its credentials."""
    from database import accounts as adb
    if req.platform not in adb.PLATFORMS:
        raise HTTPException(status_code=400, detail=f"Unknown platform: {req.platform}")
    credentials = await _checked_credentials(req.platform, req.credentials)
    conn = _accounts_conn()
    try:
        handle = req.handle or adb.derive_handle(req.platform, credentials or {})
        aid = adb.create_account(conn, req.platform, req.label,
                                 handle=handle, enabled=req.enabled)
        account = adb.get_account(conn, aid)
    finally:
        conn.close()
    _save_account_credentials(account, credentials)
    logger.info("Created %s account #%s (%s)", req.platform, aid, account.get("label"))
    return {"ok": True, "account": account}


@accounts_router.patch("/{account_id}")
async def update_account_endpoint(account_id: int, req: AccountUpdate):
    """Rename / enable / disable an account and optionally update credentials."""
    from database import accounts as adb
    conn = _accounts_conn()
    try:
        account = adb.get_account(conn, account_id)
        if not account:
            raise HTTPException(status_code=404, detail="Account not found")
        credentials = await _checked_credentials(account["platform"], req.credentials, account)
        adb.update_account(conn, account_id, label=req.label,
                           handle=req.handle, enabled=req.enabled)
        account = adb.get_account(conn, account_id)
    finally:
        conn.close()
    if credentials:
        _save_account_credentials(account, credentials)
    if req.never_post is not None:
        never = adb.never_post_ids()
        never = never | {account_id} if req.never_post else never - {account_id}
        config.save_settings({"never_post_account_ids": sorted(never)})
        logger.info("Account #%s never-post %s", account_id, "on" if req.never_post else "off")
    account["never_post"] = account_id in adb.never_post_ids()
    return {"ok": True, "account": account}


@accounts_router.delete("/{account_id}")
async def delete_account_endpoint(account_id: int):
    """Delete a non-default account and its namespaced credentials.

    Refuses to delete a platform's default account — that account owns the
    legacy flat credential keys and the pre-multi-account data history.
    """
    from database import accounts as adb
    conn = _accounts_conn()
    try:
        account = adb.get_account(conn, account_id)
        if not account:
            raise HTTPException(status_code=404, detail="Account not found")
        if account["is_default"]:
            raise HTTPException(
                status_code=400,
                detail="Cannot delete the default account for a platform.",
            )
        adb.delete_account(conn, account_id)
        if account["platform"] == "pat":     # spec 084: its supporter totals go with it (data map)
            from database import supporter_queries
            supporter_queries.delete_for_account(conn, account_id)
            conn.commit()
    finally:
        conn.close()
    # Remove the account's namespaced credential keys (and Patreon's page values, spec 084).
    fields = list(config.PLATFORM_CREDENTIAL_FIELDS.get(account["platform"], []))
    if account["platform"] == "pat":
        from clients.pat.account import ALL_KEYS
        fields += [f for f in ALL_KEYS if f not in fields]
    keys = [config.account_setting_key(account_id, f, False) for f in fields]
    if keys:
        config.delete_settings_keys(keys)
    logger.info("Deleted %s account #%s", account["platform"], account_id)
    return {"ok": True}


class PersonaAssign(BaseModel):
    persona_id: int | None = None


@accounts_router.post("/{account_id}/persona")
async def assign_account_persona_endpoint(account_id: int, req: PersonaAssign):
    """Assign an account to a persona (or clear it with persona_id=null)."""
    from database import accounts as adb, personas as pdb
    conn = _accounts_conn()
    try:
        if not adb.get_account(conn, account_id):
            raise HTTPException(status_code=404, detail="Account not found")
        if req.persona_id is not None and not pdb.get_persona(conn, req.persona_id):
            raise HTTPException(status_code=404, detail="Persona not found")
        pdb.assign_account_persona(conn, account_id, req.persona_id)
    finally:
        conn.close()
    return {"ok": True}


# ── Personas CRUD (cross-platform account grouping) ───────────────────
# A persona bundles accounts across platforms into one logical identity. The
# account→persona link lives on accounts.persona_id (the assign endpoint above);
# this router manages the persona rows + per-persona combined stats.

personas_router = APIRouter(prefix="/api/personas", tags=["personas"])


class PersonaCreate(BaseModel):
    name: str
    color: str = "#6c8cff"


class PersonaUpdate(BaseModel):
    name: str | None = None
    color: str | None = None
    sort_order: int | None = None
    # Per-persona posting defaults (gap-wave-3 §1)
    default_platforms: str | None = None    # CSV of platform codes
    default_rating: str | None = None       # general | mature | adult | ''
    preferred_post_time: str | None = None  # "HH:MM", '' = none
    preferred_post_tz: str | None = None    # IANA zone of that time; '' = the operator's zone


@personas_router.get("")
async def list_personas_endpoint():
    """All personas (each with combined stats + its accounts) + the Unassigned bucket."""
    from database import accounts as adb, personas as pdb
    conn = _accounts_conn()
    try:
        groups = pdb.list_accounts_by_persona(conn)
        out = []
        for p in pdb.list_personas(conn):
            pid = p["persona_id"]
            p["accounts"] = groups.get(pid, [])
            p["stats"] = pdb.persona_stats(conn, pid)
            out.append(p)
        unassigned = groups.get(None, [])
    finally:
        conn.close()
    return {"personas": out, "unassigned": unassigned, "platform_names": adb.PLATFORM_NAMES}


@personas_router.get("/{persona_id}")
async def get_persona_endpoint(persona_id: int):
    """One persona + its accounts (each with per-account stats) + combined stats."""
    from database import accounts as adb, personas as pdb
    conn = _accounts_conn()
    try:
        p = pdb.get_persona(conn, persona_id)
        if not p:
            raise HTTPException(status_code=404, detail="Persona not found")
        accts = [a for a in adb.list_accounts(conn) if a.get("persona_id") == persona_id]
        for a in accts:
            a["stats"] = adb.account_stats(conn, a["account_id"], a["platform"])
        p["accounts"] = accts
        p["stats"] = pdb.persona_stats(conn, persona_id)
    finally:
        conn.close()
    return {"persona": p, "platform_names": adb.PLATFORM_NAMES}


@personas_router.post("")
async def create_persona_endpoint(req: PersonaCreate):
    from database import personas as pdb
    conn = _accounts_conn()
    try:
        pid = pdb.create_persona(conn, req.name, color=req.color)
        persona = pdb.get_persona(conn, pid)
    finally:
        conn.close()
    logger.info("Created persona #%s (%s)", pid, req.name)
    return {"ok": True, "persona": persona}


def _valid_zone(z):
    """'' / None pass through; anything else must be a zone zoneinfo knows (spec 016)."""
    if not z:
        return z
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(z)
    except Exception:
        raise HTTPException(status_code=400, detail=f"Unknown time zone: {str(z)[:60]}")
    return z


@personas_router.patch("/{persona_id}")
async def update_persona_endpoint(persona_id: int, req: PersonaUpdate):
    from database import personas as pdb
    conn = _accounts_conn()
    try:
        if not pdb.get_persona(conn, persona_id):
            raise HTTPException(status_code=404, detail="Persona not found")
        pdb.update_persona(conn, persona_id, name=req.name, color=req.color,
                           sort_order=req.sort_order,
                           default_platforms=req.default_platforms,
                           default_rating=req.default_rating,
                           preferred_post_time=req.preferred_post_time,
                           preferred_post_tz=_valid_zone(req.preferred_post_tz))
        persona = pdb.get_persona(conn, persona_id)
    finally:
        conn.close()
    return {"ok": True, "persona": persona}


@personas_router.delete("/{persona_id}")
async def delete_persona_endpoint(persona_id: int):
    """Delete a persona; its accounts fall back to Unassigned (persona_id NULL)."""
    from database import personas as pdb
    conn = _accounts_conn()
    try:
        if not pdb.get_persona(conn, persona_id):
            raise HTTPException(status_code=404, detail="Persona not found")
        pdb.delete_persona(conn, persona_id)
    finally:
        conn.close()
    logger.info("Deleted persona #%s", persona_id)
    return {"ok": True}
