"""RENEWRACE: a sign-in saved while a poll, a post or a Test renews the old one wins, and an ordinary renewal is stored.
BARENAME: a name with no saved account starts no markup on the sites that read some."""
import asyncio

import pytest

import config
from database import accounts as adb
from database.db import get_connection
from posting import artist_credit


def _account(platform):
    conn = get_connection()
    try:
        return adb.get_default_account_id(conn, platform, create=True)
    finally:
        conn.close()


def _poll_sc(aid):
    from polling import sc_poller as m
    c = m._get_or_create_client(config.resolve_account_credentials("sc", aid, True))
    return c, lambda: m._persist_tokens(c, aid, True)


def _poll_yt(aid):
    from polling import yt_poller as m
    c = m._get_or_create_client(config.resolve_account_credentials("yt", aid, True))
    return c, lambda: m._persist_tokens(c, aid, True)


def _poll_fn(aid):
    from polling import fn_poller as m
    c = m._get_or_create_client(config.resolve_account_credentials("fn", aid, True))
    return c, lambda: m._persist_tokens(c, aid, True)


def _poll_ttv(aid):
    from polling import ttv_poller as m
    c = m.make_client(config.resolve_account_credentials("ttv", aid, True))
    return c, lambda: m.save_tokens(c, aid, True)


def _test_fn(aid):
    from clients.fn.client import FnClient
    from polling.account_probe import _persist_rotation
    creds = config.resolve_account_credentials("fn", aid, True)
    c = FnClient(refresh_token=creds["fn_refresh_token"])
    return c, lambda: _persist_rotation("fn", c, aid, True, creds)


def _post(module, cls, platform):
    def make(aid):
        import importlib
        p = getattr(importlib.import_module(f"posting.platforms.{module}"), cls)()
        p.account_id = aid
        p._push_rotated_creds = lambda _p: None
        got = p._ensure_client()
        c = asyncio.run(got) if asyncio.iscoroutine(got) else got
        return c, p._persist_tokens
    make.__name__ = f"post_{platform}"
    return make


CASES = [("sc", _poll_sc), ("yt", _poll_yt), ("fn", _poll_fn), ("ttv", _poll_ttv), ("fn", _test_fn),
         ("sc", _post("soundcloud", "SoundCloudPoster", "sc")), ("yt", _post("youtube", "YouTubePoster", "yt")),
         ("fn", _post("furrynetwork", "FurryNetworkPoster", "fn"))]


@pytest.mark.parametrize("platform,start", CASES, ids=lambda v: getattr(v, "__name__", v))
def test_a_newer_sign_in_wins_and_a_renewal_is_stored(platform, start):
    aid, key = _account(platform), f"{platform}_refresh_token"
    config.save_settings({key: "given", "sc_client_id": "i", "sc_client_secret": "s", "yt_client_id": "i",
                          "yt_client_secret": "s", "fn_username": "u"})
    client, persist = start(aid)
    client.refresh_token, client.access_token, client.tokens_changed = "renewed", "a", True
    persist()
    assert config.get_settings()[key] == "renewed"
    if start is not _test_fn:                                  # a Test renews once
        client.refresh_token, client.tokens_changed = "renewed twice", True
        persist()
        assert config.get_settings()[key] == "renewed twice"

    client, persist = start(aid)
    client.refresh_token, client.access_token, client.tokens_changed = "from the old one", "old", True
    config.save_settings({key: "signed in meanwhile", f"{platform}_access_token": "new"})
    persist()
    s = config.get_settings()
    assert (s[key], s[f"{platform}_access_token"]) == ("signed in meanwhile", "new")
    config.merge_synced_settings({key: "signed in meanwhile"})  # and it is not marked as spent
    assert config._spent_mark("signed in meanwhile") not in s["renewed_from"].get(key, [])
    client, _ = start(aid)                                     # the next run uses it
    assert client.refresh_token == "signed in meanwhile"


def test_a_second_furrynetwork_account_keeps_its_own_login():
    from polling import fn_poller as m
    aid = _account("fn")
    conn = get_connection()
    try:
        other = adb.create_account(conn, "fn", "SecondFur", handle="SecondFur")
    finally:
        conn.close()
    mine = config.account_setting_key(other, "fn_refresh_token", False)
    config.save_settings({"fn_refresh_token": "first's", mine: "second's"})
    c = m._get_or_create_client(config.resolve_account_credentials("fn", other, False))
    assert c.refresh_token == "second's"
    c.refresh_token = "second's, renewed"
    m._persist_tokens(c, other, False)
    s = config.get_settings()
    assert (s["fn_refresh_token"], s[mine]) == ("first's", "second's, renewed")
    c = m._get_or_create_client({"fn_username": "third", "fn_password": "pw"})      # a password only: no one else's login
    assert c.refresh_token == "" and aid != other


