"""Dashboard authentication API endpoints.

Self-hosted auth system for PawPoller: session cookies, bcrypt password
hashing, optional TOTP 2FA, API keys for programmatic access, and optional
Cloudflare Turnstile bot protection.

This is SEPARATE from the Inkbunny platform auth (routes/api.py /api/auth/*).
Dashboard auth controls who can access the PawPoller dashboard itself.
Inkbunny auth validates credentials against the live Inkbunny API for polling.
"""

from __future__ import annotations
import hashlib
import hmac
import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import JSONResponse

import config

logger = logging.getLogger(__name__)
dashboard_auth_router = APIRouter(prefix="/api/auth")

# Real dummy bcrypt hash (gap-wave-4): verified against when the username is
# wrong so a bad-username login pays the same bcrypt cost as a bad-password one,
# closing the timing side-channel that would otherwise enumerate valid usernames.
# Computed once at import (a valid hash — checkpw rejects malformed ones).
_DUMMY_HASH = config.hash_password("pawpoller-timing-dummy")


def _sanitize_for_log(value: str, limit: int = 64) -> str:
    """Make a user-supplied string safe to interpolate into a log line.

    Strips CR/LF and other control characters (so a crafted username can't
    forge additional log entries — ASVS V16.4.1) and caps the length.
    """
    if not value:
        return "-"
    cleaned = "".join(c for c in str(value) if c.isprintable() and c not in "\r\n")
    return (cleaned[:limit] + "…") if len(cleaned) > limit else (cleaned or "-")


# -- 2FA backup / recovery codes (gap-wave-4) --------------------------------
# 10 one-time codes issued at 2FA enable, shown ONCE, stored only as SHA-256
# hashes in the vault (`auth_totp_backup_codes`). Accepted at login and at
# disable so a lost authenticator can't lock the owner out. High-entropy random
# codes → SHA-256 is sufficient (same rationale as API keys), no bcrypt needed.
_BACKUP_CODE_COUNT = 10


def _clean_code(code) -> str:
    """A code as typed or pasted. Authenticator apps show a code as "123 456" (some copy it that way, some with a
    no-break space) and backup codes read "1a2b-3c4d", so every kind of space and the dashes are dropped first."""
    return re.sub(r"[\s-]", "", str(code or ""))


def _hash_backup_code(code: str) -> str:
    return hashlib.sha256(_clean_code(code).lower().encode("utf-8")).hexdigest()


def _six(code) -> str:
    """The six-digit code in what was typed. Authy lets an account be saved with 7- or 8-digit codes, and a longer code
    from the same key and moment always ENDS in the six-digit one (both are the same number cut to length), so it's
    no easier to guess. The old six-character box kept the first six digits instead, which never matched."""
    c = _clean_code(code)
    return c[-6:] if re.fullmatch(r"[0-9]{7,8}", c) else c


def _totp_ok(secret: str, code: str) -> bool:
    """A live authenticator code, allowing one 30-second step of clock drift either way."""
    import pyotp
    c = _six(code)
    return bool(c) and pyotp.TOTP(secret).verify(c, valid_window=1)


def _clock_offset(secret: str, code: str) -> int | None:
    """For a refused code only: the minutes from this machine's clock at which it WOULD be right, when that looks like a
    clock problem rather than a wrong code; None otherwise. Looks 15 minutes either side, then whole hours up to 14
    either way (a wrong time zone with the clock then set by hand), each give or take a step: about 140 times, so a
    random wrong code lands on one about once in 7,000 tries. It never accepts anything; it only explains a refusal."""
    import pyotp
    c = _six(code)
    if not re.fullmatch(r"[0-9]{6}", c):   # ASCII only: compare_digest refuses other digits
        return None
    totp, now = pyotp.TOTP(secret), int(time.time())
    offsets = [n * 30 for n in range(-30, 31) if abs(n) > 1] + [h * 3600 + n * 30 for h in range(-14, 15) if h for n in (-1, 0, 1)]
    # Every time is tried, not stopping at the first match, so how long a refusal takes says nothing.
    hits = [off for off in offsets if hmac.compare_digest(totp.at(now + off), c)]
    return round(min(hits, key=abs) / 60) if hits else None


def _clock_words(minutes: int) -> str:
    """Why a right-looking code was refused, for the owner turning 2FA on or off (they've given the password)."""
    n = abs(minutes)
    span = f"about {round(n / 60)} hour{'s' if round(n / 60) != 1 else ''}" if n >= 55 else f"about {n} minute{'s' if n != 1 else ''}"
    return (f"That code would be right {span} {'ahead of' if minutes > 0 else 'behind'} the clock on the computer running "
            "PawPoller, so one of the clocks is wrong. Set that computer and your phone to set the time (and time zone) "
            "automatically, then try a new code.")


def _generate_backup_codes() -> tuple[list[str], list[str]]:
    """Return (plaintext codes to show once, hashes to store)."""
    plain = ["-".join((secrets.token_hex(2), secrets.token_hex(2)))
             for _ in range(_BACKUP_CODE_COUNT)]
    return plain, [_hash_backup_code(c) for c in plain]


