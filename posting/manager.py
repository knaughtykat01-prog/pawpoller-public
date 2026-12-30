"""Posting manager — orchestrates multi-platform story uploads and updates.

This is the main entry point for all posting operations. It coordinates
between the story_reader (which resolves local files and tags) and the
platform posters (which handle the actual HTTP uploads).
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

from database.db import get_connection
from database import posting_queries
from posting import activity, story_reader
from posting.platforms.base import NEEDS_RATING, PAT_PICK_NEEDED, PlatformPoster, PostResult

logger = logging.getLogger(__name__)

# Retry backoff schedule: attempt 1 → 1min, attempt 2 → 5min, attempt 3 → 30min
_RETRY_DELAYS = [60, 300, 1800]

# Failures no retry can repair: they need a human to re-enter a credential or
# fix something on the platform. Retrying them is not merely wasted work —
# every failure queues another row, so an unfixable error becomes an unbounded
# loop that also hammers the platform. A DeviantArt refresh token died on
# 2026-08-19 and by 2026-08-22 had queued 919 rows and was still calling DA's
# token endpoint every five seconds.
_PERMANENT_ERROR_MARKERS = (
    "not configured",                    # credentials never entered
    "refresh token is no longer valid",  # DA, worded for humans
    "refresh_token is invalid",          # DA, as the API words it
    "invalid_grant",                     # the OAuth family's spelling of it
    "not logged in",                     # FA session cookies expired
    "expired or invalid",                # FA/SF session checks
    "token expired or invalid",
    "cookies stored for @",              # X: the session belongs to another account (4.6.3)
    "try again tomorrow",                # a site's DAILY limit (Tumblr, 4.60.0): a retry in minutes re-fails
    "press connect again",               # an OAuth sign-in that needs the owner (Tumblr, 4.60.0)
    "cloudflare bot check",              # FA mitigation (4.77.6, spec 040): FA asks tools to stop, and a submit
                                         # can land before the check answers its redirect, so a retry double-posts
    "didn't save the work",              # AO3 validation (4.78.1): the same form fails the same way
    "couldn't read this work's rating",  # AO3/SqW RatingUnreadable (SEC4885 (4)): the same form reads the same way
    "failed, partly posted:",            # the work is there without all its chapters: a person looks at it
    "as one work, so chapter",           # LONECHAPTER: the same row is refused the same way
    "its file wasn't found",             # UPDATEFAIL: a chapter with no built file needs a rebuild, not a retry
    NEEDS_RATING.lower(),                # spec 087: only the person rating the piece fixes it
    PAT_PICK_NEEDED.lower(),             # spec 087: only an audience saved on the piece fixes it
    "asked pawpoller to slow down",      # Patreon's 429 (spec 084): its stand-down sets the next try
    "patreon's bot check turned pawpoller away",   # spec 084: a bot check; waiting is the only cure
    "patreon turned pawpoller away",     # spec 084: its stand-down still running
    "left as a draft on patreon",        # a retry would make another draft (spec 084): the owner finishes or deletes it
    "furaffinity turned the post down",  # FAFINALIZE: FA refused the form, and the same form fails the same way
    "check your furaffinity gallery before posting again",   # FAFINALIZE: it may have posted; a retry could double it
    "gave no clear answer after it was sent the post",       # LOSTANSWER: the same, on every site and for a comment
)


def is_permanent_error(error: str | None) -> bool:
    """A failure no retry can repair (``_PERMANENT_ERROR_MARKERS``)."""
    low = (error or "").lower()
    return any(m in low for m in _PERMANENT_ERROR_MARKERS)


_MAX_RETRY_ATTEMPTS = 3


def _gave_up(story_name: str, ch_idx: int, platform: str, action: str, error: str, *,
             content_type: str = "story", account_id: int | None = None) -> str:
    """The 'gave up' sentence when automatic retries for this target are used up, else ''
    (055, FR-003). Called only after ``_schedule_retry`` declined; until then the give-up was
    one INFO line in the app log and the bell showed an ordinary failure, or nothing."""
    try:
        conn = get_connection()
        try:
            n = posting_queries.count_retry_rows(conn, story_name, ch_idx, platform, action,
                                                 content_type=content_type, account_id=account_id)
        finally:
            conn.close()
    except Exception:          # noqa: BLE001 — bookkeeping never sinks a post
        return ""
    if n < _MAX_RETRY_ATTEMPTS:
        return ""
    return f"gave up after {n + 1} tries — {error or 'unknown error'}"


def _rating_used(package, result) -> str:
    """The rating to record: the word the site was actually sent when the poster says (AO3 and SquidgeWorld
    raise but never lower a live work's rating, AO3RATING), otherwise the package's."""
    return (getattr(result, "extra", None) or {}).get("rating_sent") or package.rating


def _confirmed(result: PostResult, poster: PlatformPoster) -> PostResult:
    """A success counts only with a post number or a link (055, FR-002 / SC-004), on every site.

    Itaku answered 201 with no id and the result read "posted" with a link to an empty
    gallery. The upload may exist, so this is *unconfirmed*, not failed: never retried (a
    retry could post twice) and the owner is told to look first."""
    if result.success and not (result.external_id or result.external_url):
        name = getattr(poster, "platform_name", "") or "The site"
        result.success = False
        result.unconfirmed = True
        result.error = (f"{name} took the upload but sent back no link. "
                        f"Check your {name} gallery before posting again.")
    return result


def _unfinished(conn, platform: str, external_id: str) -> bool:
    """LOSTANSWER: a try to post got this id and no try ever finished it (an update that failed on a live post is not
    that, nor is a post made outside PawPoller)."""
    rows = [r["status"] for r in conn.execute(
        "SELECT status FROM posting_log WHERE platform = ? AND external_id = ? AND (action = 'post' OR status = 'success')",
        (platform, external_id))]
    return bool(external_id and rows) and not {"success", "needs_attention"} & set(rows)


def _is_unfinished(platform: str, external_id: str) -> bool:
    conn = get_connection()
    try:
        return _unfinished(conn, platform, external_id)
    finally:
        conn.close()


def _begun(package, poster: PlatformPoster, platform: str, name: str, ch_idx: int, account_id, content_type: str,
           variant_key: str = "") -> str:
    """LOSTANSWER: the site's id from a try at this same post that got one and didn't finish, for a poster that can finish
    it. "" when it was ever posted, or the file isn't the one that was sent then."""
    if not getattr(poster, "carries_on", False):
        return ""
    from posting.sync import hash_file
    lib = package.extra.get("library_path") or package.file_path
    conn = get_connection()
    try:
        r = conn.execute(
            """SELECT p.external_id, p.file_hash FROM publications p WHERE p.content_type = ? AND p.story_name = ?
               AND p.chapter_index = ? AND p.platform = ? AND p.account_id IS ? AND p.variant_key = ?
               AND p.status = 'failed'""",
            (content_type, name, ch_idx, platform, account_id, variant_key)).fetchone()
        ok = r and lib and _unfinished(conn, platform, r["external_id"]) and r["file_hash"] == hash_file(lib)
    finally:
        conn.close()
    return r["external_id"] if ok else ""


def _forget_begun(conn, result: PostResult, begun: str, platform: str) -> None:
    """The site wouldn't finish that one, so the next try, which the person asks for, starts again."""
    if begun and result.extra.get("forget"):
        conn.execute("UPDATE publications SET external_id = '', external_url = '' WHERE platform = ? AND external_id = ? "
                     "AND status = 'failed'", (platform, begun))
        conn.commit()


def _tags_left_out(package, result: PostResult, platform: str) -> list[dict]:
    """Every tag this site didn't get, with its rule (055, FR-010): cut by the budget when the
    package was built, cut again by the poster's own ``tag_budget.fit`` (deterministic from
    ``package.tags``, so it's recomputed here once rather than threaded through every poster),
    and anything the poster reported itself (e621's format rules)."""
    from posting import tag_budget
    out = list(package.extra.get("tags_left_out") or [])
    out += tag_budget.fit_report(package.tags, platform)[1]
    out += list(result.extra.get("tags_left_out") or [])
    return out


def _final_status(result: PostResult, queued_for_desktop: bool, gave_up: str) -> tuple[str, str | None]:
    """``(posting_log status, error_message)`` for one finished post — the one mapping
    post_story and post_artwork share (055 data-model)."""
    attention = getattr(result, "needs_attention", "") or ""
    if result.success:
        return ("needs_attention" if attention else "success"), attention or result.extra.get("note") or result.error
    if result.unconfirmed:
        return "unconfirmed", result.error
    if queued_for_desktop:
        return "queued_desktop", result.error
    if gave_up:
        return "gave_up", gave_up
    return "failed", result.error


def _schedule_retry(story_name: str, ch_idx: int, platform: str, action: str,
                    error: str, content_type: str = "story",
                    account_id: int | None = None, variant_key: str = "",
                    persona_id: int | None = None, draft: bool | None = None) -> bool:
    """Queue a retry for a failed post/update if under max attempts.

    Returns True if a retry was queued, False if it must not be retried.
    content_type='artwork' keeps an artwork's retry routed back to post_artwork
    by the scheduler (which branches on the queued row's content_type).

    *account_id* is the account that just failed, and it is not optional in
    spirit: a retry row queued without it falls back to the platform's DEFAULT
    account, so a failed post as account 27 quietly comes back as account 7 and
    would publish to the wrong gallery if it then succeeded. Every one of the
    919 DeviantArt retry rows from the 2026-08-19 incident had been re-pointed
    at the default account that way.

    The attempt number is counted from the queue (3.21.0), not passed in. It
    used to be a parameter, and all three call sites passed the literal 0 — so
    the ceiling below could never be reached and a permanently failing job
    queued a fresh row for ever.
    """
    # Permanent failures — retrying can never succeed, so don't queue a backoff
    # that just re-fails every minute. Two families: credentials that were
    # never entered, and credentials that have since died. Both need a person.
    _err_l = (error or "").lower()
    _permanent = next((m for m in _PERMANENT_ERROR_MARKERS if m in _err_l), None)
    if _permanent:
        # A bot check is the site turning PawPoller away, not something to fix in Settings (spec 092).
        why = ("the site's bot check turned PawPoller away, NOT retrying (only waiting clears it)"
               if "bot check" in _permanent else
               "permanent credential/config error, NOT retrying (fix it in Settings, then re-queue)")
        logger.warning("Retry: %s ch%d on %s — %s: %s", story_name, ch_idx, platform, why, error[:160])
        return False

    # The upload half already succeeded and only the metadata step failed, so
    # the submission EXISTS on the platform. A retry re-runs the whole post from
    # scratch: it cannot repair the existing submission, and it leaves another
    # one behind every time. FurryNetwork does this — a fresh upload lands as a
    # draft and the metadata PATCH is what promotes it, so a retry loop quietly
    # fills the drafts folder with untitled copies.
    if "already uploaded" in _err_l:
        logger.warning("Retry: %s ch%d on %s — NOT retrying, the upload succeeded and only "
                       "the metadata failed. Retrying would upload a second copy. "
                       "Fix or delete the existing submission on the platform: %s",
                       story_name, ch_idx, platform, error[:200])
        return False

    max_attempts = _MAX_RETRY_ATTEMPTS
    conn = get_connection()
    try:
        attempt = posting_queries.count_retry_rows(
            conn, story_name, ch_idx, platform, action,
            content_type=content_type, account_id=account_id,
        )
        if attempt >= max_attempts:
            logger.info("Retry: %s ch%d on %s — max attempts (%d) reached, giving up: %s",
                        story_name, ch_idx, platform, max_attempts, error[:120])
            return False

        delay = _RETRY_DELAYS[min(attempt, len(_RETRY_DELAYS) - 1)]
        scheduled = (datetime.now(timezone.utc) + timedelta(seconds=delay)).strftime("%Y-%m-%d %H:%M:%S")

        posting_queries.add_to_queue(
            conn, story_name, ch_idx, platform, action,
            account_id=account_id,
            content_type=content_type,
            scheduled_at=scheduled,
            priority=-1,
            # A retry must re-post the SAME render (4.34.0). Without this the row comes
            # back as the rating's pick, which for an alternate render is the primary.
            variant_key=variant_key,
            # RETRYKEEPS (4.88.9): and the same draft choice and persona, or a failed draft comes
            # back as a live post and the persona check is skipped when the retry fires.
            persona_id=persona_id, draft=draft,
        )
        logger.info("Retry: %s ch%d on %s queued for %s (attempt %d/%d, account %s, error: %s)",
                     story_name, ch_idx, platform, scheduled, attempt + 1, max_attempts,
                     account_id, error[:100])
    finally:
        conn.close()
    return True

# Platform poster registry — lazy-loaded to avoid circular imports.
# Keyed by (platform, account_id) so each account keeps its own authenticated
# client/session — reusing one poster across accounts would leak account A's
# logged-in session into account B's uploads.
_posters: dict[tuple[str, int | None], PlatformPoster] = {}
_poster_gen: dict[tuple[str, int | None], int] = {}   # config.credentials_generation() each was built at


# ── Activity reporting (4.51.0, spec 017) ─────────────────────────────────────
# Every call below is a no-op unless the caller bound an activity job (posting/activity.py),
# so a plain API publish, the CLI and the tests behave exactly as before.
# Spec 071: the bell line's words when a picture went out with its hidden details still in it. A scheduled run
# binds a job (scheduler.py), so this is how a run nobody watched still tells the artist (FR-SEC-003).
KEPT_STEP = "Sent, but its hidden details couldn't be removed"


def _kept_result(package) -> dict[str, Any]:
    """The result-dict keys for a picture that couldn't be cleaned (spec 071), else nothing."""
    note = (getattr(package, "extra", None) or {}).get("metadata_note")
    return {"metadata_kept": True, "metadata_note": note} if note else {}


def _join_note(*parts) -> str | None:
    text = " ".join(str(p) for p in parts if p)
    return text or None


def _act_settle(platform: str, results: list[dict[str, Any]]) -> None:
    """Close `platform`'s activity line from its result rows."""
    rows = [r for r in results if r.get("platform") == platform]
    if not rows:
        return
    bad = [r for r in rows if not r.get("success") and not r.get("queued_desktop") and not r.get("skipped")]
    url = next((r.get("external_url") for r in reversed(rows) if r.get("external_url")), "") or ""
    if bad:
        err = bad[0].get("error") or bad[0].get("reason") or "Failed"
        auto = any(r.get("retry_queued") for r in rows)
        # Retry in the tray re-runs the whole site, so it's offered only when that can't
        # double-post: nothing on this line went live, no automatic retry is already queued,
        # and the site doesn't say it already has the upload (release review, Medium).
        safe = (not auto and not any(r.get("success") for r in rows)
                and not any(r.get("unconfirmed") for r in rows) and "already uploaded" not in str(err).lower())
        activity.line_done(platform, False, url=url, retryable=safe,
                           error=err + (" — PawPoller will try again by itself." if auto else ""))
    elif all(r.get("skipped") for r in rows):
        activity.line_done(platform, True, step="Skipped")
    else:
        activity.line_done(platform, True, url=url,
                           step="Queued for desktop" if any(r.get("queued_desktop") for r in rows)
                           else KEPT_STEP if any(r.get("metadata_kept") for r in rows) else None)


def _act_settle_all(results: list[dict[str, Any]]) -> None:
    for plat in dict.fromkeys(r.get("platform") for r in results if r.get("platform")):
        _act_settle(plat, results)


def _ch_label(ch_idx: int, chapter_list: list[int]) -> str:
    if not ch_idx:
        return "Full story"
    n = len(chapter_list)
    return f"Ch {ch_idx}" + (f" ({chapter_list.index(ch_idx) + 1} of {n})" if n > 1 and ch_idx in chapter_list else "")


# Every site PawPoller can post a story / artwork / media piece to, and its poster class
# (module, class), imported on first use. The one table: `_get_poster` builds from it and
# the Platforms page reads WORK_POSTERS for "what this site does" (spec 020), so the two
# can never disagree. Microblog posts (Mastodon, Threads, Tumblr…) go through
# posting/post_publisher.py instead — see its SUPPORTED.
_POSTER_CLASSES = {
    "ib": ("posting.platforms.inkbunny", "InkbunnyPoster"),
    "bsky": ("posting.platforms.bluesky", "BlueskyPoster"),
    "ws": ("posting.platforms.weasyl", "WeasylPoster"),
    "sf": ("posting.platforms.sofurry", "SoFurryPoster"),
    "fa": ("posting.platforms.furaffinity", "FurAffinityPoster"),
    "sqw": ("posting.platforms.squidgeworld", "SquidgeWorldPoster"),
    "ao3": ("posting.platforms.ao3", "AO3Poster"),
    "tg": ("posting.platforms.telegram", "TelegramPoster"),
    "pod": ("posting.platforms.podcast", "PodcastPoster"),
    "sc": ("posting.platforms.soundcloud", "SoundCloudPoster"),
    "ng": ("posting.platforms.newgrounds", "NewgroundsPoster"),
    "th": ("posting.platforms.toyhouse", "ToyhousePoster"),
    "pat": ("posting.platforms.patreon", "PatreonPoster"),     # spec 084
    "yt": ("posting.platforms.youtube", "YouTubePoster"),
    "tw": ("posting.platforms.twitter", "TwitterPoster"),
    "ik": ("posting.platforms.itaku", "ItakuPoster"),
    "da": ("posting.platforms.deviantart", "DeviantArtPoster"),
    "e621": ("posting.platforms.e621", "E621Poster"),
    "fn": ("posting.platforms.furrynetwork", "FurryNetworkPoster"),
    "fbr": ("posting.platforms.furbooru", "FurbooruPoster"),
    "ig": ("posting.platforms.instagram", "InstagramPoster"),
    "fb": ("posting.platforms.facebook", "FacebookPoster"),
    "tum": ("posting.platforms.tumblr", "TumblrPoster"),   # spec 024 (4.60.0)
    "thr": ("posting.platforms.threads", "ThreadsPoster"),  # spec 030 (4.61.0)
}
WORK_POSTERS = frozenset(_POSTER_CLASSES)


def _poster_class_known(platform: str) -> bool:
    """True when `platform` has a poster class that actually imports (no network, no account)."""
    spec = _POSTER_CLASSES.get(platform)
    if not spec:
        return False
    import importlib
    try:
        return hasattr(importlib.import_module(spec[0]), spec[1])
    except ImportError:
        return False


def _get_poster(platform: str, account_id: int | None = None) -> PlatformPoster:
    """Get or create a platform poster instance for a specific account."""
    # FRIENDGUARD (4.45.4): every post, edit and sync builds its poster here, so a
    # "Never post" account can't be reached by a path that forgot to check.
    # None = the platform's default account, which is checked too.
    from database import accounts as accounts_db
    blocked = accounts_db.never_post_ids()
    if blocked:
        aid = account_id
        if aid is None:
            conn = get_connection()
            try:
                aid = accounts_db.get_default_account_id(conn, platform)
            finally:
                conn.close()
        if aid in blocked:
            raise ValueError(accounts_db.NEVER_POST_ERROR)
    import config
    key = (platform, account_id)
    gen = config.credentials_generation()
    if key not in _posters or _poster_gen.setdefault(key, gen) != gen:   # new, or built with an older key
        _poster_gen[key] = gen
        spec = _POSTER_CLASSES.get(platform)
        if spec is None:
            raise ValueError(f"Unknown platform: {platform}")
        import importlib
        module, cls = spec
        poster: PlatformPoster = getattr(importlib.import_module(module), cls)()
        # All posters carry an account_id; account-aware posters (IB, and FA
        # once refactored) read it in _ensure_client to authenticate as the
        # right account. None means "the platform's default account".
        poster.account_id = account_id
        _posters[key] = poster
    return _posters[key]


def _resolve_account_id(platform: str, account_id: int | None,
                        persona_id: int | None = None, *, create: bool = True) -> int:
    """Return a concrete account_id for a platform.

    Two regimes, and the difference is the whole of publish_flow spec §3:

    * ``persona_id`` given — a persona-first publish. The account must be one
      of that persona's on this platform, or the platform is REFUSED
      (``ValueError``). Never the platform default (it may be another
      persona's), never a freshly invented one.
    * no persona — the pre-4.2.0 behaviour, unchanged: an explicit id wins,
      else the platform's default account, created if missing. ``create=True``
      stays here deliberately; changing it is a behaviour change for every
      existing caller and belongs in its own release.

    Either way a "Never post" account is refused (4.45.4, FRIENDGUARD) — before
    the poster, so the result reads as a refusal beside the other sites.
    """
    resolved = _resolve_account_id_unchecked(platform, account_id, persona_id, create=create)
    from database import accounts as accounts_db
    if resolved is not None and resolved in accounts_db.never_post_ids():
        raise ValueError(accounts_db.NEVER_POST_ERROR)
    return resolved


def _resolve_account_id_unchecked(platform: str, account_id: int | None,
                                  persona_id: int | None, *, create: bool = True) -> int:
    if persona_id is not None:
        from database import personas as personas_db
        conn = get_connection()
        try:
            err = personas_db.persona_account_error(conn, platform, account_id, persona_id)
        finally:
            conn.close()
        if err:
            raise ValueError(err)
        return account_id
    if account_id is not None:
        return account_id
    from database import accounts as accounts_db
    conn = get_connection()
    try:
        return accounts_db.get_default_account_id(conn, platform, create=create)
    finally:
        conn.close()


# Platforms that ANNOUNCE a work rather than host it. They post LAST so the
# links they carry can include what this same publish just created — "wherever
# it lands first" (publish_flow spec §10 Q3). Everything else keeps the
# caller's order.
# Since 4.3.7 X and Bluesky are announcers too — their posts carry the same
# links — so they take the same last place. Read from one list so the manager,
# the artwork reader and the UI cannot disagree about who announces.
from posting.announce import ANNOUNCERS as _ANNOUNCES_LAST  # noqa: E402


def _announcers_last(platforms: list[str]) -> list[str]:
    return ([p for p in platforms if p not in _ANNOUNCES_LAST]
            + [p for p in platforms if p in _ANNOUNCES_LAST])


def _live(r: dict[str, Any]) -> bool:
    """Posted and showing now: a post the site will publish later (spec 084's Patreon-held time) isn't announced."""
    return bool(r.get("success")) and not r.get("scheduled_for")


def _run_links(results: list[dict[str, Any]], chapter_index: int | None = None) -> list[tuple[str, str]]:
    """``(platform, url)`` of this publish's successes so far, for the announcer.

    A chapter announcement links that chapter (or a whole-story post); an
    artwork has no chapters and takes everything.
    """
    out: list[tuple[str, str]] = []
    for r in results:
        url = r.get("external_url") or r.get("url") or ""
        if not _live(r) or not url:
            continue
        if chapter_index and r.get("chapter_index") not in (None, 0, chapter_index):
            continue
        out.append((str(r.get("platform") or ""), str(url)))
    return out


async def _comment_pass(kind: str, name: str, results: list[dict[str, Any]]) -> None:
    """Paired comments (spec 021) once every site in this publish is done, so a comment's
    {link} can point at a site that posted later in the run. Never fails the publish."""
    try:
        from posting import paired_comment
        await paired_comment.comment_pass_pieces(kind, name, results)
    except Exception:
        logger.error("Paired comment pass failed for %s %s", kind, name, exc_info=True)
    # Spec 027: a journal announcing the piece goes up after everything else, linking this run.
    try:
        from posting import journals
        await journals.journal_pass(kind, name, results)
    except Exception:
        logger.error("Journal pass failed for %s %s", kind, name, exc_info=True)


def _owner_error(artwork, platform: str, account_id: int | None) -> str | None:
    from posting.batch import owner_mismatch
    conn = get_connection()
    try:
        return owner_mismatch(conn, artwork, platform, account_id)
    finally:
        conn.close()


VAULT_LOCKED_REASON = "PawPoller can't open your saved logins yet (your keyring is locked). Posts wait until it can."


def posting_off(settings: dict | None = None) -> str:
    """Why nothing may be sent to a site right now, or ''. Settings → Publishing's switch is the master on/off for
    every send, by hand or on a schedule (POSTSWITCH); a copy that moved to another PawPoller never sends."""
    import config
    if settings is None:
        settings, unavailable = config._get_settings_state()
    else:
        unavailable = config.vault_unavailable()
    if settings.get("moved_away_at"):
        return "This copy of PawPoller moved to another one, so it doesn't post any more."
    if unavailable:
        # BGSTART: the logins are in the vault; a send now would go out with none (FR-SEC-003).
        if config.vault_locked():
            return VAULT_LOCKED_REASON
        return ("PawPoller can't open your saved logins on this computer. Enter them again in Settings; "
                "the old ones are kept aside.")
    if settings.get("posting_enabled", False) is not True:      # only a real true is on (4.93.1)
        return "Posting is switched off. Turn it on in Settings → Publishing."
    return ""


def _off_results(platforms: list[str] | None, why: str) -> list[dict[str, Any]]:
    """One refused row per site, or one line when no sites were named (update everything)."""
    if platforms:
        return [_refused(p, why) for p in platforms]
    return [{"status": "posting_off", "message": why, "success": False, "error": why}]


def _refused(platform: str, err: Exception | str, **extra) -> dict[str, Any]:
    """A result row for a platform the persona guard refused — same shape as a
    poster failure so the results panel renders it beside the others."""
    return {"platform": platform, "success": False, "url": "", "error": str(err),
            "refused": True, **extra}


def get_platform_requires(platform: str) -> str:
    """Get the runtime mode requirement for a platform."""
    try:
        poster = _get_poster(platform)
        return poster.requires_mode
    except ValueError:
        return "any"


# Error patterns that mean "the submission no longer exists on the platform".
# When we detect one of these during update_story(), we mark the publication
# as 'deleted' in the registry so the matrix flips it back to a re-postable
# state instead of repeatedly retrying an edit against a dead ID.
#
# All patterns scoped to phrasings that refer to the submission/work/URL, not
# generic "not found" (which would false-positive on unrelated errors like
# "model not found in cache" or local file-not-found exceptions).
DELETION_ERROR_PATTERNS = (
    "submission has been deleted",     # Inkbunny
    "submission not found",            # FA / generic
    "submission was not found",        # FA
    "work not found",                  # AO3
    "work has been deleted",           # AO3
    "work does not exist",             # AO3
    "page does not exist",             # generic OTW
    "no such submission",              # SF-ish
    "404 not found",                   # direct httpx error string
    "client error '404",               # httpx's formatted 404 message
)


def _queue_edit_for_desktop(content_type: str, name: str, ch_idx: int,
                            plat: str, account_id: int, poster) -> bool:
    """Hand an edit to the desktop *before* attempting a request that cannot work.

    ⚠ **Inert since 3.26.0: no platform declares ``requires_mode = 'desktop'``.**
    Kept because the mechanism is sound for a platform that genuinely cannot be
    reached from the server — but its original justification was wrong, so do
    not re-read it as evidence.

    It used to say FurAffinity "blocks the datacenter IP outright: ``/controls/``
    pages come back as an empty shell even with valid cookies", making a
    server-side edit **guaranteed** to fail, citing

        FA edit failed for 37056222: FA: Could not find changeinfo form on edit page

    That empty shell is what FA serves when you are **logged out**. The cookies
    were expired, not blocked — `validate_cookies` could not fail (3.19.1), so
    they looked valid — and a server-side FA submit has since completed in full
    (2026-08-21, view/66103446).

    The edit paths already queued for desktop, but only as *failure recovery* —
    after making the doomed request, raising, and logging a traceback that reads
    like a scraper break rather than a routing decision. Checking first is the
    same outcome with none of that, and it spends one fewer request against a
    platform that is already refusing us.

    Returns True when the job has been queued and the caller should skip the
    attempt entirely.
    """
    from posting.scheduler import _runtime_mode
    if not (poster.requires_mode == "desktop" and _runtime_mode == "server"):
        return False
    conn = get_connection()
    try:
        posting_queries.add_to_queue(
            conn, name, ch_idx, plat, "update",
            account_id=account_id,
            content_type=content_type,
            requires="desktop",
        )
    finally:
        conn.close()
    logger.info(
        "Queued %s edit of %s on %s (account %s) for desktop — %s cannot be "
        "edited from the server (datacenter IP block)",
        content_type, name, plat, account_id, plat,
    )
    return True


def _looks_like_deletion(error: str | None) -> bool:
    if not error:
        return False
    low = error.lower()
    return any(p in low for p in DELETION_ERROR_PATTERNS)


# One emoji per site, from the one table every alert uses (spec 044); this copy covered 9 sites and the rest
# showed a 📦.
from polling.telegram import PLATFORM_EMOJI as PLATFORM_EMOJIS  # noqa: E402,F401 — re-exported


def _log_validation_failure(platform: str, name: str, chapter_index: int,
                            errors: list[str], *, account_id: int = 0,
                            content_type: str = "story",
                            pending: dict[str, int] | None = None) -> None:
    """Record a refused-before-sending attempt in `posting_log`.

    Validation failures used to `continue` straight past the logging call, so
    they existed only in the app log and in the HTTP response of whoever
    triggered the post. Anyone looking afterwards — the activity feed, the
    notification centre, the per-work posting history — saw a platform that had
    simply never been attempted, which reads as "I forgot to tick it", not as
    "it was rejected".

    That is how the 3.17.0 DeviantArt tag bug stayed invisible: every other
    platform logged `success` for the same piece and DA logged nothing at all.
    Status is `failed` because from the user's side it is a failed post; the
    absent `external_id` and the "Rejected before sending" prefix distinguish it
    from a failure at the API.
    """
    try:
        conn = get_connection()
        try:
            msg = "Rejected before sending: " + "; ".join(errors)
            log_id = (pending or {}).pop(platform, None)
            if log_id:
                posting_queries.update_posting_log(conn, log_id, "failed", account_id=account_id,
                                                   error_message=msg)
            else:
                posting_queries.log_posting_action(
                    conn, platform, name, chapter_index,
                    action="post",
                    account_id=account_id,
                    content_type=content_type,
                    status="failed",
                    error_message=msg,
                )
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001 — never let bookkeeping sink a post run
        logger.debug("Could not log validation failure for %s/%s: %s",
                     name, platform, e)


def write_pending(name: str, platforms: list[str], account_ids: dict | None = None,
                  content_type: str = "artwork") -> dict[str, int]:
    """``{platform: log_id}`` of fresh ``pending`` rows, committed now (055, FR-001/FR-004)."""
    conn = get_connection()
    try:
        return posting_queries.write_pending(conn, name, platforms, account_ids=account_ids,
                                             content_type=content_type)
    finally:
        conn.close()


def mark_restart_leftovers() -> int:
    """At start-up, every ``pending`` row is a job the last process didn't finish → ``not_sent``
    (055, FR-004). Never re-posts: an upload may have been half-way. Call once after
    ``init_db()``, before anything can start a new job."""
    before = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    try:
        conn = get_connection()
        try:
            n = posting_queries.mark_stale_pending(conn, before)
        finally:
            conn.close()
    except Exception:          # noqa: BLE001 — an older DB without posting tables
        logger.warning("Could not sweep unfinished posting rows", exc_info=True)
        return 0
    if n:
        logger.warning("%d site post(s) were cut off by the last shutdown — marked 'not sent'", n)
    return n


def _log_final(conn, pending: dict[str, int] | None, platform: str, name: str, status: str,
               **fields) -> None:
    """Finish this site's ``pending`` row in place, or append a row for a later render."""
    log_id = (pending or {}).pop(platform, None)
    if log_id:
        posting_queries.update_posting_log(conn, log_id, status, **fields)
    else:
        posting_queries.log_posting_action(conn, platform, name, 0, action="post",
                                           content_type="artwork", status=status, **fields)


def _close_pending(pending: dict[str, int], results: list[dict[str, Any]]) -> None:
    """Every site still ``pending`` when a run ends gets its final row (055, FR-001).

    A site refused before its package was built (persona guard, unknown render) never reached
    a log call, so it left no row at all; a site after "Cancel the rest", or after a crash,
    is not sent."""
    if not pending:
        return
    try:
        conn = get_connection()
        try:
            for plat, log_id in list(pending.items()):
                bad = next((r for r in results if r.get("platform") == plat and not r.get("success")), None)
                if bad:
                    posting_queries.update_posting_log(
                        conn, log_id, "failed",
                        error_message="Rejected before sending: " + str(bad.get("error") or "refused"))
                else:
                    posting_queries.update_posting_log(conn, log_id, "not_sent",
                                                       error_message="not sent (the run stopped first)")
                pending.pop(plat, None)
        finally:
            conn.close()
    except Exception:          # noqa: BLE001 — a stale pending row is swept at the next start
        logger.warning("Could not close pending posting rows", exc_info=True)


async def post_story(
    story_name: str,
    platforms: list[str],
    chapters: list[int] | None = None,
    extras: dict[str, Any] | None = None,
    account_ids: dict[str, int] | None = None,
    persona_id: int | None = None,
    description_overrides: dict[str, str] | None = None,
    announce_discord: bool | None = None,
) -> list[dict[str, Any]]:
    """`_post_story` inside one CleanRun (spec 071): the cover / chapter picture / promo card goes
    out cleaned, and every copy is removed however the run ends."""
    off = posting_off()
    if off:
        return _off_results(platforms, off)
    from posting import metadata_strip
    with metadata_strip.CleanRun() as run:
        return await _post_story(story_name, platforms, chapters, extras, account_ids, persona_id,
                                 description_overrides, announce_discord, run=run)


# Sites that post a whole work at once: their poster creates every chapter itself, so a lone chapter isn't a thing
# there (the publish grid offers only the Full story row; routes/editor_api.publish_check).
WORK_ORIENTED = frozenset({"ao3", "sqw", "sf"})


def chapter_refusal(story, empties: list[int], platform: str, ch_idx: int, name: str = "") -> str | None:
    """Why this chapter can't be posted to this site, or None. LONECHAPTER: a whole-work site's poster sends every
    chapter whatever it was asked for, so a drip put chapters up early and then posted the work again for each one.
    EMPTYCHAPTER: an announcement only links to the post, so it isn't refused for an empty chapter itself."""
    whole = platform in WORK_ORIENTED
    if whole and ch_idx > 0 and story.total_chapters > 1:
        return (f"{name or 'This site'} takes a story as one work, so chapter {ch_idx} can't be sent by itself. "
                f"Post the full story there instead.")
    if platform in _ANNOUNCES_LAST:
        return None
    return story_reader.empty_refusal(empties, ch_idx, whole)


async def _post_story(
    story_name: str,
    platforms: list[str],
    chapters: list[int] | None = None,
    extras: dict[str, Any] | None = None,
    account_ids: dict[str, int] | None = None,
    persona_id: int | None = None,
    description_overrides: dict[str, str] | None = None,
    announce_discord: bool | None = None,
    *,
    run=None,
) -> list[dict[str, Any]]:
    """Post a story to multiple platforms.

    Args:
        story_name: Story folder name (e.g. "Example_Story").
        platforms: Platform IDs (e.g. ["ib", "bsky"]).
        chapters: Specific chapter indices (None = all). [0] = full story.
        extras: Per-package overrides merged into ``package.extra`` before
            posting (e.g. ``{"draft": True}`` to post as a draft on
            platforms that support it).
        account_ids: Optional ``{platform: account_id}`` selecting which account
            to post AS per platform. Platforms not listed use their default
            account — unless ``persona_id`` is given.
        persona_id: When set this is a persona-first publish: every platform
            must have one of that persona's accounts in ``account_ids`` or it
            is refused (a result row with ``refused=True``), never defaulted.
        description_overrides: ``{platform: text}`` for THIS post only —
            ``build_package``'s first cascade branch (4.3.0). The stored
            per-platform description is untouched.
        announce_discord: None follows the announce-on-publish switch; False skips it
            (the scheduler announces a slot once, after its last row — 4.43.1).

    Returns:
        List of result dicts with platform, chapter, success, url, error.
    """
    account_ids = account_ids or {}
    story = story_reader.load_story(story_name)
    results: list[dict[str, Any]] = []

    # Determine chapters to post
    if chapters is None:
        if story.total_chapters > 0:
            chapter_list = list(range(1, story.total_chapters + 1))
        else:
            chapter_list = [0]  # Full story
    else:
        chapter_list = chapters
    empties = story_reader.empty_chapters(story)          # EMPTYCHAPTER: read once per story

    _act_prev = None
    for platform in _announcers_last(platforms):
        if _act_prev:
            _act_settle(_act_prev, results)
        if activity.cancelled():          # "Cancel the rest": stop before the next site
            _act_prev = None
            break
        _act_prev = platform
        activity.step(platform, "Preparing")
        # TGAO3DUP: "all chapters" on a whole-work site is the work, once; its poster makes the chapters itself.
        plat_chapters = [0] if chapters is None and platform in WORK_ORIENTED else chapter_list
        try:
            account_id = _resolve_account_id(platform, account_ids.get(platform), persona_id)
        except ValueError as e:
            results.append(_refused(platform, e, chapter=None))
            continue
        poster = _get_poster(platform, account_id)
        for ch_idx in plat_chapters:
            package = story_reader.build_package(
                story, ch_idx, platform,
                description_override=(description_overrides or {}).get(platform))
            if extras:
                package.extra.update(extras)
            if platform in _ANNOUNCES_LAST:
                package.extra["run_links"] = _run_links(results, ch_idx)
            # Spec 071: after extras (the artwork path's order), before validation so the size
            # check sees the picture that goes out. The story text itself is not a picture.
            if run is not None:
                await asyncio.to_thread(run.clean_package, package)   # off the event loop (impl review Low)
            _kept = _kept_result(package)

            # Validate
            refusal = poster.refusal(package) if hasattr(poster, "refusal") else None   # media kind, then rating (4.21.0)
            refusal = refusal or chapter_refusal(story, empties, platform, ch_idx, getattr(poster, "platform_name", ""))
            errors = [refusal] if refusal else poster.validate(package)
            if errors:
                result_dict = {
                    "platform": platform,
                    "chapter_index": ch_idx,
                    "chapter_title": package.chapter_title,
                    "success": False,
                    "error": "; ".join(errors),
                }
                results.append(result_dict)
                logger.warning("Validation failed for %s ch%d on %s: %s",
                               story_name, ch_idx, platform, errors)
                _log_validation_failure(platform, story_name, ch_idx, errors,
                                        account_id=account_id)
                continue

            # Post
            activity.step(platform, "Uploading", _ch_label(ch_idx, plat_chapters))
            package.begun = _begun(package, poster, platform, story_name, ch_idx, account_id, "story")
            result = _confirmed(await poster.post(package), poster)

            # Compute file hash for change detection (the library file, never a temp copy; 071)
            from posting.sync import hash_file
            _lib_file = package.extra.get("library_path") or package.file_path
            current_hash = hash_file(_lib_file) if _lib_file else ""

            # If the post failed, try to auto-recover:
            # 1. Desktop-requiring platforms → queue for desktop
            # 2. Rate limit / transient errors → schedule retry with backoff
            queued_for_desktop = False
            retry_queued = False
            gave_up = ""
            # Unconfirmed (055): the upload may exist — no desktop queue, no retry.
            # The draft choice, as the scheduler stores it (None = the site's own default).
            _retry_draft = bool(extras["draft"]) if extras and "draft" in extras else None
            if not result.success and not result.unconfirmed:
                from posting.scheduler import _runtime_mode
                if poster.requires_mode == "desktop" and _runtime_mode == "server":
                    conn = get_connection()
                    try:
                        posting_queries.add_to_queue(
                            conn, story_name, ch_idx, platform, "post",
                            account_id=account_id,
                            requires="desktop",
                            persona_id=persona_id, draft=_retry_draft,   # RETRYKEEPS
                        )
                        queued_for_desktop = True
                        logger.info(
                            "Auto-queued %s ch%d on %s (account %s) for desktop (server post failed: %s)",
                            story_name, ch_idx, platform, account_id, result.error,
                        )
                    finally:
                        conn.close()
                elif not queued_for_desktop:
                    retry_queued = _schedule_retry(
                        story_name, ch_idx, platform, "post", result.error or "unknown",
                        account_id=account_id, persona_id=persona_id, draft=_retry_draft,
                    )
                    if not retry_queued:
                        gave_up = _gave_up(story_name, ch_idx, platform, "post", result.error,
                                           account_id=account_id)

            # Record in database
            conn = get_connection()
            try:
                pub_id = posting_queries.upsert_publication(
                    conn, story_name, ch_idx, platform,
                    account_id=account_id,
                    external_id=result.external_id,
                    external_url=result.external_url,
                    title_used=package.title,
                    description_used=package.description[:500],
                    tags_used=package.tags,
                    rating_used=_rating_used(package, result),
                    format_file=_lib_file or "",
                    file_hash=current_hash,
                    word_count=package.word_count,
                    status="posted" if result.success else "failed",
                )
                _forget_begun(conn, result, package.begun, platform)
                _status, _msg = _final_status(result, queued_for_desktop, gave_up)
                if _kept and (result.success or result.unconfirmed):
                    _msg = _join_note(_msg, _kept["metadata_note"])     # the log row outlives the screen (071)
                posting_queries.log_posting_action(
                    conn, platform, story_name, ch_idx,
                    action="post",
                    account_id=account_id,
                    status=_status,
                    pub_id=pub_id,
                    external_id=result.external_id,
                    external_url=result.external_url,
                    error_message=_msg,
                    duration_seconds=result.duration_seconds,
                )
            finally:
                conn.close()

            results.append({
                "platform": platform,
                "chapter_index": ch_idx,
                "chapter_title": package.chapter_title,
                "success": result.success,
                "queued_desktop": queued_for_desktop,
                "retry_queued": retry_queued,
                "account_id": account_id,      # spec 021: the comment goes out as the same account
                "external_id": result.external_id,
                "external_url": result.external_url,
                "error": gave_up or result.error,
                "unconfirmed": result.unconfirmed,
                "tags_left_out": _tags_left_out(package, result, platform),
                "duration": result.duration_seconds,
                # Spec 071: the picture went out with its hidden details still in it.
                **({"note": _kept["metadata_note"], **_kept}
                   if _kept and (result.success or result.unconfirmed) else {}),
                # The site's own note (spec 084: a Patreon-held time, a post without its collection), and that time.
                **({"note": _join_note(result.extra["note"], (_kept or {}).get("metadata_note"))}
                   if result.success and result.extra.get("note") else {}),
                "scheduled_for": result.extra.get("scheduled_for") or "",
            })

            # Rate limit between chapters on the same platform
            if ch_idx != plat_chapters[-1]:
                await poster._rate_limit()

    if _act_prev:
        _act_settle(_act_prev, results)

    await _comment_pass("story", story_name, results)

    # Discord announce for stories (4.41.0, spec 008 — stories never announced before).
    # Once per publish, only if a site succeeded.
    ok = [r for r in results if _live(r)]
    if ok and announce_discord is not False:
        await announce_story(
            story_name, story=story, first_chapter=min((r.get("chapter_index") or 0) for r in ok),
            site_links=[(r["platform"], r["external_url"]) for r in ok if r.get("external_url")],
            force=announce_discord)

    return results


async def announce_story(story_name: str, *, first_chapter: int, site_links: list,
                         story=None, force: bool | None = None) -> None:
    """The Discord announcement for one story publish. Never raises.

    The picture is the announcement image the other announcers use, else the thumbnail.
    Called by ``post_story`` and, once per scheduled slot, by ``scheduler._maybe_slot_announce``."""
    try:
        from posting import discord
        story = story or story_reader.load_story(story_name)
        title = getattr(story, "title", "") or story_name.replace("_", " ")
        if first_chapter > 0:
            title = f"{title} — new chapter"
        img = getattr(story, "announcement_image", None) or getattr(story, "thumbnail_path", None)
        if img and not Path(img).is_absolute():
            img = Path(story.path) / img
        seen: set[str] = set()
        links = []
        for plat, url in site_links:
            if url and plat not in seen:
                seen.add(plat)
                links.append((plat, url))
        tbp = getattr(story, "tags_by_platform", {}) or {}
        await discord.announce_publish(
            kind="story", title=title, rating=getattr(story, "rating", "") or "", force=force,
            body=getattr(story, "description", "") or "",
            tags=list(tbp.get("default") or tbp.get("core") or []),
            site_links=links, platforms=sorted(seen),
            image_path=img, piece=(getattr(story, "platform_options", None) or {}).get("discord"),
        )
    except Exception as e:  # noqa: BLE001 — never break a publish
        logger.debug("story Discord announce skipped (%s)", type(e).__name__)


# The sentinel a caller sends to mean "the piece's own image", as distinct from "you
# choose" (absent). Without it there is no way to say no to an automatic substitution.
_PRIMARY_RENDER = "__primary__"

# "let PawPoller choose" — the rating's pick, which is the 4.33.0 default. Needed as an
# explicit value because the picker always sends a list once a piece HAS renders, and a
# list containing only the primary would silently switch the automatic routing OFF for
# every piece that has a variant — disabling the feature for exactly the pieces it exists
# to serve.
_AUTO_RENDER = "__auto__"


def _site_renders(artwork, platform: str, poster, variant_overrides, renders,
                  results: list[dict[str, Any]]) -> list:
    """Which renders *platform* gets: a list, ``None`` for the piece's own image. A named
    render the piece doesn't have is refused into *results*; ``[]`` when nothing is left.
    Shared by the publish and the pre-check (055) so the two can't disagree."""
    from posting import artwork_reader
    _renders: list = []
    _asked = (variant_overrides or {}).get(platform) or ""
    if renders:
        for _key in renders:
            if _key == _AUTO_RENDER:
                _renders.append(artwork_reader.variant_for_rating(
                    artwork, getattr(poster, "max_rating", "adult")))
                continue
            if _key == _PRIMARY_RENDER:
                _renders.append(None)
                continue
            _v = next((v for v in (artwork.variants or [])
                       if isinstance(v, dict) and v.get("key") == _key), None)
            if _v is None:
                results.append(_refused(
                    platform, ValueError(f"no render called {_key!r} on this piece"),
                    chapter_index=0, chapter_title="", variant=_key))
                continue
            _renders.append(_v)
        # Auto can resolve to a render that was also ticked by name — one submission,
        # not two identical ones.
        _seen, _uniq = set(), []
        for _v in _renders:
            _k = (_v or {}).get("key") or ""
            if _k in _seen:
                continue
            _seen.add(_k)
            _uniq.append(_v)
        _renders = _uniq
    elif _asked == _PRIMARY_RENDER:
        _renders = [None]
    elif _asked:
        _v = next((v for v in (artwork.variants or [])
                   if isinstance(v, dict) and v.get("key") == _asked), None)
        if _v is None:
            results.append(_refused(
                platform, ValueError(f"no render called {_asked!r} on this piece"),
                chapter_index=0, chapter_title="", variant=_asked))
            return []
        _renders = [_v]
    else:
        _renders = [artwork_reader.variant_for_rating(
            artwork, getattr(poster, "max_rating", "adult"))]
    return _renders


def _prepare_render(artwork, platform: str, poster, variant, *, multi: bool, account_id,
                    description_overrides, extras, results: list[dict[str, Any]],
                    run=None):
    """``(package, errors)`` for one render on one site: build, extras, clean, watermark, then
    the poster's own ``refusal()`` / ``validate()``. ``(None, [])`` when the render's file is gone
    (refused into *results*). The publish and the pre-check (055) both run this, so a check
    can't pass what the post refuses. *run* (a ``metadata_strip.CleanRun``) None skips cleaning
    and the watermark: the check writes no temp files, and cleaning only shrinks the file."""
    from posting import artwork_reader
    try:
        package = artwork_reader.build_artwork_package(
            artwork, platform,
            description_override=(description_overrides or {}).get(platform),
            variant_key=(variant or {}).get("key") or None,
            multi_render=multi,
            account_id=account_id)
    except FileNotFoundError as e:
        # A render that vanished between the selection and the build. One platform's
        # missing file must not take the rest of the run down with it.
        results.append(_refused(platform, e,
                                chapter_index=0, chapter_title="",
                                variant=(variant or {}).get("label")
                                        or (variant or {}).get("key") or ""))
        logger.warning("Artwork %s on %s: %s", artwork.name, platform, e)
        return None, []
    if variant:
        logger.info("Artwork %s on %s: posting the %r render (rated %s)", artwork.name,
                    platform, variant.get("label") or variant.get("key"),
                    variant.get("rating") or artwork.rating)
    if extras:
        package.extra.update(extras)
    if platform in _ANNOUNCES_LAST:
        package.extra["run_links"] = _run_links(results)

    # Hidden details out (spec 071), then the watermark (gap-wave-5 §1) on the cleaned copy:
    # both swap in temp copies before validation, so the size check sees the bytes that go out.
    # Neither raises. The run owns every temp and removes them when the whole publish ends
    # (a retry within an iteration re-posts the same package, so they must outlive it).
    if run is not None:
        # shortcut: sync, on the event loop (as the watermark already was); to_thread if a big render stalls a seat.
        run.clean_package(package)
        from posting import watermark
        _wm_path, _wm_tmp = watermark.apply(package.file_path)
        if _wm_tmp:
            package.file_path = _wm_path
            run.add_temp(_wm_tmp)
            if (package.pat_files or {}).get("pictures"):    # spec 084: Patreon's main picture is the watermarked one
                package.pat_files.setdefault("upload", {})[package.extra.get("library_path", "")] = _wm_path

    refusal = poster.refusal(package) if hasattr(poster, "refusal") else None   # media kind, then rating (4.21.0)
    return package, ([refusal] if refusal else poster.validate(package))


def publish_check(artwork_name: str, platforms: list[str], *, account_ids: dict | None = None,
                  persona_id: int | None = None, renders: list[str] | None = None,
                  variant_overrides: dict[str, str] | None = None) -> dict:
    """What each site would refuse or leave out, before Post is pressed (055, US2).

    The same steps ``post_artwork`` runs before sending (account, render pick, package build,
    ``refusal()``, ``validate()``) with nothing sent, no log row and no watermark temp file.
    Returns ``{problems: {site: [sentence]}, left_out: {site: [{tag, rule}]},
    tag_counts: {site: n}, kept_details: {site: sentence}}``; a site with nothing to say is absent.
    ``kept_details`` (spec 071) warns that a picture would go out with its hidden details still in
    it; read-only, no files written, each picture read once however many sites. Raises
    FileNotFoundError for an unknown piece."""
    from posting import artwork_reader, e621_tags, metadata_strip
    artwork = artwork_reader.load_artwork(artwork_name)
    account_ids = account_ids or {}
    problems: dict[str, list[str]] = {}
    left_out: dict[str, list[dict]] = {}
    counts: dict[str, int] = {}
    kept: dict[str, str] = {}
    _notes: dict[str, str | None] = {}
    _strip_on = metadata_strip.is_enabled()

    def _note_for(path):
        if not path or not _strip_on:
            return None
        if path not in _notes:
            _notes[path] = metadata_strip.precheck_note(path, {})
        return _notes[path]
    for platform in dict.fromkeys(platforms or []):
        said: list[str] = []
        lost: list[dict] = []
        if not _poster_class_known(platform):
            problems[platform] = [f"Unknown platform: {platform}"]
            continue
        try:
            # create=False: a check writes nothing, not even a default account row.
            account_id = _resolve_account_id(platform, account_ids.get(platform), persona_id,
                                             create=False)
            poster = _get_poster(platform, account_id)
        except ValueError as e:
            problems[platform] = [str(e)]
            continue
        refused: list[dict[str, Any]] = []
        chosen = _site_renders(artwork, platform, poster, variant_overrides, renders, refused)
        for variant in chosen:
            package, errors = _prepare_render(
                artwork, platform, poster, variant, multi=len(chosen) > 1, account_id=account_id,
                description_overrides=None, extras=None, results=refused, run=None)
            if package is None:
                continue
            said += errors
            for _p in (package.file_path, package.thumbnail_path):
                _n = _note_for(_p)
                if _n and _n not in kept.get(platform, ""):
                    kept[platform] = _join_note(kept.get(platform), _n) or ""
            lost += _tags_left_out(package, PostResult(success=False), platform)
            if platform == "e621":
                sent, e6_lost = e621_tags.prepare(package.tags)
                lost += e6_lost
            else:
                from posting import tag_budget
                sent = tag_budget.fit(package.tags, platform)
            counts[platform] = len(sent)
        said += [str(r.get("error")) for r in refused if r.get("error")]
        if said:
            problems[platform] = list(dict.fromkeys(said))
        if lost:
            left_out[platform] = list({(d["tag"], d["rule"]): d for d in lost}.values())
    return {"problems": problems, "left_out": left_out, "tag_counts": counts, "kept_details": kept}


async def post_artwork(
    artwork_name: str,
    platforms: list[str],
    extras: dict[str, Any] | None = None,
    account_ids: dict[str, int] | None = None,
    persona_id: int | None = None,
    description_overrides: dict[str, str] | None = None,
    variant_overrides: dict[str, str] | None = None,
    renders: list[str] | None = None,
    announce_discord: bool | None = None,
    pending: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Post one artwork (a single image) to multiple platforms.

    Every site ends with exactly one final posting_log row (055): ``pending`` rows are written
    first (or passed in by the background publish, which writes them before it returns) and
    each site's finish updates its own.

    ``announce_discord`` is this publish's Discord choice (the tick on the artwork
    pages, spec 008): True / False, or None to follow the announce-on-publish switch.

    The image-posting parallel to ``post_story``: same per-platform posters,
    validation, registry, and desktop-queue/retry fallbacks. The only
    differences are the source (artwork_reader, not story_reader), the fixed
    chapter_index 0, and content_type='artwork' on every registry write.

    Args:
        artwork_name: Artwork folder name in the artwork archive.
        platforms: Platform IDs (e.g. ["ib", "fa", "bsky"]).
        extras: Per-package overrides merged into ``package.extra`` before posting.
        account_ids: Optional ``{platform: account_id}`` selecting which account
            to post AS per platform. Platforms not listed use their default —
            unless ``persona_id`` is given.
        persona_id: Persona-first publish: a platform without one of this
            persona's accounts in ``account_ids`` is refused, never defaulted.
        description_overrides: ``{platform: text}`` for THIS post only (4.3.0).
        variant_overrides: ``{platform: variant_key}`` — post a NAMED render to that
            site instead of the one the rating would pick (4.33.0). ``"__primary__"``
            forces the piece's own image. This is how you send an alternate render
            that the rating alone would never select, because it is rated the same as
            the piece: two colourways, a text-free version, a different pose.
            It does NOT bypass the rating gate — asking for the adult render on a
            general-audience site is refused, with the gate's own wording.
        renders: post SEVERAL renders, each as its own submission (4.34.0). A list of
            variant keys, `"__primary__"` for the piece's own image. Every site named in
            `platforms` gets every render in the list, one submission each, rate-limited
            between them. Outranks `variant_overrides`. Each render is gated on its own,
            so one refused render does not refuse its siblings.

    Returns:
        List of result dicts with platform, success, url, error.
    """
    off = posting_off()
    if off:
        results = _off_results(platforms, off)
        _close_pending(pending or {}, results)       # a background publish wrote its rows first
        return results
    from posting import artwork_reader
    account_ids = account_ids or {}
    artwork = artwork_reader.load_artwork(artwork_name)   # an unknown piece raises before any row
    if pending is None:
        pending = write_pending(artwork_name, platforms, account_ids)
    results: list[dict[str, Any]] = []
    from posting import metadata_strip
    try:
        # Spec 071: one CleanRun for the whole publish (every site, every in-run retry); its
        # cleaned copies and the watermark temps go on every way out, a raise or a cancel included.
        with metadata_strip.CleanRun() as run:
            return await _post_artwork(artwork, artwork_name, platforms, results, pending,
                                       extras=extras, account_ids=account_ids, persona_id=persona_id,
                                       description_overrides=description_overrides,
                                       variant_overrides=variant_overrides, renders=renders,
                                       announce_discord=announce_discord, run=run)
    finally:
        _close_pending(pending, results)


async def _post_artwork(artwork, artwork_name: str, platforms: list[str],
                        results: list[dict[str, Any]], pending: dict[str, int], *,
                        extras, account_ids, persona_id, description_overrides,
                        variant_overrides, renders, announce_discord, run=None) -> list[dict[str, Any]]:
    _act_prev = None
    for platform in _announcers_last(platforms):
        if _act_prev:
            _act_settle(_act_prev, results)
        if activity.cancelled():          # "Cancel the rest": stop before the next site
            _act_prev = None
            break
        _act_prev = platform
        activity.step(platform, "Preparing")
        try:
            account_id = _resolve_account_id(platform, account_ids.get(platform), persona_id)
        except ValueError as e:
            results.append(_refused(platform, e))
            continue
        _own = _owner_error(artwork, platform, account_id)
        if _own:                          # PERSONAOWN: publish now and every scheduled send pass here
            results.append(_refused(platform, ValueError(_own)))
            continue
        poster = _get_poster(platform, account_id)
        # Which render this site gets (4.33.0). A piece whose primary is adult used to be
        # refused outright on an SFW-only site even when an SFW variant of it existed;
        # now the variant is posted there, with its own rating, tags and description.
        # A named render for this site beats the rating's pick (4.33.0). This is the
        # only way to send an alternate render that the rating would never choose,
        # because it is rated the same as the piece.
        # Which renders this site gets (4.34.0, VARSPLIT). A piece can be posted to one
        # site as SEVERAL submissions — a second colourway, a text-free version — so this
        # resolves to a LIST and the loop below runs once per render.
        #
        # Precedence: an explicit `renders` list, then a named override for this site,
        # then the rating's pick. `None` in the list means the piece's own image.
        _renders = _site_renders(artwork, platform, poster, variant_overrides, renders, results)
        if not _renders:
            continue          # every named render was unknown; already reported

        # Several renders to ONE site is several uploads where there used to be one.
        # FurAffinity enforces 70 seconds between posts; post_artwork was the only
        # publish path that never rate-limited, because one post per platform never
        # needed it. Nesting platform-OUTER is what makes this per-platform sleep the
        # right one (post_story does the same between chapters).
        for _ri, _variant in enumerate(_renders):
            if _ri:
                await poster._rate_limit()
            _multi = len(_renders) > 1
            package, errors = _prepare_render(
                artwork, platform, poster, _variant, multi=_multi, account_id=account_id,
                description_overrides=description_overrides, extras=extras, results=results,
                run=run)
            if package is None:
                continue          # the render's file vanished; already reported
            if errors:
                results.append({
                    "platform": platform,
                    "chapter_index": 0,
                    "chapter_title": "",
                    "success": False,
                    "error": "; ".join(errors),
                    "variant": (_variant or {}).get("label") or (_variant or {}).get("key") or "",
                })
                logger.warning("Validation failed for artwork %s on %s: %s",
                               artwork_name, platform, errors)
                _log_validation_failure(platform, artwork_name, 0, errors,
                                        account_id=account_id,
                                        content_type="artwork", pending=pending)
                continue

            # Post
            activity.step(platform, "Uploading",
                          ((_variant or {}).get("label") or (_variant or {}).get("key") or "") if _multi else None)
            package.begun = _begun(package, poster, platform, artwork_name, 0, account_id, "artwork",
                                   (_variant or {}).get("key") or "")
            result = _confirmed(await poster.post(package), poster)

            # Compute file hash for change detection (the image itself). The LIBRARY file, never the
            # cleaned / watermarked temp copy that went out (spec 071 FR-SEC-008).
            from posting.sync import hash_file
            _lib_file = package.extra.get("library_path") or package.file_path
            current_hash = hash_file(_lib_file) if _lib_file else ""
            _kept = _kept_result(package)

            # Auto-recover failures, mirroring post_story:
            #   1. Desktop-requiring platforms (FA/DA) → queue for desktop
            #   2. Rate-limit / transient errors → backoff retry
            queued_for_desktop = False
            retry_queued = False
            gave_up = ""
            # Unconfirmed (055): the upload may exist — no desktop queue, no retry.
            if not result.success and not result.unconfirmed:
                from posting.scheduler import _runtime_mode
                if poster.requires_mode == "desktop" and _runtime_mode == "server":
                    conn = get_connection()
                    try:
                        posting_queries.add_to_queue(
                            conn, artwork_name, 0, platform, "post",
                            account_id=account_id,
                            content_type="artwork",
                            requires="desktop",
                            # Without this, N renders failing a server post queue N rows
                            # that all mean "the rating's pick" — the desktop publishes
                            # the same image N times and the alternates never go out.
                            # posting_queue has no UNIQUE, so nothing dedupes them.
                            variant_key=(_variant or {}).get("key") or "",
                            persona_id=persona_id,       # RETRYKEEPS (4.88.9)
                        )
                        queued_for_desktop = True
                        logger.info(
                            "Auto-queued artwork %s on %s (account %s) for desktop "
                            "(server post failed: %s)",
                            artwork_name, platform, account_id, result.error,
                        )
                    finally:
                        conn.close()
                elif not queued_for_desktop:
                    retry_queued = _schedule_retry(
                        artwork_name, 0, platform, "post", result.error or "unknown",
                        content_type="artwork", account_id=account_id,
                        variant_key=(_variant or {}).get("key") or "", persona_id=persona_id,
                    )
                    if not retry_queued:
                        gave_up = _gave_up(artwork_name, 0, platform, "post", result.error,
                                           content_type="artwork", account_id=account_id)

            # Record in database (content_type='artwork' so it never collides with
            # a same-named story and the Stories views never show it).
            conn = get_connection()
            try:
                pub_id = posting_queries.upsert_publication(
                    conn, artwork_name, 0, platform,
                    account_id=account_id,
                    content_type="artwork",
                    # Which render this row is (4.34.0) — the UNIQUE key includes it, so
                    # two renders on one site are two rows instead of one overwriting.
                    variant_key=(_variant or {}).get("key") or "",
                    external_id=result.external_id,
                    external_url=result.external_url,
                    title_used=package.title,
                    description_used=package.description[:500],
                    tags_used=package.tags,
                    rating_used=_rating_used(package, result),
                    format_file=_lib_file or "",
                    file_hash=current_hash,
                    word_count=0,
                    status=("draft" if getattr(result, "needs_attention", "") else "posted") if result.success else "failed",
                )
                # needs_attention (4.60.0): on the site, but the owner must finish it (the bell lists it)
                _forget_begun(conn, result, package.begun, platform)
                _status, _msg = _final_status(result, queued_for_desktop, gave_up)
                if _kept and (result.success or result.unconfirmed):
                    _msg = _join_note(_msg, _kept["metadata_note"])     # the log row outlives the screen (071)
                _log_final(conn, pending, platform, artwork_name, _status,
                           account_id=account_id,
                           pub_id=pub_id,
                           external_id=result.external_id,
                           external_url=result.external_url,
                           error_message=_msg,
                           duration_seconds=result.duration_seconds)
                # Publishing IS mastering (spec §6.1): the artwork folder IS the
                # Masterpiece (Phase 0), so a successful upload becomes a member with
                # linked_via='publication'. This is what makes a fresh "New Masterpiece"
                # accumulate its members automatically as it is posted. Idempotent
                # (add_member = INSERT OR IGNORE + ensure_indexed); best-effort so a
                # membership-link failure never breaks an already-recorded post.
                if result.success and result.external_id:
                    try:
                        from database import masterpiece_queries
                        masterpiece_queries.add_member(
                            conn, artwork_name, platform, result.external_id,
                            account_id=account_id, role="crosspost",
                            linked_via="publication",
                            # Which render this site holds — the column existed and nothing
                            # wrote it, so every edit had to guess by re-deriving (4.33.0).
                            variant_key=(_variant or {}).get("key") or "")
                        conn.commit()
                    except Exception:
                        logger.warning("Masterpiece member link failed for %s/%s",
                                       artwork_name, platform, exc_info=True)
            finally:
                conn.close()

            results.append({
                "platform": platform,
                "chapter_index": 0,
                "chapter_title": "",
                "success": result.success,
                "queued_desktop": queued_for_desktop,
                "retry_queued": retry_queued,
                "account_id": account_id,      # spec 021: the comment goes out as the same account
                "external_id": result.external_id,
                "external_url": result.external_url,
                "error": gave_up or result.error,
                "unconfirmed": result.unconfirmed,
                "tags_left_out": _tags_left_out(package, result, platform),
                "attention": getattr(result, "needs_attention", "") or "",
                "duration": result.duration_seconds,
                # Which render went to this site — "" for the primary (4.33.0).
                "variant": (_variant or {}).get("label") or (_variant or {}).get("key") or "",
                # Spec 071: the picture went out with its hidden details still in it.
                **({"note": _kept["metadata_note"], **_kept}
                   if _kept and (result.success or result.unconfirmed) else {}),
                # The site's own note (spec 084: a Patreon-held time, a post without its collection), and that time.
                **({"note": _join_note(result.extra["note"], (_kept or {}).get("metadata_note"))}
                   if result.success and result.extra.get("note") else {}),
                "scheduled_for": result.extra.get("scheduled_for") or "",
            })

    if _act_prev:
        _act_settle(_act_prev, results)

    await _comment_pass("artwork", artwork_name, results)

    # (The cleaned copies and watermark temps go when post_artwork's CleanRun closes.)

    # Discord announce (gap G4; picture + options 4.41.0, spec 008) — once per publish
    # if any platform succeeded. Best-effort; announce_publish self-gates and never raises.
    succeeded = [r["platform"] for r in results if _live(r)]
    if succeeded:
        await announce_artwork(
            artwork_name, force=announce_discord, artwork=artwork, platforms=succeeded,
            site_links=[(r["platform"], r["external_url"]) for r in results
                        if _live(r) and r.get("external_url")])
    return results


async def announce_artwork(artwork_name: str, *, force: bool | None = None, artwork=None,
                           site_links: list | None = None, platforms: list | None = None) -> None:
    """The Discord announcement for one artwork. Never raises (announce_publish doesn't).

    With ``site_links`` it lists the sites of THIS publish; without, every site the piece
    is live on, read from its posted publications — how a batch announces a piece once,
    after its last site (spec 010, ``scheduler._maybe_batch_announce``)."""
    from posting import artwork_reader, discord
    try:
        artwork = artwork or artwork_reader.load_artwork(artwork_name)
    except Exception as e:  # noqa: BLE001 — a moved piece is not worth a scheduler error
        logger.debug("announce_artwork: %s not loadable (%s)", artwork_name, type(e).__name__)
        return
    if getattr(artwork, "needs_rating", False):     # spec 087: nothing announces a piece that needs rating
        return
    if site_links is None:
        conn = get_connection()
        try:
            pubs = posting_queries.get_publications(conn, story_name=artwork_name, status="posted",
                                                    content_type="artwork")
        finally:
            conn.close()
        site_links = [(p["platform"], p["external_url"]) for p in pubs if p.get("external_url")]
        platforms = platforms or sorted({p["platform"] for p in pubs})
    await discord.announce_publish(
        kind="artwork", title=getattr(artwork, "title", "") or artwork_name,
        rating=getattr(artwork, "rating", ""), force=force,
        body=getattr(artwork, "description", "") or "",
        tags=artwork_reader._canonical_tag_list(getattr(artwork, "tags_by_platform", {}) or {}),
        site_links=site_links, platforms=platforms,
        image_path=_discord_preview_source(artwork),
        piece=(getattr(artwork, "categories_by_platform", {}) or {}).get("discord"),
    )


def _discord_preview_source(artwork) -> Path | None:
    """The file a Discord preview is made from: the image, or — for a video / audio
    piece — its poster thumbnail. None when there is nothing to show."""
    if not getattr(artwork, "path", None):
        return None
    kind = getattr(artwork, "media_kind", "image") or "image"
    # image_path / thumbnail_path keep it inside the piece's folder (4.43.1).
    p = artwork.image_path if kind == "image" else artwork.thumbnail_path
    return Path(p) if p else None


async def update_story(
    story_name: str,
    platforms: list[str] | None = None,
    chapters: list[int] | None = None,
    extras: dict[str, Any] | None = None,
    account_filter: int | None = None,
) -> list[dict[str, Any]]:
    """`_update_story` inside one CleanRun (spec 071)."""
    off = posting_off()
    if off:
        return _off_results(platforms, off)
    from posting import metadata_strip
    with metadata_strip.CleanRun() as run:
        return await _update_story(story_name, platforms, chapters, extras, account_filter, run=run)


async def _update_story(
    story_name: str,
    platforms: list[str] | None = None,
    chapters: list[int] | None = None,
    extras: dict[str, Any] | None = None,
    account_filter: int | None = None,
    *,
    run=None,
) -> list[dict[str, Any]]:
    """Push updates to already-posted submissions.

    Looks up existing publications and sends updated metadata/files. Each
    publication is updated AS the account it was posted under (pub.account_id).

    Args:
        story_name: Story folder name.
        platforms: Filter by platform (None = all posted platforms).
        chapters: Filter by chapter (None = all posted chapters).
        extras: Per-package overrides merged into ``package.extra`` before
            the edit runs (e.g. ``{"skip_content_refresh": True}`` to
            push metadata only, skipping the file/chapter content
            upload where supported).
        account_filter: When set, only update publications owned by this
            account_id (used by the scheduler to update the specific account a
            queued item targeted).

    Returns:
        List of result dicts.
    """
    story = story_reader.load_story(story_name)
    empties = story_reader.empty_chapters(story)          # EMPTYCHAPTER: read once per story
    results: list[dict[str, Any]] = []

    conn = get_connection()
    try:
        # Include both posted and failed publications (failed ones may need retrying)
        posted = posting_queries.get_publications(conn, story_name=story_name, status="posted")
        failed = posting_queries.get_publications(conn, story_name=story_name, status="failed")
        # Deduplicate by (story, chapter, platform, account) — prefer posted over
        # failed. account_id is part of the key so two accounts' copies of the
        # same chapter are updated independently.
        seen = set()
        pubs = []
        for p in posted + failed:
            key = (p["story_name"], p["chapter_index"], p["platform"], p["account_id"])
            if key not in seen:
                seen.add(key)
                pubs.append(p)
    finally:
        conn.close()

    if not pubs:
        logger.warning("No publications found for %s", story_name)
        return [{"error": f"No publications found for {story_name}"}]

    for pub in pubs:
        plat = pub["platform"]
        ch_idx = pub["chapter_index"]
        ext_id = pub["external_id"]
        account_id = pub["account_id"]

        if platforms and plat not in platforms:
            continue
        if chapters and ch_idx not in chapters:
            continue
        if account_filter is not None and account_id != account_filter:
            continue
        if not ext_id:
            continue

        try:
            poster = _get_poster(plat, account_id)
        except ValueError as e:
            results.append(_refused(plat, e, chapter_index=ch_idx))
            continue
        # LOSTANSWER: an update would never make it public
        if getattr(poster, "carries_on", False) and pub["status"] == "failed" and _is_unfinished(plat, ext_id):
            results.append(_refused(plat, ValueError("This post didn't finish. Post it again to finish it."),
                                    chapter_index=ch_idx))
            continue
        package = story_reader.build_package(story, ch_idx, plat)
        if extras:
            package.extra.update(extras)
        if pub["status"] == "failed":               # its first post stopped part way: the poster checks for what is missing
            package.extra["unfinished"] = True
        # Spec 071: cleaned whatever skip_content_refresh says: a metadata-only edit can still send the cover
        # (Weasyl's reupload_cover; impl review High). The "kept" note is only claimed when the content is re-sent.
        if run is not None:
            await asyncio.to_thread(run.clean_package, package)       # off the event loop (impl review Low)
        _kept = {} if package.extra.get("skip_content_refresh") else _kept_result(package)

        if not poster.supports_edit:
            logger.warning(
                "Platform %s does not support in-place editing — will delete+repost",
                plat,
            )

        # EMPTYCHAPTER: an update that sends the text again doesn't send a chapter with no words. Details only still go.
        empty = (None if package.extra.get("skip_content_refresh") or plat in _ANNOUNCES_LAST
                 else story_reader.empty_refusal(empties, ch_idx, plat in WORK_ORIENTED))
        if empty:
            results.append({"platform": plat, "chapter_index": ch_idx, "success": False, "error": empty})
            continue

        if activity.cancelled():
            break
        activity.step(plat, "Updating", f"Ch {ch_idx}" if ch_idx else "Full story")
        if _queue_edit_for_desktop("story", story_name, ch_idx, plat, account_id, poster):
            results.append({"platform": plat, "chapter_index": ch_idx,
                            "success": False, "queued_desktop": True})
            continue

        result = await poster.edit(ext_id, package)

        from posting.sync import hash_file
        _lib_file = package.extra.get("library_path") or package.file_path   # never a temp copy (071)
        current_hash = hash_file(_lib_file) if _lib_file else ""

        # Was the submission deleted on the platform side? Mark the
        # publication so the matrix prompts a re-post rather than
        # retrying the edit (which will keep failing).
        was_deleted = (not result.success) and _looks_like_deletion(result.error)

        # If the edit failed on the server for some OTHER reason, auto-queue
        # for desktop as a fallback. Deletion errors skip the queue — desktop
        # would hit the same wall.
        queued_for_desktop = False
        retry_queued = False
        if not result.success and not was_deleted:
            from posting.scheduler import _runtime_mode
            if poster.requires_mode == "desktop" and _runtime_mode == "server":
                conn = get_connection()
                try:
                    posting_queries.add_to_queue(
                        conn, story_name, ch_idx, plat, "update",
                        account_id=account_id,
                        requires="desktop",
                    )
                    queued_for_desktop = True
                    logger.info(
                        "Auto-queued %s ch%d on %s (account %s) for desktop (server edit failed: %s)",
                        story_name, ch_idx, plat, account_id, result.error,
                    )
                finally:
                    conn.close()
            # UPDATEFAIL: a retry row can't carry "details only", so a retry would resend every chapter.
            elif not package.extra.get("skip_content_refresh"):
                retry_queued = _schedule_retry(
                    story_name, ch_idx, plat, "update", result.error or "unknown",
                    account_id=account_id,
                    draft=bool(extras["draft"]) if extras and "draft" in extras else None,
                )
        elif was_deleted:
            logger.info(
                "Publication %s ch%d on %s was deleted upstream — marking registry",
                story_name, ch_idx, plat,
            )

        conn = get_connection()
        try:
            if was_deleted:
                # Mark as deleted so the matrix treats this slot as
                # re-postable. Keep the external_id/url for history.
                posting_queries.upsert_publication(
                    conn, story_name, ch_idx, plat,
                    account_id=account_id,
                    external_id=ext_id,
                    external_url=pub["external_url"],
                    title_used=package.title,
                    description_used=package.description[:500],
                    tags_used=package.tags,
                    rating_used=_rating_used(package, result),
                    format_file=_lib_file or "",
                    file_hash=current_hash,
                    word_count=package.word_count,
                    status="deleted",
                )
            elif result.success:
                posting_queries.upsert_publication(
                    conn, story_name, ch_idx, plat,
                    account_id=account_id,
                    external_id=result.external_id or ext_id,
                    external_url=result.external_url or pub["external_url"],
                    title_used=package.title,
                    description_used=package.description[:500],
                    tags_used=package.tags,
                    rating_used=_rating_used(package, result),
                    format_file=_lib_file or "",
                    file_hash=current_hash,
                    word_count=package.word_count,
                    status="posted",
                )
            log_status = (
                "success" if result.success
                else "deleted_upstream" if was_deleted
                else "queued_desktop" if queued_for_desktop
                else "failed"
            )
            posting_queries.log_posting_action(
                conn, plat, story_name, ch_idx,
                action="update",
                account_id=account_id,
                status=log_status,
                pub_id=pub["pub_id"],
                external_id=result.external_id or ext_id,
                external_url=result.external_url,
                error_message=_join_note(getattr(result, "needs_attention", "") or result.error,
                                         _kept.get("metadata_note") if result.success else None),
                duration_seconds=result.duration_seconds,
            )
        finally:
            conn.close()

        results.append({
            "platform": plat,
            "chapter_index": ch_idx,
            "chapter_title": package.chapter_title,
            "success": result.success,
            "queued_desktop": queued_for_desktop,
            "retry_queued": retry_queued,
            "deleted_upstream": was_deleted,
            "external_id": result.external_id or ext_id,
            "external_url": result.external_url or pub["external_url"],
            "error": result.error,
            "duration": result.duration_seconds,
            # Spec 071: the picture went out with its hidden details still in it.
            **({"note": _kept["metadata_note"], **_kept} if _kept and result.success else {}),
        })

        await poster._rate_limit()

    _act_settle_all(results)
    return results


async def update_artwork(
    artwork_name: str,
    platforms: list[str] | None = None,
    account_filter: int | None = None,
    extras: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """`_update_artwork` inside one CleanRun (spec 071): a re-uploaded picture goes out cleaned,
    and its copy is removed however the run ends."""
    off = posting_off()
    if off:
        return _off_results(platforms, off)
    from posting import metadata_strip
    with metadata_strip.CleanRun() as run:
        return await _update_artwork(artwork_name, platforms, account_filter, extras, run=run)


async def _update_artwork(
    artwork_name: str,
    platforms: list[str] | None = None,
    account_filter: int | None = None,
    extras: dict[str, Any] | None = None,
    *,
    run=None,
) -> list[dict[str, Any]]:
    """Push a Masterpiece's canonical metadata to its editable members ("Sync all",
    spec §6.2). The artwork parallel of ``update_story``, but driven off the
    ``masterpiece_members`` table (so it also reaches members linked by promote /
    pHash that never had a publication) and **metadata-only** by default.

    For each member whose poster reports ``supports_edit``: rebuild the artwork
    package from ``masterpiece.json`` and call ``poster.edit(submission_id,
    package)`` with ``extra['skip_content_refresh']=True`` — we push
    title/description/tags/rating, never re-upload the image. Members on platforms
    that can't edit (Bluesky/Itaku/Instagram/FurryNetwork) are returned as skipped
    ``post-only`` and
    never touched (§0-A1). Each edit is recorded (log + publication metadata,
    content_type='artwork').

    Args:
        artwork_name: Masterpiece / artwork folder name.
        platforms: Restrict to these platforms (None = all editable members).
        account_filter: Only members owned by this account_id.
        extras: Extra package overrides (merged after skip_content_refresh).

    Returns: one result dict per member (skipped members carry ``skipped=True``).
    """
    from posting import artwork_reader
    from database import masterpiece_queries

    artwork = artwork_reader.load_artwork(artwork_name)

    conn = get_connection()
    try:
        members = masterpiece_queries.get_members(conn, artwork_name)
    finally:
        conn.close()
    if not members:
        return [{"error": f"No linked uploads for {artwork_name}"}]

    results: list[dict[str, Any]] = []
    for m in members:
        plat = m["platform"]
        ext_id = str(m["submission_id"])
        account_id = m.get("account_id")

        if platforms and plat not in platforms:
            continue
        if account_filter is not None and account_id != account_filter:
            continue
        if not ext_id:
            continue

        # Resolve None → the platform's default account (a concrete id is required
        # for _get_poster / the publication + log writes), mirroring post_artwork.
        try:
            account_id = _resolve_account_id(plat, account_id)
            poster = _get_poster(plat, account_id)
        except ValueError as e:
            results.append({"platform": plat, "submission_id": ext_id,
                            "success": False, "skipped": True,
                            "reason": str(e) if "Never post" in str(e) else "no poster"})
            continue
        # Non-editable platforms are post-only — never silently overwrite them.
        # `supports_artwork_edit` catches the subtler case: DeviantArt CAN edit
        # (literature) but has no image-deviation endpoint, so attempting it
        # both fails and records that failure against a live deviation.
        # getattr-with-default: every real poster inherits the attribute from
        # PlatformPoster, but test stubs and any out-of-tree poster may not,
        # and the default (True) is the safe reading of "unspecified".
        if not (poster.supports_edit and getattr(poster, "supports_artwork_edit", True)):
            results.append({"platform": plat, "submission_id": ext_id,
                            "success": False, "skipped": True, "reason": "post-only"})
            continue

        # The render this site was actually POSTED as (4.33.0). Without this an edit
        # pushed the PRIMARY's rating, tags and description to a site holding the SFW
        # render — the post/edit asymmetry that arrived with variant routing. The gate
        # runs here too, for the same reason it runs on the way out.
        #
        # Read what was recorded, and only re-derive for a post made before the column
        # was written. Re-deriving is NOT equivalent: a deliberately-chosen alt render
        # rated the same as the piece would re-derive to None, and the edit would push
        # the primary's metadata over it.
        _recorded = (m.get("variant_key") or "").strip()
        if _recorded:
            _variant = next((v for v in (artwork.variants or [])
                             if isinstance(v, dict) and v.get("key") == _recorded), None)
            if _variant is None:
                # Recorded a render the piece no longer declares. Falling through to the
                # primary would push ITS rating over a live submission that still holds
                # the other render's bytes — an edit sets skip_content_refresh, so the
                # image stays. On a piece rated below one of its renders that is a rating
                # DOWNGRADE on live adult work: the same rating/bytes decoupling as the
                # post side, reached from the edit side.
                results.append({
                    "platform": plat, "submission_id": ext_id, "success": False,
                    "refused": True, "variant": _recorded,
                    "error": (f"this site holds the {_recorded!r} render, which the piece "
                              f"no longer declares — re-link or re-post it")})
                logger.warning("Artwork edit %s on %s: recorded render %r is gone",
                               artwork_name, plat, _recorded)
                continue
        else:
            _variant = artwork_reader.variant_for_rating(
                artwork, getattr(poster, "max_rating", "adult"))
        try:
            package = artwork_reader.build_artwork_package(
                artwork, plat, variant_key=(_variant or {}).get("key") or None,
                account_id=account_id)
        except FileNotFoundError as e:
            results.append({"platform": plat, "submission_id": ext_id,
                            "success": False, "error": str(e), "refused": True})
            logger.warning("Artwork edit %s on %s: %s", artwork_name, plat, e)
            continue
        package.extra["skip_content_refresh"] = True   # metadata sync only — never re-upload the image
        if extras:
            package.extra.update(extras)
        # Spec 071: cleaned whatever skip_content_refresh says: a metadata-only sync can still send a cover
        # (Weasyl re-uploads an audio/video piece's poster; impl review High). The "kept" note is only claimed when
        # the picture itself goes again (an extras override).
        if run is not None:
            await asyncio.to_thread(run.clean_package, package)       # off the event loop (impl review Low)
        _kept = {} if package.extra.get("skip_content_refresh") else _kept_result(package)

        refusal = poster.refusal(package) if hasattr(poster, "refusal") else None
        if refusal:
            results.append({"platform": plat, "submission_id": ext_id,
                            "success": False, "error": refusal, "refused": True,
                            "variant": (_variant or {}).get("label")
                                       or (_variant or {}).get("key") or ""})
            logger.warning("Artwork edit refused for %s on %s: %s", artwork_name, plat, refusal)
            continue

        # update_artwork had NO desktop handling at all — not even the
        # after-the-fact fallback the story path carried — so an FA artwork edit
        # on the server failed and stayed failed, with nothing queued to ever
        # retry it anywhere it could work.
        if _queue_edit_for_desktop("artwork", artwork_name, 0, plat, account_id, poster):
            results.append({"platform": plat, "submission_id": ext_id,
                            "success": False, "queued_desktop": True})
            continue

        if activity.cancelled():
            break
        activity.step(plat, "Updating")
        result = await poster.edit(ext_id, package)

        conn = get_connection()
        try:
            pub_id = posting_queries.upsert_publication(
                conn, artwork_name, 0, plat,
                account_id=account_id,
                content_type="artwork",
                # The render this submission IS (4.34.0). Omitting it defaults to "" and
                # matches the PRIMARY's row, so an edit to the alt overwrote the
                # primary's external_id, url, title, tags and rating — the submission
                # stays live and PawPoller loses it. Exactly the harm this release's
                # migration exists to stop, reached from the edit side.
                # `_recorded` ALONE, deliberately. Falling back to the auto-derived
                # variant writes a second row for a member linked before 4.33.0 (whose
                # key is "") whenever the rating now picks a render — one submission,
                # two publication rows. The member row is the source of truth for which
                # render a submission holds, and for a legacy member "" is the honest
                # answer: it predates renders, so it IS the primary.
                variant_key=_recorded,
                external_id=result.external_id or ext_id,
                external_url=result.external_url or "",
                title_used=package.title,
                description_used=package.description[:500],
                tags_used=package.tags,
                rating_used=_rating_used(package, result),
                status=("draft" if getattr(result, "needs_attention", "") else "posted") if result.success else "failed",
            )
            posting_queries.log_posting_action(
                conn, plat, artwork_name, 0,
                action="update",
                account_id=account_id,
                content_type="artwork",
                status=("needs_attention" if getattr(result, "needs_attention", "") else "success")
                if result.success else "failed",
                pub_id=pub_id,
                external_id=result.external_id or ext_id,
                external_url=result.external_url,
                error_message=_join_note(getattr(result, "needs_attention", "") or result.error,
                                         _kept.get("metadata_note") if result.success else None),
                duration_seconds=result.duration_seconds,
            )
        finally:
            conn.close()

        results.append({
            "platform": plat,
            "submission_id": ext_id,
            "success": result.success,
            "external_url": result.external_url or "",
            # A successful edit may carry a soft note (e.g. Weasyl: file content
            # can't be replaced via API) — surface it without failing the sync.
            # Spec 071 adds the picture's own (its hidden details couldn't be removed).
            "note": _join_note(result.error, _kept.get("metadata_note")) if result.success else None,
            "attention": getattr(result, "needs_attention", "") or "",
            "error": None if result.success else result.error,
            "duration": result.duration_seconds,
            **(_kept if result.success else {}),
        })

        await poster._rate_limit()

    _act_settle_all(results)
    return results


async def update_all_changed(
    platforms: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Push updates to all publications whose archive files have changed.

    Uses change detection to find stories with modified files, then calls
    update_story() for each changed story.

    Args:
        platforms: Filter to specific platforms (None = all).

    Returns:
        Aggregated list of result dicts from all update_story() calls.
    """
    off = posting_off()
    if off:
        return _off_results(None, off)
    from posting.sync import get_changed_stories

    changed = get_changed_stories()
    if not changed:
        return [{"status": "no_changes", "message": "All publications are up to date"}]

    all_results: list[dict[str, Any]] = []

    for story_name, items in changed.items():
        story_platforms = sorted(set(i["platform"] for i in items))
        if platforms:
            story_platforms = [p for p in story_platforms if p in platforms]
        if not story_platforms:
            continue

        story_results = await update_story(story_name, story_platforms)
        all_results.extend(story_results)

    return all_results