class _FnSite:
    """FurryNetwork's own client on a made-up site: each renewal spends the login it was given."""

    def __init__(self, monkeypatch, fail_user=False):
        from clients.fn.client import FnAuthError, FnClient
        self.spent, self.n = set(), 0

        async def token(client, data):
            old = data.get("refresh_token", "")
            if old in self.spent:
                raise FnAuthError("spent")
            self.spent.add(old)
            self.n += 1
            client.refresh_token, client.access_token = f"{old.split('.')[0]}.{self.n}", f"access of {old.split('.')[0]}"
            client._token_expiry = 0.0                       # every request renews: the hardest case
            return {}

        async def get(client, path, *a, **kw):
            await client.login()
            if fail_user:
                raise RuntimeError("HTTP 500")
            who = client.access_token.split()[-1]
            return {"email": who, "characters": []}

        async def followers(client):
            await client.login()
            return 1
        monkeypatch.setattr(FnClient, "_token_request", token)
        monkeypatch.setattr(FnClient, "_get", get)
        monkeypatch.setattr(FnClient, "get_follower_count", followers, raising=False)


def _two_fn_accounts():
    aid = _account("fn")
    conn = get_connection()
    try:
        other = adb.create_account(conn, "fn", "SecondFur", handle="SecondFur")
    finally:
        conn.close()
    names = {aid: "fn_refresh_token", other: config.account_setting_key(other, "fn_refresh_token", False)}
    config.save_settings({"fn_username": "a", config.account_setting_key(other, "fn_username", False): "b",
                          names[aid]: "A.0", names[other]: "B.0"})
    return aid, other, names


def test_furrynetwork_polls_on_one_loop_keep_each_accounts_login(monkeypatch):
    from polling import fn_poller as m
    site = _FnSite(monkeypatch)
    aid, other, names = _two_fn_accounts()

    async def cycles():
        for _ in range(3):
            for a in (aid, other):
                await m.run_fn_poll_cycle(a)
                assert m._fn_client._user["email"] == ("A" if a == aid else "B")
    asyncio.run(cycles())
    s = config.get_settings()
    assert s[names[aid]].startswith("A.") and s[names[other]].startswith("B.")
    assert not {s[names[aid]], s[names[other]]} & site.spent                       # what is stored still works
    assert s[config.account_setting_key(other, "fn_access_token", False)] == "access of B"


def test_a_failed_furrynetwork_poll_or_test_stores_what_it_renewed(monkeypatch):
    from polling import account_probe
    from polling import fn_poller as m
    site = _FnSite(monkeypatch, fail_user=True)
    aid, _other, names = _two_fn_accounts()
    with pytest.raises(RuntimeError):
        asyncio.run(m.run_fn_poll_cycle(aid))
    assert config.get_settings()[names[aid]] not in site.spent | {"A.0"}
    was = config.get_settings()[names[aid]]
    creds = config.resolve_account_credentials("fn", aid, True)
    out = asyncio.run(account_probe.probe_account("fn", creds, aid, True, config.get_settings()))
    assert out["status"] != "ok" and config.get_settings()[names[aid]] not in site.spent | {was}


def test_the_session_check_stores_the_furrynetwork_login_it_renewed(monkeypatch):
    """It runs every 6 hours, right before a poll, and only looks. It spent the stored login and dropped the new one."""
    from polling import fn_poller as m
    from polling import session_check
    site = _FnSite(monkeypatch)
    aid, other, names = _two_fn_accounts()

    async def cycles():
        old = config.get_settings()                       # check_all reads the settings once, for every site
        for _ in range(3):
            await m.run_fn_poll_cycle(other)
            assert (await session_check.check_platform("fn", old))["status"] == "valid"
            assert m._fn_client.username == "b"           # a poll's own client is not touched
            await m.run_fn_poll_cycle(aid)
    asyncio.run(cycles())
    assert config.get_settings()[names[aid]] not in site.spent


def test_the_session_check_stores_the_soundcloud_login_it_renewed(monkeypatch):
    from clients.sc.client import ScClient
    from polling import session_check
    _account("sc")
    config.save_settings({"sc_client_id": "i", "sc_client_secret": "s", "sc_refresh_token": "old"})

    async def me(client):
        client.refresh_token, client.access_token, client.tokens_changed = "new", "a", True
        return "someone"
    monkeypatch.setattr(ScClient, "validate_session", me)
    assert asyncio.run(session_check.check_platform("sc"))["status"] == "valid"
    assert config.get_settings()["sc_refresh_token"] == "new"