def _consume_backup_code(code: str, settings: dict) -> bool:
    """If `code` matches an unused backup-code hash, remove it and persist.
    Returns True on a successful consume. Constant-time per-candidate compare."""
    stored = list(settings.get("auth_totp_backup_codes") or [])
    if not stored or not code:
        return False
    target = _hash_backup_code(code)
    hit = None
    for h in stored:
        if hmac.compare_digest(str(h), target):
            hit = h
    if hit is None:
        return False
    stored.remove(hit)
    config.save_settings({"auth_totp_backup_codes": stored})
    return True


# -- Dashboard Status --------------------------------------------------------

@dashboard_auth_router.get("/dashboard-status")
def dashboard_status(request: Request):
    """Return current dashboard auth state for the frontend.

    Always exempt from auth so the SPA can decide which login form to show.
    Returns whether auth is required, whether the current request is
    authenticated (valid session cookie), and optional feature flags.
    """
    auth_required = config.is_dashboard_auth_required()
    authenticated = False

    if auth_required:
        cookie = request.cookies.get("pp_session")
        if cookie:
            payload = config.verify_session(cookie)
            authenticated = payload is not None

    settings = config.get_settings()
    totp_enabled = bool(settings.get("auth_totp_secret") and settings.get("auth_totp_enabled"))
    turnstile_site_key = settings.get("turnstile_site_key", "")
    reset_email = bool(auth_required and settings.get("auth_email") and _mail_ready())

    return {
        "auth_required": auth_required,
        "authenticated": authenticated,
        "totp_enabled": totp_enabled,
        # Spec 058: the emailed code needs a confirmed email that can be mailed; "Forgot your
        # password?" always shows, and install_kind picks the console steps (hosted: none).
        "reset_email": reset_email,
        "reset_available": reset_email,   # the 4.68.0 name, for older frontends
        "install_kind": _install_kind(),
        "remember_days": config.remember_days(),   # 4.92.4: the sign-in page's "Remember me (N days)"
        # Remaining 2FA backup codes (gap-wave-4) — only meaningful to an
        # authenticated caller; drives the "regenerate" nudge in Settings.
        "backup_codes_remaining": (
            len(settings.get("auth_totp_backup_codes") or []) if authenticated else 0),
        "turnstile_site_key": turnstile_site_key if auth_required else "",
    }


# -- Dashboard Login ---------------------------------------------------------

@dashboard_auth_router.post("/dashboard-login")
async def dashboard_login(request: Request, body: dict):
    """Validate credentials and set a session cookie.

    Accepts username, password, optional totp_code, optional turnstile_token.
    On success, sets a signed pp_session cookie.  The "remember" field
    controls cookie max_age: True = 30 days, False = 24 hours (session).
    """
    # Import rate limiting helpers from dashboard.py (same process)
    from dashboard import _record_auth_failure, _is_rate_limited, _global_soft_throttle_secs

    client_ip = request.client.host if request.client else "unknown"
    if _is_rate_limited(client_ip):
        logger.warning("Auth: login blocked by rate limiter (ip=%s)", client_ip)
        raise HTTPException(429, "Too many failed attempts. Try again later.")
    # Global soft-throttle (gap-wave-4): slow every attempt while a distributed
    # (IP-rotating) attack is in progress. Never blocks; the real admin's correct
    # login still succeeds, just a couple seconds slower.
    _throttle = _global_soft_throttle_secs()
    if _throttle:
        import asyncio
        await asyncio.sleep(_throttle)

    username = body.get("username", "").strip()
    password = body.get("password", "")
    totp_code = body.get("totp_code", "").strip()
    remember = body.get("remember", False)
    turnstile_token = body.get("turnstile_token", "")
    # Neutralize CR/LF in the (attacker-controlled) username before it reaches
    # a log line, to prevent forged log entries (ASVS V16.4.1 log injection).
    _log_user = _sanitize_for_log(username)

    settings, unavailable = config._get_settings_state()
    if unavailable:
        # BGSTART (R7.5/R7.8): the password hash is in the vault. Say why, instead of "not configured".
        raise HTTPException(409, config.vault_signin_message() or config.VAULT_LOCKED_SIGNIN)

    # Validate Turnstile if configured
    turnstile_secret = settings.get("turnstile_secret_key", "")
    if turnstile_secret:
        if not await _verify_turnstile(turnstile_token, turnstile_secret, client_ip):
            _record_auth_failure(client_ip)
            logger.warning("Auth: login failed — bot check (ip=%s user=%s)", client_ip, _log_user)
            raise HTTPException(403, "Bot verification failed. Please try again.")

    # Check credentials
    stored_hash = settings.get("auth_password_hash", "")
    stored_user = settings.get("auth_username", "admin")
    # 4.68.0 (spec 033 / 023 FR-001): the CONFIRMED email signs in too, any letter case.
    # It maps onto the username before the same timing-uniform check below.
    if "@" in username and username.lower() == str(settings.get("auth_email") or "").lower() and stored_user:
        username = stored_user

    if not stored_hash:
        # Legacy plaintext password (pre-migration)
        legacy_pw = settings.get("dashboard_password") or ""
        if not legacy_pw:
            raise HTTPException(400, "Dashboard auth is not configured.")
        if username != stored_user or password != legacy_pw:
            _record_auth_failure(client_ip)
            logger.warning("Auth: login failed — bad credentials (ip=%s user=%s)", client_ip, _log_user)
            raise HTTPException(401, "Invalid username or password.")
    else:
        # Timing-uniform (gap-wave-4): always spend bcrypt time, even on a wrong
        # username (verify against the dummy hash), so latency can't enumerate
        # the valid username. `pw_ok` gates the actual decision.
        pw_ok = config.verify_password(password, stored_hash if username == stored_user else _DUMMY_HASH)
        if username != stored_user or not pw_ok:
            _record_auth_failure(client_ip)
            logger.warning("Auth: login failed — bad credentials (ip=%s user=%s)", client_ip, _log_user)
            raise HTTPException(401, "Invalid username or password.")

    # Check TOTP if enabled — accept a valid TOTP code OR an unused backup code
    # (gap-wave-4), so a lost authenticator can't lock the owner out.
    if settings.get("auth_totp_secret") and settings.get("auth_totp_enabled"):
        totp_ok = _totp_ok(settings["auth_totp_secret"], totp_code)
        if not totp_ok and totp_code and _consume_backup_code(totp_code, settings):
            totp_ok = True
            remaining = len(config.get_settings().get("auth_totp_backup_codes") or [])
            logger.info("Auth: login via 2FA backup code (ip=%s, %d left)", client_ip, remaining)
        if not totp_ok:
            _record_auth_failure(client_ip)
            off = _clock_offset(settings["auth_totp_secret"], totp_code)
            # The person signing in may not be the owner, so the clock hint goes in the owner's log, not the reply.
            logger.warning("Auth: login failed — bad 2FA code (ip=%s user=%s)%s", client_ip, _log_user,
                           "" if off is None else f"; it would be right {off:+d} min from this machine's clock: check the clock")
            raise HTTPException(401, "Invalid or missing 2FA code.")

    # Success — clear rate limit history and create session
    from dashboard import _auth_failures
    _auth_failures.pop(client_ip, None)
    logger.info("Auth: login success (ip=%s user=%s)", client_ip, _log_user)

    return _session_response(request, username, remember, f"Welcome, {username}!")


