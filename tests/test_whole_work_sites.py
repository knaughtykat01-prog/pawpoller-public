"""TGAO3DUP: a post with no chapters named sends AO3, SquidgeWorld and SoFurry the whole work once.

Those sites post a whole work in one go (their poster creates every chapter itself). Telegram's /upload and the
API's post with no `chapters` asked the shared loop for "all chapters", which ran the poster once per chapter: a
2-chapter story became two copies of the work. Per-chapter sites still get one post per chapter.
"""
import asyncio

import pytest
from fastapi import HTTPException

import config
from database import posting_queries
from database.db import get_connection, init_db
from posting import manager
from posting.platforms.base import PostResult


class _StubPoster:
    requires_mode = "any"

    def __init__(self, code):
        self.platform_id = code
        self.posted = []

    def validate(self, package):
        return []

    async def post(self, package):
        self.posted.append(package.chapter_index)
        n = len(self.posted)
        return PostResult(success=True, external_id=f"{self.platform_id}{n}",
                          external_url=f"https://example.org/{self.platform_id}/{n}")

    async def _rate_limit(self):
        pass


@pytest.fixture(autouse=True)
def clean_db():
    init_db()
    conn = get_connection()
    for t in ("posting_log", "posting_queue", "publications"):
        conn.execute(f"DELETE FROM {t}")
    conn.commit()
    conn.close()


@pytest.fixture
def stubs(story_archive, monkeypatch):
    config.save_settings({"posting_story_archive_path": str(story_archive)})
    made = {}
    monkeypatch.setattr(manager, "_get_poster",
                        lambda plat, acct=None: made.setdefault(plat, _StubPoster(plat)))
    return made


@pytest.mark.asyncio
async def test_no_chapters_named_posts_a_whole_work_site_once(stubs):
    results = await manager.post_story("Test_Story", ["ao3", "sqw", "sf", "ib"])   # Test_Story has 2 chapters
    for code in ("ao3", "sqw", "sf"):
        assert stubs[code].posted == [0], code            # the whole work, once
    assert stubs["ib"].posted == [1, 2]                   # a per-chapter site is unchanged
    assert sorted((r["platform"], r["chapter_index"]) for r in results) == [
        ("ao3", 0), ("ib", 1), ("ib", 2), ("sf", 0), ("sqw", 0)]
    conn = get_connection()
    try:
        ao3 = [p["chapter_index"] for p in posting_queries.get_publications(conn, story_name="Test_Story", platform="ao3")]
    finally:
        conn.close()
    assert ao3 == [0]                                     # where AO3's own resume looks for the work


@pytest.mark.asyncio
async def test_chapters_named_by_the_caller_are_left_as_asked(stubs):
    await manager.post_story("Test_Story", ["ao3"], chapters=[0])
    assert stubs["ao3"].posted == [0]


def test_the_grid_and_the_loop_share_one_list():
    assert manager.WORK_ORIENTED == frozenset({"ao3", "sqw", "sf"})


# ── LONECHAPTER: one chapter can't go to a whole-work site by itself ─────────

def _queue():
    conn = get_connection()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM posting_queue ORDER BY queue_id")]
    finally:
        conn.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["ao3", "sqw", "sf"])
async def test_a_lone_chapter_is_refused_and_nothing_is_sent(stubs, code):
    results = await manager.post_story("Test_Story", [code, "ib"], chapters=[2])
    assert stubs[code].posted == [] and stubs["ib"].posted == [2]
    bad = next(r for r in results if r["platform"] == code)
    assert not bad["success"] and "chapter 2 can't be sent by itself" in bad["error"]


@pytest.mark.asyncio
async def test_a_drip_row_booked_before_the_fix_fails_once_and_sends_nothing(stubs):
    from posting import scheduler
    conn = get_connection()
    try:
        posting_queries.add_to_queue(conn, "Test_Story", 2, "ao3", drip_group="grp_old")
    finally:
        conn.close()
    await scheduler._process_queue_item(_queue()[0])
    rows = _queue()
    assert len(rows) == 1 and rows[0]["status"] == "failed"          # not set back to waiting, no retry row
    assert "ao3" not in stubs or stubs["ao3"].posted == []


def test_drip_and_schedule_refuse_it_before_anything_is_booked(stubs):
    from routes import editor_api as ed
    drip = dict(platforms=["ib", "ao3"], start="2099-01-06T09:00:00+00:00", interval_days=7)
    with pytest.raises(HTTPException) as e:
        asyncio.run(ed.drip_schedule("Test_Story", ed.DripRequest(**drip)))
    assert e.value.status_code == 400 and "can't be sent by itself" in e.value.detail
    seen = asyncio.run(ed.drip_schedule("Test_Story", ed.DripRequest(**drip, dry_run=True)))
    assert [(p["chapter"], p["platform"]) for p in seen["problems"]] == [(1, "ao3"), (2, "ao3")]
    one = dict(platform="ao3", scheduled_at="2099-01-06T09:00:00+00:00")
    with pytest.raises(HTTPException) as e:
        asyncio.run(ed.schedule_publish("Test_Story", ed.ScheduleRequest(**one, chapter=1)))
    assert "can't be sent by itself" in e.value.detail
    assert _queue() == []
    asyncio.run(ed.schedule_publish("Test_Story", ed.ScheduleRequest(**one, chapter=0)))      # the whole story still goes
    assert [(r["platform"], r["chapter_index"]) for r in _queue()] == [("ao3", 0)]


def test_a_chapter_with_no_words_is_refused_when_it_is_booked(stubs, monkeypatch):
    from posting import story_reader
    from routes import editor_api as ed
    monkeypatch.setattr(story_reader, "empty_chapters", lambda story: [2])
    with pytest.raises(HTTPException) as e:
        asyncio.run(ed.drip_schedule("Test_Story", ed.DripRequest(
            platforms=["ib"], start="2099-01-06T09:00:00+00:00", interval_days=7)))
    assert "ib ch2" in e.value.detail and "no words yet" in e.value.detail
    with pytest.raises(HTTPException):
        asyncio.run(ed.schedule_publish("Test_Story", ed.ScheduleRequest(
            platform="ib", scheduled_at="2099-01-06T09:00:00+00:00", chapter=2)))
    assert _queue() == []
