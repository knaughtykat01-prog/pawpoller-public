"""LOSTANSWER (spec 142): a site that took a post and never answered is never sent it again by itself.

Every client whose request makes a post is asked twice: once the line drops after the request left (it may be there),
once it could not be reached at all (nothing was sent, so a retry is safe).
"""
from __future__ import annotations

import asyncio

import httpx
import pytest

import config
from clients.otw_forms import MaybeCreated, Refused, create_once
from database import posting_queries, posts_queries
from database.db import get_connection
from posting import activity, manager, scheduler
from posting.platforms.base import StoryUploadPackage
from tests.test_posting_outcomes import _piece, archive  # noqa: F401

FA_FORM = '<form id="myform" method="post" action="{}"><input type="hidden" name="key" value="k"></form><a href="/logout/">x</a>'
OTW_FORM = ('<a>Log Out</a><form action="/works"><input name="authenticity_token" value="t">'
            '<input value="9" name="work[author_attributes][ids][]"></form>')
JOURNAL = '<form id="journal-form" action="/controls/journal/"><input name="key" value="k"></form><a href="/logout/">x</a>'
# what the requests before the one that makes the post are answered with
ANSWER = {"id": "1", "accessJwt": "a", "refreshJwt": "r", "did": "did:plc:x", "handle": "u.test", "access_token": "t", "status_code": "FINISHED",
          "status": "FINISHED", "username": "u", "user_id": "1", "project_id": "1", "success": "saved", "edit_url": "https://www.newgrounds.com/projects/art/1",
          "expires_in": 9999, "can_publish": True, "linked_icon": "i", "ok": True, "result": {}, "url": "https://example.test/1"}


