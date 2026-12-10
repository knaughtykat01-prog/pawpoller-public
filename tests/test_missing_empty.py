"""MISSINGEMPTY (4.93.4): a failed read is not an empty answer.

- Numbers: a failed read keeps the stored numbers. Zeros written on a failed read showed as a drop to 0, and the next
  good poll announced every like as new. Bluesky, Wattpad and Itaku skip the work, as AO3, FA and Weasyl already did.
  Threads and Instagram keep the post but not its numbers, because some posts have no insights at all.
- Comments and faves: a failed fetch is tried again on the next poll. The snapshot has already moved past the count
  rise that gates the fetch, so before, the comments waited for the next rise.
- Facebook: a malformed answer stops the check. Read as the end of the list, it flagged every unseen post as deleted.
- Listings: a failed first page stops the check. Read as an empty gallery, the poll logged "No ... found" as a success.
"""
import asyncio

import httpx
import pytest

import config
import polling.ig_poller as igp
import polling.poller as ibp
import polling.thr_poller as tp
from clients.ao3.client import AO3Client
from clients.bsky.client import BskyClient
from clients.da.client import DAClient
from clients.e621.client import E621Client
from clients.fa.client import FAClient
from clients.fb.client import FbClient, FbError
from clients.fbr.client import FurbooruClient
from clients.fn.client import FnClient
from clients.ib.client import InkbunnyClient
from clients.ib.models import SubmissionDetail
from clients.ig.client import IgClient
from clients.ik.client import IKClient
from clients.mast.client import MastClient
from clients.pix.client import PixClient
from clients.r34.client import Rule34Client
from clients.sc.client import ScClient
from clients.sf.client import SoFurryClient, SoFurryError
from clients.sqw.client import SquidgeWorldClient
from clients.thr.client import ThrClient
from clients.tum.client import TumClient
from clients.wp.client import WPClient
from database import ig_queries, queries, thr_queries
from database.db import get_connection


def _answering(client, answer):
    async def _get_json(url, params=None):
        got = answer(url) if callable(answer) else answer
        if isinstance(got, Exception):
            raise got
        return got
    client._get_json = _get_json
    return client


URIS = ["at://did:plc:sample/app.bsky.feed.post/1", "at://did:plc:sample/app.bsky.feed.post/2"]


@pytest.mark.parametrize("answer", [None, {}, RuntimeError("timed out")])
def test_bluesky_a_failed_batch_is_skipped(answer):
    c = _answering(BskyClient(identifier="sample.bsky.social", app_password="x"), answer)
    assert asyncio.run(c.get_post_details_batch([{"post_uri": u} for u in URIS])) == []


def test_bluesky_a_post_missing_from_the_answer_is_skipped():
    post = {"uri": URIS[1], "author": {"handle": "sample.bsky.social"}, "record": {"text": "Sample words"},
            "likeCount": 7}
    c = _answering(BskyClient(identifier="sample.bsky.social", app_password="x"), {"posts": [post]})
    got = asyncio.run(c.get_post_details_batch([{"post_uri": u} for u in URIS]))
    assert [(d["post_uri"], d["likes"]) for d in got] == [(URIS[1], 7)]


def test_wattpad_a_story_that_cannot_be_read_is_skipped(monkeypatch):
    monkeypatch.setattr(config, "WP_REQUEST_DELAY_SECONDS", 0)
    c = _answering(WPClient("Inkwolf"), None)
    assert asyncio.run(c.get_story_details_batch([1, 2])) == []


def test_itaku_a_piece_that_cannot_be_read_is_skipped(monkeypatch):
    monkeypatch.setattr(config, "IK_REQUEST_DELAY_SECONDS", 0)
    c = _answering(IKClient("Inkwolf"), None)
    items = [{"content_id": 1, "content_type": "image"}, {"content_id": 2, "content_type": "post"}]
    assert asyncio.run(c.get_content_details_batch(items)) == []


def test_threads_failed_insights_are_unknown_not_zero(monkeypatch):
    monkeypatch.setattr(config, "THR_REQUEST_DELAY_SECONDS", 0)
    good = {"data": [{"name": "likes", "total_value": {"value": 4}}]}
    c = _answering(ThrClient(access_token="t"), lambda url: good if url.split("/")[-2] == "1" else None)
    assert asyncio.run(c._get_insights("2")) is None
    got = asyncio.run(c.get_post_details_batch([{"post_uri": "1", "post": {"id": "1"}},
                                                {"post_uri": "2", "post": {"id": "2"}}]))
    assert [(d["post_uri"], d["likes"], d["stats_unknown"]) for d in got] == [("1", 4, False), ("2", 0, True)]