def _session_response(request: Request, username: str, remember: bool, message: str) -> JSONResponse:
    """A JSON success with the signed ``pp_session`` cookie (login, and sign-up since 4.67.0)."""
    max_age = config.remember_days() * 86400 if remember else 86400
    payload: dict[str, str | int] = {"u": username}
    if remember:
        payload["r"] = config.remember_days()   # its own length: raising the setting later can't revive it
    cookie_value = config.sign_session(payload)

    response = JSONResponse({"status": "success", "message": message})
    response.set_cookie(
        key="pp_session",
        value=cookie_value,
        max_age=max_age,
        httponly=True,
        # 2.16.8: lax instead of strict — prod live-monitor caught a
        # recurring pattern where the browser dropped the cookie under
        # specific idle/refresh conditions, producing periodic 401
        # bursts (9× polling progress + the next SPA fetch all 401),
        # then immediately recovering on the next tick. Strict was
        # never necessary anyway: dashboard is HttpOnly + JSON-only
        # state-change endpoints, so CSRF surface is already closed.
        samesite="lax",
        secure=request.url.scheme == "https",
        path="/",
    )
    return response


# -- Dashboard Setup (first-time) -------------------------------------------

_SETUP_LOCK = threading.Lock()


@dashboard_auth_router.post("/dashboard-setup")
def dashboard_setup(request: Request, body: dict):
    """First-time password setup.  Only works when no auth is configured.

    This endpoint is exempt from auth (obviously — there's no password yet).
    Once a password hash is stored, this endpoint returns 403.
    """
    # 4.70.0 (security review, Low): the "no account yet" check and the save are ~250 ms
    # of password hashing apart; two requests at once must not both make the account.
    with _SETUP_LOCK:
        return _dashboard_setup(request, body)


