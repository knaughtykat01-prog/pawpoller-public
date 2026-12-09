"""Headless server entry point -- pollers + dashboard, no GUI.

Replicates main.py's daemon thread boot sequence minus all desktop
dependencies (pywebview, pystray, Pillow, winotify).  Designed for
Docker / Linux server deployment (e.g. Oracle Cloud ARM VM).

Usage:
    python server.py              # default port 8420
    python server.py --port 9000  # custom port
"""

import argparse
import logging
import os
import signal
import sys
import threading

import uvicorn

import config
from database.db import init_db


# ── Logging ───────────────────────────────────────────────────
# Dual-output: stdout for Docker log visibility + persistent file.
# The file handler ROTATES (10 MB × 5) so long-running servers don't grow
# the log unbounded on the data volume.

from logging.handlers import RotatingFileHandler

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        RotatingFileHandler(
            str(config.LOGS_DIR / "server.log"),
            maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8",
        ),
    ],
)
# Log times are UTC on every install (spec 016): the line format stays exactly as update.sh's
# startup-log gate expects (date time [LEVEL]); only the clock behind it is fixed.
logging.Formatter.converter = __import__('time').gmtime

# Strip credentials from every record before any handler sees it (2.193.1).
# httpx logs the full request URL at INFO, and Threads/Instagram/Tumblr/Telegram
# carry tokens in the query string or path — so `docker compose logs` and
# server.log were both printing live credentials. Installed immediately after
# basicConfig so no request logging can precede it.
import log_redaction
log_redaction.install()
config.refresh_log_secrets()   # seed the secret list; config pushes on every save

logger = logging.getLogger("server")

# CF proxy debug logging is extremely verbose (every request/response/cookie).
# Only enable when actively debugging proxy issues via PAWPOLLER_DEBUG_PROXY=1.
if os.environ.get("PAWPOLLER_DEBUG_PROXY"):
    logging.getLogger("polling.cf_proxy").setLevel(logging.DEBUG)


# ── Env-to-settings seeding ──────────────────────────────────
# On headless deployments there is no UI to configure credentials.
# If environment variables are set (e.g. via Docker .env file),
# seed them into settings.json so pollers pick them up through
# the normal config.get_settings() path.

_ENV_TO_SETTINGS = {
    # Installed servers (4.14.0): the installer names a backups folder and turns auto-backup on.
    "PAWPOLLER_AUTO_BACKUP_DIR": "auto_backup_dir",
    "PAWPOLLER_AUTO_BACKUP":     "auto_backup_enabled",
    # 4.70.0 (spec 034): hosted seats keep 14 nightly backups on the home box's backup disk.
    "PAWPOLLER_AUTO_BACKUP_KEEP": "auto_backup_keep",
    "IB_USERNAME":      "username",
    "IB_PASSWORD":      "password",
    "FA_USERNAME":      "fa_username",
    "FA_COOKIE_A":      "fa_cookie_a",
    "FA_COOKIE_B":      "fa_cookie_b",
    "WS_API_KEY":       "ws_api_key",
    # SoFurry: PAT only since 3.4.0. SF_USERNAME/SF_PASSWORD are deliberately NOT
    # mapped any more — seeding them would re-create the very keys
    # migrate_sofurry_credentials() deletes, on every single restart (the BUG-004
    # pattern that defeated the dashboard-password migration in 2.14.6).
    "SF_API_TOKEN":     "sf_api_token",
    "SF_DISPLAY_NAME":  "sf_display_name",
    "SQW_USERNAME":     "sqw_username",
    "SQW_PASSWORD":     "sqw_password",
    "SQW_TARGET_USER":  "sqw_target_user",
    "AO3_USERNAME":     "ao3_username",
    "AO3_PASSWORD":     "ao3_password",
    "AO3_TARGET_USER":  "ao3_target_user",
    "DA_COOKIE":        "da_cookie",
    "DA_TARGET_USER":   "da_target_user",
    "WP_TARGET_USER":   "wp_target_user",
    "IK_TARGET_USER":   "ik_target_user",
    "BSKY_IDENTIFIER":    "bsky_identifier",
    "BSKY_APP_PASSWORD":  "bsky_app_password",
    "TW_AUTH_TOKEN":      "tw_auth_token",
    "TW_CT0":             "tw_ct0",
    "TW_TARGET_USER":     "tw_target_user",
    "MAST_INSTANCE_URL":  "mast_instance_url",
    "MAST_ACCESS_TOKEN":  "mast_access_token",
    "TUM_API_KEY":        "tum_api_key",
    "TUM_BLOG":           "tum_blog",
    "PIX_REFRESH_TOKEN":  "pix_refresh_token",
    "PIX_USER_ID":        "pix_user_id",
    "THR_ACCESS_TOKEN":   "thr_access_token",
    "THR_USER_ID":        "thr_user_id",
    "IG_ACCESS_TOKEN":    "ig_access_token",
    "IG_USER_ID":         "ig_user_id",
    "IG_PUBLIC_BASE_URL": "ig_public_base_url",
    "E621_USERNAME":      "e621_username",
    "E621_API_KEY":       "e621_api_key",
    "TELEGRAM_BOT_TOKEN": "telegram_bot_token",
    "TELEGRAM_CHAT_ID":   "telegram_chat_id",
    "TELEGRAM_ENABLED":   "telegram_enabled",
    "DASHBOARD_PASSWORD":  "dashboard_password",
    "DASHBOARD_USER":      "dashboard_user",
    "CF_WORKER_URL":       "cf_worker_url",
    "CF_WORKER_KEY":       "cf_worker_key",
}

