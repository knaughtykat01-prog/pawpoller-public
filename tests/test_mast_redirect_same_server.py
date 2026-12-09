"""SEC4811 (1): the Mastodon client followed any redirect, so a public server could send verify_credentials on to
an address inside the owner's network. A redirect may now only stay on the instance."""
import asyncio

import httpx

import clients.mast.client as mast_client
from clients.mast.client import MastClient

_real_is_public = mast_client._is_public     # taken at import, before conftest's stand-in


def _client(handler):
    c = MastClient("https://example.social", "token")
    c._http._transport = httpx.MockTransport(handler)
    return c


def test_a_redirect_to_another_server_is_not_followed():
    asked = []

    def handler(request):
        asked.append(str(request.url))
        if request.url.host == "example.social":
            return httpx.Response(302, headers={"Location": "http://192.168.1.1/admin"})
        return httpx.Response(200, json={"id": "1", "acct": "x"})

    c = _client(handler)
    assert asyncio.run(c.validate_session()) is None
    assert asked == ["https://example.social/api/v1/accounts/verify_credentials"]


def test_a_redirect_on_the_same_server_still_works():
    def handler(request):
        if request.url.path == "/api/v1/accounts/verify_credentials":
            return httpx.Response(301, headers={"Location": "https://example.social/api/v1/accounts/verify_credentials/"})
        return httpx.Response(200, json={"id": "1", "acct": "x", "username": "x"})

    c = _client(handler)
    assert asyncio.run(c.validate_session())


def test_a_saved_address_inside_the_network_is_not_called(monkeypatch):
    """SEC4811 (3): an address saved before 4.88.11 skipped the save check. The client checks it before it calls."""
    from routes import posts_api
    asked, looked_up = [], []
    monkeypatch.setattr(posts_api, "_public_host", lambda h: looked_up.append(h) or None)
    monkeypatch.setattr(mast_client, "_is_public", _real_is_public)
    c = _client(lambda request: asked.append(1) or httpx.Response(200, json={"id": "1", "acct": "x"}))
    assert asyncio.run(c.validate_session()) is None
    assert asked == [] and looked_up == ["example.social"]


def test_a_public_address_is_looked_up_once(monkeypatch):
    from routes import posts_api
    looked_up = []
    monkeypatch.setattr(posts_api, "_public_host", lambda h: looked_up.append(h) or h)
    monkeypatch.setattr(mast_client, "_is_public", _real_is_public)
    c = _client(lambda request: httpx.Response(200, json={"id": "1", "acct": "x", "username": "x"}))
    assert asyncio.run(c.validate_session()) and asyncio.run(c.validate_session())
    assert looked_up == ["example.social"]
