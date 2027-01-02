"""The app's pages, RUN in a browser — not their source searched for text.

Test audit 2026-09-29, ranked next step 1: only ~25 tests executed any JavaScript, while ~150 "tested" the
frontend by finding text in it. That is how the `window.Utils` / `window.Components` bug hid for months
(fixed 4.43.1): half a dozen features were dead code and every text test still passed, because the text was
there.

These tests boot the real app (`dashboard.app`) on a scratch database filled with a believable install —
a persona, accounts on several sites, works with stats and history on every platform, posts (published,
failed, scheduled), a queue, a commission, an artist — open every page in headless Chromium, and fail on:

- an uncaught exception in the page,
- a `console.error`,
- an `/api/` answer of 500 or worse (a 4xx can be a deliberate "not connected" answer, so it isn't counted),
- a page that renders nothing.

Each failure names the page. Requests to anything but the local app are blocked, so the run never touches
the network. Dev-only tooling: Playwright for Python + Chromium; without them (public CI, the release
image) the tests skip, with the reason.
"""
from __future__ import annotations

import re
import socket
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import config


def _tooling_missing() -> str:
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except ImportError:
        return "Playwright for Python is not installed"
    return ""


ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(bool(_tooling_missing()), reason=_tooling_missing() or "ok")


# Every page the side rail and the top bar reach, plus the settings sub-pages people land on.
PAGES = [
    "#/", "#/library", "#/posts", "#/posts/new", "#/platforms", "#/accounts", "#/analytics",
    "#/artists", "#/artwork/new", "#/artwork/quick", "#/boards", "#/characters", "#/collections",
    "#/commissions", "#/editor", "#/getting-started", "#/groups", "#/imagetool", "#/inbox",
    "#/laurels", "#/ledger", "#/posting/log", "#/posting/queue", "#/promo", "#/repost-radar",
    "#/settings", "#/settings/privacy",
]
# The platforms the seed fills — each gets its dashboard, submissions list and (where one exists) compare page.
SEEDED = ["ib", "fa", "da", "ws", "bsky", "e621", "sf", "ao3"]
PLATFORM_PAGES = [f"#/{c}" for c in SEEDED] + [f"#/{c}/submissions" for c in SEEDED]


# ── A believable install ──────────────────────────────────────────────────────

_METRIC = re.compile(r"(count|likes|reposts|replies|quotes|kudos|hits|score|bookmarks|plays|downloads)$")


