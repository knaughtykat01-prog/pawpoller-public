"""SEATSAMESITE: a write signed by the session cookie is refused when the browser says another site sent it."""
import hashlib

import pytest
from fastapi.testclient import TestClient

import config

OTHER = ("same-site", "cross-site", "Same-Site", "something-new", "")


@pytest.fixture
def client(monkeypatch):
    import dashboard
    monkeypatch.setattr(config, "is_dashboard_auth_required", lambda: True)
    c = TestClient(dashboard.app, follow_redirects=False)
    c.cookies.set("pp_session", config.sign_session({"u": "inkwolf", "r": True}))
    return c


def _writes():
    """(what, method, path, body): each kind of write, on a route that answers without the network."""
    return [
        ("multipart", "POST", "/api/backup/import", {"files": {"file": ("b.zip", b"x", "application/zip")}}),
        ("json", "POST", "/api/posting/settings", {"json": {"posting_enabled": False}}),
        ("no body", "POST", "/api/no-such-route", {}),
        ("put", "PUT", "/api/no-such-route", {"json": {}}),
        ("patch", "PATCH", "/api/no-such-route", {"json": {}}),
        ("delete", "DELETE", "/api/no-such-route", {}),
    ]


def test_a_cookie_write_from_another_site_is_refused_and_writes_nothing(client):
    config.save_settings({"posting_enabled": True})
    for what, method, path, body in _writes():
        for site in OTHER:
            r = client.request(method, path, headers={"Sec-Fetch-Site": site}, **body)
            assert r.status_code == 403 and r.json()["error"] == "other_site", (what, site, r.status_code)
    assert config.get_settings()["posting_enabled"] is True


def test_the_apps_own_writes_and_an_api_key_still_pass(client):
    for headers in ({}, {"Sec-Fetch-Site": "same-origin"}, {"Sec-Fetch-Site": "none"}):
        for what, method, path, body in _writes():
            r = client.request(method, path, headers=headers, **body)
            assert r.status_code not in (401, 403), (what, headers, r.status_code)
        config.save_settings({"posting_enabled": True})
        assert client.post("/api/posting/settings", json={"posting_enabled": False}, headers=headers).status_code == 200
        assert config.get_settings()["posting_enabled"] is False
    # A paired desktop signs with a key and never reads the cookie, whatever the header says.
    key = "pp_" + "k" * 40
    config.save_settings({"auth_api_keys": [{"hash": hashlib.sha256(key.encode()).hexdigest(), "name": "desk",
                                             "prefix": key[:8], "created": "2026-12-01"}]})
    r = client.post("/api/posting/settings", json={"posting_enabled": True},
                    headers={"Authorization": f"Bearer {key}", "Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 200 and config.get_settings()["posting_enabled"] is True


def test_a_sign_in_callback_and_other_reads_still_arrive_from_another_site(client):
    for path in ("/api/settings/preferences", "/api/da/auth/callback?code=x&state=y"):
        for method in ("GET", "HEAD", "OPTIONS"):
            r = client.request(method, path, headers={"Sec-Fetch-Site": "cross-site"})
            assert r.status_code not in (401, 403), (method, path, r.status_code, r.text[:200])