def _sites(pic):
    """site → (part of the address that makes the post, what calls it)"""
    from clients.ao3.client import AO3Client
    from clients.bsky.client import BskyClient
    from clients.da.client import DAClient
    from clients.e621.client import E621Client
    from clients.fa.client import FAClient
    from clients.fb.client import FbClient
    from clients.fbr.client import FurbooruClient
    from clients.fn.client import FnClient
    from clients.ib.client import InkbunnyClient
    from clients.ig.client import IgClient
    from clients.ik.client import IKClient
    from clients.mast.client import MastClient
    from clients.ng.client import NgClient
    from clients.sc.client import ScClient
    from clients.sf.client import SoFurryClient
    from clients.sqw.client import SquidgeWorldClient
    from clients.tg.client import TgClient
    from clients.thr.client import ThrClient
    from clients.tum.writer import TumWriter
    from clients.tw.client import TWClient
    from clients.weasyl.client import WeasylClient
    from clients.yt.client import YtClient

    def ib():
        c = InkbunnyClient("u", "p")
        c.sid = "s"
        return c.upload_submission(pic)

    def tw():
        c = TWClient("a", "c", "u")

        async def headers(*_a):
            return {}
        c._write_headers = headers
        return c.create_tweet("hi")

    def otw(cls):
        c = cls("u", "p", "u")
        c._logged_in = True
        return c.create_work(title="t", content="<p>x</p>")
    return {
        "ao3": ("archiveofourown.org/works", lambda: otw(AO3Client)),
        "sqw": ("squidgeworld.org/works", lambda: otw(SquidgeWorldClient)),
        "sf": ("/v1/submission", lambda: SoFurryClient("k").create_submission(pic, title="t")),
        "sf finish": ("/v1/submission/1", lambda: SoFurryClient("k").create_submission(pic, title="t")),
        "ib": ("api_upload.php", ib),
        "ws": ("/submit/visual", lambda: WeasylClient("k").submit_visual(pic, title="t")),
        "ws story": ("/submit/literary", lambda: WeasylClient("k").submit_literary(pic, title="t")),
        "ws journal": ("/submit/journal", lambda: WeasylClient("k").submit_journal("t", "b")),
        "fa": ("/submit/finalize", lambda: FAClient("u", "a", "b").submit_visual(pic, title="t")),
        "fa story": ("/submit/finalize", lambda: FAClient("u", "a", "b").submit_story(pic, title="t")),
        "fa journal": ("/controls/journal", lambda: FAClient("u", "a", "b").submit_journal("t", "b")),
        "da": ("/stash/publish", lambda: DAClient("c", "u").oauth_stash_publish(1, access_token="t")),
        "da story": ("/literature/create", lambda: DAClient("c", "u").oauth_create_literature(title="t", body="b", access_token="t")),
        "bsky": ("createRecord", lambda: BskyClient("u.test", "p").create_post("hi")),
        "mast": ("/api/v1/statuses", lambda: MastClient("https://m.example", "t").create_status("hi")),
        "thr": ("threads_publish", lambda: ThrClient("t", "1").create_thread("hi")),
        "thr picture": ("threads_publish", lambda: ThrClient("t", "1").create_media_post("hi", [{"kind": "image", "url": "https://x.test/a.png"}])),
        "tw": ("CreateTweet", tw),
        "ig": ("media_publish", lambda: IgClient("t", "1").create_post("hi", ["https://x.test/a.jpg"])),
        "fb": ("/feed", lambda: FbClient("t", "1").post_text("hi")),
        "fb picture": ("/photos", lambda: FbClient("t", "1").post_photos([pic], "hi")),
        "tum": ("/posts", lambda: TumWriter("b", access_token="t").create_post([{"type": "text", "text": "hi"}])),
        "tg": ("sendMessage", lambda: TgClient("t", "@c").create_post("hi")),
        "tg picture": ("sendPhoto", lambda: TgClient("t", "@c").create_post("hi", [pic])),
        "e621": ("uploads.json", lambda: E621Client("u", "k").upload_post(tag_string="a", rating="s", file_path=pic)),
        "fbr": ("/json/images", lambda: FurbooruClient("u", "k").upload_image(file_path=pic, tag_input="a, b, safe")),
        "fn": ("/upload", lambda: FnClient("u", "p", "t", "r").upload_artwork(character="c", file_path=pic, title="t")),
        "ik": ("/galleries/images/", lambda: IKClient("u").upload_image(pic, title="t", tags=["a"] * 5, token="t")),
        "ik post": ("/posts/", lambda: IKClient("u").create_post(title="t", content="b", token="t")),
        "ng": ("/publish", lambda: NgClient("u", "c").submit_project("art", file_path=pic, title="t", tags=["a"])),
        "sc": ("/tracks", lambda: ScClient("i", "s", "t", "r", 9e12).upload_track(file_path=pic, title="t")),
        "yt": ("/session", lambda: YtClient("i", "s", "t", "r", 9e12).upload_video(file_path=pic, title="t")),
    }


def _net(monkeypatch, makes, error):
    """No request leaves. The one that makes the post fails with *error*, or is answered with it when it is text; → the
    times it was sent."""
    sent = []

    async def send(self, request, **_k):
        url = str(request.url)
        if makes in url and request.method in ("POST", "PUT") and not url.endswith("/content"):
            sent.append(url)
            if isinstance(error, str):
                return httpx.Response(200, request=request, text=error)
            raise error("gone", request=request)
        if url.endswith("/works/new"):
            return httpx.Response(200, request=request, text=OTW_FORM)
        if "furaffinity" in url:
            return httpx.Response(200, request=request, text=JOURNAL if "journal" in url else FA_FORM.format(
                "/submit/finalize/" if request.method == "POST" else "/submit/upload/"))
        if "newgrounds" in url and request.method == "GET":
            return httpx.Response(200, request=request, text='{"uek":"k"}')
        return httpx.Response(200, request=request, json=ANSWER, headers={"location": "https://yt.test/session"})

    async def quiet(*_a, **_k):
        return None
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(asyncio, "sleep", quiet)
    return sent