class _Threads(ThrClient):
    likes: int | None = 10                  # None: the insights read fails

    async def validate_session(self):
        return "sample"

    async def get_all_post_uris(self):
        return [{"post_uri": "77", "post": {"id": "77", "text": "Sample words", "media_type": "TEXT_POST"}}]

    async def _get_json(self, url, params=None):
        return None if self.likes is None else {"data": [{"name": "likes", "total_value": {"value": self.likes}}]}


def test_threads_poll_keeps_stored_numbers_when_insights_fail(monkeypatch):
    monkeypatch.setattr(config, "THR_REQUEST_DELAY_SECONDS", 0)
    client = _Threads(access_token="t", user_id="42")
    monkeypatch.setattr(tp, "_get_or_create_client", lambda *a, **k: client)
    told = []
    monkeypatch.setattr(tp.notifications, "activity_item", lambda *a, **k: told.append(k) or {})

    def poll(likes):
        client.likes = likes
        asyncio.run(tp.run_thr_poll_cycle())
        conn = get_connection()
        try:
            return thr_queries.get_thr_submission(conn, "77")["likes"], len(thr_queries.get_thr_snapshots(conn, "77"))
        finally:
            conn.close()

    assert poll(10) == (10, 1)
    assert poll(None) == (10, 1) and told == []         # kept, no snapshot, no notice (it was 0, then "10 new")
    assert poll(12) == (12, 2) and told[-1]["likes"] == 2


class _Instagram(IgClient):
    views: int | None = 300                 # None: the insights read fails

    async def validate_session(self):
        return "sample"

    async def get_all_post_uris(self):
        return [{"post_uri": "88", "post": {"id": "88", "caption": "Sample words", "like_count": 5}}]

    async def _get_json(self, url, params=None):
        return None if self.views is None else {"data": [{"name": "views", "values": [{"value": self.views}]}]}


def test_instagram_poll_keeps_stored_views_when_insights_fail(monkeypatch):
    monkeypatch.setattr(config, "IG_REQUEST_DELAY_SECONDS", 0)
    client = _Instagram(access_token="t", user_id="42")
    monkeypatch.setattr(igp, "_get_or_create_client", lambda *a, **k: client)

    def poll(views):
        client.views = views
        asyncio.run(igp.run_ig_poll_cycle())
        conn = get_connection()
        try:
            row = ig_queries.get_ig_submission(conn, "88")
            return row["views"], row["likes"]
        finally:
            conn.close()

    assert poll(300) == (300, 5)
    assert poll(None) == (300, 5)                       # was (0, 5): views dropped to 0 and back


# ── comments and faves: a failed fetch is tried again ────────────────

class _Inkbunny:
    fail = True
    calls: list = []

    def __init__(self, **kw):
        self.username, self.user_id, self.sid = "SecondFur", 0, "s"

    async def ensure_session(self, sid):
        return "s"

    async def search_user_submissions(self):
        return [{"submission_id": 501}]

    async def get_submission_details(self, ids):
        return [SubmissionDetail(submission_id="501", favorites_count="1")]

    async def get_faving_users(self, sid):
        _Inkbunny.calls.append(sid)
        if _Inkbunny.fail:
            raise RuntimeError("IB: faving users for 501 could not be read")
        return [{"user_id": 9, "username": "ThirdFur"}]

    def __getattr__(self, name):            # the rest of the poll (watchers, close, ...) answers nothing
        async def _nothing(*a, **k):
            return None
        return _nothing


def test_inkbunny_tries_a_failed_fave_fetch_again_on_the_next_poll(monkeypatch):
    monkeypatch.setattr(config, "FAVE_REQUEST_DELAY_SECONDS", 0)
    monkeypatch.setattr(ibp, "InkbunnyClient", _Inkbunny)
    monkeypatch.setattr(ibp, "_refetch", set())
    monkeypatch.setattr(_Inkbunny, "calls", [])

    def poll(fail):
        _Inkbunny.fail = fail
        asyncio.run(ibp.run_poll_cycle())

    poll(True)                              # the count rose from nothing, and the fetch failed
    poll(False)                             # no rise this time, but the failed fetch is tried again
    poll(False)                             # done: no rise, no fetch
    assert _Inkbunny.calls == [501, 501]
    conn = get_connection()
    try:
        assert [u["username"] for u in queries.get_faving_users(conn, 501)] == ["ThirdFur"]
    finally:
        conn.close()


def _answer(status=200, **kw):
    return httpx.Response(status, request=httpx.Request("GET", "https://example.invalid/"), **kw)


def test_fa_comments_error_object_raises():
    c = _bare(FAClient, username="Inkwolf")
    c._get_with_retry = _returning(_answer(json={"error": "down"}))
    with pytest.raises(RuntimeError, match="could not be read"):
        asyncio.run(c.get_submission_comments(1))


def test_inkbunny_faving_users_error_raises():
    c = _bare(InkbunnyClient, sid="s", _http=type("H", (), {"post": staticmethod(_returning(_answer(json={"error_code": 2})))})())
    with pytest.raises(RuntimeError, match="could not be read"):
        asyncio.run(c.get_faving_users(1))


