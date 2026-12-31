"""TWREPLYIMPORT: a bulk import from a timeline brings in the account's own pictures only.

An X quote never takes the quoted post's picture, a Bluesky link card's preview is not the post's picture, and a
Tumblr reblog is never offered for import. X replies and quotes stay on the Discovered list (one Import each) but
"Import all" leaves them out. Rows an older version stored that can still carry someone else's picture (a Bluesky
link preview, a Tumblr row written before reblogs were marked, an X post by another author) are held back the same
way. A direct import of a repost or a reblog is refused. Stand-in ids and names only.
"""
from __future__ import annotations

import httpx
import pytest

import config
from database import accounts as adb
from database.db import get_connection
from posting import artwork_importer
from routes import artwork_api
from routes.submissions_api import get_discovered_unlinked
from tests.test_video_import import PNG, archive, web  # noqa: F401

PIC = "https://pbs.twimg.com/media/OWN.jpg"


def _add(conn, table, sid, **extra):
    cols = {"submission_id": sid, "title": f"Post {sid}", "username": "inkwolf", "account_id": 1,
            "posted_at": "2026-12-01", "thumbnail_url": PIC, **extra}
    conn.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                 tuple(cols.values()))
    conn.commit()


@pytest.fixture
def rows():
    conn = get_connection()
    aid = adb.get_default_account_id(conn, "tw", create=True)
    config.save_settings({"tw_target_user": "@Inkwolf"})
    for sid, kind in (("901", "tweet"), ("902", "reply"), ("903", "quote"), ("904", "retweet")):
        _add(conn, "tw_submissions", sid, account_id=aid, content_type=kind, media_urls=f'["{PIC}"]')
    _add(conn, "tum_submissions", "951", content_type="photo")
    _add(conn, "tum_submissions", "952", content_type="reblog")
    yield conn
    conn.close()


def test_the_import_list_for_a_timeline(rows, monkeypatch):
    found = {(d["platform"], d["submission_id"]): d for d in get_discovered_unlinked(rows)}
    assert {k for k in found if k[0] in ("tw", "tum")} == {
        ("tw", "901"), ("tw", "902"), ("tw", "903"), ("tum", "951")}      # no retweet, no reblog
    assert sorted(k for k, d in found.items() if d.get("bulk") is False) == [("tw", "902"), ("tw", "903")]

    tried = []
    monkeypatch.setattr(artwork_importer, "import_artwork",
                        lambda p, s: tried.append((p, s)) or {"status": "imported", "name": s})
    res = artwork_api.import_all_for_platform("tw")
    assert tried == [("tw", "901")] and res["held_back"] == 2
    tried.clear()
    res = artwork_api.import_all_discovered_art()
    assert ("tw", "901") in tried and ("tum", "951") in tried
    assert not {("tw", "902"), ("tw", "903"), ("tw", "904"), ("tum", "952")} & set(tried)
    assert res["held_back"] == 2


LINK_ONLY, OWN_SKEET = "at://me/app.bsky.feed.post/2", "at://me/app.bsky.feed.post/1"
HELD = {("tw", "912"), ("bsky", LINK_ONLY), ("tum", "962")}
OWN = {("tw", "911"), ("bsky", OWN_SKEET), ("tum", "961")}


@pytest.fixture
def old_rows():
    """What an older version stored, next to an ordinary own post on each site."""
    conn = get_connection()
    aid = adb.get_default_account_id(conn, "tw", create=True)
    config.save_settings({"tw_target_user": "@Inkwolf"})
    _add(conn, "tw_submissions", "911", account_id=aid, username="inkwolf", content_type="tweet", media_urls=f'["{PIC}"]')
    _add(conn, "tw_submissions", "912", account_id=aid, username="SecondFur", content_type="tweet",
         media_urls=f'["{PIC}"]')                                          # a repost stored as the account's own
    _add(conn, "bsky_submissions", OWN_SKEET, media_urls=f'["{PIC}"]')
    _add(conn, "bsky_submissions", LINK_ONLY, media_urls="[]")            # its only picture: a link card's preview
    _add(conn, "tum_submissions", "961", content_type="photo")            # written by this version's poll
    _add(conn, "tum_submissions", "962", content_type="photo", updated_at="2026-01-01 00:00:00")   # maybe a reblog
    yield conn
    conn.close()


def test_rows_an_older_version_stored_are_held_back_not_hidden(old_rows, monkeypatch):
    found = {(d["platform"], d["submission_id"]): d for d in get_discovered_unlinked(old_rows)}
    assert HELD | OWN <= set(found)                                       # every one still listed, with its own Import
    assert {k for k in HELD | OWN if found[k].get("bulk") is False} == HELD

    tried = []
    monkeypatch.setattr(artwork_importer, "import_artwork",
                        lambda p, s: tried.append((p, s)) or {"status": "imported", "name": s})
    res = artwork_api.import_all_discovered_art()
    assert OWN <= set(tried) and not HELD & set(tried) and res["held_back"] == 3
    for plat in ("tw", "bsky", "tum"):
        tried.clear()
        res = artwork_api.import_all_for_platform(plat)
        assert set(tried) == {k for k in OWN if k[0] == plat} and res["held_back"] == 1


def test_a_direct_import_refuses_a_repost_but_takes_a_reply(archive, web):  # noqa: F811
    conn = get_connection()
    _add(conn, "tw_submissions", "921", content_type="retweet", media_urls=f'["{PIC}"]')
    _add(conn, "tum_submissions", "971", content_type="reblog")
    _add(conn, "tw_submissions", "922", content_type="reply", media_urls=f'["{PIC}"]')
    conn.close()
    for plat, sid in (("tw", "921"), ("tum", "971")):
        with pytest.raises(ValueError, match="someone else's post"):
            artwork_importer.import_artwork(plat, sid)
    web[PIC] = httpx.Response(200, headers={"content-type": "image/png"}, content=PNG)
    assert artwork_importer.import_artwork("tw", "922")["status"] == "imported"


def test_parsers_keep_only_the_posts_own_pictures():
    from clients.bsky.client import BskyClient
    from clients.tum.client import TumClient
    card = {"uri": "at://x/app.bsky.feed.post/5", "record": {"text": "look"}, "author": {"handle": "me"},
            "embed": {"$type": "app.bsky.embed.external#view",
                      "external": {"uri": "https://example.com/a", "thumb": "https://cdn.bsky.app/card.jpg"}}}
    d = BskyClient("me", "pw")._parse_post(card)
    assert d["thumbnail_url"] == "" and d["media_urls"] == []

    tum = TumClient(api_key="k", blog="staff")
    photo = {"id_string": "7", "type": "photo", "blog_name": "staff",
             "photos": [{"original_size": {"url": "https://64.media.tumblr.com/x.jpg"}}]}
    assert tum._parse_post(photo)["content_type"] == "photo"
    for marker in ("reblogged_from_id", "reblogged_root_id"):
        assert tum._parse_post({**photo, marker: "123"})["content_type"] == "reblog"
