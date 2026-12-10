"""Shared fixtures for posting module tests."""

import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

import pytest

# Patch config before any PawPoller imports so DB/settings point to temp locations
_tmpdir = tempfile.mkdtemp(prefix="pawpoller_test_")
os.environ["PAWPOLLER_TEST_MODE"] = "1"
# BGSTART (096): config reads its data folder AND the settings/vault at import, so the data folder is a temp one
# before the first `import config` (it used to be the checkout's own data folder). The vault key is assigned, never
# kept from the shell: a shell holding a real key or key file must not leak into the suite. Tests that exercise key
# resolution monkeypatch these themselves.
os.environ["PAWPOLLER_APPDATA_DIR"] = str(Path(_tmpdir) / "appdata")
# SEC096 (6): made per run, so no fixed key in the public copy reads as a leaked secret to a scanner.
os.environ["PAWPOLLER_VAULT_KEY"] = __import__("base64").urlsafe_b64encode(os.urandom(32)).decode()
os.environ.pop("PAWPOLLER_VAULT_KEY_FILE", None)
os.environ["XDG_CONFIG_HOME"] = str(Path(_tmpdir) / "xdg")   # the Linux sign-in entry's folder


class _StandInKeyring:
    """The suite never reaches the real OS keyring: this records what was asked and holds nothing real."""

    def __init__(self):
        self.calls, self.store = [], {}

    def get_password(self, service, name):
        self.calls.append(("get", service, name))
        return self.store.get((service, name))

    def set_password(self, service, name, value):
        self.calls.append(("set", service, name))
        self.store[(service, name)] = value

    def delete_password(self, service, name):
        self.calls.append(("delete", service, name))
        self.store.pop((service, name), None)


import sys as _sys
_sys.modules["keyring"] = _StandInKeyring()

import config
config.DB_PATH = Path(_tmpdir) / "test.db"
config.SETTINGS_PATH = Path(_tmpdir) / "test_settings.json"
# The vault is always-on: save_settings() writes VAULT_PATH on every save,
# so it MUST be redirected or the suite would clobber the real vault.
config.VAULT_PATH = Path(_tmpdir) / "test_settings.vault.json"
# Write minimal settings
config.SETTINGS_PATH.write_text("{}", encoding="utf-8")

# Tech Centre (4.10.0): the suite must never send a report anywhere, and must not
# start the sender thread when dashboard.py is imported — an empty URL disables the
# client outright.
#
# ⚠ 4.34.4: this block spent a while INSIDE the _db_template docstring below, where
# it was inert text rather than code, so neither variable was actually being set. It
# belongs at module level and before any PawPoller import that could reach the client.
os.environ.setdefault("PAWPOLLER_TECH_CENTRE_URL", "")
os.environ.setdefault("PAWPOLLER_TECH_CENTRE_THREAD", "0")
# Spec 089: dashboard.py's lifespan must not start the announcements fetch loop under test.
os.environ.setdefault("PAWPOLLER_ANNOUNCE_LOOP", "0")

# Property tests (tests/test_properties_*.py, PROPTESTS): the same generated cases every run,
# so a failure reproduces and CI never flakes; no example database written into the repo.
# Hypothesis is a dev-only dependency: without it those files skip. Its cache folder (it keeps one
# even with database=None) goes in the suite's temp folder: in the repo it held absolute paths that
# the public copy's leak scan rightly refused.
os.environ.setdefault("HYPOTHESIS_STORAGE_DIRECTORY", str(Path(_tmpdir) / "hypothesis"))
try:
    from hypothesis import HealthCheck, settings as _hyp_settings
    _hyp_settings.register_profile("pawpoller", derandomize=True, database=None, deadline=None,
                                   max_examples=150, suppress_health_check=[HealthCheck.too_slow])
    _hyp_settings.load_profile("pawpoller")
except ImportError:
    pass


@pytest.fixture(scope="session")
def _db_template(tmp_path_factory):
    """The initialised schema, built ONCE, as bytes.

    `init_db()` reads ~20 schema files and executes every CREATE plus the
    migration chain — about 0.9s. Doing that per test was the entire cost of
    the suite: 992 tests × ~0.9s ≈ 15 of its ~17 minutes, paid even by tests
    that never open a database. The DDL is identical every time, so it is
    built once here and each test gets a byte copy instead (~1ms).

    Two details make the copy safe. Connections run in **WAL** mode, so the
    checkpoint below folds the write-ahead log back into the main file —
    without it a single-file copy would silently miss committed schema. And a
    fresh init leaves exactly one row (a `pp_meta` migration marker whose
    timestamp is informational), so a cached template is semantically
    identical to a fresh init rather than merely close.
    """
    d = tmp_path_factory.mktemp("db_template")
    saved = (config.DB_PATH, config.SETTINGS_PATH, config.VAULT_PATH)
    config.DB_PATH = d / "template.db"
    config.SETTINGS_PATH = d / "settings.json"
    config.VAULT_PATH = d / "vault.json"
    config.SETTINGS_PATH.write_text("{}", encoding="utf-8")
    try:
        from database.db import get_connection, init_db
        init_db()
        conn = get_connection()
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()
        return config.DB_PATH.read_bytes()
    finally:
        config.DB_PATH, config.SETTINGS_PATH, config.VAULT_PATH = saved