def test_a_lost_answer_is_unconfirmed_on_every_site_and_an_unsent_request_is_not(tmp_path, monkeypatch):
    pic = tmp_path / "pic.png"
    pic.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 2048)
    wrong = []
    for site, (makes, call) in _sites(str(pic)).items():
        cases = [(httpx.ReadTimeout, True), (httpx.RemoteProtocolError, True), (httpx.ConnectError, False)]
        # these answer with a page, and it holds their reason; SoFurry's last request makes no new id
        if site.split()[0] not in ("ws", "fa", "ng") and site != "sf finish":
            cases += [('{"ok": true, "result": {}}', True), ("<html>", True)]       # taken, and no id we can use
        for error, lost in cases:
            with monkeypatch.context() as m:
                sent = _net(m, makes, error)
                try:
                    got = asyncio.run(call())
                except Exception as e:
                    got = e
            if len(sent) != 1 or isinstance(got, MaybeCreated) is not lost:
                wrong.append((site, getattr(error, "__name__", error), len(sent), repr(got)[:140]))
    assert not wrong, "\n".join(map(str, wrong))


@pytest.mark.parametrize("words,lost", [("Connection timed out after 1502 milliseconds", False),
                                        ("Resolving timed out after 1502 milliseconds", False),
                                        ("Operation timed out after 1502 milliseconds with 0 bytes received", True)])
def test_curl_says_only_in_words_that_it_never_connected(words, lost):
    async def sending():
        raise httpx.TimeoutException(f"Failed to perform, curl: (28) {words}. See https://curl.se/")
    with pytest.raises(MaybeCreated if lost else httpx.TimeoutException):
        asyncio.run(create_once("AO3", sending()))


def test_every_poster_passes_it_on(tmp_path, monkeypatch):
    async def lost(*_a, **_k):
        raise MaybeCreated("The site")

    def lost_now(*_a, **_k):
        raise MaybeCreated("The site")
    pic = tmp_path / "pic.png"
    pic.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    wrong = []
    for site in ("ib", "ws", "fa", "da", "bsky", "tw", "e621", "fbr", "fn", "ik", "ng", "sc", "yt", "tg", "thr", "tum", "fb", "ig", "ao3", "sqw", "sf"):
        poster = manager._get_poster(site)
        for name in ("_ensure_client", "_writer", "_wrong_session", "_resolve_creds"):
            if hasattr(poster, name) and not (site == "tw" and name == "_resolve_creds"):
                is_async = asyncio.iscoroutinefunction(getattr(poster, name))
                monkeypatch.setattr(poster, name, lost if is_async else lost_now)
        if site == "tw":
            monkeypatch.setattr(poster, "_creds", lambda: ("a", "c", "u"))
        got = asyncio.run(poster.post(StoryUploadPackage(story_name="n", chapter_index=0, chapter_title="", platform=site, title="t", description="d", tags=["wolf", "male", "solo", "safe", "art"], rating="general",
                                                         file_path=str(pic), file_type="png")))
        if got.success or not got.unconfirmed:
            wrong.append((site, got.error))
    assert not wrong, wrong


@pytest.mark.parametrize("site", ["ao3", "sqw", "bsky", "ws", "ws journal", "fa", "fa journal"])
@pytest.mark.parametrize("status", [429, 502, 503, 525])
def test_a_post_that_was_taken_is_never_sent_again_when_the_next_page_fails(site, status, tmp_path, monkeypatch):
    """The site takes it and sends us on to its page, and that page doesn't come (AO3's limit counts it too)."""
    import clients.ao3.client as ao3
    pic = tmp_path / "pic.png"
    pic.write_bytes(b"0")
    makes, call = _sites(str(pic))[site]
    _net(monkeypatch, "nothing", "")
    real, sent = httpx.AsyncClient.send, []

    async def send(self, request, **k):
        if makes in str(request.url) and request.method == "POST":
            sent.append(1)
            page = {"ws": "/submissions/123", "fa": "/view/123/?upload-successful", "bsky": "/x"}.get(
                site, "/journal/123" if "journal" in site else "/works/123")
            to = httpx.Request("GET", f"https://{request.url.host}{page}")
            return httpx.Response(status, request=to, text="busy", history=[httpx.Response(302, request=request)])
        return await real(self, request, **k)
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(ao3, "_ao3_backoff_until_ts", 0)
    monkeypatch.setattr(ao3, "_record_throttle", lambda *_a: None)
    try:
        got = asyncio.run(call())
    except MaybeCreated as e:
        got = e
    assert len(sent) == 1
    if site == "bsky":
        assert isinstance(got, MaybeCreated)
    else:
        assert "123" in str(got)                  # its address says it was made


