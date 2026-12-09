"""BGSTART (spec 096, FR-SEC-003, research R7): a keyring locked at sign-in never costs a login.

The vault key comes from (in order) the key that opened the vault, the operator's key, `.vault_key`, then the
keyring once it has answered. Locked = the keyring hasn't answered and nothing else opens the vault: nothing is
written to the vault, no key is made, sign-in stays required. Unreadable = everything has answered and nothing opens
it: today's 4.44.2 set-aside on the next credential save.

Every test runs on its own data folder with the operator key removed and a stand-in keyring (tests/conftest.py).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import threading
import time
import types

import pytest
from cryptography.fernet import Fernet

import config

CRED = "fa_cookie_a"


@pytest.fixture
def folder(tmp_path, monkeypatch):
    d = tmp_path / "vault-data"
    d.mkdir()
    monkeypatch.setattr(config, "DATA_DIR", d)
    monkeypatch.setattr(config, "SETTINGS_PATH", d / "settings.json")
    monkeypatch.setattr(config, "VAULT_PATH", d / "settings.vault.json")
    monkeypatch.delenv("PAWPOLLER_VAULT_KEY", raising=False)
    monkeypatch.delenv("PAWPOLLER_VAULT_KEY_FILE", raising=False)
    (d / "settings.json").write_text("{}", encoding="utf-8")
    config._reset_vault_state()
    return d


def _vault(d, key: bytes, creds: dict) -> None:
    tok = Fernet(key).encrypt(json.dumps(creds).encode()).decode()
    (d / "settings.vault.json").write_text(json.dumps({"version": 1, "encrypted": tok}), encoding="utf-8")


def _opens_with(d, key: bytes) -> dict:
    tok = json.loads((d / "settings.vault.json").read_text())["encrypted"]
    return json.loads(Fernet(key).decrypt(tok.encode()))


def _keyring(monkeypatch, get=None, store=None, no_backend=False):
    """A keyring module stand-in. *get* replaces get_password (raise in it for a locked keyring)."""
    calls = []

    class NoKeyringError(RuntimeError):
        pass

    def get_password(service, name):
        calls.append(("get", service, name))
        if no_backend:
            raise NoKeyringError("no backend")
        if get is not None:
            return get(service, name)
        return (store or {}).get((service, name))

    def set_password(service, name, value):
        calls.append(("set", service, name))
        (store if store is not None else {})[(service, name)] = value

    kr = types.SimpleNamespace(get_password=get_password, set_password=set_password,
                               delete_password=lambda *a: calls.append(("delete",) + a),
                               errors=types.SimpleNamespace(NoKeyringError=NoKeyringError), calls=calls)
    monkeypatch.setitem(sys.modules, "keyring", kr)
    return kr


def _locked_keyring(monkeypatch):
    def refuse(service, name):
        raise RuntimeError("the keyring is locked")
    return _keyring(monkeypatch, get=refuse)


def _ask(timeout=5.0) -> bool:
    config.start_keyring_ask()
    return config.wait_for_vault(timeout)


def _files(d):
    return sorted(p.name for p in d.iterdir())


# ── the key ─────────────────────────────────────────────────────────────────────────────────────────────────
def test_a_locked_keyring_never_makes_a_new_key_or_touches_the_vault(folder, monkeypatch):
    kr = _locked_keyring(monkeypatch)
    _vault(folder, Fernet.generate_key(), {CRED: "a"})
    vault = folder / "settings.vault.json"
    before = (vault.read_bytes(), vault.stat().st_mtime_ns)
    assert _ask() is False and config.vault_locked()
    config.save_settings({"theme": "dark"})
    assert (vault.read_bytes(), vault.stat().st_mtime_ns) == before
    assert not (folder / ".vault_key").exists()
    assert not [c for c in kr.calls if c[0] == "set"]
    assert json.loads(config.SETTINGS_PATH.read_text())["theme"] == "dark"


def test_a_locked_keyring_with_an_old_key_file_is_locked_not_set_aside(folder, monkeypatch):
    _locked_keyring(monkeypatch)
    _vault(folder, Fernet.generate_key(), {CRED: "a"})
    (folder / ".vault_key").write_bytes(Fernet.generate_key())       # a stale key file
    assert _ask() is False and config.vault_locked() and not config._vault_unreadable
    config.save_settings({"theme": "dark"})
    assert not [n for n in _files(folder) if ".unreadable-" in n]


def test_the_key_that_opens_the_vault_wins(folder, monkeypatch):
    a, b = Fernet.generate_key(), Fernet.generate_key()
    _keyring(monkeypatch, store={("PawPoller", "vault_key"): a.decode()})
    (folder / ".vault_key").write_bytes(b)
    _vault(folder, b, {CRED: "old"})
    assert _ask() is True
    assert config.get_settings()[CRED] == "old" and config.vault_key_source() == "dotfile"
    config.save_settings({CRED: "new"})
    assert _opens_with(folder, b)[CRED] == "new"


def test_the_keyring_key_opens_a_vault_the_key_file_does_not(folder, monkeypatch):
    a, b = Fernet.generate_key(), Fernet.generate_key()
    _keyring(monkeypatch, store={("PawPoller", "vault_key"): a.decode()})
    (folder / ".vault_key").write_bytes(b)
    _vault(folder, a, {CRED: "x"})
    assert _ask() is True and config.vault_key_source() == "keyring"
    config.save_settings({CRED: "y"})
    assert _opens_with(folder, a)[CRED] == "y" and (folder / ".vault_key").read_bytes() == b


def test_an_empty_keyring_uses_the_key_file(folder, monkeypatch):
    a = Fernet.generate_key()
    _keyring(monkeypatch, store={})
    (folder / ".vault_key").write_bytes(a)
    _vault(folder, a, {CRED: "x"})
    assert _ask() is True and config.get_settings()[CRED] == "x"


@pytest.mark.parametrize("how", ["no_backend", "import_error"])
def test_no_keyring_backend_is_unreadable_not_locked(folder, monkeypatch, how):
    if how == "no_backend":
        _keyring(monkeypatch, no_backend=True)
    else:
        monkeypatch.setitem(sys.modules, "keyring", None)            # `import keyring` raises ImportError
    _vault(folder, Fernet.generate_key(), {CRED: "a"})
    assert _ask() is False
    assert config._vault_unreadable and not config.vault_locked()
    config.save_settings({CRED: "b"})                                 # 4.44.2: set aside, then a fresh vault
    assert [n for n in _files(folder) if ".unreadable-" in n]


def test_a_linux_signin_start_asks_a_missing_keyring_once_more(folder, monkeypatch):
    """SEC096 (2): at a sign-in start the Secret Service may not be up yet, and "no backend" was final for the run."""
    key = Fernet.generate_key()
    _vault(folder, key, {CRED: "x"})
    answers = iter(["none", key.decode()])

    def get(service, name):
        a = next(answers)
        if a == "none":
            raise kr.errors.NoKeyringError("not up yet")
        return a
    kr = _keyring(monkeypatch, get=get)
    monkeypatch.setattr(config.sys, "platform", "linux")
    monkeypatch.setattr(config.sys, "argv", ["pawpoller", config.SIGNIN_ARG])
    monkeypatch.setattr(config, "_SIGNIN_REASK_S", 0)
    config.start_keyring_ask()
    assert config.wait_for_vault(15) is True and config.get_settings()[CRED] == "x"
    assert len([c for c in kr.calls if c[0] == "get"]) == 2


def test_an_ordinary_start_does_not_ask_twice(folder, monkeypatch):
    kr = _keyring(monkeypatch, no_backend=True)
    monkeypatch.setattr(config.sys, "argv", ["pawpoller"])
    config.start_keyring_ask()
    config.wait_for_vault(15)
    assert len([c for c in kr.calls if c[0] == "get"]) == 1


def test_unreadable_vault_is_set_aside_before_a_key_is_chosen(folder, monkeypatch):
    store = {}
    kr = _keyring(monkeypatch, store=store)                         # answers: nothing there
    _vault(folder, Fernet.generate_key(), {CRED: "lost"})
    assert _ask() is False and config._vault_unreadable
    config.save_settings({CRED: "fresh"})
    kept = [n for n in _files(folder) if ".unreadable-" in n]
    assert len(kept) == 1
    new_key = store[("PawPoller", "vault_key")].encode()            # the keyring answered, so the new key went there
    assert _opens_with(folder, new_key)[CRED] == "fresh"
    assert ("set", "PawPoller", "vault_key") in kr.calls
    assert not (folder / ".vault_key").exists()


def test_an_existing_key_file_is_reused_never_overwritten(folder, monkeypatch):
    _locked_keyring(monkeypatch)
    a = Fernet.generate_key()
    (folder / ".vault_key").write_bytes(a)
    config.save_settings({CRED: "x"})                                # no vault yet: a new one, with the file's key
    assert _opens_with(folder, a)[CRED] == "x"
    assert (folder / ".vault_key").read_bytes() == a


def test_a_new_vault_with_no_answer_yet_uses_a_new_key_file(folder, monkeypatch):
    kr = _locked_keyring(monkeypatch)
    config.save_settings({CRED: "x"})
    key = (folder / ".vault_key").read_bytes()
    assert _opens_with(folder, key)[CRED] == "x"
    assert not [c for c in kr.calls if c[0] == "set"]


# ── writers ─────────────────────────────────────────────────────────────────────────────────────────────────
def _locked_vault(folder, monkeypatch):
    _locked_keyring(monkeypatch)
    _vault(folder, Fernet.generate_key(), {CRED: "a"})
    assert _ask() is False and config.vault_locked()
    return (folder / "settings.vault.json").read_bytes()


def test_every_vault_writer_refuses_while_locked(folder, monkeypatch):
    before = _locked_vault(folder, monkeypatch)
    vault = folder / "settings.vault.json"
    writers = [
        lambda: config.save_settings({CRED: "b"}),
        lambda: config.delete_settings_keys([CRED]),
        lambda: config.replace_settings({"theme": "x", CRED: "c"}),
        lambda: config.migrate_to_cloud(),
    ]
    for write in writers:
        with pytest.raises(config.VaultLocked):
            write()
        assert vault.read_bytes() == before
    (folder / "settings.json").write_text(json.dumps({CRED: "plain"}), encoding="utf-8")
    with pytest.raises(config.VaultLocked):
        config.migrate_to_local_vault()
    assert vault.read_bytes() == before


def test_clearing_a_login_while_locked_is_refused(folder, monkeypatch):
    before = _locked_vault(folder, monkeypatch)
    with pytest.raises(config.VaultLocked):
        config.save_settings({CRED: ""})                             # by key, not by comparing with what was read
    assert (folder / "settings.vault.json").read_bytes() == before


def test_a_locked_start_still_starts_the_dashboard(folder, monkeypatch):
    before = _locked_vault(folder, monkeypatch)
    assert config.ensure_vault() == 0
    config.migrate_dashboard_auth()
    config.save_settings({"theme": "dark", "setup_complete": True})
    assert (folder / "settings.vault.json").read_bytes() == before


# ── unlocking later ─────────────────────────────────────────────────────────────────────────────────────────
def test_unlocking_later_recovers_without_a_restart(folder, monkeypatch):
    key = Fernet.generate_key()
    answer = {"locked": True}

    def get(service, name):
        if answer["locked"]:
            raise RuntimeError("locked")
        return key.decode()
    _keyring(monkeypatch, get=get)
    _vault(folder, key, {CRED: "secret-value"})
    refreshed = []
    monkeypatch.setattr(config, "refresh_log_secrets", lambda: refreshed.append(1))
    gen = config.credentials_generation()
    assert _ask() is False and config.vault_locked()
    answer["locked"] = False
    monkeypatch.setattr(config, "_keyring_retry_at", 0.0)              # the retry is due
    config.get_settings()                                             # starts the retry from _after_read
    assert config.wait_for_vault(5) is True
    assert config.get_settings()[CRED] == "secret-value"
    assert not config.vault_unavailable() and refreshed
    assert config.credentials_generation() > gen                      # a poster built with no logins is rebuilt


def test_an_unlock_between_read_and_decision_changes_nothing(folder, monkeypatch):
    key = Fernet.generate_key()
    _locked_keyring(monkeypatch)
    _vault(folder, key, {"auth_password_hash": "x", "auth_session_secret": "real"})
    before = (folder / "settings.vault.json").read_bytes()
    assert _ask() is False
    assert config.is_dashboard_auth_required() is True
    assert config.get_or_create_session_secret() == config._THROWAWAY_SESSION_SECRET
    assert config._session_secret_cache is None                      # never kept
    assert (folder / "settings.vault.json").read_bytes() == before    # nothing saved while locked
    # the keyring answers now: the next decision reads again, and opens the vault
    monkeypatch.setattr(config, "_keyring_candidate", key)
    monkeypatch.setattr(config, "_keyring_state", "answered")
    assert config.get_or_create_session_secret() == "real"
    assert config.is_dashboard_auth_required() is True
    # the waiting migration may rewrite the vault on unlock, but with the same key and the same secret
    assert _opens_with(folder, key)["auth_session_secret"] == "real"


def test_migrations_run_after_unlock_without_deadlock(folder, monkeypatch):
    key = Fernet.generate_key()
    _vault(folder, key, {CRED: "x"})
    _locked_keyring(monkeypatch)
    assert _ask() is False
    ran = []

    def step():
        # Another thread can take the settings lock: the step runs outside it.
        got = []
        t = threading.Thread(target=lambda: got.append(config._settings_lock.acquire(timeout=2)))
        t.start()
        t.join(3)
        if got and got[0]:
            config._settings_lock.release()
        ran.append(bool(got and got[0]))
        config.get_settings()                                         # a read from inside the step doesn't hang
    monkeypatch.setattr(config, "ensure_vault", step)
    monkeypatch.setattr(config, "migrate_dashboard_auth", step)
    monkeypatch.setattr(config, "_keyring_candidate", key)
    monkeypatch.setattr(config, "_keyring_state", "answered")
    config.get_settings()
    config.get_settings()
    assert ran == [True, True]                                        # once each, not again on the second read


def test_a_keyring_that_never_answers_doesnt_hold_the_settings_lock(folder, monkeypatch):
    release = threading.Event()

    def hang(service, name):
        release.wait(10)
        return None
    _keyring(monkeypatch, get=hang)
    _vault(folder, Fernet.generate_key(), {CRED: "x"})
    try:
        config.start_keyring_ask()
        t0 = time.monotonic()
        config.get_settings()
        assert time.monotonic() - t0 < 1
        assert config.wait_for_vault(0.2) is False and config.vault_locked()
    finally:
        release.set()


def test_a_dismissed_prompt_is_not_asked_again_at_once(folder, monkeypatch):
    kr = _locked_keyring(monkeypatch)
    _vault(folder, Fernet.generate_key(), {CRED: "x"})
    real = time.monotonic
    assert _ask() is False
    asks = lambda: len([c for c in kr.calls if c[0] == "get"])
    assert asks() == 1
    gaps = []
    for _ in range(5):
        gaps.append(round((config._keyring_retry_at - real()) / 60))
        config.get_settings()
        config.wait_for_vault(1)
        assert asks() == len(gaps)                                    # not again before it's due
        due = config._keyring_retry_at + 1
        monkeypatch.setattr(time, "monotonic", lambda due=due: due)
        config.get_settings()
        config.wait_for_vault(5)
        monkeypatch.setattr(time, "monotonic", real)
        real_now = real()
        monkeypatch.setattr(config, "_keyring_retry_at", real_now + (config._keyring_retry_at - due))
    assert gaps == [5, 15, 30, 60, 60]


# ── entry points ────────────────────────────────────────────────────────────────────────────────────────────
def test_import_never_asks_the_keyring(tmp_path):
    data = tmp_path / "appdata"
    (data / "data").mkdir(parents=True)
    key = Fernet.generate_key()
    _vault(data / "data", key, {CRED: "x"})
    (data / "data" / "settings.json").write_text("{}", encoding="utf-8")
    prelude = textwrap.dedent("""
        import sys, types
        calls = []
        def _rec(name):
            def f(*a, **k):
                calls.append(name)
                return None
            return f
        sys.modules["keyring"] = types.SimpleNamespace(get_password=_rec("get"), set_password=_rec("set"),
                                                       delete_password=_rec("delete"))
        sys.path.insert(0, sys.argv[1])
        import config
        print("CALLS", len(calls))
    """)
    env = {k: v for k, v in os.environ.items() if k not in ("PAWPOLLER_VAULT_KEY", "PAWPOLLER_VAULT_KEY_FILE")}
    env["PAWPOLLER_APPDATA_DIR"] = str(data)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out = subprocess.run([sys.executable, "-c", prelude, root], capture_output=True, text=True, env=env,
                         timeout=120, cwd=str(tmp_path))
    assert "CALLS 0" in out.stdout, out.stderr[-2000:]


def test_reset_password_and_server_ask_the_keyring_synchronously(folder, monkeypatch):
    import getpass
    import server
    key = Fernet.generate_key()
    store = {("PawPoller", "vault_key"): key.decode()}
    _keyring(monkeypatch, store=store)
    _vault(folder, key, {CRED: "kept"})
    asked = []
    real_ask = config.ask_keyring_now
    monkeypatch.setattr(config, "ask_keyring_now", lambda timeout=15.0: asked.append(1) or real_ask(timeout))
    monkeypatch.setattr(server, "_app_running", lambda *a: False)
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": "a-long-password")
    assert server._reset_password() == 0
    assert asked
    assert _opens_with(folder, key)[CRED] == "kept"                   # same key, the login still there
    assert _opens_with(folder, key).get("auth_password_hash")


class _Stop(BaseException):
    pass


def test_a_signin_start_waits_for_the_keyring_up_to_15s(folder, monkeypatch):
    import bgstart
    import main
    import update_gate
    order = []
    monkeypatch.setattr(bgstart, "claim", lambda argv, data_dir, wait=10.0: order.append("claim") or "won")
    monkeypatch.setattr(config, "start_keyring_ask", lambda: order.append("ask"))
    monkeypatch.setattr(update_gate, "run", lambda *a, **k: order.append("gate") or "ok")

    def wait(timeout):
        order.append(f"wait {timeout}")
        raise _Stop()
    monkeypatch.setattr(config, "wait_for_vault", wait)
    monkeypatch.setattr(sys, "argv", ["PawPoller", bgstart.SIGNIN_ARG])
    with pytest.raises(_Stop):
        main.main()
    assert order == ["claim", "ask", "gate", "wait 15"]


def test_a_keyring_that_answers_quickly_unlocks_the_first_read(folder, monkeypatch):
    key = Fernet.generate_key()

    _keyring(monkeypatch, get=lambda service, name: key.decode())   # answered on the worker thread
    _vault(folder, key, {CRED: "x"})
    config.start_keyring_ask()
    assert config.wait_for_vault(15) is True and config.get_settings()[CRED] == "x"


# ── what waits while locked ─────────────────────────────────────────────────────────────────────────────────
def _client():
    from fastapi.testclient import TestClient
    import dashboard
    return TestClient(dashboard.app, client=("127.0.0.1", 50000))


def test_dashboard_setup_and_reset_refuse_while_unavailable(folder, monkeypatch):
    _locked_vault(folder, monkeypatch)
    c = _client()
    r = c.post("/api/auth/dashboard-setup", json={"username": "owner", "password": "a-long-password"})
    assert r.status_code == 409 and "pp_session" not in r.cookies
    r = c.post("/api/auth/reset", json={"code": "123456", "password": "a-long-password",
                                       "confirm": "a-long-password"})
    assert r.status_code == 409 and "pp_session" not in r.cookies


def test_a_locked_vault_never_opens_the_dashboard(folder, monkeypatch):
    _locked_vault(folder, monkeypatch)
    c = _client()
    su = c.get("/api/auth/signup-status").json()
    assert su["account"] is True and su["vault_locked"] is True and su["vault_message"] == config.VAULT_LOCKED_SIGNIN
    assert c.get("/api/settings/preferences").status_code == 401
    r = c.post("/api/auth/dashboard-login", json={"username": "owner", "password": "a-long-password"})
    assert r.status_code == 409 and "pp_session" not in r.cookies


def test_an_api_key_while_locked_waits_and_is_not_a_failed_sign_in(folder, monkeypatch):
    """SEC096 (4): a paired client's key can't be checked while the vault is locked. Counting it as a failed sign-in
    left that client rate-limited after the vault opened."""
    import dashboard
    _locked_vault(folder, monkeypatch)
    hits = []
    monkeypatch.setattr(dashboard, "_record_auth_failure", lambda ip: hits.append(ip))
    r = _client().get("/api/settings/preferences", headers={"Authorization": "Bearer pp_" + "a" * 48})
    assert r.status_code == 503 and hits == []


def test_unlock_after_a_locked_start_still_needs_sign_in(folder, monkeypatch):
    key = Fernet.generate_key()
    _locked_keyring(monkeypatch)
    _vault(folder, key, {"auth_password_hash": config.hash_password("a-long-password")})
    assert _ask() is False
    c = _client()
    assert c.get("/api/settings/preferences").status_code == 401
    monkeypatch.setattr(config, "_keyring_candidate", key)
    monkeypatch.setattr(config, "_keyring_state", "answered")
    assert c.get("/api/settings/preferences").status_code == 401
    assert c.get("/api/auth/signup-status").json()["vault_locked"] is False


def test_relay_and_apply_move_refuse_while_locked(folder, monkeypatch):
    import relay_server
    import routes.move_api as move_api
    _locked_vault(folder, monkeypatch)
    monkeypatch.setenv("IG_PUBLIC_BASE_URL", "https://relay.example.com")
    monkeypatch.setattr(config, "DB_PATH", folder / "no.db")
    assert "locked credential vault" in (relay_server.refusal() or "")
    with pytest.raises(move_api.MoveFailed) as e:
        move_api._moving_settings()
    assert str(e.value) == move_api.MSG_MOVE_LOCKED


def test_queued_signin_handovers_are_kept_while_locked(folder, monkeypatch):
    import desktop_agent
    key = Fernet.generate_key()
    sealed = Fernet(key).encrypt(json.dumps({"code": "x", "expires": 0}).encode()).decode()
    plain = {"id": "p1", "kind": "helper", "payload": {"code": "y"}, "created": 0, "attempts": 0, "next_at": 0}
    item = {"id": "s1", "kind": "helper", "payload": {"enc": sealed}, "created": 0, "attempts": 0, "next_at": 0}
    qpath = folder / "helper_queue.json"
    qpath.write_text(json.dumps([item, plain]), encoding="utf-8")
    _locked_vault(folder, monkeypatch)
    q = desktop_agent.Queue(qpath)                                    # the re-seal of p1 is skipped, not raised
    assert json.loads(qpath.read_text()) == [item, plain]
    assert all(i.get("locked") for i in q.pending() if i["id"] == "s1")
    sender = desktop_agent.HelperSender(queue=q, http=object())
    sender.drain(now=10**10)                                          # long past any expiry
    assert "s1" in [i["id"] for i in json.loads(qpath.read_text())]


def test_a_move_is_refused_while_locked(folder, monkeypatch):
    import routes.move_api as move_api
    _locked_vault(folder, monkeypatch)
    with pytest.raises(move_api.MoveFailed):
        move_api._moving_settings()


def test_sends_wait_while_locked(folder, monkeypatch):
    from posting import manager
    _locked_vault(folder, monkeypatch)
    assert manager.posting_off({"posting_enabled": True}) == manager.VAULT_LOCKED_REASON
    assert manager.posting_off() == manager.VAULT_LOCKED_REASON


def test_an_unreadable_settings_file_never_empties_the_vault(folder):
    """Lean review: a settings.json that won't parse returned no logins, so the next save wrote an empty vault."""
    key = Fernet.generate_key()
    (folder / ".vault_key").write_bytes(key)
    _vault(folder, key, {CRED: "kept"})
    (folder / "settings.json").write_text("{not json", encoding="utf-8")
    config._reset_vault_state()
    config.save_settings({"display_timezone": "UTC"})
    assert _opens_with(folder, key)[CRED] == "kept"
    assert config.get_settings()[CRED] == "kept"