def _dashboard_setup(request: Request, body: dict):
    settings, unavailable = config._get_settings_state()
    if unavailable:
        # BGSTART: the password hash is in the vault, so "no hash" here means locked, not "no account yet".
        raise HTTPException(409, config.vault_signin_message() or config.VAULT_LOCKED_SIGNIN)
    if settings.get("auth_password_hash") or settings.get("dashboard_password"):
        raise HTTPException(403, "Dashboard auth is already configured. Use change-password instead.")

    # HARDENING (gap-wave-4, security-review HIGH): on an UNCONFIGURED instance
    # this endpoint sets the admin password with no auth. If the server is
    # exposed (server.py binds 0.0.0.0), a remote attacker could race to claim
    # the password, then log in and exfiltrate the whole credential vault via
    # /api/settings/sync. So first-run setup must come from the local operator
    # (loopback) — the desktop app and localhost qualify. A self-hoster who
    # genuinely needs remote first-run on a trusted network sets
    # PAWPOLLER_ALLOW_OPEN_SETUP=1 as a conscious opt-in.
    from dashboard import _client_is_loopback
    # 4.70.0 (spec 034 R1): a hosted seat's invite link carries a one-time claim code. Its
    # hash and expiry live in the seat's .env; the account existing (403 above) is what
    # makes it single-use. Without those env values nothing here changes.
    claim = body.get("claim")
    if claim:
        from dashboard import _is_rate_limited
        if _is_rate_limited(request.client.host if request.client else "unknown"):
            raise HTTPException(429, "Too many attempts. Try again later.")
    if (not _client_is_loopback(request) and os.environ.get("PAWPOLLER_ALLOW_OPEN_SETUP") != "1"
            and not (claim and _claim_ok(str(claim)))):
        client_ip = request.client.host if request.client else "?"
        if claim:
            from dashboard import _record_auth_failure
            _record_auth_failure(client_ip)
            logger.warning("Auth: hosted claim refused (%s)", "expired" if _claim_state() == "expired" else "mismatch")
            raise HTTPException(403, {"error": "claim", "field": "",
                                      "message": "This invite link has expired or was already used. Ask for a new one."})
        logger.warning("Auth: remote dashboard-setup refused (ip=%s) — loopback only", client_ip)
        raise HTTPException(
            403,
            "First-time password setup must be done from the machine running PawPoller "
            "(localhost). Open the dashboard there, or set PAWPOLLER_ALLOW_OPEN_SETUP=1 to "
            "allow remote setup on a trusted network.")

    # 4.67.0 (spec 033 US1): a real account — a chosen username (no "admin" default) and a
    # required email, the address password resets will go to once it is confirmed. Each
    # refusal names its field so the form can point at it.
    username = str(body.get("username") or "").strip()
    typed = str(body.get("email") or "").strip()
    email = normalise_email(typed)
    password = body.get("password", "")
    confirm = body.get("confirm", "")

    if not _USERNAME_RE.fullmatch(username):
        raise HTTPException(400, {"field": "username",
                                  "message": "Choose a username of 3 to 32 letters, numbers, dots, dashes or underscores."})
    # Spec 058: required on a hosted seat, optional when you host PawPoller yourself. Something
    # typed that isn't an address is refused either way, so a typo never becomes "no email".
    if not email and (typed or _email_required()):
        raise HTTPException(400, {"field": "email", "message": "Enter an email address, like name@example.com."})
    if len(password) < 8:
        raise HTTPException(400, {"field": "password", "message": "Use at least 8 characters."})
    if password != confirm:
        raise HTTPException(400, {"field": "confirm", "message": "The two passwords don't match."})

    account = {"auth_username": username, "auth_password_hash": config.hash_password(password)}
    if email:
        account["auth_email_pending"] = email
    config.save_settings(account)
    config.invalidate_auth_required_cache()
    logger.info("Dashboard account created for user '%s'", _sanitize_for_log(username))
    if email:
        import account_mail
        account_mail.send_code("confirm", email)   # no-op when mail isn't available; the email waits
    # Signing up signs you in. "Keep me signed in" = the existing 30-day session.
    return _session_response(request, username, bool(body.get("remember")), f"Welcome, {username}!")


@dashboard_auth_router.post("/email")
def set_account_email(request: Request, body: dict):
    """Add or change the account email (4.67.0, spec 033 US1 / spec 023 FR-009).

    Needs the current password. The address waits for confirmation (the confirm link
    arrives with spec 023's mail; until then it is kept as the address to confirm).
    """
    s = config.get_settings()
    if not config.verify_password(str(body.get("current_password") or ""), s.get("auth_password_hash") or _DUMMY_HASH):
        _wrong_password(request)
        raise HTTPException(401, {"field": "current", "message": "That isn't your current password."})
    email = normalise_email(body.get("email"))
    if not email:
        raise HTTPException(400, {"field": "email", "message": "Enter an email address, like name@example.com."})
    config.save_settings({"auth_email_pending": email})
    logger.info("Auth: account email set, waiting for confirmation")
    import account_mail
    return {"status": "waiting", "sent": account_mail.send_code("confirm", email)}


@dashboard_auth_router.post("/email/remove")
def remove_account_email(request: Request, body: dict):
    """Take the email off the account (spec 058): self-hosted installs only, with the password.

    The confirmed address hears about it first, so a stolen session can't remove it
    quietly. Waiting codes go with it, so a reset code sent earlier stops working.
    """
    if _email_required():
        raise HTTPException(403, {"field": "", "message": "A hosted seat keeps an email so it can reset your password."})
    s = config.get_settings()
    if not config.verify_password(str(body.get("password") or ""), s.get("auth_password_hash") or _DUMMY_HASH):
        _wrong_password(request)
        raise HTTPException(401, {"field": "password", "message": "That password isn't right."})
    import account_mail
    account_mail.notice("email_removed", s.get("auth_email") or "")   # the confirmed address only
    config.delete_settings_keys(["auth_email", "auth_email_pending", "auth_code_confirm", "auth_code_reset"])
    logger.info("Auth: account email removed")
    return {"email": "none"}


@dashboard_auth_router.post("/email/send-code")
def resend_email_code():
    """Send (again) the code that confirms the waiting address (4.68.0)."""
    import account_mail
    pending = config.get_settings().get("auth_email_pending")
    if not pending:
        raise HTTPException(400, {"field": "", "message": "There's no email waiting to be confirmed."})
    if not account_mail.send_code("confirm", pending):
        raise HTTPException(429, {"field": "", "message": "The code couldn't be sent just now. Try again in a while."})
    return {"sent": True}