def _poll_offset_minutes() -> int:
    """Minutes to hold the first poll back (4.70.0, spec 034 R5).

    Ten hosted seats share one home IP; after the box reboots they'd all poll in the same
    minute. Each seat's .env gives it its own offset (0-59). Unset or bad means 0.
    """
    try:
        n = int(os.environ.get("PAWPOLLER_POLL_OFFSET_MINUTES") or 0)
    except ValueError:
        return 0
    return min(max(n, 0), 59)


def _seed_settings_from_env():
    """One-time bootstrap from env vars into settings on a fresh install.

    Only fills in fields that are MISSING or EMPTY — never overwrites an
    existing value. The UI is the source of truth for credentials once
    they've been set; .env exists purely to bootstrap a brand-new container
    so the first poll cycle has something to authenticate with.

    Previously this function clobbered any UI-set value that differed from
    the env var, which meant credentials silently reverted to .env on every
    container restart. If you need to *change* a credential, do it through
    the Settings UI.
    """
    settings = config.get_settings()
    updates = {}
    for env_key, settings_key in _ENV_TO_SETTINGS.items():
        val = os.environ.get(env_key)
        if not val and env_key == "IG_PUBLIC_BASE_URL":
            # Hosted seats only get the general public address (homebox.sh); it's the same
            # host, and without it Instagram skipped rung 1 and fell to the relay (IGSEAT).
            val = os.environ.get("PAWPOLLER_PUBLIC_BASE_URL")
        if not val:
            continue
        existing = settings.get(settings_key)
        if existing:
            # UI/vault already has a value — leave it alone.
            continue
        if settings_key in ("telegram_enabled", "auto_backup_enabled"):
            updates[settings_key] = val.lower() in ("true", "1", "yes")
        elif settings_key == "auto_backup_keep":
            try:
                updates[settings_key] = max(1, int(val))
            except ValueError:
                logger.warning("PAWPOLLER_AUTO_BACKUP_KEEP=%r isn't a number; ignored", val)
        else:
            updates[settings_key] = val
    if updates and config.vault_locked():
        # BGSTART: the vault's key isn't available yet; a login written now would be refused (VaultLocked) and
        # "missing" above only means "not readable yet". Settings that aren't logins are still seeded.
        skipped = [k for k in updates if config.is_credential_key(k)]
        updates = {k: v for k, v in updates.items() if k not in skipped}
        if skipped:
            logger.warning("The credential vault is locked, so %d login(s) from the environment weren't seeded.",
                           len(skipped))
    if updates:
        config.save_settings(updates)
        logger.info("Seeded %d credential(s) from environment (first-run only): %s",
                     len(updates), ", ".join(updates.keys()))


# ── Auth Migration ────────────────────────────────────────────


