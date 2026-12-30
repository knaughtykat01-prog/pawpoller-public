"""Unified comment inbox API (gap G3).

- ``GET  /api/inbox``          — the cross-platform comment feed (IB + FA legacy
  tables ∪ platform_comments), newest-first, with handled flags.
- ``POST /api/inbox/handled``  — mark/unmark one comment handled.
- ``POST /api/inbox/handled-all`` — mark every unhandled comment handled, optionally on one
  platform (4.76.0: a big back catalogue's first capture can bring hundreds of old comments).
- ``POST /api/inbox/reply``    — native reply where the platform supports it
  (Stage B: bsky / mast / e621 / fb). Everything else replies on-site via permalink.
- ``POST /api/inbox/backfill-own`` — re-run own-comment detection (2.192.0).

Reply creds resolve exactly like the Posts publisher (explicit account, else the
platform default, else legacy flat keys) — the comment row remembers which of
our accounts owns the submission it sits under.
"""
from __future__ import annotations

import logging
import re

from fastapi import APIRouter, HTTPException

from database.db import get_connection
from database import inbox_queries
from clients.otw_forms import MaybeCreated
from polling import self_comment

logger = logging.getLogger(__name__)
inbox_router = APIRouter(prefix="/api/inbox", tags=["inbox"])

_REPLYABLE = inbox_queries.REPLYABLE


_own_backfilled = False


@inbox_router.get("")
def get_inbox(platform: str | None = None, unhandled: bool = False,
              limit: int = 200):
    """The unified inbox + an unhandled count for the nav badge.

    Own comments are reported handled by get_inbox itself (2.192.0), so they can
    never reach the badge count.
    """
    global _own_backfilled
    conn = get_connection()
    try:
        # Retro-flag historical self-comments once per process — opening the
        # Inbox is the first place a user would notice them. Not run from
        # _run_migrations because Mastodon/Bluesky handles are only known after
        # a login has happened.
        if not _own_backfilled:
            _own_backfilled = True
            try:
                self_comment.backfill_own_comments(conn)
            except Exception as e:  # noqa: BLE001 — never fail the feed over it
                logger.warning("Self-comment backfill skipped: %s", e)
        items = inbox_queries.get_inbox(conn, platform=platform or None,
                                        unhandled_only=unhandled,
                                        limit=max(1, min(limit, 500)))
        everything = inbox_queries.get_inbox(conn, limit=500)
        unhandled_count = sum(1 for i in everything if not i["handled"])
        # The filter lists every site with something to show, not just the filtered page's
        # (INBOXFILTER: filtering to one site and handling it hid every other site).
        platforms = sorted({i["platform"] for i in everything if unhandled is False or not i["handled"]})
    finally:
        conn.close()
    return {"items": items, "unhandled_count": unhandled_count, "platforms": platforms}


@inbox_router.post("/backfill-own")
def backfill_own():
    """Re-run own-comment detection over stored comments.

    Worth calling after connecting an account or fixing a handle: identity is
    resolved at login, so rows captured before that was known stay unflagged
    until this runs.
    """
    conn = get_connection()
    try:
        flagged = self_comment.backfill_own_comments(conn)
    finally:
        conn.close()
    return {"ok": True, "flagged": flagged,
            "total": sum(flagged.values()) if flagged else 0}


_PLATFORM_RE = re.compile(r"[a-z0-9]{1,16}")


@inbox_router.post("/handled")
def set_handled(body: dict):
    platform = (body or {}).get("platform") or ""
    comment_id = str((body or {}).get("comment_id") or "")
    if not (platform and comment_id):
        raise HTTPException(400, "platform and comment_id are required")
    if not _PLATFORM_RE.fullmatch(str(platform)):
        raise HTTPException(400, "Unknown platform")
    conn = get_connection()
    try:
        inbox_queries.set_handled(conn, platform, comment_id,
                                  bool(body.get("handled", True)))
    finally:
        conn.close()
    return {"ok": True}


@inbox_router.post("/handled-all")
def set_all_handled(body: dict | None = None):
    """Everything still to answer (on one platform, if given) becomes handled. Undo is per
    comment, under "show handled"."""
    platform = (body or {}).get("platform") or None
    if platform is not None and not _PLATFORM_RE.fullmatch(str(platform)):
        raise HTTPException(400, "Unknown platform")   # it reaches the log line below (REVIEW4760)
    conn = get_connection()
    try:
        items = inbox_queries.get_inbox(conn, platform=platform, unhandled_only=True, limit=10 ** 9)
        n = inbox_queries.set_handled_many(conn, [(i["platform"], i["comment_id"]) for i in items])
    finally:
        conn.close()
    logger.info("Inbox: %d comment(s) marked handled%s", n, f" on {platform}" if platform else "")
    return {"ok": True, "handled": n}


def _get_platform_comment(platform: str, comment_id: str) -> dict | None:
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT * FROM platform_comments WHERE platform = ? AND comment_id = ?",
            (platform, str(comment_id)),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