@dashboard_auth_router.post("/email/confirm")
def confirm_email(body: dict):
    """The 6-digit code from the email confirms the address (4.68.0, 023 FR-010/011)."""
    import account_mail
    to = account_mail.check_code("confirm", body.get("code"))
    s = config.get_settings()
    if not to or to != s.get("auth_email_pending"):
        raise HTTPException(400, {"field": "code", "message": "That code isn't right, or it has run out. Send a new one."})
    old = s.get("auth_email")
    config.save_settings({"auth_email": to})
    config.delete_settings_keys(["auth_email_pending"])
    logger.info("Auth: account email confirmed")
    if old and old != to:
        account_mail.notice("email_changed", old)
    account_mail.notice("verified", to)
    return {"status": "confirmed"}


@dashboard_auth_router.post("/reset-request")
def reset_request(request: Request, body: dict):
    """Forgot password: email a reset code to the confirmed address (4.68.0, 023 FR-003/004/008).

    The answer never says whether the name or address matched. The send happens in the
    background so the time taken can't tell either.
    """
    client_ip = request.client.host if request.client else "unknown"
    if not _reset_ask_allowed(client_ip):   # its own limit: asking isn't a failed sign-in (4.69.0 review)
        raise HTTPException(429, "Too many attempts. Try again later.")
    who = str(body.get("who") or "").strip().lower()
    s = config.get_settings()
    email = str(s.get("auth_email") or "")
    if who and email and who in (email.lower(), str(s.get("auth_username") or "").lower()):
        import account_mail
        import threading
        threading.Thread(target=account_mail.send_code, args=("reset", email), daemon=True).start()
        logger.info("Auth: password reset requested")
    return {"status": "sent-if-known",
            "message": "If that matches this PawPoller's account, a code is on its way to its email."}


@dashboard_auth_router.post("/reset")
def reset_password(request: Request, body: dict):
    """Set a new password with the emailed code (4.68.0, 023 FR-005/006/012)."""
    from dashboard import _is_rate_limited, _record_auth_failure
    import account_mail
    client_ip = request.client.host if request.client else "unknown"
    if _is_rate_limited(client_ip):
        raise HTTPException(429, "Too many attempts. Try again later.")
    password, confirm = body.get("password", ""), body.get("confirm", "")
    if len(password) < 8:
        raise HTTPException(400, {"field": "password", "message": "Use at least 8 characters."})
    if password != confirm:
        raise HTTPException(400, {"field": "confirm", "message": "The two passwords don't match."})
    if config._get_settings_state()[1]:   # BGSTART: the account's email and hash are in the vault
        raise HTTPException(409, config.vault_signin_message() or config.VAULT_LOCKED_SIGNIN)
    to = account_mail.check_code("reset", body.get("code"))
    if to and to.lower() != str(config.get_settings().get("auth_email") or "").lower():
        to = None   # the account's email changed after this code was sent: it no longer counts
    if not to:
        _record_auth_failure(client_ip)
        raise HTTPException(400, {"field": "code", "message": "That code isn't right, or it has run out. Ask for a new one."})
    config.save_settings({"auth_password_hash": config.hash_password(password)})
    config.rotate_session_secret()     # every signed-in session ends; 2FA is left as it was
    logger.info("Auth: password reset with an emailed code")
    account_mail.notice("password_changed", to)
    return {"status": "success", "message": "Password changed. Sign in with it now."}


_RESET_ASKS: dict = {}
_RESET_ASKS_LOCK = threading.Lock()


def _reset_ask_allowed(ip: str, limit: int = 5, window: int = 3600) -> bool:
    """5 reset requests an hour per address. ponytail: in memory, a restart forgets it."""
    now = time.time()
    with _RESET_ASKS_LOCK:
        hits = [t for t in _RESET_ASKS.get(ip, []) if now - t < window]
        if len(hits) >= limit:
            _RESET_ASKS[ip] = hits
            return False
        _RESET_ASKS[ip] = hits + [now]
        if len(_RESET_ASKS) > 5000:
            _RESET_ASKS.clear()
        return True


@dashboard_auth_router.post("/dashboard-claim-check")
def dashboard_claim_check(request: Request, body: dict):
    """4.73.1: is this invite link's code the seat's current one? Asked when the sign-up page opens, so a
    replaced or expired link says so before the form is filled in. Same rate limit and failure count as
    the setup itself, which still checks the code again (this only decides which screen shows)."""
    from dashboard import _is_rate_limited, _record_auth_failure
    ip = request.client.host if request.client else "unknown"
    if _is_rate_limited(ip):
        raise HTTPException(429, "Too many attempts. Try again later.")
    if config.is_dashboard_auth_required():
        return {"ok": False}
    ok = _claim_ok(str(body.get("claim") or "")[:200])
    if not ok:
        _record_auth_failure(ip)
    return {"ok": ok}


def _claim_state() -> str:
    """"none" (not a claimable seat), "expired" or "open" — from the seat's env (spec 034 R1)."""
    if not os.environ.get("PAWPOLLER_CLAIM_HASH"):
        return "none"
    try:
        expires = int(os.environ.get("PAWPOLLER_CLAIM_EXPIRES") or 0)
    except ValueError:
        expires = 0
    return "open" if time.time() < expires else "expired"


def _claim_ok(code: str) -> bool:
    import hashlib
    import hmac
    if _claim_state() != "open":
        return False
    digest = hashlib.sha256(code.encode("utf-8", "replace")).hexdigest()
    return hmac.compare_digest(digest, os.environ["PAWPOLLER_CLAIM_HASH"].strip().lower())


