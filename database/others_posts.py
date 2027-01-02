"""Other people's posts that an older version stored as the account's own (XOTHERSCLEAN).

Until 4.93.6 the X check kept reposts and thread parents, and until 4.93.10 the Bluesky and Mastodon checks kept a
repost that mentioned the account, and the Tumblr check every reblog. Their numbers are the original author's, yet
every total, top list and chart reads the site's own tables. So the rows are moved out, whole, into one table: each
post with its history and the replies read from it. Nothing is thrown away, and no reader has to know the rule.
"""
from __future__ import annotations

import json
import logging
import sqlite3

import config
from database import accounts, platform_metrics

logger = logging.getLogger(__name__)

_AUTHOR = "lower(ltrim(username, '@'))"


def ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS others_posts (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            platform      TEXT NOT NULL,
            submission_id TEXT NOT NULL,
            account_id    INTEGER NOT NULL,
            data          TEXT NOT NULL,
            people        TEXT NOT NULL DEFAULT '[]',   -- the names in `data`, so error reports can mask them
            set_aside_at  TEXT NOT NULL DEFAULT (datetime('now'))
        )""")


def _own_names(conn: sqlite3.Connection, platform: str) -> set[str]:
    """Every handle of the user's own accounts on the site: one account's repost of another is still the user's post."""
    from polling.self_comment import own_handles      # knows the real handle of a Bluesky account that signs in by email
    settings, names = config.get_settings(), set()
    for a in accounts.list_accounts(conn, platform):
        signed_in_as = accounts.derive_account_handle(platform, a["account_id"], bool(a["is_default"]), settings)
        names |= {(h or "").strip().lstrip("@").lower() for h in (a["handle"], signed_in_as)}
        names |= own_handles(conn, platform, a["account_id"])
    return names | {n.split("@")[0] for n in names}      # Mastodon stores an author on the same server without it


def set_aside(conn: sqlite3.Connection, platform: str, account_id: int | None, handle: str,
              reblogs: list[str] | None = None) -> int:
    """Move the account's stored posts by another author out of the site's tables. Returns how many.

    A post by another of the user's own accounts stays. A repost is always someone else's. Any other X row is moved only when it was last written at or after the first
    row held under today's handle: the author was then read while this handle was in use. A row older than that may
    be the account's own, from before a rename, and stays. A Tumblr reblog is stored under the blog's own name, so the
    check names them (``reblogs``). A failure leaves everything as it was for the next check.
    """
    own = (handle or "").strip().lstrip("@").lower()
    spec = platform_metrics.get(platform)
    if account_id is None or not own or not spec:
        return 0
    moved = 0
    try:
        sql = (f"SELECT * FROM {spec.table} WHERE account_id = ? AND {_AUTHOR} NOT IN (SELECT value FROM json_each(?)) "
               "AND (content_type IN ('repost', 'retweet')")
        args: list = [account_id, json.dumps(sorted(_own_names(conn, platform) | {"", own}))]
        if platform == "tum":
            sql = (f"SELECT * FROM {spec.table} WHERE account_id = ? AND (content_type = 'reblog' "
                   f"OR {spec.id_col} IN (SELECT value FROM json_each(?))")
            args = [account_id, json.dumps(reblogs or [])]
        if platform == "tw":
            sql += f" OR updated_at >= (SELECT MIN(updated_at) FROM {spec.table} WHERE account_id = ? AND {_AUTHOR} = ?)"
            args += [account_id, own]
        for post in conn.execute(sql + ")", args).fetchall():
            sid = post[spec.id_col]
            history = conn.execute(f"SELECT * FROM {spec.snapshots} WHERE {spec.id_col} = ? ORDER BY id", (sid,)).fetchall()
            replies = conn.execute("SELECT * FROM platform_comments WHERE platform = ? AND submission_id = ?",
                                   (platform, sid)).fetchall()
            people = sorted({n for n in (post["username"], *(r["author"] for r in replies)) if n})
            conn.execute("INSERT INTO others_posts (platform, submission_id, account_id, people, data) VALUES (?, ?, ?, ?, ?)",
                         (platform, sid, account_id, json.dumps(people), json.dumps({
                             "post": dict(post),
                             "history": {"columns": history[0].keys() if history else [], "rows": [tuple(r) for r in history]},
                             "replies": [dict(r) for r in replies]})))
            conn.execute("DELETE FROM platform_comments WHERE platform = ? AND submission_id = ?", (platform, sid))
            conn.execute(f"DELETE FROM {spec.snapshots} WHERE {spec.id_col} = ?", (sid,))
            conn.execute(f"DELETE FROM {spec.table} WHERE {spec.id_col} = ?", (sid,))
            moved += 1
        conn.commit()
    except sqlite3.Error as e:
        conn.rollback()
        logger.warning("%s: other people's posts could not be set aside, and still count: %s", platform.upper(), e)
        return 0
    if moved:
        logger.info("%s: %d posts by other people no longer count as account %s's own", platform.upper(), moved, account_id)
    return moved


def works(conn: sqlite3.Connection) -> set[str]:
    """Library artwork whose every upload is a post set aside here. A piece with one post of the user's own is not in it."""
    return {r[0] for r in conn.execute("""
        WITH uploads AS (
            SELECT story_name AS name, platform, external_id AS sid FROM publications
             WHERE content_type = 'artwork' AND external_id != ''
            UNION SELECT masterpiece_name, platform, submission_id FROM masterpiece_members)
        SELECT name FROM uploads LEFT JOIN others_posts o ON o.platform = uploads.platform AND o.submission_id = uploads.sid
         GROUP BY name HAVING COUNT(*) = COUNT(o.id)""")}