def test_deviantart_sends_the_file_again_when_its_words_changed(monkeypatch, tmp_path):
    """Sta.sh keeps the first try's title and description, so carrying on would publish the old ones."""
    pic = tmp_path / "p.png"
    pic.write_bytes(b"0")
    client = _TwoSteps([RuntimeError("503"), RuntimeError("503"), None])
    poster = manager._get_poster("da")

    async def ready():
        return client, "t"
    monkeypatch.setattr(poster, "_ensure_client", ready)

    def go(begun, title="A", data=b"0"):
        pic.write_bytes(data)
        return asyncio.run(poster.post(StoryUploadPackage(
            story_name="n", chapter_index=0, chapter_title="", platform="da", title=title, description="d", tags=["a"],
            rating="general", file_path=str(pic), file_type="png", begun=begun)))
    first = go("").external_id
    assert go(first).external_id == first and client.sent == 1      # nothing changed: the same file is finished
    assert go(first, title="B").success and client.sent == 2
    client.answers = [None]
    go(first, data=b"watermarked")
    assert client.sent == 3


class _TwoSteps:
    """Inkbunny and DeviantArt: a file is sent, then a second request makes the post public."""

    def __init__(self, answers):
        self.sent, self.finished, self.answers = 0, [], answers

    async def upload_submission(self, *_a, **_k):
        self.sent += 1
        return 77

    async def oauth_stash_submit(self, *_a, **_k):
        self.sent += 1
        return {"itemid": 77}

    async def _finish(self, sid):
        self.finished.append(str(sid))
        a = self.answers.pop(0)
        if a:
            raise a
        return {"url": "https://example.test/9", "deviationid": "9", "submission_id": "9"}

    async def edit_submission(self, sid, **_k):
        return await self._finish(sid)

    async def oauth_stash_publish(self, sid, **_k):
        return await self._finish(sid)


@pytest.mark.parametrize("site", ["ib", "da"])
def test_a_second_try_finishes_the_post_the_first_began(site, monkeypatch, archive):  # noqa: F811
    art = _piece()
    client = _TwoSteps([RuntimeError("503"), Refused("no"), RuntimeError("503"), None])
    poster = manager._get_poster(site)

    async def ready():
        return client if site == "ib" else (client, "t")
    monkeypatch.setattr(poster, "_ensure_client", ready)
    monkeypatch.setattr(poster, "validate", lambda p: [])
    monkeypatch.setattr(manager, "_get_poster", lambda *_a, **_k: poster)
    monkeypatch.setattr(manager, "_schedule_retry", lambda *_a, **_k: True)

    def go():
        return asyncio.run(manager.post_artwork(art, [site]))[0]
    assert not go().get("unconfirmed")
    got = go()                                              # the site won't finish it: say so, and never by itself again
    assert client.sent == 1 and got["unconfirmed"] and "before you post it again" in got["error"]
    go()                                                    # the person posts it again: a new one
    assert client.sent == 2
    assert go()["success"] and client.sent == 2 and client.finished == ["77"] * 4


def test_an_expired_inkbunny_session_keeps_the_upload(monkeypatch):
    from clients.ib.client import InkbunnyClient
    for code, words, refused in ((2, "Invalid Session ID", False), (999, "No permission", True)):
        async def send(self, request, **_k):
            return httpx.Response(200, request=request, json={"error_code": code, "error_message": words})  # noqa: B023
        monkeypatch.setattr(httpx.AsyncClient, "send", send)
        client = InkbunnyClient("u", "p")
        client.sid = "s"
        with pytest.raises(RuntimeError) as e:
            asyncio.run(client.edit_submission(77, title="t"))
        assert isinstance(e.value, Refused) is refused, words