def _pb_present() -> bool:
    import pb_import
    return pb_import.present()


def _email_required() -> bool:
    """Spec 058: a hosted seat must keep an email; a self-hosted install may have none."""
    import legal
    return legal.hosted()


def _kind_signals() -> dict:
    import legal
    import server_updater
    from posting.scheduler import detect_runtime_mode
    return {"hosted": legal.hosted(), "desktop": detect_runtime_mode() == "desktop",
            "docker": Path("/.dockerenv").exists(), "service": server_updater.managed()}


def _install_kind() -> str:
    """Which reset steps the Forgot page shows (spec 058). Hosted first: a seat runs in Docker
    too, but its person can't reach the box, so it gets no console steps."""
    s = _kind_signals()
    return next((k for k in ("hosted", "desktop", "docker", "service") if s.get(k)), "other")


def _wrong_password(request: Request) -> None:
    """A wrong current password from a signed-in session counts toward the sign-in lockout
    (spec 058 FR-SEC-004): otherwise a stolen session could guess the password freely."""
    from dashboard import _record_auth_failure
    _record_auth_failure(request.client.host if request.client else "unknown")


def _mail_ready() -> bool:
    import account_mail
    return account_mail.ready()


_USERNAME_RE = re.compile(r"[A-Za-z0-9_.-]{3,32}")
_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def normalise_email(value) -> str:
    """Lower-cased, trimmed address, or "" when it doesn't look like one (one @, a dot after it)."""
    v = str(value or "").strip().lower()
    return v if len(v) <= 254 and _EMAIL_RE.fullmatch(v) else ""


@dashboard_auth_router.get("/signup-status")
def signup_status(request: Request):
    """Which sign-up screen comes first (4.67.0, spec 033). Exempt from auth.

    Signed out, it says only whether an account exists and the current document
    versions; the rest (email state, what's answered) needs a session. Nothing here is
    stored as "progress": each screen is answered or not by the settings it writes.
    """
    import legal
    from posting.scheduler import detect_runtime_mode
    account = config.is_dashboard_auth_required()
    authenticated = False
    if account:
        cookie = request.cookies.get("pp_session")
        authenticated = bool(cookie and config.verify_session(cookie))
    out = {"account": account, "authenticated": authenticated,
           "legal": legal.current(), "runtime_mode": detect_runtime_mode(),
           # 4.70.0 (spec 034): a hosted seat, and whether its invite link can still be used.
           "hosted": legal.hosted(), "claim": not account and _claim_state() == "open",
           "email_required": _email_required(),
           # BGSTART (R7.8): bare flags, so the sign-in screen can say why sign-in can't work yet.
           "vault_locked": config.vault_locked(),
           "vault_unreadable": config.vault_unavailable() and not config.vault_locked(),
           "vault_message": config.vault_signin_message()}   # a fixed sentence, or ""
    from dashboard import _client_is_loopback
    if authenticated or (not account and _client_is_loopback(request)):
        # No account yet: only the person at the machine sees the rest.
        s = config.get_settings()
        out["legal"] = legal.status(s)
        out["email"] = ("confirmed" if s.get("auth_email") and not s.get("auth_email_pending") else
                        "waiting" if s.get("auth_email_pending") else "none")
        out["email_waiting"] = s.get("auth_email_pending") or ""
        out["mail_ready"] = _mail_ready()
        out["answered"] = {
            "age": bool(s.get("age_band")),
            "timezone": bool(s.get("display_timezone")),
            "tech": "tech_reports" in s and "tech_usage" in s,
            # 4.69.0: offered once, desktop only, and only when PostyBirb is on this computer.
            "postybirb": bool(s.get("pb_import_asked")) or out["runtime_mode"] == "server" or not _pb_present(),
            "twofa": bool(s.get("twofa_offered") or s.get("auth_totp_enabled")),
        }
    return out


# -- Dashboard Logout --------------------------------------------------------

@dashboard_auth_router.post("/dashboard-logout")
def dashboard_logout(request: Request):
    """Clear the session cookie."""
    response = JSONResponse({"status": "success", "message": "Logged out."})
    response.delete_cookie("pp_session", path="/")
    return response


# -- Change Password ---------------------------------------------------------

@dashboard_auth_router.post("/dashboard-change-password")
def dashboard_change_password(request: Request, body: dict):
    """Change the dashboard password.  Requires current password."""
    current = body.get("current_password", "")
    new_password = body.get("new_password", "")
    confirm = body.get("confirm", "")

    if not new_password:
        raise HTTPException(400, "New password is required.")
    if len(new_password) < 8:
        raise HTTPException(400, "Password must be at least 8 characters.")
    if new_password != confirm:
        raise HTTPException(400, "Passwords do not match.")

    settings = config.get_settings()
    stored_hash = settings.get("auth_password_hash", "")
    if not stored_hash:
        raise HTTPException(400, "No password configured.")
    if not config.verify_password(current, stored_hash):
        _wrong_password(request)
        raise HTTPException(401, "Current password is incorrect.")

    config.save_settings({"auth_password_hash": config.hash_password(new_password)})
    # Invalidate all existing sessions (including this one) so a password change
    # terminates any other logged-in session or stolen cookie (ASVS V7.4.3).
    config.rotate_session_secret()
    logger.info("Dashboard password changed — all sessions invalidated")
    import account_mail
    account_mail.notice("password_changed", settings.get("auth_email") or "")
    return {"status": "success", "message": "Password updated. Please log in again."}