@inbox_router.post("/reply")
async def reply(body: dict):
    """Native reply (Stage B). Body: {platform, comment_id, text}.

    On success the comment is auto-marked handled. Platform-specific notes:
    Mastodon needs a write-scope token (a poll-only read token 403s — surfaced
    plainly); Bluesky threads the reply with the stored uri/cid refs; e621
    comments land flat on the post (the site has no per-comment threading).
    """
    import json as _json

    platform = (body or {}).get("platform") or ""
    comment_id = str((body or {}).get("comment_id") or "")
    text = ((body or {}).get("text") or "").strip()
    if not (platform and comment_id and text):
        raise HTTPException(400, "platform, comment_id and text are required")
    if platform not in _REPLYABLE:
        raise HTTPException(400, f"Native reply isn't supported on {platform} — "
                                 "use the comment's permalink to reply on-site.")

    row = _get_platform_comment(platform, comment_id)
    if not row:
        raise HTTPException(404, "Comment not found")
    meta = {}
    try:
        meta = _json.loads(row.get("meta") or "{}")
    except (TypeError, ValueError):
        pass

    from posting.post_publisher import _resolve_creds
    account_id, creds = _resolve_creds(platform, row.get("account_id"), None)
    # FRIENDGUARD for replies too (INBOXNEVER, 4.56.2 release review): every other way of
    # posting checks "Never post" (post_publisher, paired comments, manager._get_poster);
    # a reply from the Inbox went straight out.
    from database import accounts as accounts_db
    if account_id in accounts_db.never_post_ids():
        raise HTTPException(403, accounts_db.NEVER_POST_ERROR)

    ok, url = False, ""
    if platform == "bsky":
        ident = creds.get("bsky_identifier", "")
        pw = creds.get("bsky_app_password", "")
        if not (ident and pw):
            raise HTTPException(400, "Bluesky account isn't connected")
        if not (meta.get("cid") and meta.get("root_uri") and meta.get("root_cid")):
            raise HTTPException(400, "Missing thread refs for this comment — "
                                     "re-poll Bluesky and try again.")
        from clients.bsky.client import BskyClient
        client = BskyClient(identifier=ident, app_password=pw)
        try:
            r = await client.create_post(text, reply={
                "root": {"uri": meta["root_uri"], "cid": meta["root_cid"]},
                "parent": {"uri": comment_id, "cid": meta["cid"]},
            })
        except MaybeCreated as e:
            raise HTTPException(502, str(e))
        finally:
            await client.close()
        ok = bool(r and r.get("uri"))
        url = (r or {}).get("url", "")

    elif platform == "mast":
        instance = creds.get("mast_instance_url", "")
        token = creds.get("mast_access_token", "")
        if not (instance and token):
            raise HTTPException(400, "Mastodon account isn't connected")
        from clients.mast.client import MastClient
        client = MastClient(instance_url=instance, access_token=token)
        try:
            r = await client.create_status(text, in_reply_to_id=comment_id)
        except MaybeCreated as e:
            raise HTTPException(502, str(e))
        finally:
            await client.close()
        if r is None:
            raise HTTPException(502, client.last_error or "Mastodon rejected the reply.")
        ok = True
        url = r.get("url", "")

    elif platform == "e621":
        user = creds.get("e621_username", "")
        key = creds.get("e621_api_key", "")
        if not (user and key):
            raise HTTPException(400, "e621 account isn't connected")
        from clients.e621.client import E621Client
        client = E621Client(username=user, api_key=key)
        try:
            ok = await client.post_comment(row["submission_id"], text)
        finally:
            await client.close()
        url = row.get("permalink", "")

    elif platform == "fb":
        token, page_id = creds.get("fb_page_token", ""), creds.get("fb_page_id", "")
        if not (token and page_id):
            raise HTTPException(400, "Facebook isn't connected")
        from clients.fb.client import FbClient, FbError
        client = FbClient(token, page_id)
        try:
            # Facebook threads two deep: a reply to a reply goes under the top comment.
            await client.reply_comment(meta.get("parent_id") or comment_id, text)
        except FbError as e:
            raise HTTPException(400, str(e))
        finally:
            await client.close()
        ok, url = True, row.get("permalink", "")

    elif platform == "tw":
        # Spec 043: the same CreateTweet reply paired comments use, under the person's reply.
        if not (creds.get("tw_auth_token") and creds.get("tw_ct0")):
            raise HTTPException(400, "X isn't connected (the reply needs the auth_token + ct0 cookies)")
        from clients.tw.client import TWClient
        client = TWClient(auth_token=creds["tw_auth_token"], ct0=creds["tw_ct0"],
                          target_user=creds.get("tw_target_user", ""))
        try:
            r = await client.create_tweet(text, reply_to=comment_id)
        except MaybeCreated as e:
            raise HTTPException(502, str(e))
        finally:
            await client.close()
        if not (r and r.get("id")):
            raise HTTPException(502, client.last_error or "X rejected the reply and gave no reason.")
        ok, url = True, r.get("url", "")

    if not ok:
        raise HTTPException(502, f"{platform} rejected the reply — check the logs.")

    conn = get_connection()
    try:
        inbox_queries.set_handled(conn, platform, comment_id, True)
        # XPLEVELS (spec 050): a reply leaves no record of its own, so it awards here. Never
        # let it fail the request: the reply is already out, and a 500 invites a second one.
        try:
            import xp
            xp.award(conn, "reply", f"reply:{platform}:{comment_id}", xp.config.XP_TABLE["reply"],
                     site=platform)
            conn.commit()
        except Exception as e:
            logger.warning("reply XP skipped: %s", e)
    finally:
        conn.close()
    logger.info("Inbox reply posted on %s (comment %s, account %s)",
                platform, comment_id[:60], account_id)
    return {"ok": True, "url": url}