def _start_poll_orchestrator():
    """Unified poll + digest scheduler.  One thread, one clock.

    Replaces the 11 separate per-platform poller threads AND the digest
    scheduler.  Every cycle:
      1. Poll all configured platforms concurrently
      2. Send ONE consolidated Telegram summary
      3. If regular digest is due → send digest
      4. If weekly digest is due → send weekly digest
      5. Sleep for poll_interval_minutes

    The poll interval is intended to be a divisor of the digest interval
    (e.g. poll every 4h, digest every 12h = digest fires every 3rd cycle).
    This guarantees fresh data for every digest without double-polling.

    Runs regardless of polling_paused for the sleep/schedule logic, but
    skips actual polling when paused.  Manual /poll commands still work
    via the bot thread calling the individual poll functions directly.
    """
    import asyncio
    import time as _time
    from datetime import datetime, timezone
    from polling.telegram import (
        send_digest_report, send_weekly_digest_report,
        send_consolidated_poll_summary, check_goals,
    )
    import polling.telegram as _tg

    def _get_poll_interval() -> int:
        """Read unified poll interval from settings (in seconds)."""
        minutes = config.get_settings().get("poll_interval_minutes", 240)
        allowed = config.allowed_interval(minutes)
        if allowed != int(minutes or 0) and config.hosted_intervals() is not None:
            # 4.74.0 (spec 039): a value saved before the list existed is rounded once, with the notice.
            config.save_settings({"poll_interval_minutes": minutes})
        return max(allowed, 15) * 60

    def _get_digest_interval() -> int:
        hours = config.get_settings().get("telegram_digest_interval_hours", 6)
        return max(int(hours), 1) * 60 * 60

    def _seconds_until_next(key: str, interval_seconds: int) -> float:
        MIN_STARTUP_DELAY = 300
        last = config.get_settings().get(key)
        if last:
            try:
                last_dt = datetime.fromisoformat(last)
                if last_dt.tzinfo is None:
                    last_dt = last_dt.replace(tzinfo=timezone.utc)
                elapsed = (datetime.now(timezone.utc) - last_dt).total_seconds()
                remaining = interval_seconds - elapsed
                if remaining > MIN_STARTUP_DELAY:
                    return remaining
                return 0  # Due now (or overdue)
            except (ValueError, TypeError):
                pass
        return 0  # No record — due now

    def _digest_due() -> bool:
        return _seconds_until_next("last_digest_sent_at", _get_digest_interval()) <= 60

    def _session_check_due() -> bool:
        # Re-validate platform sessions ~every 6 h (independent of the digest
        # and of polling pause). Startup runs an immediate check separately.
        return _seconds_until_next("last_session_check_at", 6 * 60 * 60) <= 60

    def _weekly_digest_due() -> bool:
        settings = config.get_settings()
        if not settings.get("telegram_weekly_digest", True):
            return False
        return _seconds_until_next("last_weekly_digest_sent_at", 7 * 24 * 60 * 60) <= 60

    def _email_digest_due() -> bool:
        settings = config.get_settings()
        if not settings.get("email_digest_enabled", False):
            return False
        # After a failed send, wait 6 hours before trying again rather than retrying
        # on every poll (DIGESTFAIL); the error is on the bell and the Settings tab.
        if settings.get("last_email_digest_error") and \
                _seconds_until_next("last_email_digest_error_at", 6 * 60 * 60) > 60:
            return False
        days = int(settings.get("email_digest_interval_days", 7) or 7)
        return _seconds_until_next("last_email_digest_sent_at", days * 24 * 60 * 60) <= 60

    async def _poll_all() -> list[dict]:
        """Poll all configured platforms concurrently.

        Returns a list of result dicts, each with 'platform' and either
        'stats' (success) or 'error' (failure).
        """
        from polling.multi_account import get_poll_cycles

        settings = config.get_settings()
        from polling.notifications import describe_error
        from database.db import get_connection
        from database import accounts as accounts_db

        # Every platform enumerates its ENABLED accounts (polled sequentially
        # within a platform to respect per-IP rate limits).
        #
        # 4.3.2: this was a hand-written twenty-entry copy of get_poll_cycles(),
        # with a comment in multi_account.py obliging whoever added a platform
        # to keep the two in sync. The desktop's copy of the same fact drifted
        # by four platforms before anyone noticed, so there is now one list.
        account_aware = get_poll_cycles()

        # Ensure every configured platform has its default account row (covers
        # creds added since the last startup migration), then read enabled ones.
        conn = get_connection()
        try:
            accounts_db.seed_default_accounts(conn, settings)
            enabled_accounts = accounts_db.list_accounts(conn, enabled_only=True)
        finally:
            conn.close()
        accts_by_platform: dict[str, list] = {}
        for a in enabled_accounts:
            accts_by_platform.setdefault(a["platform"], []).append(a)

        # X round-robin: the scraper backends share one per-IP rate budget and
        # the datacenter IP throttles after ~2 account-scrapes per window, so
        # they always poll only the N least-recently-polled accounts and rotate
        # the rest. Only when the IP-agnostic official API is the *primary* path
        # can we poll every account each cycle (unless the user throttles to save
        # paid reads via tw_roundrobin_save_tokens). Since 2.119.0 gallery-dl is
        # the default primary and the official API is a paid fallback, so
        # "official is primary" = official enabled AND no scraper preempts it.
        # selection is from tw_poll_log timestamps so it's fair across redeploys.
        tw_accts = accts_by_platform.get("tw", [])
        if tw_accts:
            from polling.roundrobin import select_roundrobin, effective_batch
            from clients.tw import official_api as _tw_official, gallerydl as _tw_gdl
            _official_primary = (_tw_official.is_enabled(settings)
                                 and not _tw_gdl.is_enabled(settings))
            _configured = int(settings.get("tw_roundrobin_batch", config.TW_ROUNDROBIN_BATCH) or 0)
            tw_batch = effective_batch(
                _configured, official_primary=_official_primary,
                save_tokens=bool(settings.get("tw_roundrobin_save_tokens", False)))
            if tw_batch and len(tw_accts) > tw_batch:
                from database import tw_queries as _twq
                _c = get_connection()
                try:
                    _last_poll = _twq.get_tw_last_poll_by_account(_c)
                finally:
                    _c.close()
                selected = select_roundrobin(tw_accts, tw_batch, _last_poll)
                accts_by_platform["tw"] = selected
                _reason = "save-tokens" if _official_primary else "per-IP throttle"
                logger.info("TW round-robin (%s): polling %d/%d accounts this cycle (%s)",
                            _reason, len(selected), len(tw_accts),
                            ", ".join(str(a.get("label") or a["account_id"]) for a in selected))

        # All 15 platforms are now account-aware — no legacy single-account path.
        legacy_checks: list = []

        async def _poll_accounts(platform, fn, accts):
            """Poll each enabled account on one platform, in sequence."""
            out = []
            check = accounts_db.DEFAULT_CRED_CHECKS.get(platform, lambda s: True)
            from polling.rate_limit import tw_account_stagger
            polled_count = 0
            for a in accts:
                creds = config.resolve_account_credentials(
                    platform, a["account_id"], bool(a["is_default"]), settings)
                if not check(creds):
                    continue  # account has no usable credentials — skip
                # Space X account polls into bursts so polling all of them never
                # trips the per-IP throttle (no-op for other platforms / first burst).
                await tw_account_stagger(platform, polled_count, settings)
                polled_count += 1
                label = a.get("label") or platform
                # Tag this account onto the task context so per-cycle instant
                # alerts (maybe_send_telegram_summary) can label which account /
                # persona they belong to. Isolated per gathered platform task.
                from polling.notifications import current_alert_account
                current_alert_account.set((platform, a["account_id"]))
                try:
                    stats = await fn(a["account_id"])
                    out.append({"platform": platform, "account_id": a["account_id"],
                                "label": label, "stats": stats or {}})
                except Exception as e:  # noqa: BLE001 — one account must not kill the cycle
                    out.append({"platform": platform, "account_id": a["account_id"],
                                "label": label, "error": describe_error(e)})
            return out

        async def _poll_legacy(platform, fn):
            try:
                stats = await fn()
                return [{"platform": platform, "stats": stats or {}}]
            except Exception as e:  # noqa: BLE001
                return [{"platform": platform, "error": describe_error(e)}]

        # Per-platform pause: platforms whose code is in polling_paused_platforms
        # are skipped this cycle (distinct from the global polling_paused flag,
        # which skips the whole cycle upstream). Manual "Poll Now" still works.
        paused_platforms = set(settings.get("polling_paused_platforms", []) or [])
        if paused_platforms:
            logger.info("Per-platform pause active — skipping: %s",
                        ", ".join(sorted(paused_platforms)))

        # Build one task group per platform — account-aware platforms poll their
        # accounts sequentially inside the group; groups run concurrently.
        tasks = []
        for plat, fn in account_aware.items():
            if plat in paused_platforms:
                continue
            accts = accts_by_platform.get(plat, [])
            if accts:
                tasks.append(_poll_accounts(plat, fn, accts))
        for creds_ok, plat, fn in legacy_checks:
            if creds_ok and plat not in paused_platforms:
                tasks.append(_poll_legacy(plat, fn))

        if not tasks:
            logger.info("No platforms configured — skipping poll cycle")
            return []

        logger.info("Polling %d platform group(s)...", len(tasks))

        # Suppress individual per-platform Telegram summaries/errors —
        # we send one consolidated message after all polls complete.
        _tg.orchestrated_poll_active = True
        try:
            grouped = await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            _tg.orchestrated_poll_active = False

        results = []
        for g in grouped:
            if isinstance(g, BaseException):   # incl. CancelledError, which isn't an Exception
                logger.warning("Poll task group crashed: %s", describe_error(g))
                continue
            results.extend(g)
        for r in results:
            if "error" in r:
                logger.warning("Poll %s failed: %s", r["platform"], r["error"])
        return results

    from polling import schedule as _schedule

    async def _wait_for_slot():
        """4.72.0 (spec 037): a seat waits for its next clock slot (start minute + k x interval, UTC).

        Sleeps in steps of at most a minute so a changed interval moves the next slot straight away (FR-005).
        """
        off = _schedule.offset_minutes() or 0
        iv = _get_poll_interval()
        target = _schedule.next_slot(_time.time(), off, iv)
        logger.info("Next poll at %s UTC (slot)", datetime.fromtimestamp(target, timezone.utc).strftime("%H:%M"))
        while True:
            remaining = target - _time.time()
            if remaining <= 0:
                return
            await asyncio.sleep(min(remaining, 60))
            if _get_poll_interval() != iv:
                iv = _get_poll_interval()
                target = _schedule.next_slot(_time.time(), off, iv)
                logger.info("Poll interval changed: next poll at %s UTC (slot)",
                            datetime.fromtimestamp(target, timezone.utc).strftime("%H:%M"))

    async def _run():
        _slots = _schedule.slot_mode()
        # Brief startup delay so uvicorn is ready and settings are seeded. On a seat the offset also spreads the
        # start-up session check below, so seats don't all probe every site from the box's address at once.
        _offset = _poll_offset_minutes()
        if _offset:
            logger.info("Poll start offset: %d min (hosted seat)", _offset)
        await asyncio.sleep(5 + 60 * _offset)
        _first_cycle = True
        poll_interval = _get_poll_interval()
        logger.info("Poll orchestrator started (interval: %d min)",
                     poll_interval // 60)

        # Validate platform sessions once, up front, so the dashboard banner +
        # Settings status dots reflect real cookie/token validity within a
        # minute of startup — independent of the poll-skip logic below (which
        # can defer the first poll by hours). 8 serial probes; gentle on limits.
        try:
            from polling.session_check import check_all as _check_sessions
            await _check_sessions()
            config.save_settings({"last_session_check_at": datetime.now(timezone.utc).isoformat()})
        except Exception as e:
            logger.warning("Initial session check failed: %s", e)

        # Skip the immediate first poll if the last cycle was recent enough.
        # This prevents hammering platforms on every app restart / deploy.
        secs_until = _seconds_until_next("last_poll_completed_at", poll_interval)
        if _slots:
            # A seat always starts at its next slot: never straight away, never a catch-up (FR-002/FR-003).
            # As before, the first cycle is silent when the last poll is overdue (never polled, or stopped a while),
            # so a backlog doesn't arrive as a burst of "new" alerts.
            _first_cycle = secs_until <= 60
            await _wait_for_slot()
        elif secs_until > 60:
            wait_min = int(secs_until / 60)
            logger.info("Skipping startup poll — last cycle was recent, next in %d min", wait_min)
            _first_cycle = False
            await asyncio.sleep(secs_until)

        while True:
            paused = config.get_settings().get("polling_paused", False)

            # Session validity is independent of polling — re-check on its own
            # ~6 h cadence even while polling is paused, so the banner stays
            # honest about expired cookies.
            if _session_check_due():
                try:
                    from polling.session_check import check_all as _check_sessions
                    await _check_sessions()
                    config.save_settings({"last_session_check_at": datetime.now(timezone.utc).isoformat()})
                except Exception as e:
                    logger.warning("Session check failed: %s", e)

            if not paused:
                start = _time.time()
                results = await _poll_all()
                duration = _time.time() - start

                # Record completion time so next restart knows when we last polled
                config.save_settings({
                    "last_poll_completed_at": datetime.now(timezone.utc).isoformat(),
                })

                if _first_cycle:
                    logger.info("First poll cycle complete — notifications suppressed "
                                "(%d platforms in %.1fs)", len(results), duration)
                    _first_cycle = False
                else:
                    # Consolidated Telegram summary
                    try:
                        await send_consolidated_poll_summary(results, duration)
                    except Exception as e:
                        logger.warning("Consolidated summary failed: %s", e)

                    # Single goal check for all platforms (replaces 11
                    # per-poller check_goals calls suppressed during
                    # orchestrated polls).
                    try:
                        await check_goals()
                    except Exception as e:
                        logger.warning("Goal check failed: %s", e)

                    # Check if regular digest is due
                    if _digest_due():
                        try:
                            await send_digest_report()
                        except Exception as e:
                            logger.error("Digest report failed: %s", e)

                    # Weekly digest piggy-backs on the regular cycle
                    if _weekly_digest_due():
                        try:
                            await send_weekly_digest_report()
                        except Exception as e:
                            logger.error("Weekly digest report failed: %s", e)

                    # Weekly EMAIL digest (deterministic, templated — no AI). Runs
                    # in an executor so the blocking SMTP send never stalls the loop.
                    if _email_digest_due():
                        try:
                            from polling.email_digest import send_weekly_email_digest
                            await asyncio.get_event_loop().run_in_executor(
                                None, send_weekly_email_digest)
                        except Exception as e:
                            logger.error("Weekly email digest failed: %s", e)
            else:
                logger.info("Poll cycle skipped — polling is paused")

            if _slots:
                await _wait_for_slot()
                continue
            interval_min = _get_poll_interval() // 60
            logger.info("Next poll cycle in %d minutes", interval_min)
            await asyncio.sleep(_get_poll_interval())

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(_run())
    except Exception as e:
        logger.debug("Poll orchestrator thread exiting: %s", e)


# ── Legacy per-platform starters (removed) ───────────────────
# The 11 individual _start_XX_poller() functions and _start_digest_scheduler()
# have been replaced by _start_poll_orchestrator() above.  The poll cycle
# functions themselves (polling/*.py) are unchanged and still callable by
# the /poll bot command for manual single-platform triggers.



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


def _start_server(host: str, port: int):
    """Run uvicorn in a daemon thread."""
    logger.info("Uvicorn thread starting on %s:%d ...", host, port)
    try:
        import dashboard
        from dashboard import app as dash_app
        dashboard.SIGNUP_GATES = True   # 4.67.0 (spec 033): the account + Terms gates
        uvicorn.run(
            dash_app, host=host, port=port, log_level="info",
            # Behind a reverse proxy (the maintainer's Caddy terminates TLS for
            # pawpoller.syncopates.app), honour X-Forwarded-Proto/-For so
            # request.url.scheme is https — the dashboard session cookie's
            # Secure flag depends on it (routes/dashboard_auth.py) — and
            # request.client.host is the real client, not the proxy. Default
            # trusts only 127.0.0.1; PAWPOLLER_FORWARDED_IPS widens it.
            proxy_headers=True,
            forwarded_allow_ips=config.DASHBOARD_FORWARDED_IPS,
        )
    except Exception as e:
        logger.error("Uvicorn failed to start: %s", e, exc_info=True)


# ── Main ──────────────────────────────────────────────────────

def _reset_password(port: int | None = None) -> int:
    """Set a new dashboard password from the machine's own console (4.34.1, PWRESET).

    There was no way back from a forgotten password on a frozen install. The old guides
    promised `auth.reset_admin_password(...)`, which does not exist, and "change
    DASHBOARD_PASSWORD in .env", which is ignored once a hash exists —
    `migrate_dashboard_auth` only seeds an EMPTY vault. Docker users can run Python
    inside the container; a packaged .exe has no Python to run, so they were simply
    locked out of their own install.

    Why this is safe to expose, and why it is a flag rather than a screen: running it
    requires a shell on the machine, and anyone with that already has the data directory
    — the vault, the database and every stored credential sit there. It grants nothing
    that position did not already give. A loopback-only reset SCREEN would be weaker:
    it would answer the network, and "loopback only" is exactly the assumption an
    X-Forwarded-For spoof attacks (see config.py on why PAWPOLLER_FORWARDED_IPS must
    never be `*`).

    The password is read from a prompt, never an argument, so it does not land in shell
    history or in the process list where any local user could read it.

    4.92.3 (TOTPRESET): with two-step sign-in on, it then asks whether to turn that off too. A desktop install that
    lost its authenticator app and its backup codes had no way back in: this reset left 2FA on. Same reasoning as the
    password: it needs this machine's console, and that already has the vault holding the 2FA key.
    """
    import getpass

    # Spec 058 FR-008: PawPoller still running would write its own settings over the new
    # password. It checks the usual port and the one this command was given (--port N), so a
    # server started on another port is seen too (SEC058). ponytail: only sees this machine,
    # so a Docker reset in its own container can't tell; the Docker steps stop the app first.
    if _app_running(config.DASHBOARD_PORT, port or config.DASHBOARD_PORT):
        # Plain ASCII: an old console code page garbles arrows (SEC058).
        print("PawPoller is still open. Close it (right-click the tray icon, then Quit), then run this again.")
        return 1
    import warnings
    try:
        with warnings.catch_warnings():
            # getpass falls back to SHOWING what is typed when it can't hide it, with only a warning.
            warnings.simplefilter("error", getpass.GetPassWarning)
            pw = getpass.getpass("New dashboard password: ")
            again = getpass.getpass("Type it again: ")
    except getpass.GetPassWarning:
        print("This window can't hide what you type, so nothing was asked. Run it in a normal terminal window.")
        return 1
    except (EOFError, KeyboardInterrupt):
        print("")
        print("Cancelled. Nothing was changed.")
        return 1
    if pw != again:
        print("Those did not match. Nothing was changed.")
        return 1
    if len(pw) < 8:
        print("Too short: use at least 8 characters. Nothing was changed.")
        return 1
    # BGSTART: this console run has no keyring worker of its own; ask once, with a time limit.
    config.ask_keyring_now()
    if config.vault_unavailable() and not config.vault_locked():
        print("PawPoller can't open the saved logins on this computer, so they are kept aside (not deleted) and "
              "the new password starts a fresh store. Enter your site logins again in Settings after you sign in.")
    try:
        config.save_settings({"auth_password_hash": config.hash_password(pw)})
        config.rotate_session_secret()   # every signed-in browser is signed out, as the emailed reset does
    except Exception as e:
        print(f"Could not save the new password: {e}")
        return 1
    print("Password changed.")
    if config.get_settings().get("auth_totp_enabled"):
        if not _ask_yes("Two-step sign-in is on. Turn it off too? Only if you've lost your authenticator app and your "
                        "backup codes. Type y and press Enter to turn it off, or just press Enter to keep it: "):
            print("Two-step sign-in stays on.")
        elif _app_running(config.DASHBOARD_PORT, port or config.DASHBOARD_PORT):
            # SEC4923 (2): the question can wait while PawPoller is started, and it would write its settings back.
            print("PawPoller was started while this asked, so two-step sign-in stays on. Close PawPoller and run this "
                  "again to turn it off.")
        else:
            try:
                config.delete_settings_keys(["auth_totp_secret", "auth_totp_enabled",
                                             "auth_totp_pending_secret", "auth_totp_backup_codes"])
            except Exception as e:                   # SEC4923 (3): said in the window, which stays open to be read
                print(f"Could not turn two-step sign-in off: {e}")
                return 1
            logger.info("TOTP 2FA disabled by the console reset")
            print("Two-step sign-in is off. Once you're in, turn it on again in Settings, then Security, with a new key.")
    print("Start PawPoller again and sign in.")
    print("If someone else may have got in, open Settings, then Security, then API keys, and remove any you don't recognise.")
    return 0


def _ask_yes(prompt: str) -> bool:
    """A yes/no question in the reset's console; anything but y or yes is no. The Windows build is a windowed
    program with no stdin, so there it reads the console itself, as getpass does. Elsewhere it reads the terminal
    as getpass does, never stdin (SEC4923 (1)): `yes | ... --reset-password` must not answer it; no terminal is no."""
    print(prompt, end="", flush=True)
    if sys.platform == "win32":
        import msvcrt
        typed: list[str] = []
        while (ch := msvcrt.getwche()) not in ("\r", "\n"):
            if ch == "\x03":   # Ctrl+C
                print("", flush=True)
                return False
            if ch == "\b":
                typed = typed[:-1]
            else:
                typed.append(ch)
        print("", flush=True)
        answer = "".join(typed)
    else:
        try:
            with open("/dev/tty", encoding="utf-8", errors="replace") as tty:
                answer = tty.readline()
        except (OSError, KeyboardInterrupt):
            answer = ""
    return answer.strip().lower() in ("y", "yes")


def _app_running(*ports: int) -> bool:
    """Whether PawPoller answers on any of these ports on this machine (default: the dashboard's)."""
    import urllib.error
    import urllib.request
    for port in dict.fromkeys(ports or (config.DASHBOARD_PORT,)):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1)
            return True
        except urllib.error.HTTPError:
            return True   # it answered, with an error: still running
        except Exception:
            continue
    return False


