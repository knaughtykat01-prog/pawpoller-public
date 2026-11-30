"""POSTSWITCH: Settings → Publishing's posting switch is the master on/off for every send.

It once covered only scheduled posts: "Post now" ignored it, so an owner with it off could post by hand while
everything they scheduled sat "overdue" and nothing said why. Now every path that sends to a site asks
`manager.posting_off` first, and a copy that moved to another PawPoller never sends."""
from __future__ import annotations

import asyncio

import pytest

import config
from database.db import get_connection

OFF = "Posting is switched off. Turn it on in Settings → Publishing."


@pytest.fixture()
def off(monkeypatch):
    """The switch off, and any poster or publisher that gets built fails the test."""
    from posting import manager, post_publisher
    config.save_settings({"posting_enabled": False})

    def built(*a, **k):
        raise AssertionError("something was sent with posting switched off")
    monkeypatch.setattr(manager, "_get_poster", built)
    monkeypatch.setattr(post_publisher, "_publish_post", built)


def test_posting_off_says_why():
    from posting.manager import posting_off
    assert posting_off({}) == OFF                                   # never turned on: off
    assert posting_off({"posting_enabled": False}) == OFF
    assert posting_off({"posting_enabled": True}) == ""
    moved = posting_off({"posting_enabled": True, "moved_away_at": "2026-11-01 00:00:00"})
    assert "moved to another one" in moved                          # a moved copy never sends, switch or not


@pytest.mark.parametrize("call", [
    lambda m: m.post_story("Sample_Story", ["ib", "sf"]),
    lambda m: m.post_artwork("Sample_Piece", ["ib", "sf"]),
    lambda m: m.update_story("Sample_Story", ["ib", "sf"]),
    lambda m: m.update_artwork("Sample_Piece", ["ib", "sf"]),
])
def test_post_now_and_updates_refuse_every_site(off, call):
    from posting import manager
    res = asyncio.run(call(manager))
    assert [r["platform"] for r in res] == ["ib", "sf"]
    assert all(r["success"] is False and r["error"] == OFF for r in res)


def test_update_everything_refuses_once(off):
    from posting import manager
    assert asyncio.run(manager.update_all_changed()) == [
        {"status": "posting_off", "message": OFF, "success": False, "error": OFF}]


def test_a_background_publish_closes_its_rows_as_refused(off):
    """The artwork route writes a pending row per site before its job runs; they end as failures that say why."""
    from posting import manager
    pending = manager.write_pending("Sample_Piece", ["ib"], {})
    log_id = pending["ib"]                         # closing a row takes it out of `pending`
    asyncio.run(manager.post_artwork("Sample_Piece", ["ib"], pending=pending))
    conn = get_connection()
    try:
        row = conn.execute("SELECT status, error_message FROM posting_log WHERE log_id = ?", (log_id,)).fetchone()
    finally:
        conn.close()
    assert row["status"] == "failed" and OFF in row["error_message"]


def test_short_posts_journal_edits_and_comment_retries_refuse(off):
    from posting import journals, paired_comment, post_publisher
    res = asyncio.run(post_publisher.publish_post(1, ["bsky"], {}))
    assert res[0]["success"] is False and res[0]["error"] == OFF
    pub = {"platform": "ws", "account_id": 0, "external_id": "1"}
    assert asyncio.run(journals.edit_journal({"title": "t"}, pub))["error"] == OFF
    assert asyncio.run(journals.remove_journal(pub))["error"] == OFF
    with pytest.raises(RuntimeError, match="switched off"):
        asyncio.run(paired_comment.resend(1))


def test_the_artwork_post_now_route_sends_nothing(off):
    """The path a tester used: Post now with the switch off. Before, it posted; now every site says why not."""
    from fastapi.testclient import TestClient
    import dashboard
    c = TestClient(dashboard.app, client=("127.0.0.1", 50000))
    r = c.post("/api/artwork/publish", json={"artwork_name": "Sample_Piece", "platforms": ["sf"], "confirm_live": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["successes"] == 0 and body["results"][0]["error"] == OFF


@pytest.mark.parametrize("enabled, looked", [(False, False), (True, True)])
def test_the_scheduler_leaves_the_queue_alone_while_off(monkeypatch, enabled, looked):
    """While off, scheduled rows stay pending (not failed); once on, the next check picks them up."""
    from posting import paired_comment, scheduler
    config.save_settings({"posting_enabled": enabled})
    seen = []

    class Stop(BaseException):                 # the loop catches Exception; this ends it after one turn
        pass

    naps = []

    async def one_turn(_s):                    # the first nap is the start-up delay; the second ends the turn
        naps.append(_s)
        if len(naps) > 1:
            raise Stop

    async def no_comments(_s):
        return 0
    monkeypatch.setattr(scheduler.asyncio, "sleep", one_turn)
    monkeypatch.setattr(paired_comment, "run_due", no_comments)
    monkeypatch.setattr(scheduler.posting_queries, "get_pending_queue", lambda *a, **k: seen.append(1) or [])
    with pytest.raises(Stop):
        asyncio.run(scheduler._scheduler_loop())
    assert bool(seen) is looked
