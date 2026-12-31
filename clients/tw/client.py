"""X/Twitter (TW) HTTP client using cookie-based GraphQL scraping.

X/Twitter's internal GraphQL API is accessed via browser cookies, the same
approach used by the DeviantArt integration. Authentication requires two
cookies from the user's browser session: auth_token and ct0 (CSRF token).

Key details:
  - Tweet IDs are numeric strings (TEXT in SQLite — 64-bit ints exceed safe range)
  - Stats: views, likes, retweets, replies, quotes, bookmarks (6 metrics)
  - Auth: cookie-based (auth_token + ct0 from browser)
  - GraphQL endpoints: https://x.com/i/api/graphql/{queryId}/{operationName}
  - Rate limiting: aggressive — 2.0s delay between requests, 60s on 429
  - Content type detection: tweet, reply, retweet, quote

Note: GraphQL query IDs may rotate over time. The IDs below are hardcoded
from the current X web client JS bundle. If requests start failing with 404,
these IDs may need updating.
"""

from __future__ import annotations
import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any

import httpx

import config
from posting import video_media
from clients.tw import transaction as _txn
from clients.otw_forms import MaybeCreated, create_once

logger = logging.getLogger(__name__)

_BASE = "https://x.com"

# Public bearer token — NOT a secret.  This is embedded in X's web client JS
# bundle and shared by all users.  It identifies the "X Web App" client, not
# any individual user.
_BEARER = "AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs%3D1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA"

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.5",
    "Referer": "https://x.com/",
    "Authorization": f"Bearer {_BEARER}",
    "x-twitter-active-user": "yes",
    "x-twitter-client-language": "en",
}

# Extra headers X's own web client sends on AUTHENTICATED WRITES. Reads work
# without them — polling has never needed them — so they are applied only on
# the write path, where a regression cannot take working polling down with it.
#
# `x-twitter-auth-type: OAuth2Session` is the one a cookie session is expected
# to carry. ⚠ It is a plausible mitigation for error 226, not a proven one: X
# also computes an `x-client-transaction-id` per request that PawPoller does
# not reproduce, and that may be what 226 is really about (see BACKLOG TWAUTO).
# 4.6.2: those two headers were shown NOT to clear 226 (two identical refusals
# two minutes apart, 2026-09-04). The transaction id is now sent on every write
# — clients/tw/transaction.py — as the next experiment. Reads still never send it.
_WRITE_HEADERS = {
    "x-twitter-auth-type": "OAuth2Session",
    "Origin": "https://x.com",
}

# X's own error codes, which say far more than the prose that accompanies them
# and are stable across message rewordings. Checked BEFORE any text matching:
# code 226's message begins "Authorization: …", so a substring test for "auth"
# reads an anti-automation block as a credentials failure — which is exactly
# the wrong thing to tell someone whose credentials are demonstrably working
# (4.3.5, found in a real log the day 4.3.4 shipped).
_X_ERROR_CODES = {
    226: ("X blocked this post as automated activity (error 226). This is NOT a login problem — "
          "the same connection polls your timeline fine. X applies this to posts made from "
          "outside its own apps. Posting once from x.com in a browser sometimes clears it; a new, "
          "unverified or recently-flagged account is more likely to be blocked this way."),
    187: ("X refused this as a duplicate (error 187) — it matches something posted recently. "
          "Change the text and try again."),
    88: ("X is rate-limiting this session (error 88). Polling and posting share one connection, so "
         "a large sync can use up what a post needs. Wait and retry."),
    326: ("This X account is temporarily locked (error 326). Open x.com and complete the check it "
          "shows, then try again."),
    64: ("This X account is suspended (error 64). Nothing PawPoller does can post from it."),
    186: ("The post is too long for X (error 186)."),
    170: ("X rejected an empty post (error 170)."),
}

# GraphQL query IDs — these may rotate when X updates their web client.
# Last verified: 2025-03.  If requests return 404, update these IDs by
# inspecting X's main.*.js bundle for the corresponding operation names.
_GRAPHQL_USER_BY_SCREEN_NAME = "xmU6X_CKVnQ5lSrCbAmJsg"
_GRAPHQL_USER_TWEETS = "E3opETHurmVJflFsUBVuUQ"
_GRAPHQL_TWEET_RESULT_BY_REST_ID = "zXaXQgfyR4GxE3UFlgapRQ"
def _graphql_errors(payload: dict) -> list[str]:
    """The messages from a GraphQL ``errors`` array, if X sent one."""
    out = []
    for err in (payload or {}).get("errors") or []:
        msg = (err or {}).get("message") or ""
        if msg:
            out.append(str(msg))
    return out


def _error_codes(payload: dict) -> list[int]:
    """Every numeric error code X returned, from either place it puts them."""
    out = []
    for err in (payload or {}).get("errors") or []:
        if not isinstance(err, dict):
            continue
        for value in (err.get("code"), (err.get("extensions") or {}).get("code")):
            try:
                code = int(value)
            except (TypeError, ValueError):
                continue
            if code not in out:
                out.append(code)
    return out


def _http_reason(op_name: str, resp) -> str:
    """A short, true sentence about a non-200 GraphQL response."""
    if resp.status_code == 429:
        return ("X is rate-limiting this session (HTTP 429) — wait before trying again. "
                "A large poll can use up the same budget posting needs.")
    if resp.status_code in (401, 403):
        return (f"X refused the request (HTTP {resp.status_code}) — the cookie session is "
                "expired or not permitted to post. Reconnect X in Settings.")
    if resp.status_code == 404:
        return (f"X no longer serves this {op_name} endpoint (HTTP 404) — its GraphQL query id "
                "has rotated and PawPoller needs updating.")
    try:
        errs = _graphql_errors(resp.json() or {})
    except Exception:
        errs = []
    detail = f": {'; '.join(errs)}" if errs else ""
    return f"X returned HTTP {resp.status_code} for {op_name}{detail}"