# ── Facebook: a malformed answer is not the end of the list ──────────

@pytest.mark.parametrize("body", [{}, {"error_free": True}, {"data": None}])
def test_facebook_malformed_listing_raises(body):
    c = FbClient("t", "1")
    c._call = _returning(body)
    with pytest.raises(FbError):
        asyncio.run(c.list_posts())


def test_facebook_real_last_page_still_ends():
    c = FbClient("t", "1")
    c._call = _returning({"data": [], "paging": {"cursors": {"after": "x"}}})
    assert asyncio.run(c.list_posts()) == ([], "")


# ── listings: a failed first page is not an empty gallery ────────────

def _bare(cls, **attrs):
    c = cls.__new__(cls)
    for k, v in attrs.items():
        setattr(c, k, v)
    return c


def _returning(value):
    async def _f(*a, **k):
        return value
    return _f


async def _sf_down(*a, **k):
    raise SoFurryError("SoFurry answered HTTP 500", status=500)


def _listers(answer):
    """(site, coroutine factory) for each lister, with its page read answering `answer`."""
    read = _returning(answer)
    yes = _returning(True)
    return [
        ("ao3", lambda: _bare(AO3Client, target_user="Inkwolf", ensure_logged_in=yes,
                              _get_page=read).get_all_work_ids()),
        ("sqw", lambda: _bare(SquidgeWorldClient, target_user="Inkwolf", ensure_logged_in=yes,
                              _get_page=read).get_all_work_ids()),
        ("bsky", lambda: _bare(BskyClient, _did="did:plc:sample", _handle="sample", ensure_logged_in=yes,
                               _get_json=read).get_all_post_uris()),
        ("da", lambda: _bare(DAClient, target_user="Inkwolf", _get_page=read)._scrape_gallery_ids()),
        ("fbr", lambda: _bare(FurbooruClient, username="Inkwolf", _get_json=read).get_all_post_uris()),
        ("ig", lambda: _bare(IgClient, user_id="1", _username="sample", ensure_logged_in=yes, _get_json=read).get_all_post_uris()),
        ("mast", lambda: _bare(MastClient, _account_id="1", _handle="sample", ensure_logged_in=yes,
                               _get_json=read).get_all_post_uris()),
        ("pix", lambda: _bare(PixClient, user_id="1", _get_json=read)._fetch_works("illust")),
        ("sc", lambda: _bare(ScClient, _get_json=read).get_my_tracks()),
        ("thr", lambda: _bare(ThrClient, user_id="1", _username="sample", ensure_logged_in=yes, _get_json=read).get_all_post_uris()),
        ("tum", lambda: _bare(TumClient, blog="sample", _blog_name="sample", api_key="k", ensure_logged_in=yes,
                              _get_json=read).get_all_post_uris()),
        ("wp", lambda: _bare(WPClient, target_user="Inkwolf", _get_json=read).get_all_story_ids()),
        ("e621", lambda: _bare(E621Client, username="Inkwolf", _get_json=read).get_all_post_uris()),
        ("r34", lambda: _bare(Rule34Client, username="Inkwolf", _posts=read).get_all_post_uris()),
        ("fn", lambda: _bare(FnClient, get_characters=_returning([{"name": "Sample"}]),
                             _get=read).get_all_post_uris()),
    ]


@pytest.mark.parametrize("site", [s for s, _ in _listers(None)])
def test_a_failed_first_page_stops_the_check(site, monkeypatch):
    monkeypatch.setattr(config, "IG_REQUEST_DELAY_SECONDS", 0)
    make = dict(_listers(None))[site]
    with pytest.raises(RuntimeError, match="could not be read"):
        asyncio.run(make())


def test_fa_gallery_error_object_stops_the_check():
    c = _bare(FAClient, username="Inkwolf", _get_with_retry=_returning(_answer(json={"error": "down"})))
    with pytest.raises(RuntimeError, match="could not be read"):
        asyncio.run(c.get_gallery_page(1))


def test_sofurry_failed_first_page_stops_the_check():
    c = _bare(SoFurryClient, display_name="Inkwolf", _require_token=_returning(None),
              _api=type("A", (), {"get": staticmethod(_sf_down)})())
    with pytest.raises(SoFurryError):
        asyncio.run(c.get_all_gallery_ids())


@pytest.mark.parametrize("site,answer", [
    ("mast", []), ("tum", {"response": {"posts": []}}), ("wp", {"stories": []}), ("sc", {"collection": []}),
    ("bsky", {"feed": []}), ("thr", {"data": []}), ("pix", {"illusts": []}), ("ig", {"data": []}),
])
def test_an_empty_account_is_still_empty(site, answer):
    assert asyncio.run(dict(_listers(answer))[site]()) == []