def test_a_lost_thread_part_says_so(monkeypatch):
    from posting import post_publisher

    class Client:
        async def create_post(self, *_a, **_k):
            raise MaybeCreated("Bluesky")

        async def close(self):
            pass
    monkeypatch.setattr("clients.bsky.client.BskyClient", lambda *_a, **_k: Client())
    monkeypatch.setattr(post_publisher, "_resolve_creds", lambda *_a: (1, {}))
    (part,) = asyncio.run(post_publisher._publish_thread_parts(
        [{"post_id": 2, "body": "b"}, {"post_id": 3, "body": "c"}], "bsky", 1, {}, {"_refs": {"uri": "u", "cid": "c"}}))
    assert part["unconfirmed"] and not part["success"] and "Look on Bluesky" in part["error"]


def test_a_short_post_with_a_lost_answer_is_sent_once(monkeypatch, archive):  # noqa: F811
    sends = []

    class Client:
        async def create_post(self, *_a, **_k):
            sends.append(1)
            raise MaybeCreated("Bluesky")

        def __getattr__(self, _n):
            async def ok(*_a, **_k):
                return True
            return ok
    monkeypatch.setattr("clients.bsky.client.BskyClient", lambda *_a, **_k: Client())
    monkeypatch.setattr(config, "get_settings", lambda: {"bsky_identifier": "u.test", "bsky_app_password": "p"})
    conn = get_connection()
    try:
        pid = posts_queries.create_post(conn, rating="general", body="hi", now="2026-01-01 00:00:00")
        qid = posting_queries.add_to_queue(conn, str(pid), 0, "bsky", content_type="post")
        row = conn.execute("SELECT * FROM posting_queue WHERE queue_id = ?", (qid,)).fetchone()
    finally:
        conn.close()
    asyncio.run(scheduler._process_queue_item_core(row))
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM posting_queue WHERE queue_id = ?", (qid,)).fetchone()
    finally:
        conn.close()
    assert (len(sends), row["status"]) == (1, "failed") and row["last_error"].startswith("unconfirmed:"), dict(row)
    logged = _log()
    assert [(r["status"], r["platform"]) for r in logged] == [("unconfirmed", "bsky")]


def _log():
    conn = get_connection()
    try:
        return conn.execute("SELECT status, platform FROM posting_log").fetchall()
    finally:
        conn.close()


def test_retry_in_the_tray_is_refused_for_a_lost_answer(monkeypatch, archive):  # noqa: F811
    async def lost(*_a, **_k):
        raise MaybeCreated("Weasyl")
    art = _piece()
    poster = manager._get_poster("ws")
    monkeypatch.setattr(poster, "_ensure_client", lost)
    monkeypatch.setattr(poster, "validate", lambda p: [])
    monkeypatch.setattr(manager, "_get_poster", lambda *_a, **_k: poster)

    async def go():
        async def run(_site="ws"):
            return await manager.post_artwork(art, ["ws"])
        jid = activity.start("publish", art, ["ws"], retry=run)
        await activity.run_in_job(jid, run)
        job = next(j for j in activity.snapshot() if j["id"] == jid)
        return job["lines"][0], await activity.retry(jid, "ws")
    line, again = asyncio.run(go())
    assert line["state"] == "failed" and "Look on Weasyl" in line["error"]
    assert not again


def test_a_story_that_may_be_there_is_left_out_of_a_run(archive):  # noqa: F811
    from database import posting_queries as pq
    from routes import editor_api
    conn = get_connection()
    try:
        for ch, statuses in ((1, ["unconfirmed"]), (2, ["unconfirmed", "failed"]), (3, ["failed"]), (4, ["failed", "unconfirmed"])):
            for st in statuses:
                pq.log_posting_action(conn, "fa", "Sample_Story", ch, action="post", status=st, account_id=3)
            pq.upsert_publication(conn, "Sample_Story", ch, "fa", account_id=3, status="failed")
        pq.log_posting_action(conn, "ws", "Sample_Story", 1, action="post", status="unconfirmed", account_id=3)  # record removed
        assert pq.maybe_there(conn, "Sample_Story") == {(1, "fa"), (4, "fa")}
        assert editor_api._already_there(conn, "Sample_Story", ["fa"]) == {(1, "fa"): "may be there", (4, "fa"): "may be there"}
    finally:
        conn.close()