def _iso(days_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S")


def _fill(conn: sqlite3.Connection, table: str, values: dict) -> None:
    """Insert one row, giving every NOT NULL column without a default a plausible value.

    Driven by the live schema, so a new column doesn't break the seed — it just gets a blank."""
    cols = conn.execute(f"PRAGMA table_info({table})").fetchall()
    row = {}
    for c in cols:
        name, ctype, notnull, default, pk = c[1], (c[2] or "").upper(), c[3], c[4], c[5]
        if name in values:
            row[name] = values[name]
        elif notnull and default is None and not (pk and "INT" in ctype):
            row[name] = 0 if "INT" in ctype or "REAL" in ctype else ""
    names = ", ".join(row)
    conn.execute(f"INSERT INTO {table} ({names}) VALUES ({', '.join('?' * len(row))})", list(row.values()))


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {c[1] for c in conn.execute(f"PRAGMA table_info({table})")}


def _seed(conn: sqlite3.Connection) -> None:
    from database import accounts, personas, posts_queries, posting_queries, commissions_queries, artist_queries

    pid = personas.create_persona(conn, "Inkwolf", "#c47a3a")
    acct = {}
    for code in SEEDED:
        acct[code] = accounts.create_account(conn, code, "", handle="inkwolf", is_default=True)
        if "persona_id" in _columns(conn, "accounts"):
            conn.execute("UPDATE accounts SET persona_id = ? WHERE account_id = ?", (pid, acct[code]))

    titles = ["Moonlit Fox", "Harbour Sketch", "The Lantern Keeper", "Copper Dragon", "Rainy Window",
              "Penwright Tale", "Autumn Study", "Night Market"]
    for code in SEEDED:
        subs = "submissions" if code == "ib" else f"{code}_submissions"
        snaps = "snapshots" if code == "ib" else f"{code}_snapshots"
        scols, ncols = _columns(conn, subs), _columns(conn, snaps)
        for i, title in enumerate(titles):
            sid = 1000 + i
            views, faves, comments = 40 * (i + 1), 5 * (i + 1), i
            row = {"submission_id": sid, "title": title, "username": "inkwolf", "views": views,
                   "favorites_count": faves, "comments_count": comments, "description": f"{title}, a sample."}
            for k in ("create_datetime", "posted_at", "published_at", "created_at", "upload_date"):
                if k in scols:
                    row[k] = _iso(30 - 3 * i)
            if "account_id" in scols:
                row["account_id"] = acct[code]
            for k in scols - row.keys():                 # each site's own numbers: likes, kudos, score…
                if _METRIC.search(k):
                    row[k] = faves
            if "keywords" in scols:
                row["keywords"] = '["fox", "sketch"]'
            _fill(conn, subs, {k: v for k, v in row.items() if k in scols})
            for day in range(5):                         # history, so charts and "trending" have a line
                snap = {"submission_id": sid, "polled_at": _iso(5 - day), "views": views * (day + 1) // 5,
                        "favorites_count": faves * (day + 1) // 5, "comments_count": comments}
                if "account_id" in ncols:
                    snap["account_id"] = acct[code]
                _fill(conn, snaps, {k: v for k, v in snap.items() if k in ncols})

    # Posts: one published to two sites, one that failed, one scheduled, one draft.
    now = _iso(0)
    p1 = posts_queries.create_post(conn, body="New piece up: Moonlit Fox 🦊 #art", now=_iso(2))
    posts_queries.upsert_post_publication(conn, post_id=p1, platform="bsky", account_id=acct["bsky"],
                                          status="posted", external_id="at://x/1",
                                          external_url="https://bsky.app/profile/inkwolf/post/1", now=_iso(2))
    posts_queries.upsert_post_publication(conn, post_id=p1, platform="fa", account_id=acct["fa"],
                                          status="posted", external_id="55", now=_iso(2))
    p2 = posts_queries.create_post(conn, body="Commissions open this weekend!", now=_iso(1))
    posts_queries.upsert_post_publication(conn, post_id=p2, platform="bsky", account_id=acct["bsky"],
                                          status="failed", error="Rate limited", now=_iso(1))
    p3 = posts_queries.create_post(conn, body="Stream tonight at 8", now=now)
    if "scheduled_at" in _columns(conn, "posts"):
        conn.execute("UPDATE posts SET scheduled_at = ? WHERE post_id = ?",
                     ((datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S"), p3))
    posts_queries.create_post(conn, body="A draft I haven't finished", now=now)

    posting_queries.add_to_queue(conn, "Penwright Tale", 1, "ao3", account_id=acct["ao3"],
                                 scheduled_at=(datetime.now(timezone.utc) + timedelta(days=2)).isoformat(),
                                 persona_id=pid)
    commissions_queries.create_commission(conn, client_name="Sample Client", description="Ref sheet",
                                          price=80, status="in_progress" if "in_progress" in
                                          getattr(commissions_queries, "STATUSES", ()) else "quote")
    artist_queries.upsert_artist(conn, "Penwright", handles={"fa": "penwright", "bsky": "penwright.bsky.social"})
    conn.commit()


# ── The app and the browser ────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"Chromium is not available: {e}")
        yield b
        b.close()


_DUMMY_LOGINS = {
    "username": "inkwolf", "password": "x", "fa_username": "inkwolf", "fa_cookie_a": "x", "fa_cookie_b": "x",
    "ws_api_key": "x", "sf_api_token": "x", "ao3_username": "inkwolf", "ao3_password": "x",
    "da_target_user": "inkwolf", "da_client_id": "1", "da_client_secret": "x",
    "bsky_identifier": "inkwolf.bsky.social", "bsky_app_password": "x", "e621_username": "inkwolf",
    "e621_api_key": "x",
}


def _signed_up() -> dict:
    """An account, its email and the current Terms (4.67.0, spec 033) — or every page is the sign-up."""
    import legal
    cur = legal.current()
    return {"auth_username": "inkwolf", "auth_password_hash": config.hash_password("sample-password"),
            "auth_email": "owner@example.com", "tech_reports": False, "tech_usage": False,
            "legal_accepted": {"terms": cur["terms"], "privacy": cur["privacy"], "at": "2026-10-11T00:00:00+00:00"}}


_SIGNED_UP = _signed_up()


@pytest.fixture
def _offline(monkeypatch):
    """The app may not reach the network while a page is open — the browser is fenced in by _Watched,
    the server by this. A refused connection is what an offline install sees, so pages must cope."""
    real = socket.socket.connect

    def connect(self, address):
        host = address[0] if isinstance(address, tuple) else ""
        if host and host not in ("127.0.0.1", "::1", "localhost"):
            raise ConnectionRefusedError(f"test_frontend_runs: no network ({host})")
        return real(self, address)
    monkeypatch.setattr(socket.socket, "connect", connect)


@pytest.fixture
def app_url(_offline):
    import uvicorn

    import dashboard
    from database.db import get_connection
    # Every guided tour marked seen (names read from tour.js, so a new tour is covered), or the welcome
    # tour sits over every page. Dummy logins for the seeded sites, so their dashboards draw their
    # charts instead of "not connected" — nothing can use them: see _offline.
    tours = re.findall(r"^ {8}'([a-z0-9-]+)': \[", (ROOT / "frontend/js/tour.js").read_text(encoding="utf-8"), re.M)
    config.save_settings({"setup_complete": True, "age_band": "adult", "setup_mode": "server", "levels_enabled": True, "tours_seen": tours,
                          "display_timezone": "Australia/Sydney", **_DUMMY_LOGINS, **_SIGNED_UP})
    config.invalidate_auth_required_cache()
    # The pollers' progress dicts are module globals: a poll an earlier test left mid-run kept `active` set,
    # so the progress bar drew over the page (it covered the phone bar, 4.88.8). Every page starts idle.
    from polling.multi_account import get_poll_progress
    for prog in get_poll_progress().values():
        for key in ("active", "running"):
            if key in prog:
                prog[key] = False
    conn = get_connection()
    try:
        _seed(conn)
    finally:
        conn.close()
    server = uvicorn.Server(uvicorn.Config(dashboard.app, host="127.0.0.1", port=0, log_level="warning",
                                           lifespan="off"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    deadline = time.time() + 15
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    t.join(timeout=10)
    # The account would make every later test's TestClient need a login.
    config.delete_settings_keys(list(_SIGNED_UP))
    config.invalidate_auth_required_cache()


class _Watched:
    """One browser tab on the app that records everything that went wrong."""

    def __init__(self, browser, base: str, viewport: dict):
        self.base = base
        self.ctx = browser.new_context(viewport=viewport)
        # Nothing leaves the machine: fonts, avatars, platform thumbnails are all refused.
        self.ctx.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base) else r.abort())
        # Signed in (4.67.0): every install has an account now.
        self.ctx.add_cookies([{"name": "pp_session", "value": config.sign_session({"u": "inkwolf", "r": True}),
                               "url": base}])
        self.page = self.ctx.new_page()
        self.errors: list[str] = []
        self.page.on("pageerror", lambda e: self.errors.append(f"uncaught: {e}"))
        self.page.on("console", self._console)
        self.page.on("response", self._response)
        self.page.goto(base + "/#/", wait_until="networkidle")

    def _console(self, msg):
        # Refused off-site requests log as failed loads; they are ours, not the app's.
        if msg.type == "error" and "ERR_FAILED" not in msg.text and "net::" not in msg.text:
            self.errors.append(f"console.error: {msg.text[:300]}")

    def _response(self, r):
        if r.status >= 500 and "/api/" in r.url:
            self.errors.append(f"HTTP {r.status} {r.request.method} {r.url.replace(self.base, '')}")

    def open(self, hash_: str) -> list[str]:
        self.errors.clear()
        self.page.evaluate("h => { location.hash = h; }", hash_)
        self.page.wait_for_load_state("networkidle")
        self.page.wait_for_timeout(400)
        found = list(dict.fromkeys(self.errors))
        text = self.page.evaluate("(document.querySelector('#main-content, .main-content, main') || document.body)"
                                  ".innerText.trim().length")
        if text < 20:
            found.append(f"the page rendered nothing ({text} characters)")
        return [f"{hash_}: {e}" for e in found]

    def close(self):
        self.ctx.close()


def _visit_all(browser, url, viewport, pages) -> list[str]:
    tab = _Watched(browser, url, viewport)
    try:
        fails = list(dict.fromkeys(tab.errors))           # anything the first load threw
        for h in pages:
            fails += tab.open(h)
    finally:
        tab.close()
    return fails


# ── The tests ──────────────────────────────────────────────────────────────────

def test_every_page_runs_without_errors(browser, app_url):
    fails = _visit_all(browser, app_url, {"width": 1400, "height": 900}, PAGES + PLATFORM_PAGES)
    assert not fails, "\n".join(fails)


def test_every_page_runs_without_errors_on_a_phone(browser, app_url):
    """The phone layout runs different code: the bottom-sheet menus, the moved top-bar controls (4.53.0)."""
    fails = _visit_all(browser, app_url, {"width": 390, "height": 844}, PAGES)
    assert not fails, "\n".join(fails)


def test_the_count_ask_ignores_a_click_already_on_its_way(browser, app_url):
    # SEC489 (1): the ask can open unprompted, so its answers only work a moment after it appears.
    tab = _Watched(browser, app_url, {"width": 1400, "height": 900})
    try:
        at_open = tab.page.evaluate("""async () => {
            await App._showUsagePromptModal({ checkin_fields: ['the version'] });
            return [...document.querySelectorAll('[data-usage]')].map(b => b.disabled);
        }""")
        assert at_open == [True, True]
        tab.page.wait_for_function("() => [...document.querySelectorAll('[data-usage]')].every(b => !b.disabled)",
                                   timeout=3000)
    finally:
        tab.close()


def test_leaving_a_page_before_it_answers_throws_nothing(browser, app_url):
    """A page that answers after you've left must not write to the page you're on now (only showed up under load)."""
    tab = _Watched(browser, app_url, {"width": 390, "height": 844})
    try:
        # Every fetch answers 600 ms late; count calls and the ones still out, so the walk waits on the page, not a clock.
        tab.page.evaluate("() => { const f = window.fetch; window.__calls = 0; window.__out = 0;"
                          " window.fetch = (...a) => { window.__calls++; window.__out++;"
                          " return new Promise(r => setTimeout(r, 600)).then(() => f(...a))"
                          ".finally(() => { window.__out--; }); }; }")
        tab.errors.clear()
        for h in ("#/posts", "#/accounts", "#/artists", "#/characters", "#/collections", "#/artwork/quick",
                  "#/persona/1", "#/collections/1", "#/commissions/1", "#/posts/journal", "#/artwork/log", "#/"):
            before = tab.page.evaluate("h => { const n = window.__calls; location.hash = h; return n; }", h)
            tab.page.wait_for_function("n => window.__calls > n", arg=before, timeout=5000)   # it began to load: leave now
        tab.page.wait_for_function("() => window.__out === 0", timeout=20000)
        tab.page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        uncaught = [e for e in tab.errors if e.startswith("uncaught")]
        assert not uncaught, "\n".join(uncaught)
    finally:
        tab.close()


def test_posting_defaults_is_found_and_quick_publish_links_to_it(browser, app_url):
    """POSTDEFAULTS: the card sat last on a persona's page, below every account row, and Quick publish had no way
    there. It now comes first, and Quick publish's persona chip links to it."""
    tab = _Watched(browser, app_url, {"width": 1400, "height": 900})
    try:
        tab.open("#/persona/1")
        tab.page.wait_for_selector("#persona-defaults", timeout=5000)
        assert tab.page.evaluate("() => { const d = document.getElementById('persona-defaults'), "
                                 "s = document.querySelector('#persona-detail .stats-grid'); "
                                 "return !!(d.compareDocumentPosition(s) & Node.DOCUMENT_POSITION_FOLLOWING); }")
        tab.open("#/artwork/quick")
        tab.page.wait_for_selector("#qp-personas .qp-persona-chip", timeout=5000)
        chips = tab.page.eval_on_selector_all("#qp-personas .qp-persona-chip", "cs => cs.map(c => c.dataset.preset)")
        persona = next((c for c in chips if c.startswith("p")), None)
        assert persona, chips
        tab.page.click(f"[data-preset='{persona}']")
        link = tab.page.locator("#qp-usual a")
        assert link.get_attribute("href") == f"#/persona/{persona[1:]}" and link.is_visible()
        assert not tab.errors, tab.errors
    finally:
        tab.close()


def test_the_seeded_data_reaches_the_screen(browser, app_url):
    """Guards the guard: if the seed stopped landing, every page would be 'clean' and prove nothing."""
    tab = _Watched(browser, app_url, {"width": 1400, "height": 900})
    try:
        for hash_, expect in (("#/fa/submissions", "Moonlit Fox"), ("#/ib/submissions", "Night Market"),
                              ("#/posts", "Commissions open this weekend"), ("#/commissions", "Sample Client")):
            tab.open(hash_)
            tab.page.wait_for_function("t => document.body.innerText.includes(t)", arg=expect, timeout=5000)
    finally:
        tab.close()


def test_a_broken_page_is_caught(browser, app_url):
    """Guards the guard: an exception thrown while a page renders must fail the run."""
    tab = _Watched(browser, app_url, {"width": 1400, "height": 900})
    try:
        tab.page.evaluate("setTimeout(() => { throw new Error('planted by the test'); }, 0)")
        tab.page.wait_for_timeout(100)
        assert any("planted by the test" in e for e in tab.errors), tab.errors
    finally:
        tab.close()


# ── The newest screens, clicked through (specs 018–020) ───────────────────────────

def test_the_account_menu_opens_closes_and_navigates(browser, app_url):
    """Spec 019: the avatar menu opens, Escape closes it and hands focus back, and its items go somewhere."""
    tab = _Watched(browser, app_url, {"width": 1400, "height": 900})
    page = tab.page
    try:
        btn, menu = page.locator("#account-menu-btn"), page.locator("#account-menu")
        btn.click()
        assert menu.is_visible() and btn.get_attribute("aria-expanded") == "true"
        assert "Sign out" in menu.inner_text()
        page.keyboard.press("Escape")
        page.wait_for_timeout(100)
        assert not menu.is_visible() and btn.get_attribute("aria-expanded") == "false"
        assert page.evaluate("document.activeElement.id") == "account-menu-btn", "focus didn't come back"
        btn.click()
        menu.locator("[data-acct=accounts]").click()
        page.wait_for_function("() => location.hash === '#/accounts'", timeout=3000)
        page.wait_for_load_state("networkidle")
        assert not tab.errors, tab.errors
    finally:
        tab.close()


def test_the_safe_mode_pill_and_its_shortcut(browser, app_url):
    """Spec 019: the 18+ pill turns safe mode on (click) and off again (Shift + S), and says so."""
    tab = _Watched(browser, app_url, {"width": 1400, "height": 900})
    page = tab.page
    try:
        pill = page.locator("#sfw-toggle-btn")
        assert pill.get_attribute("aria-pressed") == "false"
        pill.click()
        page.wait_for_function("() => document.getElementById('sfw-toggle-btn').getAttribute('aria-pressed') === 'true'",
                               timeout=3000)
        page.locator("body").click(position={"x": 700, "y": 600})   # focus off the pill, onto the page
        page.keyboard.press("Shift+S")
        page.wait_for_function("() => document.getElementById('sfw-toggle-btn').getAttribute('aria-pressed') === 'false'",
                               timeout=3000)
        assert not tab.errors, tab.errors
    finally:
        tab.close()


_GIF = "data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw=="


def test_a_versions_own_rating_drives_its_blur(browser, app_url):
    """SEC070 item 6 (4.88.8): in safe mode an adult version's tile is blurred before any click (an unrated
    one too), and switching the hero to it re-labels the hero, so an adult version of a general piece
    never shows. Runs the real CSS and the real switch."""
    tab = _Watched(browser, app_url, {"width": 1400, "height": 900})
    page = tab.page
    try:
        page.evaluate("""g => {
            document.documentElement.dataset.sfw = '1';
            const d = document.createElement('div');
            d.innerHTML = `<div class="mp-alts">
                <img class="mp-alt" id="t-gen" data-rating="general" src="${g}" alt="">
                <img class="mp-alt" id="t-adult" data-rating="adult" src="${g}" alt="">
                <img class="mp-alt" id="t-none" data-rating="" src="${g}" alt=""></div>
                <img class="mp-hero-img sfw-revealed" id="mp-hero-img" data-rating="general" src="${g}" alt="">`;
            document.body.appendChild(d);
        }""", _GIF)

        def blurred(sel):
            return page.evaluate("s => getComputedStyle(document.querySelector(s)).filter", sel) != "none"
        assert not blurred("#t-gen") and blurred("#t-adult") and blurred("#t-none")
        page.evaluate("g => Masterpieces._showVersion(g, 'adult')", _GIF)
        assert blurred("#mp-hero-img"), "the hero kept the piece's rating, or an old peek"
        page.evaluate("g => Masterpieces._showVersion(g, 'general')", _GIF)
        assert not blurred("#mp-hero-img")
        assert not tab.errors, tab.errors
    finally:
        tab.close()


def test_the_top_bar_controls_move_to_the_phone_bar(browser, app_url):
    """Spec 019: on a phone the one control cluster lives in #mobile-bar, and the menu still opens."""
    tab = _Watched(browser, app_url, {"width": 390, "height": 844})
    page = tab.page
    try:
        assert page.evaluate("!!document.querySelector('#mobile-bar #bar-controls')"), "controls not in the phone bar"
        page.locator("#account-menu-btn").click()
        assert page.locator("#account-menu").is_visible()
        assert not tab.errors, tab.errors
    finally:
        tab.close()


def test_the_posts_feed_switches_to_the_table_and_back(browser, app_url):
    """Spec 018: feed ↔ table, both drawing the same posts."""
    tab = _Watched(browser, app_url, {"width": 1400, "height": 900})
    page = tab.page
    try:
        tab.open("#/posts")
        for view in ("table", "feed"):
            page.locator(f"[data-view={view}]").first.click()
            page.wait_for_load_state("networkidle")
            page.wait_for_function("() => document.body.innerText.includes('Commissions open this weekend')",
                                   timeout=3000)
        assert not tab.errors, tab.errors
    finally:
        tab.close()


def test_the_composer_previews_what_you_type(browser, app_url):
    """Spec 018: what you type shows up in the per-site preview."""
    tab = _Watched(browser, app_url, {"width": 1400, "height": 900})
    page = tab.page
    try:
        tab.open("#/posts/new")
        page.locator("#post-body").fill("Testing the preview, fox 🦊")
        page.wait_for_function(
            "() => (document.getElementById('pp-preview') || {innerText: ''}).innerText.includes('Testing the preview')",
            timeout=5000)
        assert not tab.errors, tab.errors
    finally:
        tab.close()


def test_hiding_the_platforms_you_dont_use_sticks(browser, app_url):
    """Spec 020: "Hide all" on the not-set-up sites hides them, says so, and survives a reload."""
    tab = _Watched(browser, app_url, {"width": 1400, "height": 900})
    page = tab.page
    try:
        tab.open("#/platforms")
        page.locator("[data-act=hide-unset]").click()
        page.wait_for_selector(".ph-hidden-line", timeout=3000)
        assert not page.locator("#ph-unset-h").count(), "the not-set-up list is still showing"
        hidden = page.evaluate("fetch('/api/settings/preferences').then(r => r.json()).then(p => p.hidden_platforms)")
        assert hidden and not set(hidden) & set(SEEDED), f"hid the wrong ones: {hidden}"
        # A reload must still honour it. 4.54.6: the first page used to draw before the saved
        # preferences arrived, so about one load in three listed the hidden sites again — hence
        # several reloads, not one.
        for _ in range(3):
            page.reload(wait_until="networkidle")
            page.wait_for_selector(".ph-sec", timeout=5000)
            assert page.locator(".ph-hidden-line").count(), "after a reload the hidden platforms are back"
            assert not page.locator("#ph-unset-h").count(), "after a reload the not-set-up list is back"
        assert not tab.errors, tab.errors
    finally:
        tab.close()


@pytest.mark.parametrize("mode", ["default", "brut"])
def test_the_top_bar_keeps_the_bell_and_menu_on_screen(browser, app_url, mode):
    """4.54.6: in the top bar the links never shrink, so below ~1540px they pushed the bell and the
    account menu (Theme, Settings, Sign out) off the right edge — on most laptops. Every width from the
    phone breakpoint up must keep the 18+ pill, the bell and the account button fully on screen."""
    tab = _Watched(browser, app_url, {"width": 1920, "height": 900})
    page = tab.page
    try:
        if mode != "default":
            page.evaluate("m => { document.documentElement.dataset.mode = m; }", mode)
        fails = []
        for w in sorted(set(range(770, 1930, 10)) | {769, 899, 900, 1199, 1200, 1399, 1400, 1719, 1720}):
            page.set_viewport_size({"width": w, "height": 900})
            page.wait_for_timeout(30)
            off = page.evaluate("""() => ['sfw-toggle-btn', 'bell-slot', 'account-menu-btn'].filter(id => {
                const b = document.getElementById(id).getBoundingClientRect();
                return !(b.width > 0 && b.left >= 0 && b.right <= innerWidth && b.top >= 0 && b.bottom <= innerHeight);
            })""")
            if off:
                fails.append(f"{w}px: {', '.join(off)} off screen")
        assert not fails, "\n".join(fails)
    finally:
        tab.close()


def test_account_rows_fit_on_a_phone(browser, app_url):
    """ACCTROWS (phone screenshot, 2026-10-06): each account row ran off the right edge —
    Rename and the buttons after it were cut. Every control stays inside its card at 390px."""
    tab = _Watched(browser, app_url, {"width": 390, "height": 844})
    page = tab.page
    try:
        tab.open("#/accounts")
        page.wait_for_selector(".acct-card", timeout=5000)
        spill = page.evaluate("""() => {
            const out = [];
            for (const card of document.querySelectorAll('.acct-card')) {
                const edge = card.getBoundingClientRect().right + 0.5;
                for (const el of card.querySelectorAll('button, label, select, .acct-stat')) {
                    const r = el.getBoundingClientRect();
                    if (r.width && r.right > edge) out.push((el.textContent || el.tagName).trim().slice(0, 20));
                }
            }
            return out;
        }""")
        assert not spill, f"controls past the card's right edge: {spill}"
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"), "the page scrolls sideways"
        assert not tab.errors, tab.errors
    finally:
        tab.close()


def test_the_phone_bar_covers_the_top_edge_when_scrolled(browser, app_url):
    """PHONEBAR2 (operator's iPhone screenshots, 2026-10-08): Library cards scrolled up behind the
    clock above the bar. The bar's backing is a real fixed element from the very top (iOS Safari
    fills its status-bar area from one and ignores pseudo-elements), solid, and nothing on the
    page shows through the top strip once scrolled."""
    tab = _Watched(browser, app_url, {"width": 390, "height": 844})
    page = tab.page
    try:
        tab.open("#/library")
        page.evaluate("window.scrollTo(0, 600)")
        page.wait_for_timeout(300)
        info = page.evaluate("""() => {
            const bg = document.getElementById('mobile-bar-bg');
            const cs = getComputedStyle(bg), r = bg.getBoundingClientRect();
            const hit = document.elementFromPoint(200, 4);
            return {pos: cs.position, top: r.top, h: r.height, w: r.width, color: cs.backgroundColor,
                    blur: cs.backdropFilter, hitIsBar: hit === bg || !!hit.closest('#mobile-bar, .hamburger-btn, #poll-progress-bar'),   // a poll left running by an earlier test draws its bar here: chrome, not page
                    hit: hit.tagName + '#' + hit.id + '.' + hit.className + ' < ' + (hit.parentElement ? hit.parentElement.id + '.' + hit.parentElement.className : '')};
        }""")
        assert info["pos"] == "fixed" and info["top"] == 0 and info["h"] >= 64 and info["w"] >= 389, info
        assert info["color"].startswith("rgb(") or info["color"].endswith(", 1)"), info   # opaque
        assert info["blur"] in ("none", ""), info
        assert info["hitIsBar"], f"page content shows at the very top while scrolled: {info['hit']}"
        assert not tab.errors, tab.errors
    finally:
        tab.close()


def test_the_open_drawer_is_not_covered_on_a_phone(browser, app_url):
    """DRAWERTOP (operator's screenshot, 2026-10-08): with the menu open on the Library, the Filters
    pill covered the PawPoller name and the 18+ badge covered ☰, which moves to the drawer's edge
    to close it. While the drawer is open nothing sits on it, and ☰ can be tapped."""
    tab = _Watched(browser, app_url, {"width": 390, "height": 844})
    page = tab.page
    try:
        tab.open("#/library")
        page.evaluate("window.scrollTo(0, 900)")
        page.wait_for_timeout(400)
        page.locator(".hamburger-btn").click()
        page.wait_for_timeout(400)          # the drawer slides in
        out = page.evaluate("""() => {
            const at = (el) => { const r = el.getBoundingClientRect();
                return document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); };
            const ham = document.querySelector('.hamburger-btn');
            const brand = document.querySelector('.sidebar .sidebar-header');
            const hit = at(brand);
            return {hamOnTop: at(ham)?.closest('.hamburger-btn') === ham,
                    brandOnTop: !!(hit && hit.closest('.sidebar')),
                    barHidden: getComputedStyle(document.getElementById('mobile-bar')).visibility === 'hidden'};
        }""")
        assert out["hamOnTop"], "☰ (the drawer's close button) is covered"
        assert out["brandOnTop"], "something covers the top of the open drawer"
        assert out["barHidden"], out
        page.locator(".hamburger-btn").click()
        page.wait_for_timeout(400)
        assert page.evaluate("getComputedStyle(document.getElementById('mobile-bar')).visibility") == "visible"
        assert not tab.errors, tab.errors
    finally:
        tab.close()


def test_the_age_question_and_the_under_18_lock(browser, app_url):
    """LEGALPAGES (4.58.0): an install with no answer asks once; answering "under 18" keeps safe mode on
    (the 18+ pill won't switch it off) and greys Mature / Adult in rating menus."""
    config.save_settings({"age_band": ""})
    tab = _Watched(browser, app_url, {"width": 1400, "height": 900})
    page = tab.page
    try:
        page.wait_for_selector("#age-ask", timeout=5000)
        page.locator("#age-ask-minor").click()
        page.wait_for_function("() => !document.getElementById('age-ask')", timeout=3000)
        assert page.evaluate("document.documentElement.dataset.ageLocked") == "1"
        assert page.evaluate("document.documentElement.dataset.sfw") == "1"
        # The pill is aria-disabled (Playwright won't click that), so press it as a tap would.
        assert page.evaluate("document.getElementById('sfw-toggle-btn').getAttribute('aria-disabled')") == "true"
        page.evaluate("document.getElementById('sfw-toggle-btn').click()")
        assert page.evaluate("document.documentElement.dataset.sfw") == "1", "the pill turned safe mode off"
        tab.open("#/posts/new")
        page.locator("#post-rating").focus()
        disabled = page.evaluate("[...document.querySelectorAll('#post-rating option')]"
                                 ".filter(o => o.disabled).map(o => o.value)")
        assert "general" not in disabled and set(disabled) >= {"mature", "adult"}, disabled
        assert not tab.errors, tab.errors
    finally:
        tab.close()
        config.save_settings({"age_band": "adult"})


def test_gamification_is_asked_and_off_hides_it(browser, app_url):
    """22 Oct: levels, medals and rewards are a choice. Unanswered, the app asks on load; "No
    thanks" hides Laurels and every level surface, and Laurels offers the way back on."""
    config.delete_settings_keys(["levels_enabled"])
    tab = _Watched(browser, app_url, {"width": 390, "height": 844})
    page = tab.page
    try:
        page.wait_for_selector("#fun-ask", timeout=8000)
        page.click("#fun-ask-no")
        page.wait_for_selector("#fun-ask", state="detached")
        assert config.get_settings()["levels_enabled"] is False
        page.wait_for_timeout(300)
        assert page.evaluate("document.documentElement.dataset.gamification") == "off"
        # Spec 053: Laurels lives in the side menu (the phone bar leads with Start); off hides it.
        laurels_shown = "getComputedStyle(document.querySelector('.nav-link[data-page=\"laurels\"]')).display !== 'none'"
        assert not page.evaluate(laurels_shown)
        tab.open("#/laurels")
        page.click("#lr-turn-on")
        page.wait_for_selector(".lr-eyebrow")                                           # the real Laurels page
        assert config.get_settings()["levels_enabled"] is True
        assert page.evaluate(laurels_shown)
        page.click("#account-menu-btn")                                                 # the menu's switch
        sw = page.locator('[data-acct="gamification"]')
        assert sw.get_attribute("aria-checked") == "true" and sw.inner_text().strip().endswith("On")
        sw.click()
        page.wait_for_function("() => document.documentElement.dataset.gamification === 'off'")
        assert config.get_settings()["levels_enabled"] is False
        assert sw.get_attribute("aria-checked") == "false"
        assert not page.locator("#acct-level").is_visible()                            # no level under your name
        assert not page.locator("#acct-next").is_visible()
        assert not page.evaluate(laurels_shown)
        page.reload(wait_until="networkidle")
        page.wait_for_timeout(1500)
        assert page.locator("#fun-ask").count() == 0                                    # answered: never asked again
        assert not tab.errors, tab.errors
    finally:
        tab.close()

def _sample_story(root: Path, chapters: int = 3) -> str:
    """A chaptered story on disk, the shape the editor writes (MASTER.md, story.json, split chapters)."""
    import json
    d = root / "Sample_Story"
    (d / "Markdown").mkdir(parents=True)
    (d / "Chapters" / "BBCode").mkdir(parents=True)
    bodies = [f"# Chapter {i}: Part {i}\n\nSample chapter {i}, a few words long." for i in range(1, chapters + 1)]
    (d / "Markdown" / "MASTER.md").write_text("# Sample Story\n\n" + "\n\n".join(bodies) + "\n", encoding="utf-8")
    info = [{"index": i, "title": f"Part {i}", "words": 7} for i in range(1, chapters + 1)]
    for c in info:
        (d / "Chapters" / "BBCode" / f"Chapter_{c['index']}_Part_{c['index']}.txt").write_text(
            f"Sample chapter {c['index']}.", encoding="utf-8")
    (d / "Chapters" / "split_manifest.json").write_text(json.dumps({"chapters": [
        {"index": c["index"], "title": c["title"], "filename": f"Chapter_{c['index']}_Part_{c['index']}",
         "word_count": 7, "files": {"bbcode": f"BBCode/Chapter_{c['index']}_Part_{c['index']}.txt"}}
        for c in info]}), encoding="utf-8")
    (d / "story.json").write_text(json.dumps({
        "title": "Sample Story", "author": "Inkwolf", "description": "A sample.", "summary": "A sample.",
        "rating": "general", "word_count": 7 * chapters, "chapters": chapters, "chapter_info": info,
        "tags": {"default": ["fox", "story", "adventure", "anthro"]}, "platforms": {"ib": {}}}), encoding="utf-8")
    return d.name


@pytest.mark.parametrize("viewport", [{"width": 1280, "height": 900}, {"width": 390, "height": 844}],
                         ids=["desktop", "phone"])
def test_scheduling_a_storys_chapters_takes_few_clicks(browser, app_url, tmp_path, viewport):
    """Spec 053 SC-001: from a cold start, every chapter of a story goes on a weekly schedule to one
    site in eight clicks or fewer. It used to be ~34 for ten chapters, through the Publish Check."""
    from database.db import get_connection
    name = _sample_story(tmp_path)
    config.save_settings({"posting_story_archive_path": str(tmp_path)})
    tab = _Watched(browser, app_url, viewport)
    page = tab.page
    clicks = 0

    def click(sel):
        nonlocal clicks
        page.locator(sel).first.click()
        clicks += 1

    try:
        page.wait_for_selector(".start-card")                                  # Start is the home screen
        click('.start-card[href="#/start/schedule"]')
        click('[data-start-pick="story"]')
        click(".wp-card")
        page.wait_for_selector('.ss-site-check[value="ib"]:not([disabled])', timeout=10000)
        click('.ss-site-check[value="ib"]')
        page.wait_for_selector("[data-ss-next]:not([disabled])")              # the check ran: no problems
        click("[data-ss-next]")                                                # → When (a week, 8 pm tomorrow)
        click("[data-ss-next]")                                                # → Check
        page.wait_for_selector(".ss-cal-day.is-mine")                          # the run, on a calendar
        page.wait_for_selector("[data-ss-next]:not([disabled])")
        click("[data-ss-next]")                                                # Schedule
        page.wait_for_selector(".ss-sheet", state="detached", timeout=10000)
        assert clicks <= 8, clicks
        conn = get_connection()
        try:
            rows = conn.execute("SELECT chapter_index, scheduled_at FROM posting_queue WHERE story_name = ? AND "
                                "platform = 'ib' AND status = 'pending' ORDER BY chapter_index", (name,)).fetchall()
            conn.execute("DELETE FROM posting_queue WHERE story_name = ?", (name,))
            conn.commit()
        finally:
            conn.close()
        assert [r[0] for r in rows] == [1, 2, 3], rows
        assert not tab.errors, tab.errors
    finally:
        tab.close()
        config.delete_settings_keys(["posting_story_archive_path"])

def test_the_drip_panel_leaves_out_sites_that_take_the_whole_story(browser, app_url, tmp_path):
    """LONECHAPTER: AO3 was offered here, and got every chapter at once, then the whole work again per chapter."""
    name = _sample_story(tmp_path)
    config.save_settings({"posting_story_archive_path": str(tmp_path)})
    tab = _Watched(browser, app_url, {"width": 1280, "height": 900})
    page = tab.page
    try:
        page.evaluate("n => PublishCheck.open(n)", name)
        page.locator("#publish-check-drip").click()
        page.wait_for_selector("#drip-panel .drip-plat-check")
        offered = set(page.locator("#drip-panel .drip-plat-check").evaluate_all("els => els.map(e => e.value)"))
        assert "ib" in offered and not offered & {"ao3", "sqw", "sf"}, offered
        assert "Not here: AO3" in page.locator("#drip-panel").inner_text()
        assert not tab.errors, tab.errors
    finally:
        tab.close()
        config.delete_settings_keys(["posting_story_archive_path"])


def test_the_grid_asks_before_a_second_copy(browser, app_url, tmp_path):
    """LOSTANSWER: a site that never answered may have the story, so the grid says so and asks first."""
    from database import posting_queries as pq
    from database.db import get_connection
    name = _sample_story(tmp_path)
    config.save_settings({"posting_story_archive_path": str(tmp_path)})
    conn = get_connection()
    try:
        acct = conn.execute("SELECT account_id FROM accounts WHERE platform = 'ib'").fetchone()[0]
        pq.upsert_publication(conn, name, 1, "ib", account_id=acct, status="failed")
        pq.log_posting_action(conn, "ib", name, 1, action="post", status="unconfirmed", account_id=acct)
    finally:
        conn.close()
    tab = _Watched(browser, app_url, {"width": 1280, "height": 900})
    page, asked, sent = tab.page, [], []
    page.on("dialog", lambda d: (asked.append(d.message), d.dismiss()))
    page.on("request", lambda r: sent.append(r.url) if r.method == "POST" and r.url.endswith("/publish") else None)
    try:
        page.evaluate("n => PublishCheck.open(n)", name)
        page.locator('[title*="May be there already"]').first.click()
        page.locator('[data-publish-action="post"]').click()
        page.wait_for_function("() => true")
        assert asked and "may be there already" in asked[0] and not sent, (asked, sent)
        assert not tab.errors, tab.errors
    finally:
        tab.close()
        config.delete_settings_keys(["posting_story_archive_path"])


def test_signing_in_does_not_double_the_page_listeners(browser, app_url):
    """The sign-in ran App.init() a second time, so each press and each page change was handled twice."""
    tab = _Watched(browser, app_url, {"width": 1280, "height": 900})
    page = tab.page
    try:
        tab.ctx.clear_cookies()
        page.goto(app_url + "/?signed-out=1", wait_until="networkidle")
        page.fill("#dash-login-username", "inkwolf")
        page.fill("#dash-login-password", "sample-password")
        page.click("#dash-login-submit")
        page.wait_for_selector("#dash-login-submit", state="detached")
        page.wait_for_load_state("networkidle")
        assert "dashboard-login" not in page.url
        page.evaluate("() => { window.__n = 0; const r = App.route; App.route = function () { window.__n++; return r.apply(this, arguments); }; }")
        page.evaluate("() => { location.hash = '#/library'; }")
        page.wait_for_load_state("networkidle")
        assert page.evaluate("window.__n") == 1
    finally:
        tab.close()


def test_the_sheet_takes_a_short_gap_and_moves_one_chapter(browser, app_url, tmp_path):
    """Amendment A: "Other gap" down to minutes, and Move shifts one chapter while the rest keep theirs."""
    from database.db import get_connection
    name = _sample_story(tmp_path)
    config.save_settings({"posting_story_archive_path": str(tmp_path)})
    tab = _Watched(browser, app_url, {"width": 390, "height": 844})
    page = tab.page
    try:
        tab.open(f"#/library/work/{name}?schedule=1")
        page.wait_for_selector('.ss-site-check[value="ib"]')
        page.check('.ss-site-check[value="ib"]')
        page.wait_for_selector("[data-ss-next]:not([disabled])")
        page.click("[data-ss-next]")
        page.select_option("#ss-every", "30")
        page.wait_for_selector("[data-ss-next]:not([disabled])")
        page.click("[data-ss-next]")
        page.wait_for_selector(".ss-list li")
        page.click('[data-ss-move="2"]')
        page.fill('[data-ss-movebox="2"] input', "2031-03-01T09:15")
        page.wait_for_selector('.ss-list li[data-ch="2"] .ss-pill')
        page.wait_for_selector("[data-ss-next]:not([disabled])")
        page.click("[data-ss-next]")
        page.wait_for_selector(".ss-sheet", state="detached", timeout=10000)
        conn = get_connection()
        try:
            rows = dict(conn.execute("SELECT chapter_index, scheduled_at FROM posting_queue WHERE story_name = ? "
                                     "AND platform = 'ib' AND status = 'pending'", (name,)).fetchall())
            conn.execute("DELETE FROM posting_queue WHERE story_name = ?", (name,))
            conn.commit()
        finally:
            conn.close()
        from datetime import datetime as _dt
        t1, t3 = (_dt.fromisoformat(rows[c].replace(" ", "T")) for c in (1, 3))
        assert (t3 - t1).total_seconds() == 60 * 60, rows                     # 30 minutes apart, ch 2 out of line
        assert rows[2].startswith("2031-02-28") or rows[2].startswith("2031-03-01"), rows   # 9:15 Sydney = UTC day before
        assert not tab.errors, tab.errors
    finally:
        tab.close()
        config.delete_settings_keys(["posting_story_archive_path"])


# ── Spec 089: the announcement bar, and closing a Needs attention alert ────────

_HOSTILE = '<img src=x onerror="window.__pwned=1">Sign in again'
_FIXED_LINE = "PawPoller never asks you to download anything from an address in an announcement."


@pytest.fixture
def announcement(monkeypatch, tmp_path):
    """A signed set this copy trusts, whose words are as hostile as words can be."""
    import base64
    import json

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    import announce
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setattr(announce, "PUBLIC_KEYS", {"t1": base64.b64encode(public).decode()})
    monkeypatch.setattr(announce, "_state_path", lambda: tmp_path / "announce_state.json")
    now, fmt = datetime.now(timezone.utc), "%Y-%m-%dT%H:%M:%SZ"
    payload = json.dumps({"kind": "pawpoller-announcements", "issued_at": now.strftime(fmt), "items": [{
        "id": "sample-notice", "level": "urgent", "title": _HOSTILE,
        "body": "First line.\n<b>bold?</b> https://example.com/fix",
        "starts": (now - timedelta(days=1)).strftime(fmt), "ends": (now + timedelta(days=3)).strftime(fmt)}]}).encode()
    raw = json.dumps({"v": 1, "key": "t1", "payload": base64.b64encode(payload).decode(),
                      "sig": base64.b64encode(key.sign(announce.PREFIX + payload)).decode()}).encode()
    announce._save(raw, now.strftime(fmt))
    config.save_settings({"announcements_enabled": True, "announce_closed": []})
    yield
    config.delete_settings_keys(["announcements_enabled", "announce_closed"])


def test_bar_text_is_never_markup(browser, app_url, announcement):
    """The bar is on every page, says its level in a word, and an announcement's text stays text."""
    tab = _Watched(browser, app_url, {"width": 1400, "height": 900})
    page = tab.page
    try:
        for h in ("#/platforms", "#/library", "#/settings"):
            tab.open(h)
            page.wait_for_selector("#pp-announce:not([hidden])", timeout=4000)
        bar = page.locator("#pp-announce")
        assert bar.locator(".pp-announce-level").inner_text() == "Urgent"
        assert bar.locator(".pp-announce-title").inner_text() == _HOSTILE
        assert page.evaluate("window.__pwned") is None, "the announcement's text ran as script"
        assert bar.locator("img, a, b, script, iframe").count() == 0
        assert not tab.errors, tab.errors
    finally:
        tab.close()


def test_details_ends_with_the_fixed_line(browser, app_url, announcement):
    tab = _Watched(browser, app_url, {"width": 1400, "height": 900})
    page = tab.page
    try:
        tab.open("#/platforms")
        details = page.locator(".pp-announce-details")
        assert details.get_attribute("aria-expanded") == "false" and not page.locator("#pp-announce-more").is_visible()
        details.click()
        assert details.get_attribute("aria-expanded") == "true"
        lines = page.locator("#pp-announce-more p").all_inner_texts()
        assert lines == ["First line.\n<b>bold?</b> https://example.com/fix", _FIXED_LINE]
        assert page.locator("#pp-announce a").count() == 0, "an address in an announcement is never a link"
        details.click()
        assert not page.locator("#pp-announce-more").is_visible()
    finally:
        tab.close()


def test_closing_the_bar_sticks_after_reload(browser, app_url, announcement):
    tab = _Watched(browser, app_url, {"width": 1400, "height": 900})
    page = tab.page
    try:
        tab.open("#/platforms")
        page.get_by_role("button", name="Close this announcement").click()
        page.wait_for_selector("#pp-announce", state="hidden", timeout=3000)
        page.reload(wait_until="networkidle")
        tab.open("#/library")
        assert not page.locator("#pp-announce").is_visible(), "a closed announcement came back"
        assert not tab.errors, tab.errors
    finally:
        tab.close()


def test_the_bar_fits_on_a_phone(browser, app_url, announcement):
    tab = _Watched(browser, app_url, {"width": 390, "height": 844})
    page = tab.page
    try:
        tab.open("#/platforms")
        page.wait_for_selector("#pp-announce:not([hidden])", timeout=4000)
        page.locator(".pp-announce-details").click()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "the bar scrolls sideways"
        box = page.locator(".pp-announce-x").bounding_box()
        assert box["width"] >= 24 and box["height"] >= 24 and box["x"] + box["width"] <= 390
    finally:
        tab.close()


@pytest.mark.parametrize("viewport", [{"width": 1400, "height": 900}, {"width": 390, "height": 844}],
                         ids=["computer", "phone"])
def test_closing_an_alert_folds_it_and_show_brings_it_back(browser, app_url, monkeypatch, viewport):
    from routes import api
    ok = {"configured": True, "session": {}, "last_poll_status": "ok", "last_poll_error": None,
          "last_poll_at": None, "next_poll_at": None, "throttled_until": None}
    health = {"fa": dict(ok), "ws": dict(ok, last_poll_status="error", last_poll_error="HTTP 500 from the site")}
    monkeypatch.setattr(api, "_health_snapshot", lambda settings=None: health)
    monkeypatch.setattr(config, "credential_age_report",
                        lambda settings=None: [{"code": "fa", "age_days": 50, "ttl_days": 45}])
    config.save_settings({"alerts_closed": {}, "hidden_platforms": []})
    tab = _Watched(browser, app_url, viewport)
    page = tab.page
    try:
        tab.open("#/platforms")
        page.wait_for_selector(".ph-alert", timeout=5000)
        assert page.locator(".ph-alert").count() == 2
        page.get_by_role("button", name="Close: FurAffinity: login has probably expired").click()
        page.wait_for_selector(".ph-closed-line", timeout=3000)
        assert page.locator(".ph-alert").count() == 1
        assert page.locator(".ph-closed-line").inner_text().startswith("1 closed")
        assert "2 need you" in " ".join(page.locator(".ph-summary").inner_text().split()), \
            "closing must not hide that a site needs you"
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.reload(wait_until="networkidle")
        page.wait_for_selector(".ph-closed-line", timeout=5000)
        assert page.locator(".ph-alert").count() == 1, "after a reload the closed alert is back"
        page.locator("[data-act=show-alerts]").click()
        page.wait_for_selector(".ph-closed-line", state="detached", timeout=3000)
        assert page.locator(".ph-alert").count() == 2
        page.locator("[data-act=close-alerts]").click()
        page.wait_for_selector(".ph-closed-line", timeout=3000)
        assert page.locator(".ph-alert").count() == 0 and page.locator("#ph-att-h").count() == 1, \
            "with everything closed the heading and the way back must stay"
        assert page.locator(".ph-closed-line").inner_text().startswith("2 closed")
        assert not tab.errors, tab.errors
    finally:
        tab.close()
        config.delete_settings_keys(["alerts_closed"])


_CONTRAST_JS = """
() => {
  const cv = document.createElement('canvas'); cv.width = cv.height = 1;
  const ctx = cv.getContext('2d', { willReadFrequently: true });
  const rgb = (css) => { ctx.clearRect(0, 0, 1, 1); ctx.fillStyle = '#000'; ctx.fillStyle = css; ctx.fillRect(0, 0, 1, 1);
                         return [...ctx.getImageData(0, 0, 1, 1).data].slice(0, 3); };
  const lum = (c) => { const [r, g, b] = c.map(v => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; });
                       return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
  const ratio = (a, b) => { const x = lum(rgb(a)), y = lum(rgb(b)); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
  const bar = document.getElementById('pp-announce');
  const bg = getComputedStyle(bar).backgroundColor;
  const out = {};
  for (const sel of ['.pp-announce-level', '.pp-announce-title', '.pp-announce-details', '.pp-announce-x',
                     '.pp-announce-body', '.pp-announce-fixed'])
    out[sel] = ratio(getComputedStyle(bar.querySelector(sel)).color, bg);
  return out;
}
"""


def test_the_bar_is_readable_in_every_theme_at_every_level(browser, app_url, announcement):
    """Gap check (FR-007): coloured words on a tint of the same colour fell below 4.5:1 in most themes."""
    themes = sorted(set(re.findall(r'^\[data-theme="([a-z0-9_]+)"\] \{', (ROOT / "frontend/css/tokens.css").read_text(encoding="utf-8"), re.M)))
    assert len(themes) >= 14, themes
    tab = _Watched(browser, app_url, {"width": 1400, "height": 900})
    page = tab.page
    try:
        tab.open("#/platforms")
        page.wait_for_selector(".pp-announce-details", timeout=4000)
        page.locator(".pp-announce-details").click()
        low = []
        for theme in ["", *themes]:
            page.evaluate("t => { if (t) document.documentElement.dataset.theme = t; else delete document.documentElement.dataset.theme; }", theme)
            for level in ("info", "heads-up", "urgent"):
                page.evaluate("l => { document.getElementById('pp-announce').className = 'pp-announce pp-announce--' + l; }", level)
                for sel, r in page.evaluate(_CONTRAST_JS).items():
                    if r < 4.5:
                        low.append(f"{theme or 'default'} / {level} / {sel}: {r:.2f}")
        assert not low, low
    finally:
        tab.close()


def test_an_unchanged_refresh_leaves_the_bar_and_the_focus_alone(browser, app_url, announcement):
    """The half-hourly refresh must not make a screen reader read the bar again or drop the keyboard focus."""
    tab = _Watched(browser, app_url, {"width": 1400, "height": 900})
    page = tab.page
    try:
        tab.open("#/platforms")
        page.wait_for_selector(".pp-announce-details", timeout=4000)
        page.locator(".pp-announce-details").focus()
        page.evaluate("document.querySelector('.pp-announce-title').dataset.same = '1'")
        page.evaluate("window.AnnounceBar.refresh()")
        page.wait_for_load_state("networkidle")
        page.wait_for_timeout(200)
        assert page.evaluate("document.querySelector('.pp-announce-title').dataset.same") == "1", "the bar was redrawn"
        assert page.evaluate("document.activeElement.className") == "pp-announce-details"
        assert page.locator("#pp-announce").get_attribute("role") == "status"
    finally:
        tab.close()


@pytest.mark.parametrize("mode", ["schedule", "post"])
@pytest.mark.parametrize("width", [1400, 390], ids=["computer", "phone"])
def test_the_piece_picker_offers_upload(browser, app_url, mode, width):
    """PICKUPLOAD: when the piece to schedule or post isn't in the Library yet, the picker has a way to add it."""
    tab = _Watched(browser, app_url, {"width": width, "height": 844})
    page = tab.page
    try:
        tab.open(f"#/start/{mode}")
        page.locator('[data-start-pick="artwork"]').click()
        more = page.locator(".wp-root [data-wp-more]")
        more.wait_for()
        assert more.inner_text() == "Upload new artwork"
        box = more.bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= width, box
        more.click()
        page.wait_for_selector(".wp-root", state="detached")
        assert page.evaluate("location.hash") == "#/artwork/new"
        page.goto(f"{app_url}/#/start/{mode}")
        page.locator('[data-start-pick="story"]').click()
        page.wait_for_selector(".wp-root .wp-grid")
        assert page.locator(".wp-root [data-wp-more]").count() == 0      # only the artwork picker has it
        assert not tab.errors, tab.errors
    finally:
        tab.close()


@pytest.mark.parametrize("width", [1400, 390], ids=["computer", "phone"])
def test_a_refused_site_says_why_on_the_row(browser, app_url, width):
    """PUBLISHTO: the site list says what it is, a refused site's reason is words under the row (a phone has
    no tooltip), and gating a row never re-enables the box of a site with no account."""
    tab = _Watched(browser, app_url, {"width": width, "height": 844})
    page = tab.page
    try:
        tab.open("#/artwork/new")
        page.wait_for_selector("#art-platforms .other-sites")
        assert "Tick the sites to post to" in page.locator("#art-platforms .artwork-plat-hint").inner_text()
        got = page.evaluate("""() => {
            const q = s => document.querySelector('#art-platforms ' + s);
            const on = q('.artwork-plat-row[data-platform]:not(.is-unavailable):not([hidden])');
            const off = q('.other-sites .artwork-plat-row[data-platform]');
            const box = r => r.querySelector('.art-plat-check');
            const out = { offBefore: box(off).disabled };
            Artwork._gateRow(off, true, '');
            out.offAfterOk = box(off).disabled;
            Artwork._gateRow(off, false, 'No');
            Artwork._gateRow(off, true, '');
            out.offAfterRefusedThenOk = box(off).disabled;
            box(on).checked = true;
            Artwork._gateRow(on, false, '<b>Adult work</b> is not allowed');
            const why = on.querySelector('.artwork-plat-why');
            const r = why.getBoundingClientRect();
            Object.assign(out, { refusedDisabled: box(on).disabled, refusedChecked: box(on).checked,
                why: why.textContent, markup: why.children.length, left: r.left, right: r.right,
                seen: getComputedStyle(why).opacity });
            Artwork._gateRow(on, true, '');
            out.backOn = !box(on).disabled && !on.querySelector('.artwork-plat-why');
            return out;
        }""")
        assert got["offBefore"] and got["offAfterOk"] and got["offAfterRefusedThenOk"], got
        assert got["refusedDisabled"] and not got["refusedChecked"], got
        assert got["why"] == "<b>Adult work</b> is not allowed" and got["markup"] == 0, got
        assert got["left"] >= 0 and got["right"] <= width and got["seen"] == "1", got
        assert got["backOn"], got
        assert not tab.errors, tab.errors
    finally:
        tab.close()


def test_scheduled_turns_posting_on_in_one_click(browser, app_url):
    """POSTPAUSE (4.93.1): a tester's scheduled posts sat unsent for days with the switch off two menus away."""
    config.save_settings({"posting_enabled": False})
    tab = _Watched(browser, app_url, {"width": 1400, "height": 900})
    page = tab.page
    try:
        tab.open("#/posting/queue")
        page.get_by_role("button", name="Turn posting on").click()
        page.wait_for_selector("text=Posting is switched off", state="detached", timeout=4000)
        assert config.get_settings()["posting_enabled"] is True
        assert not tab.errors, tab.errors
    finally:
        tab.close()


def test_turn_posting_on_says_why_when_it_cant(browser, app_url):
    """Release security review (4.93.1, Low): a refused save, such as the 403 a remote browser gets on an install with
    no password, left the button greyed out and said nothing."""
    config.save_settings({"posting_enabled": False})
    tab = _Watched(browser, app_url, {"width": 1400, "height": 900})
    page = tab.page
    try:
        tab.open("#/posting/queue")
        page.route("**/api/posting/settings", lambda r: r.fulfill(status=403, json={"detail": "Refused"})
                   if r.request.method == "POST" else r.continue_())
        with page.expect_event("dialog", timeout=4000) as said:
            page.get_by_role("button", name="Turn posting on").click()
        assert said.value.message.startswith("Could not turn posting on")
        said.value.accept()
        assert page.locator("[data-posting-on]").is_enabled()
        assert config.get_settings()["posting_enabled"] is False
        assert not [e for e in tab.errors if "403" not in e], tab.errors          # only the refusal it was given
    finally:
        tab.close()


def test_the_settings_posting_switch_saves_on_click(browser, app_url):
    """It saved only through the Save button a screen below it, so a click alone changed nothing."""
    config.save_settings({"posting_enabled": False})
    tab = _Watched(browser, app_url, {"width": 1400, "height": 900})
    page = tab.page
    try:
        tab.open("#/settings/publishing")
        page.locator("details:has(#posting-enabled-toggle) > summary").click()      # the Publishing section opens
        row = page.locator("label:has(#posting-enabled-toggle)")
        row.click()
        page.wait_for_selector("#posting-enabled-status:has-text('Posting is on.')", timeout=4000)
        assert config.get_settings()["posting_enabled"] is True
        # Switched off elsewhere (another tab, a move) while this tab still shows it on: Save leaves it off.
        config.save_settings({"posting_enabled": False})
        page.locator("#save-posting-settings-btn").click()
        page.wait_for_selector("#posting-settings-status:has-text('Saved!')", timeout=4000)
        assert config.get_settings()["posting_enabled"] is False
        config.save_settings({"posting_enabled": True})
        row.click()
        page.wait_for_selector("#posting-enabled-status:has-text('Posting is off.')", timeout=4000)
        assert config.get_settings()["posting_enabled"] is False
        assert not tab.errors, tab.errors
    finally:
        tab.close()


@pytest.mark.parametrize("width", [1400, 390], ids=["computer", "phone"])
def test_other_peoples_posts_are_junked_and_restored_in_one_go(browser, app_url, tmp_path, width):
    """LIBOTHERS (4.93.11): the Library shows the pieces made from posts the user only reposted; "Select all shown",
    untick one to keep, "Move to junk"; the junk view restores them the same way."""
    from database import masterpiece_queries as mq
    from database.db import get_connection
    for n in ("Mine", "Theirs_1", "Theirs_2", "Theirs_3"):
        (tmp_path / n).mkdir()
        (tmp_path / n / "artwork.json").write_text('{"title": "%s", "rating": "general"}' % n, encoding="utf-8")
    config.save_settings({"artwork_archive_path": str(tmp_path)})
    conn = get_connection()
    for n in ("Mine", "Theirs_1", "Theirs_2", "Theirs_3"):
        conn.execute("INSERT INTO publications (content_type, story_name, platform, external_id, status) VALUES "
                     "('artwork', ?, 'tw', ?, 'posted')", (n, n))
        if n != "Mine":
            conn.execute("INSERT INTO others_posts (platform, submission_id, account_id, data) VALUES ('tw', ?, 1, '{}')", (n,))
    conn.commit()
    tab = _Watched(browser, app_url, {"width": width, "height": 844})
    page = tab.page
    asked, agree = [], [False, True]

    def answer(d):
        asked.append(d.message)
        d.accept() if agree.pop(0) else d.dismiss()
    page.on("dialog", answer)

    def names():
        return sorted(page.evaluate("[...document.querySelectorAll('#shelf-grid .book[data-mp-name]')].map(b => b.dataset.mpName)"))

    def pick(status):
        if not page.locator("#shelf-status").is_visible():
            page.locator("#shelf-fab").click()
        page.locator("#shelf-status").select_option(status)

    def press(sel):
        b = page.locator(f'#mp-selbar [data-sel="{sel}"]')
        box = b.bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= width, (sel, box)
        b.click()

    def statuses():
        return {n: s for n, s in mq.statuses(conn).items() if s}
    try:
        tab.open("#/library/browse")
        assert names() == ["Mine", "Theirs_1", "Theirs_2", "Theirs_3"]            # nothing is hidden for the user
        page.locator("[data-mp-select]").click()
        page.locator('.book[data-mp-name="Mine"]').click()                        # ticked here, hidden by the filter next
        pick("others")
        assert names() == ["Theirs_1", "Theirs_2", "Theirs_3"]
        press("all")
        press("junk")
        assert "Move 4 pieces" in asked[0] and "1 of them isn't on the screen" in asked[0] and statuses() == {}
        press("none")
        press("all")
        page.locator('.book[data-mp-name="Theirs_2"]').click()                    # keep this one
        assert page.locator("#mp-selbar strong").inner_text() == "2 selected"
        page.screenshot(path=str(tmp_path / f"others-{width}.png"))
        press("junk")
        page.locator('.book[data-mp-name="Theirs_1"]').wait_for(state="detached")
        page.locator('.book[data-mp-name="Theirs_2"]').wait_for()                 # the shelf is drawn again
        assert names() == ["Theirs_2"]
        assert statuses() == {"Theirs_1": "junk", "Theirs_3": "junk"} and "on the screen" not in asked[1]
        assert all((tmp_path / n / "artwork.json").exists() for n in ("Theirs_1", "Theirs_3"))
        pick("junk")
        assert names() == ["Theirs_1", "Theirs_3"]
        assert page.locator('#mp-selbar [data-sel="post"], #mp-selbar [data-sel="junk"]').count() == 0
        press("all")
        press("restore")
        page.get_by_text("The junk bin is empty").wait_for()
        assert statuses() == {}
        assert not tab.errors, tab.errors
    finally:
        tab.close()
        conn.close()
