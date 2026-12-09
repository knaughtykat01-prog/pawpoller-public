"""DIAGSTALE: four Diagnostics checks had gone out of date and failed or skipped on every seat, though polling and
the digests worked. Each now asks what the app really uses."""
import asyncio
from pathlib import Path

from testing.registry import TestContext
from testing.tests import notifications, platforms, pytest_runner


def _run(fn):
    ctx = TestContext(spec=None)
    asyncio.run(fn(ctx))
    return ctx


def test_the_digest_check_reads_the_tables_the_digest_walks():
    """(1) It named v2.23.0's tables, so all ten failed "no such table" on a fresh database."""
    ctx = _run(notifications.t_digest_data_fetch)
    assert ctx.details["errors"] == {} and len(ctx.details["ok"]) >= 20


def test_the_error_labels_check_uses_texts_a_client_really_raises():
    """(2) No client raised "Cloudflare challenge encountered", so that case always missed."""
    assert _run(notifications.t_classify_error).details["misses"] == []


def test_the_suite_check_runs_a_smoke_set_that_exists():
    """(3) The whole suite can't finish in Diagnostics' limit; every smoke-set file must be in the repo."""
    tests = Path(__file__).resolve().parent
    assert all((tests / f).is_file() for f in pytest_runner.SMOKE), pytest_runner.SMOKE


def test_the_discovery_checks_call_methods_the_clients_have():
    """(4) They looked for methods the clients never had, so Bluesky and X polling were never checked."""
    import inspect
    from clients.bsky.client import BskyClient
    from clients.tw.client import TWClient
    assert "cli.get_all_post_uris()" in inspect.getsource(platforms.t_bsky_discovery)
    assert hasattr(BskyClient, "get_all_post_uris")
    assert "cli.user_id_for(" in inspect.getsource(platforms.t_tw_discovery) and hasattr(TWClient, "user_id_for")
    assert all(not hasattr(BskyClient, n) for n in ("get_author_feed", "list_posts", "get_posts_page"))
