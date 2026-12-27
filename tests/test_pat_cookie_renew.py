"""PATSESSIONDROP: a session cookie Patreon renews during a poll or a post is used at once and stored on the account,
through the same settings save as a sign-in. Only a cookie PawPoller already holds, for www.patreon.com, counts.

Against test_patreon's stand-in Patreon (no network). The renewal tests fail on the old code, which stored nothing
back and, after a renewal set for .patreon.com, sent the old and the new session_id together, the old one first.
The refusal tests pin what must stay out.
"""
from __future__ import annotations

import logging

import httpx
import pytest

import config
from clients.pat import account as pat_account
from clients.pat import client as patc
from polling import pat_poller
from tests.test_patreon import (PLANTED_COOKIE, FakePatreon, _no_sleep, _quiet, make_account, pkg, piece,  # noqa: F401
                                poster, run)

RENEWED = "RENEWED_SESSION_VALUE_789"


class RenewingPatreon(FakePatreon):
    """Answers the first account check with ``set_cookie`` (a list of Set-Cookie lines)."""

    def __init__(self, set_cookie, **kw):
        super().__init__(**kw)
        self.set_cookie, self._sent = set_cookie, False

    def handler(self, request):
        r = super().handler(request)
        if request.url.path == "/api/current_user" and not self._sent:
            self._sent = True
            r = httpx.Response(r.status_code, content=r.content,
                               headers=r.headers.multi_items() + [("set-cookie", line) for line in self.set_cookie])
        return r


def _stored() -> str:
    return config.get_settings().get("pat_cookie") or ""


def _sent_cookies(fake) -> list[str]:
    return [r["headers"].get("cookie", "") for r in fake.requests if r["host"] == "www.patreon.com"]


@pytest.mark.parametrize("line", [
    f"session_id={RENEWED}; Path=/; Domain=.patreon.com; Secure; HttpOnly",     # the parent domain
    f"session_id={RENEWED}; Path=/; Secure; HttpOnly",                          # host-only, www.patreon.com
    f"session_id={RENEWED}; Path=/api; Secure",                                 # a narrower path
])
def test_a_renewed_session_is_sent_next_and_stored(monkeypatch, caplog, line):
    caplog.set_level(logging.DEBUG)
    aid = make_account()
    fake = RenewingPatreon([line])
    monkeypatch.setattr(pat_poller, "_transport", fake.transport())
    run(pat_poller.run_pat_poll_cycle(aid))
    sent = _sent_cookies(fake)
    assert sent[0] == PLANTED_COOKIE
    assert len(sent) > 2 and all(c == f"session_id={RENEWED}" for c in sent[1:])   # only the new copy, never both
    assert _stored() == f"session_id={RENEWED}"
    assert RENEWED not in caplog.text and "PLANTED_SESSION_VALUE_123" not in caplog.text


@pytest.mark.parametrize("line", [
    "session_id=EVIL_VALUE; Path=/; Domain=evil.example",       # another host: the jar refuses it
    "session_id=EVIL_VALUE; Path=/; Domain=api.patreon.com",    # another Patreon host
    "tracker=NEW_NAME_VALUE; Path=/",                           # a name PawPoller never held
    'session_id="has space"; Path=/',                           # not a plain cookie value
])
def test_another_hosts_cookie_or_a_new_name_is_not_kept(monkeypatch, line):
    aid = make_account()
    fake = RenewingPatreon([line])
    monkeypatch.setattr(pat_poller, "_transport", fake.transport())
    run(pat_poller.run_pat_poll_cycle(aid))
    assert _stored() == PLANTED_COOKIE
    assert all("EVIL_VALUE" not in c for c in _sent_cookies(fake))     # another host's cookie is never even sent