def main():
    parser = argparse.ArgumentParser(description="PawPoller headless server")
    parser.add_argument("--port", type=int, default=config.DASHBOARD_PORT,
                        help="Dashboard port (default: %(default)s)")
    parser.add_argument("--host", type=str, default="0.0.0.0",
                        help="Bind address (default: %(default)s)")
    parser.add_argument("--reset-password", action="store_true",
                        help="Set a new dashboard password and exit. Must be run on "
                             "the machine itself; asks for the new password at the "
                             "prompt so it never lands in shell history.")
    args = parser.parse_args()

    if args.reset_password:
        raise SystemExit(_reset_password(args.port))

    # BGSTART (R7.4): a server has no worker asking the keyring for it; one bounded ask before anything decides
    # sign-in or seeds logins. Most servers keep their key in PAWPOLLER_VAULT_KEY or .vault_key and skip this.
    config.ask_keyring_now()

    # SECURITY: don't silently expose an unauthenticated dashboard.
    if args.host not in ("127.0.0.1", "::1", "localhost") and not config.is_dashboard_auth_required():
        logger.warning(
            "SECURITY: binding to %s with NO dashboard password set — the "
            "dashboard and its API (including stored platform credentials) are "
            "exposed with no authentication. Set DASHBOARD_PASSWORD (or complete "
            "setup), and/or bind to 127.0.0.1 behind a reverse proxy.",
            args.host,
        )

    # Graceful shutdown event
    shutdown_event = threading.Event()

    def _handle_signal(signum, frame):
        signame = signal.Signals(signum).name
        logger.info("Received %s -- shutting down.", signame)
        shutdown_event.set()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    # Step 1: Database
    logger.info("Initialising database...")
    init_db()
    # Posts cut off by the last shutdown show as "not sent" in the bell (055).
    from posting.manager import mark_restart_leftovers
    mark_restart_leftovers()
    # Cleaned picture copies a crash left behind (spec 071); never stops start-up.
    try:
        from posting import metadata_strip
        metadata_strip.sweep_stale()
    except Exception:  # noqa: BLE001
        pass

    # Step 2: Seed credentials from environment variables
    _seed_settings_from_env()

    # Step 2b: Migrate legacy plaintext password to bcrypt hash
    config.migrate_dashboard_auth()

    # Step 2b-i: Scrub the dead SoFurry login credentials (3.4.0 — PAT migration)
    config.migrate_sofurry_credentials()
    config.migrate_browser_login_usernames()
    config.migrate_meta_user_ids()
    # People (4.6.0): link pre-4.6.0 artist snapshots to their registry rows.
    from posting import artwork_reader as _artwork_reader
    _artwork_reader.link_artist_keys()

    # Step 2b-ii: Vault is always-on — sweep any plaintext credentials into
    # the vault BEFORE pollers/threads read settings (idempotent, cheap).
    _vault_migrated = config.ensure_vault()
    if _vault_migrated:
        logger.info("Credential vault: migrated %d plaintext field(s)", _vault_migrated)

    # Step 2c: Force setup_mode = "server" on first run. The headless
    # container is unambiguously the server side of any pairing — we
    # never want it to fall through to "standalone" inference and stop
    # polling for itself, and we never want it to try to push settings
    # to a configured posting_server_url (that'd be a loopback storm).
    _settings_now = config.get_settings()
    if _settings_now.get("setup_mode") != config.SETUP_MODE_SERVER:
        config.save_settings({"setup_mode": config.SETUP_MODE_SERVER})
        logger.info("setup_mode set to 'server' (was %r)",
                    _settings_now.get("setup_mode"))

    # Step 3: Launch daemon threads
    # The poll orchestrator replaces the old 11 per-platform poller threads
    # and the digest scheduler with a single unified clock thread.
    from posting.scheduler import start_posting_scheduler
    from routes.backup_api import run_auto_backup_scheduler
    from mirror.watcher import run_drift_watcher
    from polling.trello_mirror import run_trello_mirror, run_trello_outbox

    threads = [
        ("Uvicorn",             lambda: _start_server(args.host, args.port)),
        ("Poll orchestrator",   _start_poll_orchestrator),
        ("Telegram bot",        _start_telegram_bot),
        ("Posting scheduler",   start_posting_scheduler),
        ("Auto-backup",         run_auto_backup_scheduler),
        # Trello board mirror (spec 006): reads, and the outbox that writes.
        # Self-gate on credentials and on THIS instance owning the connection.
        ("Trello mirror",       run_trello_mirror),
        ("Trello outbox",       run_trello_outbox),
        # Detects drift against the paired server; never applies anything.
        # Self-gates on mirror_auto_check + paired mode, re-read each tick, so
        # it costs nothing when off (3.18.0).
        ("Mirror drift watcher", run_drift_watcher),
    ]

    # Installed (dockerless) servers update themselves (4.12.0): the installer's unit sets
    # PAWPOLLER_SERVER_MANAGED=1 + PAWPOLLER_SERVER_ROOT; Docker and source runs never see them.
    import server_updater
    if server_updater.managed():
        threads.append(("Server self-update", server_updater.loop))

    for name, target in threads:
        logger.info("Starting %s...", name)
        t = threading.Thread(target=target, daemon=True, name=name)
        t.start()

    logger.info("PawPoller server ready at http://%s:%d", args.host, args.port)

    # Step 4: Block until signal
    shutdown_event.wait()
    logger.info("Server stopped.")


if __name__ == "__main__":
    main()
