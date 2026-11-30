"""SCHEDLOG (spec 096, operator 30 Nov): the log says why a scheduled post didn't go out on time.

A tester's schedules sat overdue for five days and the log said nothing: the scheduler skipped silently (posting
switched off), and nothing showed when PawPoller wasn't running or the computer slept. Each line here is one of
the answers the log now gives.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

import pytest

import config
from posting import scheduler as sch


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(sch, "_paused_why", None)
    monkeypatch.setattr(sch, "_beat_at", 0.0)
    return tmp_path


def _ts(s: str) -> float:
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp()


def _lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == sch.logger.name]


def test_a_pause_is_logged_once_with_its_reason_and_the_resume_once(folder, caplog):
    caplog.set_level(logging.INFO, logger=sch.logger.name)
    sch._note_pause("")                                           # a normal start: nothing to say
    for _ in range(3):
        sch._note_pause("Posting is switched off. Turn it on in Settings → Publishing.")
    sch._note_pause("")
    sch._note_pause("")
    assert _lines(caplog) == ["Scheduled posts are paused: Posting is switched off. Turn it on in Settings → Publishing.",
                              "Scheduled posts resumed."]


def test_a_start_that_is_paused_says_so_at_once(folder, caplog):
    caplog.set_level(logging.INFO, logger=sch.logger.name)
    sch._note_pause(sch.manager.VAULT_LOCKED_REASON)
    assert _lines(caplog) == ["Scheduled posts are paused: " + sch.manager.VAULT_LOCKED_REASON]


def test_a_long_gap_in_a_nap_is_logged_as_asleep(folder, caplog):
    caplog.set_level(logging.INFO, logger=sch.logger.name)
    times = iter([_ts("2026-11-30 04:28:00"), _ts("2026-11-30 07:40:00")])

    async def sleep(s):
        pass

    asyncio.run(sch._nap(60, sleep=sleep, clock=lambda: next(times)))
    assert _lines(caplog) == ["The computer was asleep (or PawPoller was suspended, or the clock changed) from "
                              "2026-11-30 04:28 to 2026-11-30 07:40 UTC (3 h 12 min)"]


def test_an_ordinary_nap_says_nothing_and_beats(folder, caplog):
    caplog.set_level(logging.INFO, logger=sch.logger.name)
    times = iter([_ts("2026-11-30 04:28:00"), _ts("2026-11-30 04:29:00")])

    async def sleep(s):
        pass

    asyncio.run(sch._nap(60, sleep=sleep, clock=lambda: next(times)))
    assert _lines(caplog) == []
    assert (folder / "last_running.txt").read_text(encoding="utf-8").startswith("2026-11-30T04:29:00")


def test_a_start_says_how_long_it_was_not_running(folder, caplog):
    caplog.set_level(logging.INFO, logger=sch.logger.name)
    (folder / "last_running.txt").write_text("2026-11-25T09:05:00+00:00", encoding="utf-8")
    sch._note_downtime(now=_ts("2026-11-30 10:20:00"))
    assert _lines(caplog) == ["Scheduled sending last ran at about 2026-11-25 09:05 UTC and started again at "
                              "2026-11-30 10:20 UTC (5 d 1 h 15 min): PawPoller was closed, the computer was off or "
                              "asleep, or a send was stuck"]
    assert (folder / "last_running.txt").read_text(encoding="utf-8").startswith("2026-11-30T10:20:00")


@pytest.mark.parametrize("content", [None, "not a time", "2026-11-30T10:15:00+00:00"])
def test_a_first_start_a_bad_file_or_a_quick_restart_says_nothing(folder, caplog, content):
    caplog.set_level(logging.INFO, logger=sch.logger.name)
    if content is not None:
        (folder / "last_running.txt").write_text(content, encoding="utf-8")
    sch._note_downtime(now=_ts("2026-11-30 10:20:00"))
    assert _lines(caplog) == []


@pytest.mark.parametrize("due,late", [
    ("2026-11-30 04:00:00", ("3 h 12 min", "2026-11-30 04:00")),     # SQLite's datetime('now') form
    ("2026-11-30T04:00:00Z", ("3 h 12 min", "2026-11-30 04:00")),
    ("2026-11-30 07:05:00", None),                                    # 7 min: not worth a line
    (None, None),                                                     # "now", not scheduled
    ("soon", None),
])
def test_how_late_a_row_is(due, late):
    got = sch._late_by({"scheduled_at": due}, now=_ts("2026-11-30 07:12:00"))
    assert (got and (sch._span(got[0]), got[1])) == (late or None)


def test_spans_read_plainly():
    assert [sch._span(s) for s in (59, 60 * 24, 60 * 192, 86400 * 2 + 60)] == ["0 min", "24 min", "3 h 12 min",
                                                                              "2 d 1 min"]


def test_a_date_out_of_range_never_stops_the_scheduler(folder, caplog):
    """Security review, third pass: a hand-edited or restored last_running.txt from year 1 raised OSError on Windows
    before the loop's try, and stopped the scheduler on every start."""
    caplog.set_level(logging.INFO, logger=sch.logger.name)
    (folder / "last_running.txt").write_text("0001-01-01T00:00:00+00:00", encoding="utf-8")
    sch._note_downtime(now=_ts("2026-11-30 10:20:00"))
    assert sch._utc(-1e18) == "?"
    assert sch._late_by({"scheduled_at": "0001-01-01 00:00:00"}, now=_ts("2026-11-30 07:12:00"))


def test_a_retry_is_not_called_late(folder):
    """Lean review: a failed first try puts the same row back to pending with its old time; the retry isn't late."""
    now = _ts("2026-11-30 07:12:00")
    assert sch._late_by({"scheduled_at": "2026-11-30 04:00:00", "attempts": 0}, now=now)
    assert sch._late_by({"scheduled_at": "2026-11-30 04:00:00", "attempts": 1}, now=now) is None


def test_a_clock_set_back_keeps_the_time_written(folder):
    """Lean review: with the clock set back, now - last write went negative and nothing was written for hours."""
    sch._beat(_ts("2026-11-30 20:00:00"))
    sch._beat(_ts("2026-11-30 09:00:00"))                            # the clock moved back 11 h
    assert (folder / "last_running.txt").read_text(encoding="utf-8").startswith("2026-11-30T09:00:00")