def _create_tweet_reason(payload: dict, result: dict) -> str:
    """Why CreateTweet produced no tweet, in X's words where it gave any.

    ⚠ The three cases below are NOT interchangeable, and until 4.3.4 they were
    all reported as "the cookie session may be expired, or the CreateTweet
    query id/features need refreshing" — which is a guess, is usually wrong,
    and points the user at the credentials rather than at the post.
    """
    # X's numeric code first: it is unambiguous, and the accompanying prose is
    # not. Error 226 reads "Authorization: This request looks like it might be
    # automated…", which any substring test for "auth" misfiles as a
    # credentials failure — sending the user to replace cookies that work.
    for code in _error_codes(payload):
        if code in _X_ERROR_CODES:
            return _X_ERROR_CODES[code]
    errs = _graphql_errors(payload)
    if errs:
        joined = "; ".join(errs)
        low = joined.lower()
        if "feature" in low:
            return (f"X rejected the request's feature flags — PawPoller needs updating for "
                    f"X's current CreateTweet payload ({joined})")
        if "unauthorized" in low or "unauthenticated" in low or "bad token" in low:
            return f"X rejected the credentials for this post: {joined}"
        return f"X rejected the post: {joined}"
    reason = (result or {}).get("reason") or ""
    if reason:
        return f"X blocked this post ({reason})"
    # HTTP 200, no errors array, empty tweet_results.
    return ("X accepted the request and created nothing, without saying why. That is what X "
            "returns for a DUPLICATE of something recently posted, for a session it is "
            "temporarily limiting (often after a 429 from a big poll), and sometimes for a post "
            "it has silently blocked as automated. Try different text, or wait and retry; if a "
            "manual tweet from x.com also fails, the account is limited rather than the "
            "connection being broken.")


# Posting mutation. Query IDs rotate; if CreateTweet 404s, refresh this from
# x.com's main.*.js bundle (search for "CreateTweet").
_GRAPHQL_CREATE_TWEET = "a1p9RWpkYKBjWv_I3WzS-A"

# Standard GraphQL features dict required by X's API
_GRAPHQL_FEATURES = {
    "rweb_tipjar_consumption_enabled": True,
    "responsive_web_graphql_exclude_directive_enabled": True,
    "verified_phone_label_enabled": False,
    "creator_subscriptions_tweet_preview_api_enabled": True,
    "responsive_web_graphql_timeline_navigation_enabled": True,
    "responsive_web_graphql_skip_user_profile_image_extensions_enabled": False,
    "communities_web_enable_tweet_community_results_fetch": True,
    "c9s_tweet_anatomy_moderator_badge_enabled": True,
    "articles_preview_enabled": True,
    "responsive_web_edit_tweet_api_enabled": True,
    "graphql_is_translatable_rweb_tweet_is_translatable_enabled": True,
    "view_counts_everywhere_api_enabled": True,
    "longform_notetweets_consumption_enabled": True,
    "responsive_web_twitter_article_tweet_consumption_enabled": True,
    "tweet_awards_web_tipping_enabled": False,
    "creator_subscriptions_quote_tweet_preview_enabled": False,
    "freedom_of_speech_not_reach_fetch_enabled": True,
    "standardized_nudges_misinfo": True,
    "tweet_with_visibility_results_prefer_gql_limited_actions_policy_enabled": True,
    "rweb_video_timestamps_enabled": True,
    "longform_notetweets_rich_text_read_enabled": True,
    "longform_notetweets_inline_media_enabled": True,
    "responsive_web_enhance_cards_enabled": False,
}

# CreateTweet needs its own feature set. This too rotates — if the mutation
# errors with "features cannot be null" / a missing-feature list, sync this with
# x.com's current CreateTweet payload.
_CREATE_TWEET_FEATURES = {
    "communities_web_enable_tweet_community_results_fetch": True,
    "c9s_tweet_anatomy_moderator_badge_enabled": True,
    "responsive_web_edit_tweet_api_enabled": True,
    "graphql_is_translatable_rweb_tweet_is_translatable_enabled": True,
    "view_counts_everywhere_api_enabled": True,
    "longform_notetweets_consumption_enabled": True,
    "responsive_web_twitter_article_tweet_consumption_enabled": True,
    "tweet_awards_web_tipping_enabled": False,
    "longform_notetweets_rich_text_read_enabled": True,
    "longform_notetweets_inline_media_enabled": True,
    "rweb_video_timestamps_enabled": True,
    "responsive_web_graphql_exclude_directive_enabled": True,
    "verified_phone_label_enabled": False,
    "freedom_of_speech_not_reach_fetch_enabled": True,
    "standardized_nudges_misinfo": True,
    "tweet_with_visibility_results_prefer_gql_limited_actions_policy_enabled": True,
    "responsive_web_graphql_skip_user_profile_image_extensions_enabled": False,
    "responsive_web_graphql_timeline_navigation_enabled": True,
    "responsive_web_enhance_cards_enabled": False,
}


def _safe_int(val: Any) -> int:
    """Safely convert a value to int."""
    if val is None:
        return 0
    try:
        if isinstance(val, str):
            val = val.replace(",", "").strip()
        return int(val)
    except (ValueError, TypeError):
        return 0


# Snowflake epoch (2010-11-04T01:42:54.657Z). X tweet ids encode their creation
# time in the high bits — the reliable source for a tweet's date now that X has
# stopped consistently populating legacy.created_at in the timeline response.
_TWITTER_EPOCH_MS = 1288834974657


def _snowflake_to_utc(tweet_id: Any) -> str:
    """Creation time from a Snowflake tweet id as 'YYYY-MM-DD HH:MM:SS' (UTC),
    or '' if the id isn't a usable snowflake."""
    try:
        ms = (int(tweet_id) >> 22) + _TWITTER_EPOCH_MS
        dt = datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
    except (ValueError, TypeError, OverflowError, OSError):
        return ""
    if dt.year < 2006:   # sanity: pre-Twitter → not a snowflake
        return ""
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _is_repost(result: dict) -> bool:
    """True if a UserTweets timeline result is a repost (retweet of another
    account). The UserTweets timeline interleaves the account's own posts and
    replies with its retweets; a retweet's engagement (likes/views/etc.) belongs
    to the ORIGINAL author, not this account, so we skip them when discovering
    what to track. Quote tweets are the account's own posts (they use
    `quoted_status_id_str`, not `retweeted_status_result`) and are kept.
    """
    legacy = (result or {}).get("legacy", {}) or {}
    return bool(legacy.get("retweeted_status_result"))


def _repost_original(result: dict) -> dict | None:
    """The original tweet object inside a repost timeline entry, or None."""
    orig = (((result or {}).get("legacy", {}) or {})
            .get("retweeted_status_result", {}) or {}).get("result", {})
    if orig.get("__typename") == "TweetWithVisibilityResults":
        orig = orig.get("tweet", orig)
    return orig or None


def _is_own_repost(result: dict, target_user: str) -> bool:
    """True if a repost is of the account's OWN post (a self-retweet). Only these
    are kept: the post and its numbers are the account's. A repost of anyone
    else's post — even one that tags the account — is their work and their stats.
    X has moved ``screen_name`` from the user's ``legacy`` into its ``core``; check both.
    """
    tu = (target_user or "").lower().lstrip("@")
    user = ((((_repost_original(result) or {}).get("core") or {})
             .get("user_results") or {}).get("result") or {})
    name = ((user.get("core") or {}).get("screen_name")
            or (user.get("legacy") or {}).get("screen_name") or "")
    return bool(tu) and name.lower() == tu