@pytest.mark.parametrize("verdict, status", [("ok", "valid"), ("invalid", "expired"), ("error", "error")])
def test_what_the_session_check_says_about_furrynetwork(monkeypatch, verdict, status):
    from polling import account_probe, session_check

    async def probe(*a):
        return {"status": verdict, "detail": "why"}
    monkeypatch.setattr(account_probe, "probe_account", probe)
    out = asyncio.run(session_check.check_platform("fn", {"fn_username": "a", "fn_refresh_token": "t"}))
    assert (out["status"], out["detail"]) == (status, None if verdict == "ok" else "why")


@pytest.mark.parametrize("code, status", [(400, "expired"), (401, "expired"), (429, "error"), (502, "error")])
def test_furrynetwork_being_down_is_not_a_dead_login(monkeypatch, code, status):
    import httpx

    from clients.fn.client import FnClient
    from polling import session_check
    site = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(code, json={"error": "invalid_grant"} if code < 429 else {})))
    monkeypatch.setattr(FnClient, "_http", lambda self: site)
    config.save_settings({"fn_username": "a", "fn_refresh_token": "t"})
    assert asyncio.run(session_check.check_platform("fn"))["status"] == status
    assert config.get_settings()["fn_refresh_token"] == "t"


@pytest.mark.parametrize("platform", ["sc", "yt"])
def test_an_account_with_no_login_never_uses_the_last_ones(platform):
    import importlib
    m = importlib.import_module(f"polling.{platform}_poller")

    async def go():
        m._get_or_create_client({f"{platform}_refresh_token": "first's", f"{platform}_access_token": "a"})
        c = m._get_or_create_client({})
        return c.refresh_token, c.access_token
    assert asyncio.run(go()) == ("", "")


def test_a_disconnect_during_a_poll_stays_disconnected():
    aid = _account("ttv")
    config.save_settings({"ttv_refresh_token": "given"})
    client, persist = _poll_ttv(aid)
    config.save_settings({"ttv_refresh_token": "", "ttv_access_token": ""})
    client.refresh_token, client.tokens_changed = "renewed", True
    persist()
    assert not config.get_settings().get("ttv_refresh_token")


def test_twitchs_own_sign_in_always_writes():
    from polling import ttv_poller
    aid = _account("ttv")
    config.save_settings({"ttv_refresh_token": "older"})
    client = ttv_poller.make_client({})
    client.refresh_token, client.tokens_changed = "approved", True
    ttv_poller.save_tokens(client, aid, True, signed_in=True)
    assert config.get_settings()["ttv_refresh_token"] == "approved"


def test_the_ao3_cookie():
    from clients.ao3.client import AO3Client, SESSION_COOKIE
    from polling import ao3_poller
    aid = _account("ao3")
    config.save_settings({"ao3_session_cookie": "given"})
    client = AO3Client("", "", "kat", session_cookie="given")
    visit = lambda v: client._http.cookies.set(SESSION_COOKIE, v, domain="archiveofourown.org")
    visit("renewed")
    ao3_poller.save_fresh_cookies(client, aid, True)
    assert config.get_settings()["ao3_session_cookie"] == "renewed"
    config.save_settings({"ao3_session_cookie": "signed in meanwhile"})
    client._drop(SESSION_COOKIE)
    visit("from the old one")
    ao3_poller.save_fresh_cookies(client, aid, True)
    assert config.get_settings()["ao3_session_cookie"] == "signed in meanwhile"


def test_the_shared_poster_save():
    from posting.platforms.deviantart import DeviantArtPoster
    p, pushed = DeviantArtPoster(), []
    p.account_id = _account("da")
    p._push_rotated_creds = pushed.append
    config.save_settings({"da_refresh_token": "given"})
    assert p._save_creds("da", {"da_refresh_token": "renewed"}, was={"da_refresh_token": "given"})
    assert not p._save_creds("da", {"da_refresh_token": "late"}, was={"da_refresh_token": "given"})
    assert config.get_settings()["da_refresh_token"] == "renewed" and pushed == ["da"]


@pytest.mark.parametrize("site", ["fa", "ib", "ws", "fn", "ik", "fbr"])
def test_a_name_with_no_account_starts_no_markup(site):
    out = artist_credit.render({"name": "[b]Ink[/b] [x](https://evil.example) <b>wolf</b> (Alt)"}, site)
    assert not set("[]" if site in ("fa", "ib") else "[]<>") & set(out) and out.endswith("(Alt)")
    assert artist_credit.person_link({"name": "<fa:x> [y](z) (Alt)"}, site).endswith("(Alt)")
    assert "<fa:x>" not in artist_credit.person_link({"name": "<fa:x>"}, "ws")