@pytest.fixture(autouse=True)
def _isolated_db(tmp_path, monkeypatch, _db_template):
    """Give every test its own fresh, fully-initialised database + settings file.

    The suite used to share ONE temp DB across all tests, isolating only by
    per-test `DELETE`s (which swallowed OperationalErrors, so a stale row or a
    leaked WAL lock bled into later tests → the intermittent assertion failures
    in test_personas / test_scope_bsky). A shared WAL file also meant any leaked
    connection stalled other tests for up to `busy_timeout` (30s) — the whole
    suite took ~15 min. Pointing `config.DB_PATH` at a per-test file (get_connection
    reads it fresh each call) removes both the bleed and the contention. `monkeypatch`
    auto-reverts after each test. Runs before other DB fixtures (autouse, deps only
    on builtins), so their init_db()/wipes operate on this clean file.

    Isolation is unchanged — still a private file per test. Only the *cost* of
    producing it changed: the schema is copied from `_db_template` rather than
    rebuilt. A test that calls `init_db()` itself still works, because it is
    idempotent (CREATE TABLE IF NOT EXISTS) and a no-op against this file.
    """
    db_path = tmp_path / "test.db"
    db_path.write_bytes(_db_template)
    monkeypatch.setattr(config, "DB_PATH", db_path)
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "test_settings.json")
    monkeypatch.setattr(config, "VAULT_PATH", tmp_path / "test_settings.vault.json")
    # POSTSWITCH: the posting switch now stops every send, so a test starts as an owner who has it on;
    # the switch's own tests turn it off (tests/test_posting_switch.py).
    config.SETTINGS_PATH.write_text('{"posting_enabled": true}', encoding="utf-8")
    # turn_skips' in-memory twin: a test that polls can record a skip, and a later test on the same worker then
    # read it (found by the random-order run, test_health_details).
    from polling import last_check
    monkeypatch.setattr(last_check, "_skips", {})
    yield


@pytest.fixture(autouse=True)
def _mast_hosts_are_public(monkeypatch):
    """SEC4811 (3): the Mastodon client looks up its server before it calls it. Tests use made-up names and stand-in
    transports, so no test asks real DNS. test_mast_redirect_same_server checks the real rule."""
    import clients.mast.client as mast_client
    monkeypatch.setattr(mast_client, "_is_public", lambda host: True)


@pytest.fixture(autouse=True)
def _no_real_keys(monkeypatch):
    """BGSTART (096): every test starts with a fresh stand-in keyring, no remembered vault key, and registry writes
    that raise, so no test can read or pin the operator's real key or write a real sign-in entry. A test that needs
    a keyring or registry puts its own stand-in in with monkeypatch."""
    monkeypatch.setitem(sys.modules, "keyring", _StandInKeyring())
    config._reset_vault_state()
    try:
        import winreg
    except ImportError:
        winreg = None
    if winreg is not None:
        def _refused(*a, **k):
            raise OSError("tests: registry writes are blocked (tests/conftest.py)")
        for name in ("SetValueEx", "DeleteValue", "CreateKey", "CreateKeyEx", "DeleteKey"):
            monkeypatch.setattr(winreg, name, _refused)
    yield
    config._reset_vault_state()


@pytest.fixture(autouse=False)
def db_conn():
    """Fresh database connection with posting tables wiped between tests."""
    from database.db import init_db, get_connection
    init_db()
    conn = get_connection()
    # Wipe ALL posting tables for test isolation (order matters for FK)
    conn.execute("DELETE FROM posting_log")
    conn.execute("DELETE FROM posting_queue")
    conn.execute("DELETE FROM publications")
    conn.commit()
    yield conn
    conn.close()

    # Also wipe with a separate connection to ensure cross-test isolation
    conn2 = get_connection()
    conn2.execute("DELETE FROM posting_log")
    conn2.execute("DELETE FROM posting_queue")
    conn2.execute("DELETE FROM publications")
    conn2.commit()
    conn2.close()