@dashboard_auth_router.post("/remember-days")
def set_remember_days(request: Request, body: dict):
    """How long "Remember me" keeps you signed in: 30, 90 or 365 days (4.92.4, STAYSIGNEDIN).

    Needs the password because the server enforces the length, not the cookie: without it a stolen
    session could stretch itself, and every other remembered one, to a year. Shortening it signs out
    remembered sessions older than the new length straight away. A remembered session making the
    change gets a fresh cookie with the new length, so it applies here now rather than from next sign-in.
    """
    days = body.get("days")
    if type(days) is not int or days not in config.REMEMBER_DAYS:
        raise HTTPException(400, "Choose 30, 90 or 365 days.")
    stored_hash = config.get_settings().get("auth_password_hash", "")
    if not stored_hash or not config.verify_password(str(body.get("password") or ""), stored_hash):
        _wrong_password(request)
        raise HTTPException(401, "Your account password is required to change this.")
    config.set_remember_days(days)
    logger.info("Remember me now lasts %d days", days)
    session = config.verify_session(request.cookies.get("pp_session") or "")
    if session and session.get("r") and session.get("u"):
        return _session_response(request, session["u"], True, f"Saved: {days} days.")
    return {"status": "success", "message": f"Saved: {days} days."}


# -- TOTP 2FA ---------------------------------------------------------------

@dashboard_auth_router.post("/totp-setup")
def totp_setup():
    """Generate a TOTP secret and return the otpauth URI for QR rendering.

    Does NOT enable 2FA yet — the user must verify a code first via
    /totp-enable.  The secret is stored as a pending value until verified.
    """
    import pyotp
    secret = pyotp.random_base32()
    settings = config.get_settings()
    username = settings.get("auth_username", "admin")
    totp = pyotp.TOTP(secret)
    # Said outright (pyotp leaves out the defaults): an app that picks its own code length when it isn't told, such as
    # Authy, then makes the six-digit, 30-second, SHA-1 codes this checks.
    uri = totp.provisioning_uri(name=username, issuer_name="PawPoller") + "&algorithm=SHA1&digits=6&period=30"

    # Store pending secret (not yet active)
    config.save_settings({"auth_totp_pending_secret": secret})
    return {"secret": secret, "uri": uri}


@dashboard_auth_router.post("/totp-enable")
def totp_enable(request: Request, body: dict):
    """Verify a TOTP code and activate 2FA.

    The user must provide a valid code generated from the pending secret AND
    their account password (gap-wave-4: requiring the password stops a brief
    session hijack from binding an attacker's authenticator and locking the
    owner out). Returns one-time backup codes to store — shown ONCE.
    """
    code = body.get("code", "").strip()
    password = body.get("password", "")
    if not code:
        raise HTTPException(400, "Verification code is required.")

    settings = config.get_settings()
    stored_hash = settings.get("auth_password_hash", "")
    if not stored_hash or not config.verify_password(password, stored_hash):
        _wrong_password(request)                        # SEC4924 (1): counts toward the lockout, as change-password does
        raise HTTPException(401, "Your account password is required to enable 2FA.")

    pending = settings.get("auth_totp_pending_secret")
    if not pending:
        raise HTTPException(400, "No pending TOTP setup. Call /totp-setup first.")

    if not _totp_ok(pending, code):
        off = _clock_offset(pending, code)
        raise HTTPException(400, _clock_words(off) if off is not None else "Invalid code. Check your authenticator app and try again.")

    # Activate: move pending secret to active + issue recovery codes.
    plain_codes, hashes = _generate_backup_codes()
    config.save_settings({
        "auth_totp_secret": pending,
        "auth_totp_enabled": True,
        "auth_totp_backup_codes": hashes,
    })
    config.delete_settings_keys(["auth_totp_pending_secret"])
    logger.info("TOTP 2FA enabled (+%d backup codes)", len(plain_codes))
    return {
        "status": "success",
        "message": "Two-factor authentication enabled.",
        "backup_codes": plain_codes,
    }


@dashboard_auth_router.post("/totp-backup-codes/regenerate")
def totp_regenerate_backup_codes(request: Request, body: dict):
    """Replace the backup codes with a fresh set (invalidating the old ones).
    Requires the account password. Returns the new codes ONCE (gap-wave-4)."""
    password = body.get("password", "")
    settings = config.get_settings()
    stored_hash = settings.get("auth_password_hash", "")
    if not stored_hash or not config.verify_password(password, stored_hash):
        _wrong_password(request)
        raise HTTPException(401, "Your account password is required.")
    if not settings.get("auth_totp_enabled"):
        raise HTTPException(400, "2FA is not enabled.")
    plain_codes, hashes = _generate_backup_codes()
    config.save_settings({"auth_totp_backup_codes": hashes})
    logger.info("TOTP backup codes regenerated (%d)", len(plain_codes))
    return {"status": "success", "backup_codes": plain_codes}


