"""XOTHERSCLEAN: other people's posts stored by an older version stop counting as the account's own, and nothing is lost.

Stand-in names and numbers only.
"""
from __future__ import annotations

import asyncio
import importlib
import json

import pytest

import config
from database import accounts as accounts_db
from database import others_posts, platform_metrics, tw_queries
from database.db import get_connection, init_db


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "pawpoller.db")
    init_db()
    c = get_connection()
    yield c
    c.close()


def _account(conn, platform):
    return accounts_db.create_account(conn, platform, "Mine", handle="mine")


def _tweet(conn, acct, sid, who, views, when="2026-12-20 10:00:00", kind="tweet"):
    tw_queries.upsert_tw_submission(conn, {"tweet_id": sid, "title": f"post {sid}", "username": who, "content_type": kind,
                                           "views": views, "likes": views // 10}, acct)
    conn.execute("UPDATE tw_submissions SET updated_at = ? WHERE submission_id = ?", (when, sid))
    for day in ("2026-12-01 10:00:00", "2026-12-20 10:00:00"):
        tw_queries.insert_tw_snapshot(conn, acct, sid, views, views // 10, 0, 0, 0, 0, polled_at=day)
    conn.commit()


def _ids(conn, table):
    return {r[0] for r in conn.execute(f"SELECT submission_id FROM {table}")}


def test_every_total_drops_other_peoples_posts(conn):
    acct = _account(conn, "tw")
    _tweet(conn, acct, "1", "Mine", 100)
    _tweet(conn, acct, "2", "someone", 9_000_000)
    _tweet(conn, acct, "3", "another", 50, kind="reply")
    _tweet(conn, acct, "4", "third", 70, when="2026-09-01 10:00:00", kind="retweet")   # marked by an old reader
    conn.execute("INSERT INTO platform_comments (platform, comment_id, submission_id, author) VALUES "
                 "('tw', 'c1', '1', 'fan'), ('tw', 'c2', '2', 'stranger')")
    conn.commit()

    assert others_posts.set_aside(conn, "tw", acct, "@mine") == 3

    summary = tw_queries.get_tw_summary(conn)
    assert summary["total_views"] == 100
    assert [t["submission_id"] for t in summary["top_viewed"]] == ["1"]
    assert accounts_db.account_stats(conn, acct, "tw")["views"] == 100
    assert {r["views"] for r in tw_queries.get_tw_aggregate_snapshots(conn)} == {100}
    assert tw_queries.get_tw_growth_rates(conn)["24h"]["views_per_day"] == 0      # no false fall
    assert set(platform_metrics.read_stats(conn, "tw", ["1", "2"])) == {"1"}
    assert [r[0] for r in conn.execute("SELECT comment_id FROM platform_comments")] == ["c1"]


def test_what_is_set_aside_is_whole_and_it_happens_once(conn):
    acct = _account(conn, "tw")
    _tweet(conn, acct, "1", "mine", 100)
    _tweet(conn, acct, "2", "someone", 900)
    conn.execute("INSERT INTO platform_comments (platform, comment_id, submission_id, author, body) "
                 "VALUES ('tw', 'c2', '2', 'fan', 'hi')")
    conn.commit()
    before = dict(conn.execute("SELECT * FROM tw_submissions WHERE submission_id = '2'").fetchone())
    history = [tuple(r) for r in conn.execute("SELECT * FROM tw_snapshots WHERE submission_id = '2' ORDER BY id")]

    assert others_posts.set_aside(conn, "tw", acct, "mine") == 1
    assert others_posts.set_aside(conn, "tw", acct, "mine") == 0

    kept = conn.execute("SELECT * FROM others_posts").fetchall()
    data = json.loads(kept[0]["data"])
    assert len(kept) == 1 and data["post"] == before
    assert [tuple(r) for r in data["history"]["rows"]] == history and "polled_at" in data["history"]["columns"]
    assert data["replies"][0]["body"] == "hi"


def test_posts_from_before_a_rename_stay(conn):
    acct = _account(conn, "tw")
    _tweet(conn, acct, "1", "oldname", 500, when="2026-06-01 10:00:00")     # last read before the new name was in use
    _tweet(conn, acct, "2", "mine", 100, when="2026-08-01 10:00:00")
    _tweet(conn, acct, "3", "someone", 900, when="2026-08-01 10:00:00")
    assert others_posts.set_aside(conn, "tw", acct, "mine") == 1
    assert _ids(conn, "tw_submissions") == {"1", "2"}


@pytest.mark.parametrize("handle", ["", "@", "wrongname"])
def test_an_unknown_handle_moves_no_post(conn, handle):
    acct = _account(conn, "tw")
    _tweet(conn, acct, "1", "mine", 100)
    _tweet(conn, acct, "2", "someone", 900)
    assert others_posts.set_aside(conn, "tw", acct, handle) == 0


def test_another_accounts_posts_are_not_touched(conn):
    mine, second = _account(conn, "tw"), _account(conn, "tw")
    _tweet(conn, mine, "1", "mine", 100)
    _tweet(conn, second, "2", "second", 900)
    assert others_posts.set_aside(conn, "tw", mine, "mine") == 0


@pytest.mark.parametrize("platform", ["bsky", "mast"])
def test_a_kept_repost_goes_and_an_own_post_stays(conn, platform):
    acct, table = _account(conn, platform), f"{platform}_submissions"
    for sid, who, kind in (("a", "mine", "post"), ("b", "someone", "repost"), ("c", "oldname", "post"), ("d", "mine", "repost")):
        conn.execute(f"INSERT INTO {table} (submission_id, account_id, username, content_type, likes) VALUES (?, ?, ?, ?, 5)",
                     (sid, acct, who, kind))
    conn.commit()
    assert others_posts.set_aside(conn, platform, acct, "mine") == 1
    assert _ids(conn, table) == {"a", "c", "d"}


def test_a_failed_write_keeps_the_post(conn):
    acct = _account(conn, "tw")
    _tweet(conn, acct, "1", "mine", 100)
    _tweet(conn, acct, "2", "someone", 900)
    conn.execute("CREATE TRIGGER refuse BEFORE INSERT ON others_posts BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    assert others_posts.set_aside(conn, "tw", acct, "mine") == 0
    assert _ids(conn, "tw_submissions") == {"1", "2"}
    assert conn.execute("SELECT COUNT(*) FROM tw_snapshots").fetchone()[0] == 4


def test_the_x_check_cleans_up_even_when_the_sign_in_is_dead(conn, monkeypatch):
    from polling import tw_poller
    acct = _account(conn, "tw")
    _tweet(conn, acct, "1", "mine", 100)
    _tweet(conn, acct, "2", "someone", 900)
    monkeypatch.setattr(config, "resolve_account_credentials", lambda *a, **k: {"tw_target_user": "mine"})
    try:
        asyncio.run(tw_poller.run_tw_poll_cycle(acct))
    except ValueError:
        pass            # no cookies, so the check itself fails
    assert tw_queries.get_tw_summary(conn)["total_views"] == 100


@pytest.mark.parametrize("platform, signed_in_as", [("bsky", "mine"), ("mast", "@mine@server.example")])
def test_the_other_two_checks_clean_up_after_sign_in(conn, monkeypatch, platform, signed_in_as):
    poller = importlib.import_module(f"polling.{platform}_poller")
    acct = _account(conn, platform)
    conn.execute(f"INSERT INTO {platform}_submissions (submission_id, account_id, username, content_type) "
                 "VALUES ('b', ?, 'someone', 'repost'), ('d', ?, 'mine', 'repost')", (acct, acct))
    conn.commit()

    class Client:
        async def validate_session(self):
            return signed_in_as

        async def get_all_post_uris(self):
            return []

    monkeypatch.setattr(poller, "_get_or_create_client", lambda *a, **k: Client())
    asyncio.run(getattr(poller, f"run_{platform}_poll_cycle")(acct))
    assert _ids(conn, f"{platform}_submissions") == {"d"}


def test_a_tumblr_reblog_is_not_counted_however_it_was_stored(conn, monkeypatch):
    """Its note count is the whole thread's. Before 4.93.7 it was stored like the blog's own post, so only the listing knows."""
    from clients.tum.client import TumClient
    from polling import tum_poller
    acct = _account(conn, "tum")
    for sid, kind, notes in (("1", "photo", 5), ("2", "photo", 90_000), ("3", "reblog", 70_000)):
        conn.execute("INSERT INTO tum_submissions (submission_id, account_id, username, content_type, notes) VALUES (?, ?, 'mine', ?, ?)",
                     (sid, acct, kind, notes))
    conn.commit()
    client = TumClient("mine", "key")
    pages = [{"response": {"posts": [
        {"id_string": "1", "blog_name": "mine", "type": "photo", "note_count": 6},
        {"id_string": "2", "blog_name": "mine", "type": "photo", "note_count": 90_001, "reblogged_from_id": "77"},
        {"id_string": "4", "blog_name": "mine", "type": "text", "note_count": 40_000, "reblogged_root_id": "78"}]}}]

    async def name():
        return "mine"

    async def signed_in():
        return True

    async def page(path, params=None):
        return pages.pop(0)

    client.validate_session, client.ensure_logged_in, client._get_json = name, signed_in, page
    monkeypatch.setattr(tum_poller, "_get_or_create_client", lambda *a, **k: client)
    stats = asyncio.run(tum_poller.run_tum_poll_cycle(acct))
    assert stats["submissions_found"] == 1
    assert {r[0]: r[1] for r in conn.execute("SELECT submission_id, notes FROM tum_submissions")} == {"1": 6}
    assert {r[0] for r in conn.execute("SELECT submission_id FROM others_posts")} == {"2", "3"}


def test_a_post_of_my_other_account_stays(conn):
    """One account reposted or answered the other: the post is stored under the first, and is still the user's own."""
    acct = _account(conn, "tw")
    accounts_db.create_account(conn, "tw", "Second", handle="@SecondFur")
    third = accounts_db.create_account(conn, "tw", "Third")               # its handle is only in its sign-in
    config.save_settings({config.account_setting_key(third, "tw_target_user", False): "ThirdFur"})
    _tweet(conn, acct, "1", "mine", 100)
    _tweet(conn, acct, "2", "secondfur", 200, kind="retweet")
    _tweet(conn, acct, "3", "ThirdFur", 300)
    _tweet(conn, acct, "4", "someone", 400)
    assert others_posts.set_aside(conn, "tw", acct, "mine") == 1
    assert _ids(conn, "tw_submissions") == {"1", "2", "3"}


def test_my_other_mastodon_account_is_known_with_and_without_its_server(conn):
    acct = _account(conn, "mast")
    accounts_db.create_account(conn, "mast", "Second", handle="@second@example.social")
    for sid, who in (("1", "second"), ("2", "second@example.social"), ("3", "someone@example.social")):
        conn.execute("INSERT INTO mast_submissions (submission_id, account_id, username, content_type) VALUES (?, ?, ?, 'repost')",
                     (sid, acct, who))
    conn.commit()
    assert others_posts.set_aside(conn, "mast", acct, "mine") == 1
    assert _ids(conn, "mast_submissions") == {"1", "2"}


def test_my_other_bluesky_account_that_signs_in_by_email_is_known(conn):
    acct = _account(conn, "bsky")
    second = accounts_db.create_account(conn, "bsky", "Second", handle="owner@example.com")
    config.save_settings({config.account_setting_key(second, "bsky_identifier", False): "owner@example.com",
                          config.account_setting_key(second, "bsky_own_handle", False): "second.bsky.social"})
    for sid, who in (("1", "second.bsky.social"), ("2", "someone.bsky.social")):
        conn.execute("INSERT INTO bsky_submissions (submission_id, account_id, username, content_type) VALUES (?, ?, ?, 'repost')",
                     (sid, acct, who))
    conn.commit()
    assert others_posts.set_aside(conn, "bsky", acct, "mine.bsky.social") == 1
    assert _ids(conn, "bsky_submissions") == {"1"}


def test_the_names_in_it_are_masked_in_an_error_report(conn, monkeypatch):
    import techcentre
    acct = _account(conn, "tw")
    _tweet(conn, acct, "1", "mine", 100)
    _tweet(conn, acct, "2", "someone", 900)
    conn.execute("INSERT INTO platform_comments (platform, comment_id, submission_id, author) VALUES ('tw', 'c2', '2', 'Passer_By')")
    conn.commit()
    assert others_posts.set_aside(conn, "tw", acct, "mine") == 1
    monkeypatch.setattr(techcentre, "_names_cache", (0.0, frozenset(), ()))
    assert {"someone", "passer_by"} <= techcentre._other_people()[0]


# ── The Library pieces made from such posts (4.93.11) ───────────────────────────────

def _upload(conn, piece, platform, sid):
    conn.execute("INSERT INTO publications (content_type, story_name, platform, external_id, status) VALUES "
                 "('artwork', ?, ?, ?, 'posted')", (piece, platform, sid))


def test_a_piece_is_other_peoples_only_when_every_upload_is(conn):
    from database import masterpiece_queries as mq
    acct = _account(conn, "tw")
    _tweet(conn, acct, "1", "mine", 100)
    for sid in "234":
        _tweet(conn, acct, sid, "someone", 900)
    _upload(conn, "Mine", "tw", "1")
    _upload(conn, "Theirs", "tw", "2")
    _upload(conn, "Both", "tw", "3")
    mq.add_member(conn, "Both", "tw", "1")
    _upload(conn, "Linked", "tw", "4")
    mq.add_member(conn, "Linked", "tw", "4")
    _upload(conn, "Never_Posted", "tw", "")
    conn.commit()
    assert others_posts.works(conn) == set()                 # nothing is called someone else's before the check says so
    assert others_posts.set_aside(conn, "tw", acct, "mine") == 3
    assert others_posts.works(conn) == {"Theirs", "Linked"}


def test_the_library_marks_them_and_hides_none():
    from routes.submissions_api import assemble_works
    works = assemble_works(stories=[], artworks=[{"name": "Mine", "title": "Mine"}, {"name": "Theirs", "title": "Theirs"}],
                           pubs=[], acct_to_persona={}, personas={}, others={"Theirs"})["works"]
    assert {w["name"]: (w["from_others"], w["is_junk"]) for w in works} == {"Mine": (False, False), "Theirs": (True, False)}