def test_nothing_changed_saves_nothing(monkeypatch):
    """A poll where Patreon renews nothing writes no setting (the AO3 rule: save only a changed value)."""
    aid = make_account()
    saves = []
    monkeypatch.setattr(config, "save_settings", lambda d, _real=config.save_settings: (saves.append(d), _real(d)))
    monkeypatch.setattr(pat_poller, "_transport", FakePatreon().transport())
    saves.clear()
    run(pat_poller.run_pat_poll_cycle(aid))
    assert not any("pat_cookie" in d for d in saves)


def test_a_401_still_says_expired_and_keeps_nothing_it_set(monkeypatch):
    aid = make_account()
    fake = FakePatreon()
    fake.status_override = ("/api/current_user", 401, b"", {"set-cookie": "session_id=SIGNED_OUT_VALUE; Path=/"})
    monkeypatch.setattr(pat_poller, "_transport", fake.transport())
    with pytest.raises(patc.PatAuthError, match="has expired. Sign in to Patreon again: on the Accounts page"):
        run(pat_poller.run_pat_poll_cycle(aid))
    assert _stored() == PLANTED_COOKIE


def test_a_sign_in_saved_during_the_poll_wins(monkeypatch):
    aid = make_account()
    fake = RenewingPatreon([f"session_id={RENEWED}; Path=/"])

    def newer_sign_in(request):
        if request.url.path == "/api/posts":
            config.save_settings({"pat_cookie": "session_id=FRESH_SIGN_IN"})
        return fake.handler(request)
    monkeypatch.setattr(pat_poller, "_transport", httpx.MockTransport(newer_sign_in))
    run(pat_poller.run_pat_poll_cycle(aid))
    assert _stored() == "session_id=FRESH_SIGN_IN"


def test_a_post_stores_the_renewed_session(piece):  # noqa: F811
    aid = make_account()
    fake = RenewingPatreon([f"session_id={RENEWED}; Path=/; Secure"])
    res = run(poster(fake, aid).post(pkg(piece)))
    assert res.success, res.error
    assert _stored() == f"session_id={RENEWED}"


def test_the_other_cookies_keep_their_values():
    c = RenewingPatreon([f"session_id={RENEWED}; Path=/"]).client("session_id=OLD; patreon_device_id=DEV1")
    run(c.current_campaign())
    assert c.fresh_cookie() == f"session_id={RENEWED}; patreon_device_id=DEV1"
    assert c.fresh_cookie() == ""                         # reported once
    run(c.close())


class SetsOnFirstCheck(FakePatreon):
    """The first account check answers ``status`` with ``line`` set (a 302 points back at the check itself)."""

    def __init__(self, status, line=f"session_id={RENEWED}; Path=/", **kw):
        super().__init__(**kw)
        self.status, self.line, self._sent = status, line, False

    def handler(self, request):
        if request.url.path == "/api/current_user" and not self._sent:
            self._sent = True
            return httpx.Response(self.status, headers={"set-cookie": self.line, "location": "/api/current_user"})
        return super().handler(request)


def test_a_cookie_set_on_a_redirect_is_not_stored(monkeypatch):
    """The old code read the whole jar at the next 2xx, so a cookie a 302 set was stored as the sign-in."""
    aid = make_account()
    monkeypatch.setattr(pat_poller, "_transport", SetsOnFirstCheck(302).transport())
    run(pat_poller.run_pat_poll_cycle(aid))
    assert _stored() == PLANTED_COOKIE


def test_a_cookie_set_on_an_error_page_is_not_kept_at_the_next_answer():
    saved = []
    c = patc.PatClient(PLANTED_COOKIE, transport=SetsOnFirstCheck(500).transport(), sleep=_no_sleep,
                       on_renew=lambda was, now: saved.append(now))

    async def go():
        with pytest.raises(patc.PatUnavailable):
            await c.current_campaign()
        await c.current_campaign()          # a 200 with no Set-Cookie of its own
        await c.close()
    run(go())
    assert saved == []


