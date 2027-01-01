"""XGROWTHPART: a site's "per day" numbers compare each post with its own earlier reading.

The older sum took every stored post and subtracted one check, so anything that check had not read came out as growth.
"""
from __future__ import annotations

import importlib

import pytest

import config
from database import growth, platform_metrics, tw_queries
from database.db import get_connection, init_db


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "pawpoller.db")
    init_db()
    c = get_connection()
    yield c
    c.close()


def _post(conn, sid, readings, posted="2020-01-01 00:00:00", now=None):
    """One X post with ``{hours ago: views}``; its stored total is ``now`` or the newest reading."""
    conn.execute("INSERT INTO tw_submissions (submission_id, account_id, username, posted_at, views) VALUES (?, 1, 'mine', ?, ?)",
                 (sid, posted, now if now is not None else readings[min(readings)]))
    for ago, views in readings.items():
        conn.execute("INSERT INTO tw_snapshots (account_id, submission_id, polled_at, views) VALUES (1, ?, datetime('now', ?), ?)",
                     (sid, f"-{ago} hours", views))
    conn.commit()


def _views(conn, window="24h"):
    return tw_queries.get_tw_growth_rates(conn)[window]["views_per_day"]


def test_a_post_the_last_check_did_not_read_is_not_growth(conn):
    _post(conn, "1", {30: 100, 1: 150})
    _post(conn, "2", {400: 9_000_000})          # an old post the newer checks no longer reach
    assert _views(conn) == 50


def test_two_accounts_checked_at_different_times(conn):
    _post(conn, "1", {30: 100, 2: 110})
    _post(conn, "2", {26: 5_000, 1: 5_020})
    assert _views(conn) == 30


def test_a_new_post_counts_in_full_and_an_old_one_found_late_does_not(conn):
    _post(conn, "1", {30: 100, 1: 100})
    now = conn.execute("SELECT datetime('now', '-5 hours')").fetchone()[0]
    _post(conn, "2", {4: 300, 1: 400}, posted=now)
    _post(conn, "3", {4: 80_000, 1: 80_007})     # posted years ago, first read today
    assert _views(conn) == 407


def test_no_reading_that_old_is_unknown_not_zero(conn):
    _post(conn, "1", {30: 100, 1: 170})
    rates = tw_queries.get_tw_growth_rates(conn)
    assert rates["24h"]["views_per_day"] == 70 and rates["7d"]["views_per_day"] is None
    assert set(rates) == {"24h", "7d", "30d"}


def test_a_week_is_shared_over_its_days(conn):
    _post(conn, "1", {200: 100, 1: 800})
    assert _views(conn, "7d") == 100


def _site_functions():
    for code, spec in platform_metrics.BY_CODE.items():
        name = "queries" if code == "ib" else f"{code}_queries"
        fn = getattr(importlib.import_module(f"database.{name}"), "get_growth_rates" if code == "ib" else f"get_{code}_growth_rates", None)
        if fn and code != "pic":                 # Picarto counts a channel, not posts
            yield pytest.param(spec, fn, id=code)


@pytest.mark.parametrize("spec, fn", _site_functions())
def test_every_site_reads_its_own_tables(conn, spec, fn):
    """Each site's own columns, over real tables: 10 then 25 in every metric is 15 a day."""
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({spec.snapshots})")} - {"id", "submission_id", "polled_at", "account_id"}
    have = {r[1] for r in conn.execute(f"PRAGMA table_info({spec.table})")}
    conn.execute("PRAGMA foreign_keys=OFF")
    both = sorted(cols & have)
    marks = ", ".join("?" * len(both))
    conn.execute(f"INSERT INTO {spec.table} ({spec.id_col}, title, {', '.join(both)}) VALUES (7, 't', {marks})", [25] * len(both))
    for ago, n in ((30, 10), (1, 25)):
        conn.execute(f"INSERT INTO {spec.snapshots} ({spec.id_col}, polled_at, {', '.join(both)}) VALUES (7, datetime('now', ?), {marks})",
                     [f"-{ago} hours"] + [n] * len(both))
    day = fn(conn)["24h"]
    assert day and set(day.values()) == {15.0}


def test_growth_is_shared_by_every_site():
    assert len(list(_site_functions())) >= 24 and growth.WINDOWS[0] == ("24h", 24)
