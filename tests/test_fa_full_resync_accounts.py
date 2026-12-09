"""FAFULLACCT: FurAffinity's Full Resync read only the default account, so since spec 092 a second FA account had no
way to have every piece read on demand."""
import asyncio

from fastapi import FastAPI
from fastapi.testclient import TestClient

import config
import routes.fa_api as fa_api
from database import accounts as accounts_db


def test_full_resync_reads_every_enabled_fa_account(monkeypatch):
    seen, spawned = [], []

    async def cycle(account_id=None, force_full=False):
        seen.append((account_id, force_full))

    def row(i, platform="fa", enabled=1):
        return {"account_id": i, "platform": platform, "enabled": enabled, "is_default": i == 3, "label": ""}

    monkeypatch.setattr(fa_api, "run_fa_poll_cycle", cycle)
    monkeypatch.setattr(fa_api, "spawn_poll", lambda coro, name: spawned.append(coro))
    monkeypatch.setattr(accounts_db, "seed_default_accounts", lambda conn, s: None)
    monkeypatch.setattr(accounts_db, "list_accounts", lambda conn: [row(3), row(7), row(9, enabled=0), row(4, "ib")])
    monkeypatch.setitem(accounts_db.DEFAULT_CRED_CHECKS, "fa", lambda s: True)
    monkeypatch.setattr(config, "resolve_account_credentials", lambda *a, **k: {"cookie_a": "a", "cookie_b": "b"})
    app = FastAPI()
    app.include_router(fa_api.fa_router)
    assert TestClient(app).post("/api/fa/poll/full-resync").json() == {"status": "started"}
    asyncio.run(spawned[0])
    assert seen == [(3, True), (7, True)]