@dashboard_auth_router.post("/totp-disable")
def totp_disable(request: Request, body: dict):
    """Disable 2FA.  Requires password and a valid TOTP code for safety."""
    password = body.get("password", "")
    code = body.get("code", "").strip()

    settings = config.get_settings()
    stored_hash = settings.get("auth_password_hash", "")
    if not stored_hash or not config.verify_password(password, stored_hash):
        _wrong_password(request)
        raise HTTPException(401, "Password is incorrect.")

    totp_secret = settings.get("auth_totp_secret")
    if not totp_secret:
        raise HTTPException(400, "2FA is not enabled.")

    # Accept a live TOTP code OR an unused backup code (gap-wave-4) so a lost
    # authenticator can still be turned off from the UI (with the password).
    if not (_totp_ok(totp_secret, code) or _consume_backup_code(code, settings)):
        _wrong_password(request)        # TOTPOFFHINT: a wrong code counts too, so the clock hint can't be guessed against
        off = _clock_offset(totp_secret, code)
        raise HTTPException(400, _clock_words(off) if off is not None else "Invalid 2FA code (use an authenticator code or a backup code).")

    config.delete_settings_keys(["auth_totp_secret", "auth_totp_enabled",
                                 "auth_totp_pending_secret", "auth_totp_backup_codes"])
    logger.info("TOTP 2FA disabled")
    return {"status": "success", "message": "Two-factor authentication disabled."}


# -- API Keys ----------------------------------------------------------------

@dashboard_auth_router.get("/api-keys")
def list_api_keys():
    """List API keys (prefix + name only, never the full key)."""
    settings = config.get_settings()
    keys = settings.get("auth_api_keys", [])
    return {"keys": [{"name": k["name"], "prefix": k["prefix"], "created": k["created"]} for k in keys]}


@dashboard_auth_router.post("/api-keys")
def create_api_key(body: dict):
    """Generate a new API key.  Returns the full key ONCE.

    The full key is ``pp_`` + 48 hex chars.  Only the SHA-256 hash is
    stored in settings.json.  If the user loses the key, they must
    generate a new one.
    """
    name = body.get("name", "").strip()
    if not name:
        raise HTTPException(400, "Key name is required.")
    if len(name) > 64:
        raise HTTPException(400, "Key name must be 64 characters or less.")

    # Generate key: pp_ prefix + 48 hex chars = 51 chars total
    raw = secrets.token_hex(24)  # 24 bytes = 48 hex chars
    full_key = f"pp_{raw}"
    prefix = f"pp_{raw[:8]}"
    key_hash = hashlib.sha256(full_key.encode("utf-8")).hexdigest()

    settings = config.get_settings()
    api_keys = settings.get("auth_api_keys", [])
    api_keys.append({
        "name": name,
        "prefix": prefix,
        "hash": key_hash,
        "created": datetime.now(timezone.utc).isoformat(),
    })
    config.save_settings({"auth_api_keys": api_keys})
    logger.info("API key created: %s (%s)", name, prefix)

    return {
        "status": "success",
        "key": full_key,
        "prefix": prefix,
        "name": name,
        "message": "Save this key now — it won't be shown again.",
    }


@dashboard_auth_router.delete("/api-keys/{prefix}")
def revoke_api_key(prefix: str):
    """Revoke an API key by its prefix."""
    settings = config.get_settings()
    api_keys = settings.get("auth_api_keys", [])
    original_len = len(api_keys)
    api_keys = [k for k in api_keys if k["prefix"] != prefix]
    if len(api_keys) == original_len:
        raise HTTPException(404, "API key not found.")
    config.save_settings({"auth_api_keys": api_keys})
    logger.info("API key revoked: %s", prefix)
    return {"status": "success", "message": f"API key {prefix}... revoked."}


# -- Cloudflare Turnstile Config ---------------------------------------------

@dashboard_auth_router.post("/turnstile-config")
def save_turnstile_config(body: dict):
    """Save Cloudflare Turnstile site key and secret key.

    A blank key keeps the stored one (SEC069 (2)): the secret box is never filled in, so a
    blank meant "cleared" and changing only the site key turned login protection off.
    Turning it off is its own request, ``{"off": true}``."""
    if body.get("off") is True:
        site_key = secret_key = ""
    else:
        current = config.get_settings()
        site_key = str(body.get("site_key") or "").strip() or current.get("turnstile_site_key") or ""
        secret_key = str(body.get("secret_key") or "").strip() or current.get("turnstile_secret_key") or ""

    config.save_settings({
        "turnstile_site_key": site_key,
        "turnstile_secret_key": secret_key,
    })
    # Invalidate cached CSP so the Turnstile origins are added/removed
    from dashboard import invalidate_csp_cache
    invalidate_csp_cache()

    status = "enabled" if site_key and secret_key else "disabled"
    logger.info("Turnstile %s", status)
    return {"status": "success", "message": f"Turnstile {status}."}


# -- Turnstile Verification Helper -------------------------------------------

async def _verify_turnstile(token: str, secret_key: str, remote_ip: str) -> bool:
    """Verify a Cloudflare Turnstile token server-side.

    Returns True if the token is valid, False otherwise.  Network errors
    are treated as failure (deny access rather than bypass verification).
    """
    if not token:
        return False
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(
                "https://challenges.cloudflare.com/turnstile/v0/siteverify",
                data={
                    "secret": secret_key,
                    "response": token,
                    "remoteip": remote_ip,
                },
            )
            result = resp.json()
            return result.get("success", False)
    except Exception as e:
        logger.error("Turnstile verification failed: %s", e)
        return False