@pytest.mark.parametrize("line", [
    "session_id=; Path=/; Max-Age=0",
    "session_id=deleted; Path=/; Expires=Thu, 01 Jan 1970 00:00:00 GMT",
])
def test_a_cookie_patreon_deletes_is_not_stored(line):
    c = RenewingPatreon([line]).client()
    run(c.current_campaign())
    assert c.fresh_cookie() == ""
    run(c.close())


@pytest.mark.parametrize("value, ok", [
    ("RENEWED-value_1.~", True), ("ends-in-a-newline\n", False), ("has,comma", False), ("back\\slash", False),
    ('"quoted"', False), ("semi;colon", False), ("", False),
])
def test_the_value_rule_is_rfc6265s(value, ok):
    assert bool(patc._COOKIE_VALUE_RE.fullmatch(value)) is ok


def test_a_sign_in_saved_between_the_renewals_read_and_write_wins(monkeypatch):
    """The read and the write are one take of the settings lock. Before, they were two, and a sign-in saved right
    after the first was overwritten by the renewal."""
    aid = make_account()
    real = config._settings_lock

    class SignInAfterFirstTake:
        fired = False

        def __enter__(self):
            real.acquire()

        def __exit__(self, *exc):
            real.release()
            if not SignInAfterFirstTake.fired:
                SignInAfterFirstTake.fired = True
                config.save_settings({"pat_cookie": "session_id=FRESH_SIGN_IN"})
    monkeypatch.setattr(config, "_settings_lock", SignInAfterFirstTake())
    pat_account.save_renewed(aid, PLANTED_COOKIE, f"session_id={RENEWED}")
    assert _stored() == "session_id=FRESH_SIGN_IN"


def test_a_renewal_does_not_restamp_the_sign_in_age():
    aid = make_account()
    config.save_settings({"credential_set_at": {"pat": "2026-01-01 00:00:00"}})
    pat_account.save_renewed(aid, PLANTED_COOKIE, f"session_id={RENEWED}")
    s = config.get_settings()
    assert s["pat_cookie"] == f"session_id={RENEWED}" and s["credential_set_at"]["pat"] == "2026-01-01 00:00:00"


@pytest.fixture
def renewing_net(monkeypatch):
    """Every PatClient built without a transport meets a Patreon that renews the session at its first check."""
    fake = RenewingPatreon([f"session_id={RENEWED}; Path=/"])
    real_init = patc.PatClient.__init__

    def init(self, cookie="", **kw):
        kw.setdefault("transport", fake.transport())
        kw.setdefault("sleep", _no_sleep)
        real_init(self, cookie, **kw)
    monkeypatch.setattr(patc.PatClient, "__init__", init)
    return fake


def test_the_session_check_stores_what_patreon_renews(renewing_net):
    from polling import session_check
    make_account()
    assert run(session_check.check_platform("pat"))["status"] == "valid"
    assert _stored() == f"session_id={RENEWED}"


def test_the_test_button_stores_it_on_its_own_account(renewing_net):
    from database import accounts as adb
    from database.db import get_connection
    from polling import account_probe
    make_account()                                     # the default account keeps its own sign-in
    conn = get_connection()
    try:
        aid = adb.create_account(conn, "pat", "Second page")
        conn.commit()
    finally:
        conn.close()
    key = config.account_setting_key(aid, "pat_cookie", False)
    config.save_settings({key: PLANTED_COOKIE, config.account_setting_key(aid, "pat_username", False): "inkwolf"})
    creds = config.resolve_account_credentials("pat", aid, False)
    assert run(account_probe.probe_account("pat", creds, aid, False, {}))["status"] == "ok"
    assert config.get_settings()[key] == f"session_id={RENEWED}" and _stored() == PLANTED_COOKIE


def test_a_renewal_past_the_size_cap_is_not_stored(monkeypatch):
    monkeypatch.setattr(patc, "COOKIE_MAX", 20)
    c = RenewingPatreon([f"session_id={RENEWED}; Path=/"]).client()
    run(c.current_campaign())
    assert c.fresh_cookie() == ""
    run(c.close())