@pytest.fixture
def story_archive(tmp_path):
    """Create a minimal story archive structure for testing."""
    story_dir = tmp_path / "Test_Story"
    story_dir.mkdir()

    # Markdown/MASTER.md
    md_dir = story_dir / "Markdown"
    md_dir.mkdir()
    (md_dir / "MASTER.md").write_text(
        "# Test Story\n\nOnce upon a time...\n\n---\n\n# Chapter 2: The End\n\nThe end.\n",
        encoding="utf-8",
    )

    # Chapters structure
    chapters_dir = story_dir / "Chapters"
    chapters_dir.mkdir()
    bb_dir = chapters_dir / "BBCode"
    bb_dir.mkdir()
    (bb_dir / "Chapter_1_Beginning.txt").write_text(
        "[center][b]Test Story[/b][/center]\n\nOnce upon a time...\n",
        encoding="utf-8",
    )
    (bb_dir / "Chapter_2_The_End.txt").write_text(
        "[center][b]Chapter 2: The End[/b][/center]\n\nThe end.\n",
        encoding="utf-8",
    )

    sf_dir = chapters_dir / "SoFurry_HTML"
    sf_dir.mkdir()
    (sf_dir / "Chapter_1_Beginning.html").write_text(
        "<p>Once upon a time...</p>",
        encoding="utf-8",
    )

    # split_manifest.json
    manifest = {
        "story": "Test Story",
        "author": "TestAuthor",
        "total_chapters": 2,
        "total_words": 100,
        "split_date": "2026-04-01",
        "chapters": [
            {
                "index": 1,
                "title": "Beginning",
                "filename": "Chapter_1_Beginning",
                "word_count": 60,
                "files": {
                    "markdown": "Markdown/Chapter_1_Beginning.md",
                    "bbcode": "BBCode/Chapter_1_Beginning.txt",
                    "sofurry_html": "SoFurry_HTML/Chapter_1_Beginning.html",
                },
            },
            {
                "index": 2,
                "title": "The End",
                "filename": "Chapter_2_The_End",
                "word_count": 40,
                "files": {
                    "markdown": "Markdown/Chapter_2_The_End.md",
                    "bbcode": "BBCode/Chapter_2_The_End.txt",
                },
            },
        ],
    }
    (chapters_dir / "split_manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )

    # Tags/tags_upload.txt
    tags_dir = story_dir / "Tags"
    tags_dir.mkdir()
    (tags_dir / "tags_upload.txt").write_text(
        """TEST STORY - Master Upload File
=====================================
Total Parts: 2 | Total Words: ~100

STORY DESCRIPTION:
A test story for unit testing.

=============================================
PART 1 OF 2: "Beginning" (~60 words)
=============================================

DESCRIPTION:
Chapter 1 of the test story.

TAGS (5):
furry, anthro, test, story, fiction

INKBUNNY TAGS (Categorized):

Sex/Gender:
male, female, mf, heterosexual

Species:
anthro, furry, wolf, canine

Themes/Kinks:
test, fiction, romance, drama

Other Keywords:
story, original, complete

WATTPAD TAGS (5 max):
furry anthro test story fiction

=============================================
PART 2 OF 2: "The End" (~40 words)
=============================================

DESCRIPTION:
The conclusion.

TAGS (3):
furry, anthro, ending
""",
        encoding="utf-8",
    )

    return tmp_path


@pytest.fixture
def upload_file(tmp_path):
    """Create a small test file for upload testing."""
    f = tmp_path / "test_upload.txt"
    f.write_text("This is a test story for uploading.", encoding="utf-8")
    return str(f)


def pytest_configure(config):
    """FULLRUNLOCK: a second full run on this computer refuses to start (tests/fullrun_lock.py)."""
    from tests import fullrun_lock
    fullrun_lock.take(config)


def pytest_unconfigure(config):
    from tests import fullrun_lock
    fullrun_lock.release(config)


def pytest_collection_modifyitems(config, items):
    """Inside the release image (4.43.2) skip tests that read repo-only files.

    The candidate run (`deploy/security_scan.py candidate`) tests the image itself, which
    leaves build specs, CLAUDE.md and the private docs out on purpose. Anywhere else the
    marker does nothing, so a file that really went missing still fails."""
    if not os.environ.get("PAWPOLLER_TEST_IN_IMAGE"):
        return
    skip = pytest.mark.skip(reason="reads a repo file the server image leaves out (.dockerignore)")
    for item in items:
        if item.get_closest_marker("repo_only"):
            item.add_marker(skip)


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    """Always print the "N passed, M failed" line. pytest.ini already has `addopts = -q`, so one more
    `-q` on the command line makes it -qq, and at that level pytest drops the line that every commit
    is gated on. Below -1 we write it ourselves (above it pytest's own line is already there)."""
    if config.get_verbosity() < -1:
        parts, _ = terminalreporter.build_summary_stats_line()
        terminalreporter.write_line(", ".join(text for text, _markup in parts))


# A test client posing as this machine must also use this machine's name: `dashboard._client_is_loopback`
# doesn't trust another name (DNS rebinding), and the default "testserver" is one.
from starlette.testclient import TestClient as _TestClient  # noqa: E402

_test_client_init = _TestClient.__init__


def _local_client_uses_a_local_name(self, *a, **k):
    if (k.get("client") or ("",))[0] in ("127.0.0.1", "::1") and "base_url" not in k and len(a) < 2:
        k["base_url"] = "http://127.0.0.1"
    _test_client_init(self, *a, **k)


_TestClient.__init__ = _local_client_uses_a_local_name