class TWClient:
    """Async HTTP client for X/Twitter using cookie-based GraphQL endpoints."""

    def __init__(self, auth_token: str, ct0: str, target_user: str,
                 proxy_url: str = "", proxy_key: str = ""):
        self.auth_token = auth_token    # auth_token cookie from browser
        self.ct0 = ct0                  # ct0 CSRF cookie from browser
        self.target_user = target_user  # Username to track (without @)
        self._user_rest_id: str = ""    # Cached user ID
        # What X said about the last failed write, for the caller to show the
        # user (4.3.4). Same pattern as TgClient.last_error: the poster has no
        # other way to tell a duplicate from an expired cookie, and guessing
        # sent a tester to re-copy working credentials for a week.
        self.last_error: str = ""
        self.throttled = False          # set True on a 429; read + reset by the poller each cycle
        # Where a cut-short timeline walk stopped, for the poller to store and hand
        # back next cycle. "" means the last walk reached the end.
        self.stopped_cursor: str = ""
        self.backend_used: str = ""     # which source answered the last get_all_tweets
        self._owners: list[str] | None = None   # whose session (4.6.3), asked once

        if proxy_url and proxy_key:
            from polling.cf_proxy import CloudflareProxyTransport
            transport = CloudflareProxyTransport(proxy_url, proxy_key)
            logger.info("TW client using CF proxy: %s", proxy_url)
        else:
            transport = httpx.AsyncHTTPTransport(retries=2)
        self._http = httpx.AsyncClient(
            timeout=30.0,
            follow_redirects=True,
            headers=_HEADERS,
            transport=transport,
        )
        # The per-request signing X's web client does (4.6.2): built from the
        # home page + ondemand.s on the first write, kept for an hour, dropped
        # on a 226 so the retry starts from a fresh page. `_txn_http` is a
        # separate plain-browser client: the home page must be fetched the way
        # a browser fetches it (no API bearer, no csrf header), with the same
        # cookies. Both are lazy so polling never pays for them.
        self._txn: _txn.ClientTransaction | None = None
        self._txn_http: httpx.AsyncClient | None = None
        self._txn_failed_at: float = 0.0
        self._update_cookies()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.close()

    async def close(self) -> None:
        await self._http.aclose()
        if self._txn_http is not None:
            await self._txn_http.aclose()

    # -- Transaction id (4.6.2) ----------------------------------------------

    _TXN_TTL = 3600.0          # rebuild from a fresh page after an hour
    _TXN_RETRY_AFTER = 300.0   # after a failed build, do not hammer x.com/home

    def _browser_client(self) -> httpx.AsyncClient:
        if self._txn_http is None:
            self._txn_http = httpx.AsyncClient(
                timeout=30.0, follow_redirects=True,
                headers={
                    "User-Agent": _HEADERS["User-Agent"],
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "en-US,en;q=0.9",
                    "Referer": "https://x.com/",
                })
            self._txn_http.cookies.set("auth_token", self.auth_token, domain=".x.com")
            self._txn_http.cookies.set("ct0", self.ct0, domain=".x.com")
        return self._txn_http

    async def _ensure_transaction(self) -> _txn.ClientTransaction | None:
        """The signing state, built or refreshed as needed; None if X's page no
        longer parses (logged once per cool-down — the write proceeds without)."""
        import time as _time
        now = _time.time()
        if self._txn is not None and now - self._txn.built_at < self._TXN_TTL:
            return self._txn
        if self._txn is None and now - self._txn_failed_at < self._TXN_RETRY_AFTER:
            return None
        try:
            http = self._browser_client()
            resp = await http.get(f"{_BASE}/home")
            html = resp.text
            hop = _txn.migration_url(html)
            if hop:
                html = (await http.get(hop)).text
            od = await http.get(_txn.ondemand_file_url(html))
            self._txn = _txn.ClientTransaction(html, od.text)
            logger.info("TW: transaction signing ready (key %d bytes)", len(self._txn.key_bytes))
            return self._txn
        except Exception as e:
            # X changed the page/bundle, or the fetch failed. Soft: the post
            # still goes out as it did before 4.6.2, and the log says why.
            self._txn = None
            self._txn_failed_at = now
            logger.warning("TW: transaction id unavailable, posting without it: %s", e)
            return None

    async def _write_headers(self, method: str, url: str) -> dict:
        """`_WRITE_HEADERS` plus the transaction id for THIS request."""
        headers = dict(_WRITE_HEADERS)
        txn = await self._ensure_transaction()
        if txn is not None:
            from urllib.parse import urlparse
            headers["x-client-transaction-id"] = txn.generate(method.upper(), urlparse(url).path)
        return headers

    def _forget_transaction(self) -> None:
        """A 226 with the header sent: the next attempt starts from a fresh page."""
        self._txn = None

    def _update_cookies(self) -> None:
        """Set auth_token + ct0 cookies and CSRF header on the HTTP client."""
        self._http.cookies.set("auth_token", self.auth_token, domain=".x.com")
        self._http.cookies.set("ct0", self.ct0, domain=".x.com")
        self._http.headers["x-csrf-token"] = self.ct0

    def update_credentials(self, auth_token: str, ct0: str, target_user: str) -> None:
        """Update stored credentials and refresh cookies."""
        self.auth_token = auth_token
        self.ct0 = ct0
        self.target_user = target_user
        self._user_rest_id = ""
        self._owners = None
        self._update_cookies()

    # -- Authentication -------------------------------------------------------

    async def session_owner(self) -> list[str]:
        """Whose session these cookies are (4.6.3): the screen names X reports
        for the logged-in browser session — one, or several when the browser
        had account switching set up, the active one first. ``[]`` when X will
        not say (endpoint gone, cookies dead) — "unknown", never "a match".

        ⚠ Not the polled target. ``target_user`` is whose TIMELINE we read, and
        reading a public timeline with your own session is fine. Posting is
        not: a post goes out AS the session's owner, whatever the account row
        says. 2026-09-04: three X account rows, one session — a post "as" the
        second account landed on the first. The v1.1 ``account/settings.json``
        and ``verify_credentials`` are 404 (code 34) for a cookie session now;
        ``account/multi/list.json`` — the account-switcher's list — answers.
        """
        if self._owners is not None:
            return list(self._owners)
        if not (self.auth_token and self.ct0):
            return []
        try:
            resp = await self._http.get(f"{_BASE}/i/api/1.1/account/multi/list.json")
            if resp.status_code != 200:
                logger.warning("TW: could not ask X whose session this is (HTTP %s)", resp.status_code)
                return []
            users = [u for u in ((resp.json() or {}).get("users") or []) if isinstance(u, dict)]
            names = [str(u.get("screen_name") or "").strip() for u in users]
            active = [str(u.get("screen_name")).strip() for u in users
                      if u.get("is_active") and u.get("screen_name")]
            self._owners = active + [n for n in names if n and n not in active]
            return list(self._owners)
        except Exception as e:
            logger.warning("TW: could not ask X whose session this is: %s", e)
            return []

    async def validate_cookies(self) -> bool:
        """Verify the active poll backend can authenticate.

        Backend-aware, mirroring get_all_tweets() priority:
          1. **Official X API v2** — validates the Bearer token; needs NO cookies.
          2. **gallery-dl** — a single-item fetch (avoids brittle GraphQL query IDs).
          3. **GraphQL** UserByScreenName with the auth_token + ct0 cookies.
        A definitive result from a higher-priority backend wins; a valid Bearer
        token lets a cookie-less user poll. (Posting still needs cookies, but
        that's validated separately by the Posts flow.)
        """
        settings = config.get_settings()
        # 1. Official API (opt-in). A valid Bearer token authenticates polling
        #    with no cookies. A bad/None verdict falls through, so a user who
        #    ALSO has cookies can still poll via a scraper.
        try:
            from clients.tw import official_api
            if official_api.is_enabled(settings):
                if await official_api.validate(None, self.target_user, settings) is True:
                    return True
        except Exception as e:
            logger.debug("TW: official-API validation errored: %s", e)

        # 2/3 need cookies.
        if not self.auth_token or not self.ct0:
            return False
        try:
            from clients.tw import gallerydl
            verdict = await gallerydl.validate(self.auth_token, self.ct0, self.target_user)
        except Exception as e:
            logger.debug("TW: gallery-dl validation errored, using GraphQL: %s", e)
            verdict = None
        if verdict is not None:
            return verdict
        try:
            # Fallback: UserByScreenName endpoint
            user_id = await self._get_user_id()
            return bool(user_id)
        except Exception as e:
            logger.warning("TW: Cookie validation failed: %s", e)
            return False

    # -- User Resolution ------------------------------------------------------

    async def _get_user_id(self) -> str:
        """Resolve screen name to user rest_id via UserByScreenName GraphQL."""
        if self._user_rest_id:
            return self._user_rest_id

        variables = json.dumps({"screen_name": self.target_user, "withSafetyModeUserFields": True})
        features = json.dumps(_GRAPHQL_FEATURES)

        data = await self._get_json(
            f"{_BASE}/i/api/graphql/{_GRAPHQL_USER_BY_SCREEN_NAME}/UserByScreenName",
            params={"variables": variables, "features": features},
        )

        if not data or not isinstance(data, dict):
            return ""

        user_result = data.get("data", {}).get("user", {}).get("result", {})
        rest_id = user_result.get("rest_id", "")
        if rest_id:
            self._user_rest_id = rest_id
            logger.info("TW: Resolved %s → rest_id=%s", self.target_user, rest_id)
        return rest_id

    async def user_id_for(self, screen_name: str) -> str:
        """Another account's rest_id (4.43.1, X photo tags). '' when X doesn't answer."""
        screen_name = (screen_name or "").lstrip("@").strip()
        if not screen_name:
            return ""
        data = await self._get_json(
            f"{_BASE}/i/api/graphql/{_GRAPHQL_USER_BY_SCREEN_NAME}/UserByScreenName",
            params={"variables": json.dumps({"screen_name": screen_name, "withSafetyModeUserFields": True}),
                    "features": json.dumps(_GRAPHQL_FEATURES)},
        )
        if not isinstance(data, dict):
            return ""
        return str(data.get("data", {}).get("user", {}).get("result", {}).get("rest_id", "") or "")

    async def get_follower_count(self) -> int | None:
        """Follower count for the tracked account.

        Order mirrors get_all_tweets() so the follower total rides along for free
        with whatever backend already polled the timeline this cycle:
          1. **gallery-dl** — the count captured during this cycle's tweet fetch
             (author.followers_count); zero extra requests, so a gallery-dl poll
             stays $0 end to end.
          2. **Official API** — the value its own fetch_tweets() cached, else one
             billed user-lookup (only reached when the official API is the active
             backend; a cache hit still costs nothing).
          3. **GraphQL UserByScreenName** — the cookie-based scrape fallback.
        """
        # 1. gallery-dl already fetched this during get_all_tweets() — free.
        try:
            from clients.tw import gallerydl
            fc = gallerydl.get_follower_count(self.target_user)
            if fc is not None:
                return fc
        except Exception as e:
            logger.debug("TW: gallery-dl follower lookup errored: %s", e)

        # 2. Official API (paid) — cached during its fetch, else one billed call.
        try:
            from clients.tw import official_api
            fc = await official_api.get_follower_count(None, self.target_user)
            if fc is not None:
                return fc
        except Exception as e:
            logger.debug("TW: official-API follower lookup errored: %s", e)

        variables = json.dumps({"screen_name": self.target_user, "withSafetyModeUserFields": True})
        features = json.dumps(_GRAPHQL_FEATURES)
        data = await self._get_json(
            f"{_BASE}/i/api/graphql/{_GRAPHQL_USER_BY_SCREEN_NAME}/UserByScreenName",
            params={"variables": variables, "features": features},
        )
        if not data or not isinstance(data, dict):
            return None
        result = data.get("data", {}).get("user", {}).get("result", {}) or {}
        legacy = result.get("legacy", {}) or {}
        fc = legacy.get("followers_count")
        if fc is None:
            fc = result.get("followers_count")
        return _safe_int(fc) if fc is not None else None

    # -- HTTP Helpers ---------------------------------------------------------

    async def _get_json(self, url: str, params: dict | None = None) -> dict | None:
        """Fetch a JSON endpoint with error handling for X's rate limiting.

        Each request first acquires a slot in the shared cross-account X rate
        limiter (polling/rate_limit.py) so polling several accounts back-to-back
        can't blow through X's per-IP window.
        """
        from polling.rate_limit import tw_acquire
        try:
            await tw_acquire()
            resp = await self._http.get(url, params=params)

            if resp.status_code == 403:
                logger.error("TW: Access denied (403) for %s", url.split("?")[0])
                return None

            if resp.status_code == 429:
                logger.warning("TW: Rate limited (429), waiting 60s...")
                self.throttled = True   # surfaced by the poller as a 'partial' poll
                await asyncio.sleep(60)
                await tw_acquire()
                resp = await self._http.get(url, params=params)

            if resp.status_code == 404:
                logger.warning("TW: Not found (404) for %s", url.split("?")[0])
                return None

            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPError as e:
            logger.error("TW: Failed to fetch %s: %s", url.split("?")[0], e)
            return None
        except Exception as e:
            logger.error("TW: JSON parse error: %s", e)
            return None

    async def _post_graphql(self, query_id: str, op_name: str,
                            variables: dict, features: dict) -> dict | None:
        url = f"{_BASE}/i/api/graphql/{query_id}/{op_name}"
        body = {"variables": variables, "features": features, "queryId": query_id}
        try:
            headers = await self._write_headers("POST", url)
            resp = await create_once("X", self._http.post(url, json=body, headers=headers))      # CreateTweet is its one caller
            if resp.status_code != 200:
                logger.error("TW: %s failed (%s): %s", op_name, resp.status_code, resp.text[:300])
                self.last_error = _http_reason(op_name, resp)
                return None
            try:
                return resp.json()
            except ValueError as e:
                raise MaybeCreated("X") from e
        except MaybeCreated:
            raise
        except Exception as e:
            logger.error("TW: %s error: %s", op_name, e)
            self.last_error = f"{op_name} could not reach X: {e}"
            return None

    # -- Posting --------------------------------------------------------------

    async def upload_media(self, image_path: str) -> str | None:
        """Upload one image to X's media endpoint; return its media_id (or None).

        Uses the simple (non-chunked) v1.1 upload, which handles the small images
        a tweet carries (X caps tweet images at ~5 MB). Reuses the exact same
        cookie / x-csrf-token / bearer auth as the GraphQL polling client —
        ``self._http`` already carries all three. The endpoint is on upload.x.com
        so the ``.x.com`` cookies are sent; if X moves it back to
        upload.twitter.com this will 401 and the domain here needs updating.
        Returns the media_id_string, or None on any failure (logged).
        """
        import mimetypes
        import os
        if not (self.auth_token and self.ct0):
            return None
        mime = mimetypes.guess_type(image_path)[0] or "image/jpeg"
        try:
            url = "https://upload.x.com/1.1/media/upload.json"
            headers = await self._write_headers("POST", url)
            with open(image_path, "rb") as f:  # noqa: ASYNC230
                files = {"media": (os.path.basename(image_path), f, mime)}
                resp = await self._http.post(url, files=files, timeout=120.0, headers=headers)
            if resp.status_code != 200:
                logger.error("TW: media upload failed (%s): %s",
                             resp.status_code, resp.text[:200])
                self.last_error = _http_reason("the image upload", resp)
                return None
            return str((resp.json() or {}).get("media_id_string") or "") or None
        except Exception as e:
            logger.error("TW: media upload error: %s", e)
            return None

    # ── chunked video upload (MEDIATYPES phase 2, 4.19.4) ────────────────────
    # X's v1.1 media/upload takes a video in three commands — INIT (declares the
    # size, MIME and `media_category=tweet_video`), APPEND (the bytes in ≤ 5 MB
    # segments), FINALIZE — after which X transcodes it; STATUS is polled until
    # `processing_info.state` is `succeeded` (or `failed`, with X's own reason).
    # Same cookie / csrf / bearer / transaction-id auth as the simple upload.
    VIDEO_SEGMENT = 4 * 1024 * 1024
    VIDEO_MAX_BYTES = 512 * 1024 * 1024
    VIDEO_MAX_SECONDS = 140
    VIDEO_POLL_CAP_SECONDS = 300

    async def upload_video(self, video_path: str) -> str | None:
        """Chunked upload of one video; return its media_id (or None, with
        ``last_error`` set to X's own words)."""
        import asyncio as _asyncio
        import mimetypes
        import os
        if not (self.auth_token and self.ct0):
            return None
        if not os.path.isfile(video_path):  # noqa: ASYNC240
            self.last_error = f"File not found: {video_path}"
            return None
        size = os.path.getsize(video_path)  # noqa: ASYNC240
        mime = mimetypes.guess_type(video_path)[0] or "video/mp4"
        url = "https://upload.x.com/1.1/media/upload.json"
        try:
            # INIT
            headers = await self._write_headers("POST", url)
            resp = await self._http.post(url, data={
                "command": "INIT", "total_bytes": str(size), "media_type": mime,
                "media_category": "tweet_video"}, headers=headers, timeout=60.0)
            if resp.status_code not in (200, 201, 202):
                self.last_error = _http_reason("the video upload (INIT)", resp)
                logger.error("TW: video INIT failed (%s): %s", resp.status_code, resp.text[:200])
                return None
            media_id = str((resp.json() or {}).get("media_id_string") or "")
            if not media_id:
                self.last_error = "X accepted the video INIT but returned no media id"
                return None
            # APPEND — one multipart request per segment.
            with open(video_path, "rb") as fh:  # noqa: ASYNC230
                index = 0
                while True:
                    blob = fh.read(self.VIDEO_SEGMENT)
                    if not blob:
                        break
                    headers = await self._write_headers("POST", url)
                    resp = await self._http.post(
                        url, data={"command": "APPEND", "media_id": media_id, "segment_index": str(index)},
                        files={"media": (os.path.basename(video_path), blob, "application/octet-stream")},
                        headers=headers, timeout=600.0)
                    if resp.status_code not in (200, 201, 204):
                        self.last_error = _http_reason(f"the video upload (segment {index + 1})", resp)
                        logger.error("TW: video APPEND %d failed (%s): %s", index, resp.status_code, resp.text[:200])
                        return None
                    index += 1
            # FINALIZE
            headers = await self._write_headers("POST", url)
            resp = await self._http.post(url, data={"command": "FINALIZE", "media_id": media_id},
                                         headers=headers, timeout=60.0)
            if resp.status_code not in (200, 201):
                self.last_error = _http_reason("the video upload (FINALIZE)", resp)
                logger.error("TW: video FINALIZE failed (%s): %s", resp.status_code, resp.text[:200])
                return None
            info = (resp.json() or {}).get("processing_info") or {}
            # STATUS — X transcodes after FINALIZE; wait as long as it asks, up to a cap.
            waited = 0.0
            while info and info.get("state") in ("pending", "in_progress"):
                delay = float(info.get("check_after_secs") or 2)
                if waited + delay > self.VIDEO_POLL_CAP_SECONDS:
                    self.last_error = "X is still processing the video after five minutes — try again later"
                    return None
                await _asyncio.sleep(delay)
                waited += delay
                headers = await self._write_headers("GET", url)
                resp = await self._http.get(url, params={"command": "STATUS", "media_id": media_id},
                                            headers=headers, timeout=30.0)
                if resp.status_code != 200:
                    self.last_error = _http_reason("the video processing check", resp)
                    return None
                info = (resp.json() or {}).get("processing_info") or {}
            if info and info.get("state") == "failed":
                err = info.get("error") or {}
                self.last_error = f"X could not process the video: {err.get('message') or err.get('name') or 'no reason given'}"
                logger.error("TW: video processing failed: %s", err)
                return None
            return media_id
        except Exception as e:
            logger.error("TW: video upload error: %s", e)
            self.last_error = f"Video upload error: {e}"
            return None

    async def set_media_alt(self, media_id: str, text: str) -> bool:
        """Attach alt text to an uploaded image. Best-effort (4.3.7).

        The v1.1 ``media/metadata/create`` endpoint, sent with the same cookie
        session as the upload. ⚠ Not verified against X's current anti-
        automation stance: it may be refused where the upload was not. A
        refusal is logged and returns False; it never fails the post, because
        alt text is worth having and not worth losing the post over.
        """
        if not (self.auth_token and self.ct0 and media_id and text):
            return False
        try:
            url = "https://upload.x.com/1.1/media/metadata/create.json"
            resp = await self._http.post(
                url, json={"media_id": str(media_id), "alt_text": {"text": text[:1000]}},
                headers=await self._write_headers("POST", url), timeout=30.0,
            )
            if resp.status_code in (200, 204):
                return True
            logger.warning("TW: alt text refused (%s): %s", resp.status_code, resp.text[:200])
        except Exception as e:
            logger.warning("TW: alt text error: %s", e)
        return False

    async def create_tweet(self, text: str, media_ids: list[str] | None = None,
                           *, sensitive: bool = False,
                           tagged_user_ids: list[str] | None = None,
                           reply_to: str = "") -> dict | None:
        """Post a tweet via the internal CreateTweet GraphQL mutation.

        Same cookie auth as polling; attaches up to 4 uploaded ``media_ids``
        (from :meth:`upload_media`) when given. X's query IDs + feature flags
        rotate and X actively fights automation — if this 404s/errors, refresh
        ``_GRAPHQL_CREATE_TWEET`` / ``_CREATE_TWEET_FEATURES`` from x.com's bundle.
        Returns {id, url} or None.
        """
        if not (self.auth_token and self.ct0):
            return None
        # X photo tags (4.43.1): rest_ids tagged on the image, max 10 — X's own cap.
        tagged = [str(u) for u in (tagged_user_ids or []) if u][:10]
        media_entities = [{"media_id": str(m), "tagged_users": tagged}
                          for m in (media_ids or [])]
        variables = {
            "tweet_text": text,
            "dark_request": False,
            # `sensitive` is X's own flag for adult media (4.3.7). It used to be
            # hard-coded False, which posted adult art unflagged — the kind of
            # thing that gets an account restricted rather than the post refused.
            "media": {"media_entities": media_entities, "possibly_sensitive": bool(sensitive)},
            "semantic_annotation_ids": [],
        }
        if reply_to:
            # Spec 021: a paired comment. The web client's own reply shape.
            variables["reply"] = {"in_reply_to_tweet_id": str(reply_to), "exclude_reply_user_ids": []}
        self.last_error = ""
        data = await self._post_graphql(
            _GRAPHQL_CREATE_TWEET, "CreateTweet", variables, _CREATE_TWEET_FEATURES)
        if data is None:
            return None
        result = ((data.get("data", {}) or {}).get("create_tweet", {})
                  .get("tweet_results", {}).get("result", {}))
        rest_id = result.get("rest_id") or (result.get("tweet") or {}).get("rest_id", "")      # a tweet with limits is wrapped
        if not rest_id:
            # ⚠ Three different failures used to arrive here and leave as one
            # message blaming the query id and the cookies. They are
            # distinguishable in the response, and only one of them is ours:
            #
            #   errors[]           — X said why (stale queryId, missing feature
            #                        flag, unauthorised). Ours to fix.
            #   result.reason      — X blocked this specific write.
            #   tweet_results: {}  — HTTP 200, no errors, nothing created. This
            #                        is what X returns for a duplicate of a
            #                        recent tweet, and for a session it is
            #                        soft-limiting (often after a 429).
            #
            # Log the WHOLE payload: it is small, and truncating it at 300 was
            # why the first report could not be diagnosed from the log alone.
            logger.error("TW: CreateTweet created nothing: %s", data)
            # An empty tweet_results is X's plain "nothing was made". No errors and no such field, or a result that
            # names no tweet, says neither.
            made_nothing = (data.get("data") or {}).get("create_tweet", {}).get("tweet_results") == {}
            if not (made_nothing or data.get("errors") or result.get("reason")):
                raise MaybeCreated("X")
            self.last_error = _create_tweet_reason(data, result)
            if 226 in _error_codes(data):
                # Refused as automated WITH the header: rebuild from a fresh
                # page before the manager's retry, so the retry is a new test.
                self._forget_transaction()
            return None
        handle = self.target_user or "i"
        return {"id": str(rest_id), "url": f"https://x.com/{handle}/status/{rest_id}"}

    # -- Tweet Discovery ------------------------------------------------------

    async def get_all_tweets(self, start_cursor: str = "") -> list[dict]:
        """Fetch the target user's tweets with full stats.

        Backend priority (each returns None when it's not its turn / fails, so we
        simply fall through):
          1. **gallery-dl** (clients/tw/gallerydl.py) — free, tracks X's internal
             API; the primary path so a normal poll costs nothing.
          2. **Official X API v2** (clients/tw/official_api.py) — the paid
             fallback: ToS-compliant and IP-agnostic, so it rescues a poll only
             when gallery-dl fails. You're billed a request only on that fallback,
             not every cycle.
          3. **GraphQL scrape** (:meth:`_get_all_tweets_graphql`) — always-available
             last-ditch fallback (fragile: hardcoded query IDs).

        The ``tw_polling_backend`` setting overrides this: ``"gallerydl"`` drops
        the paid fallback, ``"official"`` forces the paid API first (gallery-dl
        disabled), ``"graphql"`` forces the scrape only. Under the default
        ``"auto"`` all three chain in the order above.

        A backend result (even an empty list) is authoritative; only ``None``
        triggers the next backend. Posting is unaffected by all of this.
        """
        # 1. gallery-dl subprocess (free primary — X polls cost nothing here)
        from clients.tw import gallerydl
        # Which source actually answered, for the poll log: "gallerydl", "official"
        # or "graphql", plus ":missing" / ":failed" when gallery-dl should have and
        # didn't — a quiet fallback used to look exactly like a normal poll.
        settings = config.get_settings()
        if gallerydl.find_gallerydl(settings) is None:
            gdl_state = "missing"
        elif not gallerydl.is_enabled(settings):
            gdl_state = ""            # turned off on purpose (tw_polling_backend)
        else:
            gdl_state = "failed"      # cleared below if it answers
        try:
            via_gdl = await gallerydl.fetch_tweets(self.auth_token, self.ct0, self.target_user)
        except Exception as e:
            logger.warning("TW: gallery-dl backend error, trying next: %s", e)
            via_gdl = None
        if via_gdl is not None:
            self.backend_used = "gallerydl"
            if gallerydl.was_rate_limited(self.target_user):
                self.throttled = True   # it waited a limit out: still a limited check (spec 039)
            return via_gdl
        suffix = f":{gdl_state}" if gdl_state else ""
        limited = gallerydl.was_rate_limited(self.target_user)
        if gallerydl.was_auth_refused(self.target_user):
            from clients.tw import official_api
            if not official_api.is_enabled(config.get_settings()):
                # Same cookies would fail GraphQL too; say so instead of a silent 0.
                raise ValueError("X/Twitter credential validation failed -- update the "
                                 "auth_token/ct0 cookies in Settings")

        # 2. Official X API v2 (paid fallback — only reached when gallery-dl fails)
        try:
            from clients.tw import official_api
            via_api = await official_api.fetch_tweets(None, self.target_user)
        except Exception as e:
            logger.warning("TW: official-API backend error, using GraphQL: %s", e)
            via_api = None
        if via_api is not None:
            self.backend_used = "official" + suffix
            return via_api

        if limited:
            # gallery-dl ran out of time waiting out X's limit. The scrape below draws
            # on that same exhausted budget: it would 429 on page 2 and save a stub.
            self.throttled = True
            self.backend_used = "gallerydl:limited"
            return []

        # 3. GraphQL timeline scrape (always-available last-ditch fallback). Only this
        # backend walks the timeline page by page, so only it can be resumed.
        self.backend_used = "graphql" + suffix
        return await self._get_all_tweets_graphql(start_cursor)

    async def _get_all_tweets_graphql(self, start_cursor: str = "") -> list[dict]:
        """Fetch the target user's tweets — with full stats — via UserTweets.

        The timeline response already carries each tweet's text and engagement
        (legacy.favorite_count, retweet_count, views, …), so we parse stats
        straight from it instead of a second per-tweet TweetResultByRestId fetch
        (that endpoint's GraphQL id rotates and was returning 404 for every
        tweet, leaving everything "(untitled)" with zero stats).

        Reposts are dropped unless they are of the account's own post, which is
        then recorded as that post. Returns a list of full detail dicts
        (same shape as :meth:`_extract_tweet_stats`). Cursor-paginated.
        """
        user_id = await self._get_user_id()
        if not user_id:
            # Not "no tweets": X wouldn't say who the account is, which with the poller
            # no longer probing first (4.77.4) is the only sign of dead cookies here.
            logger.error("TW: Could not resolve user ID for %s", self.target_user)
            raise ValueError("X/Twitter credential validation failed -- X would not look up "
                             f"@{self.target_user}; update the auth_token/ct0 cookies in Settings")

        all_tweets: list[dict] = []
        seen_ids: set[str] = set()
        # Where to carry on from, when the last walk was cut short. X's per-IP budget
        # runs out part-way down a long timeline, so starting from the top every cycle
        # reads the same first N tweets for ever and never reaches the tail: an account
        # was seen stopping at exactly the same count two cycles running, each ending on
        # a 429. The poller hands back the cursor the last walk died on, and clears it
        # once a walk reaches the end. ponytail: while a backfill is in progress new
        # tweets wait for it to finish — a cycle or two — which beats never reading the
        # rest at all; per-cycle interleaving if that ever matters.
        cursor: str | None = start_cursor or None
        self.stopped_cursor = ""
        others = 0

        for _page_safety in range(1000):
            variables: dict[str, Any] = {
                "userId": user_id,
                "count": 40,
                "includePromotedContent": False,
                "withQuickPromoteEligibilityTweetFields": True,
                "withVoice": True,
                "withV2Timeline": True,
            }
            if cursor:
                variables["cursor"] = cursor

            params = {
                "variables": json.dumps(variables),
                "features": json.dumps(_GRAPHQL_FEATURES),
            }

            data = await self._get_json(
                f"{_BASE}/i/api/graphql/{_GRAPHQL_USER_TWEETS}/UserTweets",
                params=params,
            )

            if not data or not isinstance(data, dict):
                # Rate-limited or a page that would not load: remember where to resume.
                self.stopped_cursor = cursor or ""
                break

            # Navigate the nested timeline structure
            timeline = (data.get("data", {})
                        .get("user", {})
                        .get("result", {})
                        .get("timeline_v2", {})
                        .get("timeline", {}))
            instructions = timeline.get("instructions", [])

            new_this_page = 0
            next_cursor = None

            for instruction in instructions:
                inst_type = instruction.get("type", "")

                entries = []
                if inst_type == "TimelineAddEntries":
                    entries = instruction.get("entries", [])
                elif inst_type == "TimelineAddToModule":
                    entries = instruction.get("moduleItems", [])

                for entry in entries:
                    entry_id = entry.get("entryId", "")

                    # Cursor entries for pagination
                    if "cursor-bottom" in entry_id:
                        content = entry.get("content", {})
                        next_cursor = content.get("value", "")
                        continue
                    if "cursor-top" in entry_id:
                        continue

                    # Tweet entries
                    content = entry.get("content", {})
                    item_content = content.get("itemContent", {})
                    tweet_results = item_content.get("tweet_results", {})
                    result = tweet_results.get("result", {})

                    # Handle tweet with visibility results
                    if result.get("__typename") == "TweetWithVisibilityResults":
                        result = result.get("tweet", result)

                    # Reposts are dropped unless they are of the account's own post.
                    # A self-repost is recorded AS that own post (its id, its stats,
                    # its real type), so it merges with the original via seen_ids.
                    # Quote tweets aren't reposts: they keep their OWN stats.
                    if _is_repost(result):
                        if not _is_own_repost(result, self.target_user):
                            continue
                        result = _repost_original(result)

                    # A thread's parent and the like: another author's post is not the account's.
                    _u = (((result.get("core") or {}).get("user_results") or {}).get("result") or {})
                    _name = ((_u.get("core") or {}).get("screen_name")
                             or (_u.get("legacy") or {}).get("screen_name") or "")
                    if _name and _name.lower() != (self.target_user or "").lstrip("@").lower():
                        others += 1
                        continue

                    detail = self._extract_tweet_stats(result)
                    tweet_id = detail.get("tweet_id", "")
                    if tweet_id and tweet_id not in seen_ids:
                        seen_ids.add(tweet_id)
                        all_tweets.append(detail)
                        new_this_page += 1

            if new_this_page == 0 and not next_cursor:
                break

            cursor = next_cursor
            if not cursor:
                break

            await asyncio.sleep(config.TW_REQUEST_DELAY_SECONDS)

        if others and not all_tweets:
            logger.warning("TW: every post read belongs to another account than the one tracked, so none was kept. "
                           "If the X handle was renamed, update it on Accounts.")
        if self.stopped_cursor:
            logger.warning("TW: timeline walk stopped early at %d tweets — will resume from "
                           "this point next cycle", len(all_tweets))
        logger.info("TW: Found %d tweets for %s", len(all_tweets), self.target_user)
        return all_tweets

    # -- Tweet Details --------------------------------------------------------

    async def get_tweet_detail(self, tweet_id: str) -> dict:
        """Fetch full stats for a single tweet via TweetResultByRestId GraphQL."""
        variables = json.dumps({
            "tweetId": tweet_id,
            "withCommunity": False,
            "includePromotedContent": False,
            "withVoice": False,
        })
        features = json.dumps(_GRAPHQL_FEATURES)

        data = await self._get_json(
            f"{_BASE}/i/api/graphql/{_GRAPHQL_TWEET_RESULT_BY_REST_ID}/TweetResultByRestId",
            params={"variables": variables, "features": features},
        )

        if not data or not isinstance(data, dict):
            return self._empty_detail(tweet_id)

        result = (data.get("data", {})
                  .get("tweetResult", {})
                  .get("result", {}))

        if result.get("__typename") == "TweetWithVisibilityResults":
            result = result.get("tweet", result)

        if not result.get("rest_id"):
            return self._empty_detail(tweet_id)

        return self._extract_tweet_stats(result)

    async def get_tweet_details_batch(self, items: list[dict]) -> list[dict]:
        """Fetch details for multiple tweets sequentially with rate limiting."""
        details = []
        for i, item in enumerate(items):
            if i > 0:
                await asyncio.sleep(config.TW_REQUEST_DELAY_SECONDS)
            try:
                detail = await self.get_tweet_detail(item["tweet_id"])
                details.append(detail)
            except Exception as e:
                logger.warning("TW: Failed to fetch tweet %s: %s", item.get("tweet_id"), e)
                details.append(self._empty_detail(item["tweet_id"]))
        return details

    # -- Parsing Helpers ------------------------------------------------------

    def _extract_tweet_stats(self, result: dict) -> dict:
        """Parse a GraphQL tweet result into a normalised stats dict."""
        tweet_id = result.get("rest_id", "")
        legacy = result.get("legacy", {})
        core = result.get("core", {})
        user_results = core.get("user_results", {}).get("result", {})
        user_legacy = user_results.get("legacy", {})

        text = legacy.get("full_text", "")
        username = user_legacy.get("screen_name", self.target_user)

        # Content type detection
        content_type = "tweet"
        if legacy.get("in_reply_to_status_id_str"):
            content_type = "reply"
        elif legacy.get("retweeted_status_result"):
            content_type = "retweet"
        elif legacy.get("quoted_status_id_str"):
            content_type = "quote"

        # Stats from legacy object
        views_data = result.get("views", {})
        views = _safe_int(views_data.get("count", 0)) if isinstance(views_data, dict) else 0

        likes = _safe_int(legacy.get("favorite_count", 0))
        retweets = _safe_int(legacy.get("retweet_count", 0))
        replies = _safe_int(legacy.get("reply_count", 0))
        quotes = _safe_int(legacy.get("quote_count", 0))
        bookmarks = _safe_int(legacy.get("bookmark_count", 0))

        # Thumbnail (first item) + the full set of PHOTO urls. extended_entities
        # covers multi-image tweets (up to 4); entities.media is the older single
        # fallback. `media_urls` keeps every photo so the artwork importer can
        # bring them all in — videos/GIFs are skipped (their media_url_https is a
        # still preview, not an importable image).
        thumbnail_url = ""
        media = ((legacy.get("extended_entities") or {}).get("media")
                 or (legacy.get("entities") or {}).get("media") or [])
        media_urls = [m.get("media_url_https", "") for m in media
                      if m.get("type") == "photo" and m.get("media_url_https")]
        if media:
            thumbnail_url = media[0].get("media_url_https", "")
        # A quote's own media only: the QUOTED post's picture is someone else's work, and taking it
        # imported it as the account's art (TWREPLYIMPORT). gallery-dl (quoted=false) and the v2 API agree.

        # Posted at — derive from the Snowflake id (X no longer reliably fills
        # legacy.created_at in the timeline); fall back to created_at if needed.
        posted_at = _snowflake_to_utc(tweet_id) or legacy.get("created_at", "")

        # Keywords from hashtags
        hashtags = legacy.get("entities", {}).get("hashtags", [])
        keywords = [h.get("text", "") for h in hashtags if h.get("text")]

        # Link
        link = f"https://x.com/{username}/status/{tweet_id}"

        return {
            "tweet_id": tweet_id,
            "title": text[:80] + ("..." if len(text) > 80 else "") if text else "",
            "username": username,
            "posted_at": posted_at,
            "content_type": content_type,
            "rating": "General",
            "description": text,
            "keywords": keywords,
            "link": link,
            "thumbnail_url": thumbnail_url,
            "media_urls": media_urls,
            # Spec 047: this post's own videos/GIFs (never the quoted post's — that's someone else's).
            "video_media": video_media.from_x_graphql(media),
            "views": views,
            "likes": likes,
            "retweets": retweets,
            "replies": replies,
            "quotes": quotes,
            "bookmarks": bookmarks,
        }

    def _empty_detail(self, tweet_id: str) -> dict:
        """Return an empty detail dict for a tweet that couldn't be fetched."""
        return {
            "tweet_id": tweet_id,
            "title": "",
            "username": self.target_user,
            "posted_at": "",
            "content_type": "tweet",
            "rating": "General",
            "description": "",
            "keywords": [],
            "link": f"https://x.com/{self.target_user}/status/{tweet_id}",
            "thumbnail_url": "",
            "media_urls": [],
            "views": 0,
            "likes": 0,
            "retweets": 0,
            "replies": 0,
            "quotes": 0,
            "bookmarks": 0,
        }
