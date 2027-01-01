"""Active session / cookie validity checks for the credential-bearing platforms.

The poll-derived health snapshot (``routes/api.py`` :: ``/platforms/health``) only
learns a session is bad *after* a poll fails. This module actively calls each
configured platform client's ``validate_session()`` so an expired cookie/token is
caught — and surfaced in the dashboard banner + the Settings status dots — before
it breaks a post or the next poll.

``validate_session()`` makes a real network request, and several platforms (AO3
most of all) rate-limit these, so the check runs on a *slow* cadence: once shortly
after startup, then roughly every 6 hours, plus an explicit user-triggered
"Check now". It deliberately never rides the 60 s health poll. Results live in a
process-local cache (the same pattern as the AO3 backoff cache) read by
``/api/platforms/sessions`` and folded into ``/api/platforms/health``.

Only the eight platforms whose client exposes ``validate_session()`` are
checkable; the rest (IB user/pass, FA/DA cookies, WS/WP/IK/TW tokens) have no
cheap standalone probe and fall back to poll-derived status.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone

import config

logger = logging.getLogger(__name__)

# code -> {"status": str, "detail": str | None, "checked_at": ISO str}
#   status: 'valid' | 'expired' | 'error' | 'unconfigured'
_session_health: dict[str, dict] = {}
# A thread lock, not asyncio.Lock: check_all() runs on the server's orchestrator
# loop AND on the dashboard's loop ("Check sessions now"), and an asyncio.Lock
# contended across two loops raises "bound to a different event loop".
_lock = threading.Lock()

# Platforms with a real validate_session() network check. Order = check order.
CHECKABLE: tuple[str, ...] = ("ao3", "sf", "sqw", "bsky", "mast", "tum", "pix",
                              "thr", "ig", "e621", "fn", "fbr", "r34", "tg", "sc", "ng", "th", "yt",
                              "pic", "ttv", "tw", "fb", "pat")

# Human labels for log/UI fallback (the frontend has its own map too).
LABELS = {
    "ao3": "AO3", "sf": "SoFurry", "sqw": "SquidgeWorld", "bsky": "Bluesky",
    "mast": "Mastodon", "tum": "Tumblr", "pix": "Pixiv", "thr": "Threads",
    "ig": "Instagram", "e621": "e621", "fn": "FurryNetwork", "fbr": "Furbooru", "r34": "Rule34.xxx", "sc": "SoundCloud",
    "ng": "Newgrounds", "th": "Toyhouse", "pat": "Patreon", "yt": "YouTube", "pic": "Picarto", "ttv": "Twitch",
    "tg": "Telegram", "tw": "X/Twitter", "fb": "Facebook",
}

# What to tell the user when a check comes back CONFIRMED-failed. The default
# is about an expired credential, which is right for a cookie or a token and
# wrong for Telegram: a bot token does not expire, so the realistic cause is
# that the bot was removed from the channel or lost its admin rights. Sending
# someone to re-enter a token that was never the problem is worse than saying
# nothing.
_EXPIRED_DETAIL = {
    "tg": "Telegram refused the channel — check the bot is still an admin of it.",
    # Picarto has no login to expire; a failed check means the channel name stopped resolving (4.46.0).
    "pic": "Picarto has no channel by that name any more — check the channel name in Settings.",
    # Twitch: the app key was refused, or the channel's id stopped resolving (spec 045).
    "ttv": "Twitch refused the app key, or the channel is gone — check Settings → Platforms → Twitch.",
}
_DEFAULT_EXPIRED_DETAIL = "Session/cookie is no longer valid — re-enter credentials."


def _configured(code: str, s: dict) -> bool:
    """Whether *code* has the credentials it needs to even attempt a check.
    Mirrors the gates in routes/api.py::_PLATFORM_HEALTH_CONFIG."""
    if code == "ao3":
        return bool((s.get("ao3_username") and s.get("ao3_password")) or s.get("ao3_session_cookie"))
    if code == "sf":
        return bool(s.get("sf_api_token"))
    if code == "sqw":
        return bool(s.get("sqw_username") and s.get("sqw_password"))
    if code == "bsky":
        return bool(s.get("bsky_identifier") and s.get("bsky_app_password"))
    if code == "mast":
        return bool(s.get("mast_instance_url") and s.get("mast_access_token"))
    if code == "tum":
        return bool(s.get("tum_api_key") and s.get("tum_blog"))
    if code == "pix":
        return bool(s.get("pix_refresh_token"))
    if code == "thr":
        return bool(s.get("thr_access_token"))
    if code == "ig":
        return bool(s.get("ig_access_token"))
    if code == "fb":
        return bool(s.get("fb_page_token") and s.get("fb_page_id"))
    if code == "e621":
        return bool(s.get("e621_username") and s.get("e621_api_key"))
    if code == "fn":
        return bool(s.get("fn_username") and (s.get("fn_password") or s.get("fn_refresh_token")))
    if code == "sc":
        return bool(s.get("sc_client_id") and s.get("sc_client_secret") and s.get("sc_refresh_token"))
    if code == "ng":
        return bool(s.get("ng_cookie"))
    if code == "th":
        return bool(s.get("th_cookie"))
    if code == "pat":
        return bool(s.get("pat_cookie"))
    if code == "yt":
        return bool(s.get("yt_client_id") and s.get("yt_client_secret") and s.get("yt_refresh_token"))
    if code == "tw":
        # Either backend can authenticate on its own: the official API needs only a
        # Bearer token, the scrapers only cookies. routes/api.py gates health on the
        # cookies alone, which understates a token-only install (4.34.2). The token
        # only counts when the backend setting has not disabled that path, or a user
        # who picked "graphql" with a stale token would look configured and never be.
        from clients.tw import official_api
        return bool((s.get("tw_auth_token") and s.get("tw_ct0"))
                    or (official_api.is_enabled(s) and s.get("tw_api_bearer_token")))
    if code == "fbr":
        return bool(s.get("fbr_username"))   # public read API — username is enough
    if code == "r34":
        return bool(s.get("r34_api_key") and s.get("r34_user_id"))
    if code == "pic":
        return bool(s.get("pic_channel"))    # public read API — the channel name is enough (4.46.0)
    if code == "ttv":
        return bool(s.get("ttv_user_id"))    # the channel; the app key may be the seat's (spec 045)
    if code == "tg":
        # 4.8.0: only the posting bot counts — the notification bot is never
        # borrowed for channels. A channel is mandatory because there is nothing
        # to check without one.
        return bool(s.get("tg_bot_token") and s.get("tg_channel"))
    return False


class _TgSessionProbe:
    """Adapter giving Telegram the ``validate_session()`` shape this module
    expects. Telegram has no session at all — a bot token is a permanent
    credential — so what is being checked is the RELATIONSHIP: is this bot
    still an admin of that channel?

    It deliberately calls ``getChatMemberCount`` rather than ``getChat``.
    ``getChat`` succeeds for any public channel including a stranger's, so it
    returns a confident yes for entirely the wrong chat (documentation_guide
    §55, observed live). ``getChatMemberCount`` is the call that fails with
    "bot is not a member of the channel chat" once the bot is removed — which
    is the failure this check exists to surface, and it is otherwise invisible
    until the next post fails.

    Reads flat settings, so it checks the DEFAULT channel only. Every other
    platform's probe has the same limitation; a per-account session check is a
    separate piece of work.
    """

    def __init__(self, settings: dict):
        self._settings = settings

    async def validate_session(self):
        from clients.tg.client import TgClient
        s = self._settings
        token = s.get("tg_bot_token", "")
        try:
            client = TgClient(bot_token=token, channel=s.get("tg_channel", ""))
        except ValueError as e:      # an invite link, not a channel
            raise RuntimeError(str(e)) from e
        # None on refusal, an int on success — never 0 for a failure, which
        # matters because a channel really can have very few members.
        return (await client.get_follower_count()) is not None


async def _validate(code: str, s: dict):
    """Build the platform's singleton client from settings and return its
    ``validate_session()`` result (truthy = alive). Each branch mirrors the
    corresponding ``/auth/*/connect`` route's client construction so the check
    warms the same session the pollers reuse."""
    if code == "ao3":
        from polling.ao3_poller import _get_or_create_client
        c = _get_or_create_client(
            s, s.get("ao3_username", ""), s.get("ao3_password", ""),
            s.get("ao3_target_user", ""), s.get("ao3_session_cookie", ""),
            ao3_remember=s.get("ao3_remember_token", ""))
    elif code == "sf":
        from polling.sf_poller import _get_or_create_client
        c = _get_or_create_client(s, 0, True)
    elif code == "sqw":
        from polling.sqw_poller import _get_or_create_client
        c = _get_or_create_client(
            s, s.get("sqw_username", ""), s.get("sqw_password", ""),
            s.get("sqw_target_user", ""))
    elif code == "bsky":
        from polling.bsky_poller import _get_or_create_client
        c = _get_or_create_client(s, s.get("bsky_identifier", ""), s.get("bsky_app_password", ""))
    elif code == "mast":
        from polling.mast_poller import _get_or_create_client
        c = _get_or_create_client(s, s.get("mast_instance_url", ""), s.get("mast_access_token", ""))
        # 4.34.2 (PLATAUDIT): validate_session returns the real "@user@instance".
        # Persisting it here means an install already connected before the fix heals
        # on its next check instead of waiting for someone to reconnect by hand.
        handle = await c.validate_session()
        if handle and str(handle) != s.get("mast_handle", ""):
            config.save_settings({"mast_handle": str(handle)})
        return handle
    elif code == "tum":
        from polling.tum_poller import _get_or_create_client
        c = _get_or_create_client(s, s.get("tum_api_key", ""), s.get("tum_blog", ""))
    elif code == "pix":
        from polling.pix_poller import _get_or_create_client
        c = _get_or_create_client(s, s.get("pix_refresh_token", ""), s.get("pix_user_id", ""))
    elif code == "thr":
        from polling.thr_poller import _get_or_create_client
        c = _get_or_create_client(s, s.get("thr_access_token", ""), s.get("thr_user_id", ""))
    elif code == "ig":
        from polling.ig_poller import _get_or_create_client
        c = _get_or_create_client(s, s.get("ig_access_token", ""), s.get("ig_user_id", ""))
    elif code == "e621":
        from polling.e621_poller import _get_or_create_client
        c = _get_or_create_client(s, s.get("e621_username", ""), s.get("e621_api_key", ""))
    elif code in ("fn", "sc"):
        # Being checked renews this login and spends the old one, so the check must store the new one, and must not
        # touch the client a poll is using. Settings are read again: an earlier check or a poll may have renewed it.
        from polling.account_probe import probe_account
        fresh = config.get_settings()
        verdict = await probe_account(code, fresh, 0, True, fresh)     # True: the default account, on the bare keys
        assert verdict is not None      # both sites have a test
        if verdict["status"] == "error":
            raise RuntimeError(verdict["detail"])
        return {"ok": verdict["status"] == "ok", "detail": verdict["detail"]}
    elif code == "fbr":
        from polling.fbr_poller import _get_or_create_client
        c = _get_or_create_client(s, s.get("fbr_username", ""), s.get("fbr_api_key", ""))
    elif code == "r34":
        from polling.r34_poller import _get_or_create_client
        c = _get_or_create_client(s, s.get("r34_username", ""), s.get("r34_api_key", ""), s.get("r34_user_id", ""))
    elif code == "pic":
        # No login to expire: "valid" means the channel still exists under that name.
        from clients.pic.client import PicClient
        c = PicClient(s.get("pic_channel", ""))
        try:
            return bool(await c.validate_session())
        finally:
            await c.close()
    elif code == "ttv":
        # "Valid" = the app key works and the channel's id still resolves (spec 045).
        from polling.ttv_poller import make_client
        c = make_client(s)
        try:
            return bool(await c.validate_session())
        finally:
            await c.close()
    elif code == "fb":
        # A Page token from a long-lived user token has no expiry; "valid" = it still reads the Page.
        from clients.fb.client import FbClient
        async with FbClient(page_token=s.get("fb_page_token", ""), page_id=s.get("fb_page_id", "")) as c:
            return bool(await c.validate_session())
    elif code == "yt":
        from polling.yt_poller import _get_or_create_client
        c = _get_or_create_client({k: s.get(k, "") for k in (
            "yt_client_id", "yt_client_secret", "yt_access_token", "yt_refresh_token", "yt_token_expires_at")})
    elif code == "tw":
        # The point of this check (spec status_and_sort.md 1.4 step 2, and
        # documentation_guide 55): a session that is ALIVE is not a session that is
        # YOURS. validate_cookies() proves some backend can authenticate;
        # session_owner() is the only thing that says WHOSE cookies these are. A post
        # goes out as the session owner whatever the account row says -- observed
        # 2026-09-04: three X account rows, one session, a post "as" the second
        # landed on the first.
        from polling.tw_poller import _get_or_create_client
        c = _get_or_create_client(s, s.get("tw_auth_token", ""), s.get("tw_ct0", ""),
                                  s.get("tw_target_user", ""))
        if not await c.validate_cookies():
            return False
        target = (s.get("tw_target_user") or "").strip().lstrip("@")
        owners = [o for o in (await c.session_owner()) if o]
        if not owners:
            if not (s.get("tw_auth_token") and s.get("tw_ct0")):
                # Bearer-token-only install: polling works and posting is not
                # configured at all, so there is no owner to be wrong about.
                return True
            # Cookies that authenticate while X declines to say who they belong to is
            # exactly the DeviantArt bug. Unknown must not render as a confident yes,
            # so raise -- which lands as "error" (amber, could not verify), not as a
            # confirmed expiry.
            raise RuntimeError("X would not say which account these cookies belong to, "
                               "so who a post would go out as cannot be confirmed.")
        if target and target.lower() not in [o.lower() for o in owners]:
            return {"ok": False,
                    "detail": "These cookies belong to " + ", ".join(owners[:3])
                              + " - not " + target + ". Polling a public timeline still"
                              + " works, but a post would go out as " + owners[0]
                              + ". Re-enter cookies taken from " + target + "."}
        return True
    elif code == "tg":
        c = _TgSessionProbe(s)
    elif code == "ng":
        # The Newgrounds client answers the FA-shaped dict; only `ok` (signed in AND the
        # right account) counts as valid here.
        from polling.ng_poller import _get_or_create_client
        c = _get_or_create_client({"ng_username": s.get("ng_username", ""), "ng_cookie": s.get("ng_cookie", "")})
        return bool((await c.validate_session()).get("ok"))
    elif code == "th":
        # A bot check raises (THChallenged) and lands as "error" (amber), never as "expired" (FR-SEC-008).
        from clients.th.client import THChallenged
        from polling import fa_standdown
        if fa_standdown.remaining("th") > 0:      # don't knock while Toyhouse is turning us away
            raise THChallenged(f"Toyhouse's bot check is on; next try around {fa_standdown.next_try_text('th')}")
        from polling.th_poller import _get_or_create_client as _th_client
        c = _th_client({"th_username": s.get("th_username", ""), "th_cookie": s.get("th_cookie", "")})
        return bool((await c.validate_session()).get("ok"))
    elif code == "pat":
        # Spec 084: the session's page must be the saved one (its id); a bot check raises and lands as "error".
        from clients.pat import account as pat_account
        from clients.pat.client import PAUSED, PatChallenged
        from polling import fa_standdown
        if fa_standdown.remaining("pat") > 0:
            raise PatChallenged(PAUSED.format(when=fa_standdown.next_try_text('pat')))
        async with pat_account.client(s.get("pat_cookie", "")) as pc:     # the bare keys: the default account
            return bool((await pc.validate_session(expected_campaign=str(s.get("pat_campaign_id") or ""))).get("ok"))
    else:
        raise ValueError(f"unknown platform {code}")
    return await c.validate_session()


async def check_platform(code: str, s: dict | None = None) -> dict:
    """Validate one platform and update the cache. Returns its cache entry."""
    s = s if s is not None else config.get_settings()
    now = datetime.now(timezone.utc).isoformat()
    if not _configured(code, s):
        entry = {"status": "unconfigured", "detail": None, "checked_at": now}
        _session_health[code] = entry
        return entry
    try:
        result = await _validate(code, s)
        # A platform that can explain its own verdict answers a dict; the rest answer
        # a bool and take the per-code message. Needed where the reason is RUNTIME
        # data (which account a session actually belongs to) rather than a constant.
        detail_override = result.get("detail") if isinstance(result, dict) else None
        ok = bool(result.get("ok")) if isinstance(result, dict) else bool(result)
        entry = {
            "status": "valid" if ok else "expired",
            "detail": None if ok else (detail_override
                                       or _EXPIRED_DETAIL.get(code, _DEFAULT_EXPIRED_DETAIL)),
            "checked_at": now,
        }
    except Exception as e:
        # A network / transient failure is NOT proof of expiry. Mark 'error'
        # (amber) — distinct from a confirmed 'expired' (red) — so a blip
        # doesn't cry wolf and send the user chasing a perfectly good cookie.
        logger.warning("session check: %s failed: %s", code, e)
        entry = {"status": "error", "detail": str(e)[:200], "checked_at": now}
    _session_health[code] = entry
    # A user can mute a platform's session alert while they fix an external
    # problem (e.g. a Meta app-block). Auto-clear that mute the moment the
    # session validates again, so a *future* failure re-alerts — "mute until
    # fixed", never "mute forever". Re-read settings fresh (not the possibly
    # stale snapshot) so concurrent per-platform clears don't clobber.
    if entry["status"] == "valid" and code in (s.get("muted_session_codes") or []):
        fresh = config.get_settings().get("muted_session_codes") or []
        if code in fresh:
            config.save_settings({"muted_session_codes": [c for c in fresh if c != code]})
    return entry


async def check_all() -> dict:
    """Validate every checkable platform, serially (gentle on rate limits)."""
    s = config.get_settings()
    if not _lock.acquire(blocking=False):
        # One is already running; its results land in the same cache.
        logger.info("session check already running — skipped")
        return dict(_session_health)
    try:
        for code in CHECKABLE:
            await check_platform(code, s)
    finally:
        _lock.release()
    logger.info("session check complete: %s",
                {k: v["status"] for k, v in _session_health.items()})
    return dict(_session_health)


def get_session_health() -> dict:
    """Process-local cached snapshot. Empty until the first check runs."""
    return dict(_session_health)


def summarize_problems(snapshot: dict | None = None) -> list[dict]:
    """Return the entries that need user attention (expired / error), each as
    ``{code, label, status, detail}`` — the shape the banner/notification layer
    consumes. 'unconfigured' and 'valid' are healthy and omitted."""
    snap = snapshot if snapshot is not None else _session_health
    out = []
    for code, entry in snap.items():
        if entry.get("status") in ("expired", "error"):
            out.append({
                "code": code,
                "label": LABELS.get(code, code.upper()),
                "status": entry["status"],
                "detail": entry.get("detail"),
            })
    return out
