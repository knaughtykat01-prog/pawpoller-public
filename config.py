"""Configuration — loads .env / settings.json and defines paths.

This module is imported early by every other module, so it establishes all
paths, credentials, and tunables in one place.  Two runtime modes are
supported:
  - **Dev mode**: run via `python main.py`, paths are relative to this file.
  - **Frozen mode**: packaged with PyInstaller into a single .exe; bundled
    assets live in a temp directory (sys._MEIPASS) while user data goes
    to %APPDATA%/PawPoller so it persists across updates.
"""

from pathlib import Path
from dotenv import load_dotenv
import hashlib
import json
import logging
import os
import re
import secrets
import stat
import sys
import threading
import time

import datamap as _datamap  # the data classification registry; stdlib-only, imports nothing from the app

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Path resolution: frozen (PyInstaller) vs dev mode
# ---------------------------------------------------------------------------
# PyInstaller bundles assets into a temporary directory exposed via
# sys._MEIPASS.  The `frozen` attribute is set to True by PyInstaller.
# In dev mode neither attribute exists, so we fall back to the directory
# that contains this source file.  This dual-path pattern lets the same
# code locate icons, templates, and static files regardless of how the
# app was launched.
# ---------------------------------------------------------------------------

def resource_path(relative: str) -> Path:
    """Resolve a path relative to the application root.

    When frozen by PyInstaller, bundled data files live under sys._MEIPASS.
    In normal dev mode this is just the directory containing this file.
    """
    if getattr(sys, "frozen", False):
        base = Path(sys._MEIPASS)  # PyInstaller temp extraction directory
    else:
        base = Path(__file__).resolve().parent  # project root in dev mode
    return base / relative


# ── Source directory (code / bundled assets) ──────────────────
# Points to the root of bundled assets (frozen) or the project folder (dev).
SRC_DIR = resource_path(".")

# ── Persistent data directory ─────────────────────────────────
# The APPDATA_DIR split separates *mutable* user data from *immutable*
# bundled code.  In a frozen build the .exe unpacks read-only assets to a
# temp folder that is deleted on exit, so databases, logs, and settings
# must live somewhere persistent -- %APPDATA%/PawPoller is the standard
# Windows location for per-user application data.
# In dev mode everything stays in the project directory for convenience.
#
# Frozen exe  -> %APPDATA%/PawPoller/
# Dev mode    -> ./data, ./logs  (project-local)

_appdata_override = os.environ.get("PAWPOLLER_APPDATA_DIR", "").strip()

if _appdata_override:
    # 3.6.0: explicit override so a source checkout can operate on an INSTALLED
    # install's data — the mirror seed (scripts/mirror_pull.py) has to target
    # %APPDATA%\PawPoller while running from source, and running it as the
    # frozen app instead would mean the GUI holds the database open exactly
    # when the pulled snapshot needs to be swapped in.
    #
    # Point this at the PawPoller folder, NOT at its `data` subfolder — DATA_DIR
    # is derived as APPDATA_DIR/"data" below. Getting that wrong produces a
    # nested `data/data` and an install that silently uses an empty database.
    APPDATA_DIR = Path(_appdata_override)
elif getattr(sys, "frozen", False):
    # Persistent roaming AppData folder survives app updates / reinstalls.
    # On Linux AppImage builds APPDATA is unset — without the XDG fallback
    # the path collapsed to a RELATIVE "PawPoller" dir (CWD-dependent data,
    # and the uninstaller's rm -rf would target a relative path too).
    _appdata = os.environ.get("APPDATA", "")
    if _appdata:
        APPDATA_DIR = Path(_appdata) / "PawPoller"
    else:
        _xdg = os.environ.get("XDG_DATA_HOME", "")
        _base = Path(_xdg) if _xdg else (Path.home() / ".local" / "share")
        APPDATA_DIR = _base / "PawPoller"
else:
    # Dev mode: keep data alongside source for easy inspection
    APPDATA_DIR = Path(__file__).resolve().parent

DATA_DIR = APPDATA_DIR / "data"         # SQLite database and JSON caches
LOGS_DIR = APPDATA_DIR / "logs"         # Rotating log files
DB_PATH = DATA_DIR / "pawpoller.db"     # Main SQLite database
SETTINGS_PATH = DATA_DIR / "settings.json"      # User preferences and credentials

# Create data/log directories on first run (no-op if they already exist)
DATA_DIR.mkdir(parents=True, exist_ok=True)
LOGS_DIR.mkdir(parents=True, exist_ok=True)

# Migrate settings.json from old location (APPDATA_DIR) to new (DATA_DIR)
# so it lives on the persistent Docker volume and survives container rebuilds.
_old_settings = APPDATA_DIR / "settings.json"
if _old_settings.exists() and not SETTINGS_PATH.exists():
    import shutil
    shutil.copy2(_old_settings, SETTINGS_PATH)


# ── Goal Metrics Whitelist ─────────────────────────────────────
# Single source of truth for valid metric column names used in SQL queries
# for goal tracking.  Referenced by routes/api.py (create + read) and
# polling/telegram.py (goal completion notifications).  Any metric name
# interpolated into SQL MUST be validated against this set first.
ALLOWED_GOAL_METRICS = frozenset({
    "views", "favorites_count", "comments_count", "watchers",
    "reads", "votes", "likes", "reshares", "downloads", "num_lists",
    "reposts", "retweets", "bookmarks", "quotes", "replies",
})


def _secure_file_permissions(path) -> None:
    """Set file to owner-read/write only (0600) on Unix/Linux.

    No-op on Windows where POSIX permissions don't apply.
    Protects settings.json (which contains credentials) from being
    readable by other users/processes in the Docker container.
    """
    if sys.platform != "win32":
        try:
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass  # Best-effort — don't crash if permissions can't be set


# ── Credential vault (Phase 7b) ────────────────────────────────
# Must be declared BEFORE _load_settings because the module-level
# `_settings = _load_settings()` at import time calls _decrypt_vault()
# when settings.json has credential_mode="local". If these live below
# that init line Python raises NameError at import on vault-mode servers.

VAULT_PATH = DATA_DIR / "settings.vault.json"


def _operator_vault_key() -> bytes | None:
    """An operator-supplied vault key, or None if none is configured.

    Read from ``PAWPOLLER_VAULT_KEY`` (the key itself) or, failing that, from
    the file named by ``PAWPOLLER_VAULT_KEY_FILE`` (e.g. a Docker/K8s secret).
    This lets a server operator hold the key OUT-OF-BAND (secrets manager,
    Docker secret, env) instead of the ``.vault_key`` dotfile that otherwise
    sits next to the ciphertext on the data volume — the only way the vault
    gives real at-rest protection on a server (see docs/setup/ADVANCED.md, "The credential vault").

    Raises if a key is supplied but malformed, so a typo fails fast at startup
    rather than silently making the vault undecryptable.
    """
    raw = os.environ.get("PAWPOLLER_VAULT_KEY", "").strip()
    if not raw:
        key_path = os.environ.get("PAWPOLLER_VAULT_KEY_FILE", "").strip()
        if key_path:
            try:
                raw = Path(key_path).read_text(encoding="utf-8").strip()
            except OSError as e:
                raise RuntimeError(f"PAWPOLLER_VAULT_KEY_FILE unreadable: {e}") from e
    if not raw:
        return None
    key = raw.encode("ascii")
    try:
        from cryptography.fernet import Fernet
        Fernet(key)  # validates it's a 32-byte url-safe-base64 Fernet key
    except Exception as e:
        raise RuntimeError(
            "PAWPOLLER_VAULT_KEY is not a valid Fernet key. Generate one with: "
            'python -c "from cryptography.fernet import Fernet; '
            'print(Fernet.generate_key().decode())"'
        ) from e
    return key


class VaultLocked(RuntimeError):
    """The vault exists but its key isn't available yet (a locked or slow keyring), so a write that would change it
    is refused rather than lose the logins in it (BGSTART, FR-SEC-003)."""


VAULT_LOCKED_MESSAGE = ("PawPoller can't open your saved logins yet (your keyring is locked), so this can't be saved. "
                        "Unlock it and try again.")
# What the sign-in screen says while the vault can't be opened (R7.8). Unreadable can't be fixed by unlocking
# anything, so it points to the password reset instead.
VAULT_LOCKED_SIGNIN = ("PawPoller can't open your saved logins and sign-in yet: unlock your computer's keyring "
                       "(it may be asking you now). PawPoller keeps trying.")
VAULT_UNREADABLE_SIGNIN = ("PawPoller can't open your saved logins with the key on this computer (for example after "
                           "restoring a backup from another computer). Use the password reset in the guide to get "
                           "back in; your old logins are kept aside, not deleted.")


def vault_signin_message() -> str:
    """The sign-in screen's sentence for the vault's state as of the last read ("" while it opens)."""
    return VAULT_LOCKED_SIGNIN if _vault_locked else VAULT_UNREADABLE_SIGNIN if _vault_unreadable else ""

# ── Vault key state (BGSTART, research R7 + addendum) ─────────────────────────────────────────────────────────
# The key that opened the vault is remembered for the run and used to write it; only _decrypt_vault (under
# _settings_lock) changes these. The OS keyring is never asked from a settings read: a worker thread asks it
# (start_keyring_ask) and hands its answer over as _keyring_candidate, so a keyring that is locked at sign-in, or
# hangs, can neither stall every settings call nor push PawPoller into making a new key beside the real one.
_vault_key: bytes | None = None
_vault_key_source: str | None = None        # "operator" | "dotfile" | "keyring"
_vault_locked = False                       # the vault exists and no key we have opens it, keyring not answered yet
# True while the vault file exists but the last read of it failed for good (the keyring answered, or there is no
# keyring, and nothing opens it: a restore from another computer, a lost key file, a damaged file).
_vault_unreadable = False
_unlock_work_pending = False                # a read just opened a vault that couldn't be opened before

_keyring_lock = threading.Lock()
_keyring_state = "unasked"                  # unasked | pending | answered | no_backend | error
_keyring_candidate: bytes | None = None
_keyring_thread: threading.Thread | None = None
_keyring_done = threading.Event()
_keyring_fails = 0
_keyring_retry_at = 0.0
_KEYRING_RETRY_MINUTES = (5, 15, 30, 60)    # after a failed ask; then every 60 minutes


def _reset_vault_state() -> None:
    """Forget the remembered key and every vault flag (tests, and nothing else)."""
    global _vault_key, _vault_key_source, _vault_locked, _vault_unreadable, _unlock_work_pending
    global _keyring_state, _keyring_candidate, _keyring_thread, _keyring_fails, _keyring_retry_at
    global _auth_required_cache, _session_secret_cache
    _vault_key = _vault_key_source = None
    _vault_locked = _vault_unreadable = _unlock_work_pending = False
    _keyring_state, _keyring_candidate, _keyring_thread = "unasked", None, None
    _keyring_fails, _keyring_retry_at = 0, 0.0
    _keyring_done.clear()
    _auth_required_cache = _session_secret_cache = None


def _dotfile_key() -> bytes | None:
    key_file = DATA_DIR / ".vault_key"
    try:
        return key_file.read_bytes().strip() or None
    except OSError:
        return None


def _key_candidates():
    """(source, key) pairs to try against the vault, cheapest first; the keyring only as already handed over."""
    seen = set()
    if _vault_key:
        seen.add(_vault_key)
        yield _vault_key_source or "operator", _vault_key
    try:
        op = _operator_vault_key()
    except RuntimeError:
        op = None                            # malformed: a write fails loudly (_choose_key_for_new_vault)
    for source, key in (("operator", op), ("dotfile", _dotfile_key()),
                        ("keyring", _keyring_candidate if _keyring_state == "answered" else None)):
        if key and key not in seen:
            seen.add(key)
            yield source, key


def _choose_key_for_new_vault() -> tuple[str, bytes]:
    """The key a NEW vault is written with (no vault file exists now). Caller holds _settings_lock.

    Reuses a key that already exists (operator key, then .vault_key, then the keyring's) and never overwrites
    .vault_key: a backup carries the vault, not the key. A new key goes in the keyring only when the keyring has
    answered on this run; otherwise in .vault_key (today's fallback when the keyring isn't there)."""
    op = _operator_vault_key()              # raises on a malformed operator key: fail loud
    if op:
        return "operator", op
    existing = _dotfile_key()
    if existing:
        return "dotfile", existing
    from cryptography.fernet import Fernet
    if _keyring_state == "answered":
        if _keyring_candidate:
            return "keyring", _keyring_candidate
        new_key = Fernet.generate_key()
        try:
            import keyring
            keyring.set_password("PawPoller", "vault_key", new_key.decode())
            return "keyring", new_key
        except Exception as e:  # noqa: BLE001 — fall back to the dotfile, as before
            logger.warning("Couldn't store a new vault key in the keyring (%s); using a key file instead.",
                           type(e).__name__)
    new_key = Fernet.generate_key()
    key_file = DATA_DIR / ".vault_key"
    fd = os.open(str(key_file), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)   # never replaces one
    with os.fdopen(fd, "wb") as fp:
        fp.write(new_key)
    _secure_file_permissions(key_file)
    return "dotfile", new_key


def _key_for_write() -> bytes:
    """The key to encrypt the vault with: the one that opened it, else a new vault's. Caller holds _settings_lock
    and has just read the vault (so the flags are current)."""
    global _vault_key, _vault_key_source
    if VAULT_PATH.exists() and (_vault_locked or _vault_unreadable):
        raise VaultLocked(VAULT_LOCKED_MESSAGE)
    if not _vault_key:
        _vault_key_source, _vault_key = _choose_key_for_new_vault()
    return _vault_key


def _get_vault_key() -> bytes:
    """The vault's key for code outside config (the sign-in helper's queue, the self-tests): the key that opened
    the vault, or a new vault's key when there is none. Raises VaultLocked while the vault can't be opened."""
    with _settings_lock:
        _decrypt_vault()
        key = _key_for_write()
    _after_read()
    return key


def vault_key_source() -> str:
    """Where the vault key comes from: 'operator' | 'keyring' | 'dotfile'. Never asks the keyring.

    The source of the key that opened the vault when there is one; otherwise where a key would come from. Used by
    the vault status endpoint and the uninstaller.
    """
    if _vault_key_source:
        return _vault_key_source
    try:
        if _operator_vault_key():
            return "operator"
    except RuntimeError:
        return "operator"                    # malformed: report the intent, not a fallback
    if _dotfile_key():
        return "dotfile"
    return "dotfile" if _keyring_state == "no_backend" else "keyring"


def vault_unavailable() -> bool:
    """True while the vault exists but can't be opened (locked keyring, or unreadable), as of the last read."""
    return _vault_locked or _vault_unreadable


def vault_locked() -> bool:
    """True while the vault exists and the keyring hasn't given a key that opens it yet (as of the last read)."""
    return _vault_locked


# ── The keyring worker ──────────────────────────────────────────────────────────────────────────────────────
def start_keyring_ask() -> None:
    """Ask the OS keyring for the vault key on a worker thread (never on a settings read). One ask at a time; none
    once a key opens the vault or the keyring has answered. Returns at once; wait_for_vault() waits for it."""
    global _keyring_state, _keyring_thread
    with _keyring_lock:
        if _vault_key or _keyring_state in ("answered", "no_backend"):
            _keyring_done.set()
            return
        if _keyring_thread is not None and _keyring_thread.is_alive():
            return                           # a hung ask stays the one ask: locked for the run until it answers
        try:
            import keyring as kr             # imported here, on the calling thread, never on the worker
        except Exception:  # noqa: BLE001 — no keyring at all: "answered, nothing there"
            _keyring_state = "no_backend"
            _keyring_done.set()
            return
        _keyring_state = "pending"
        _keyring_done.clear()
        _keyring_thread = threading.Thread(target=_keyring_worker, args=(kr, _keyring_fails > 0),
                                           name="vault-keyring", daemon=True)
        _keyring_thread.start()


_SIGNIN_REASK_S = 5     # SEC096 (2): how long a Linux sign-in start waits before asking the keyring once more


def _keyring_get(kr, re_resolve: bool):
    """One ask: (state, the key or None, the exception or None)."""
    try:
        init = getattr(getattr(kr, "core", None), "init_backend", None)
        if re_resolve and init:
            init()                           # a backend that wasn't up at sign-in gets another chance
        got = kr.get_password("PawPoller", "vault_key")
        return "answered", (got.encode() if got else None), None
    except Exception as exc:  # noqa: BLE001
        no_backend = getattr(getattr(kr, "errors", None), "NoKeyringError", None)
        return ("no_backend" if (no_backend and isinstance(exc, no_backend)) else "error"), None, exc


def _keyring_worker(kr, re_resolve: bool) -> None:
    global _keyring_state, _keyring_candidate, _keyring_fails, _keyring_retry_at
    import time as _t
    state, cand, e = _keyring_get(kr, re_resolve)
    if (cand is None and state in ("answered", "no_backend") and sys.platform.startswith("linux")
            and SIGNIN_ARG in sys.argv[1:] and VAULT_PATH.exists()):
        # SEC096 (2): "no backend" or "nothing there" is final for the run, and at a sign-in start the Secret
        # Service may not be up yet. Ask once more before the vault is called unreadable.
        _t.sleep(_SIGNIN_REASK_S)
        state, cand, e = _keyring_get(kr, True)
    with _keyring_lock:
        _keyring_state, _keyring_candidate = state, cand
        if state == "error":
            _keyring_fails += 1
            wait = _KEYRING_RETRY_MINUTES[min(_keyring_fails, 4) - 1]
            _keyring_retry_at = _t.monotonic() + 60 * wait
            logger.warning("The keyring didn't give PawPoller's vault key (%s): saved logins wait. "
                           "Asking again in %d minutes.", type(e).__name__, wait)
        else:
            _keyring_fails = 0
    _keyring_done.set()


def wait_for_vault(timeout: float) -> bool:
    """Wait up to *timeout* seconds for a keyring ask in progress, then read the settings so the state is current.
    True when the vault can be opened (or there isn't one)."""
    if _keyring_state == "pending":
        _keyring_done.wait(timeout)
    get_settings()
    return not vault_unavailable()


def ask_keyring_now(timeout: float = 15.0) -> bool:
    """A bounded, synchronous ask for processes with no worker of their own (the server, --reset-password, console
    tools). True when the vault can be opened (or there isn't one)."""
    get_settings()
    if not vault_unavailable() and _vault_key:
        return True
    start_keyring_ask()
    return wait_for_vault(timeout)


def _after_read() -> None:
    """Run after a settings read, outside _settings_lock: the work a first unlock owes (migrations that waited, the
    log scrubber's secret list) and a keyring retry when one is due. Never raises."""
    global _unlock_work_pending
    if _unlock_work_pending:
        with _keyring_lock:
            run, _unlock_work_pending = _unlock_work_pending, False
        if run:
            for step in (refresh_log_secrets, ensure_vault, migrate_dashboard_auth, migrate_sofurry_credentials,
                         migrate_browser_login_usernames, migrate_meta_user_ids):
                try:
                    step()
                except Exception as e:  # noqa: BLE001 — never fatal
                    logger.warning("After the vault opened, %s failed: %s", step.__name__, type(e).__name__)
    if _vault_locked and _keyring_state == "error":
        import time as _t
        if _t.monotonic() >= _keyring_retry_at:
            start_keyring_ask()


def _set_aside_unreadable_vault() -> None:
    """Move a vault we could not read out of the way instead of overwriting it (4.44.2).

    _decrypt_vault() returns {} on any failure, so the next settings save used to
    re-encrypt only what it could see and REPLACE the vault — every stored login
    gone for good. Now the old file is kept beside it, recoverable with the right key.
    """
    global _vault_unreadable
    if not (_vault_unreadable and VAULT_PATH.exists()):
        return
    import time as _t
    base = f"{VAULT_PATH.name}.unreadable-{_t.strftime('%Y%m%d-%H%M%S', _t.gmtime())}"
    kept, n = VAULT_PATH.with_name(base), 1
    while kept.exists():                  # never replace an earlier set-aside from the same second
        n += 1
        kept = VAULT_PATH.with_name(f"{base}-{n}")
    _replace(VAULT_PATH, kept)
    _secure_file_permissions(kept)       # it may have been restored by hand with loose permissions
    _vault_unreadable = False
    logger.error("The credential vault could not be read, so it was NOT overwritten: kept as %s. "
                 "Stored logins need re-entering, or restore that file with the right vault key.", kept.name)


def _replace(src, dst, tries: int = 6, wait: float = 0.1) -> None:
    """os.replace, tried again for about half a second on a PermissionError (SETREPLACE). On Windows an antivirus
    scan or the search indexer can hold the file for a moment, and the save answered 500 with the error pop-up."""
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(wait)


def _encrypt_vault(creds: dict) -> None:
    """Encrypt credential fields to settings.vault.json.

    NOTE: Callers must hold _settings_lock and have read the vault in the same locked section.
    Raises VaultLocked while the keyring is locked. An unreadable vault is set aside FIRST, then a key is chosen
    for the new one (BGSTART: never a new key while a vault exists).
    """
    from cryptography.fernet import Fernet
    import tempfile
    if VAULT_PATH.exists() and _vault_locked:
        raise VaultLocked(VAULT_LOCKED_MESSAGE)
    _set_aside_unreadable_vault()
    key = _key_for_write()
    f = Fernet(key)
    payload = json.dumps(creds).encode("utf-8")
    encrypted = f.encrypt(payload)
    vault_data = {"version": 1, "encrypted": encrypted.decode("ascii")}

    fd, tmp = tempfile.mkstemp(dir=VAULT_PATH.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            json.dump(vault_data, fp, indent=2)
        _replace(tmp, str(VAULT_PATH))
        _secure_file_permissions(VAULT_PATH)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _set_vault_state(locked: bool, unreadable: bool, why: str = "") -> None:
    """Change the flags; log once per change, not on every read (N8). Caller holds _settings_lock."""
    global _vault_locked, _vault_unreadable, _unlock_work_pending, _cred_generation
    global _auth_required_cache, _session_secret_cache
    was_unavailable = _vault_locked or _vault_unreadable
    if (locked, unreadable) == (_vault_locked, _vault_unreadable):
        return
    _vault_locked, _vault_unreadable = locked, unreadable
    _auth_required_cache = None              # decided again from the next read
    if locked:
        logger.debug("The credential vault is locked until the keyring gives its key.")   # the worker logs failures
    elif unreadable:
        logger.error("Failed to decrypt vault: %s", why or "no key on this computer opens it")
    elif was_unavailable:
        logger.info("The credential vault is open again.")
        _cred_generation += 1                # posters built with no logins are rebuilt
        _session_secret_cache = None
        _unlock_work_pending = True


def _decrypt_vault() -> dict:
    """Decrypt credential fields from settings.vault.json: the only place the vault state changes.

    NOTE: Callers must hold _settings_lock before calling this function.
    """
    global _vault_key, _vault_key_source
    if not VAULT_PATH.exists():
        _set_vault_state(False, False)
        return {}
    try:
        from cryptography.fernet import Fernet
        vault = json.loads(VAULT_PATH.read_text(encoding="utf-8"))
        token = vault["encrypted"].encode("ascii")
    except Exception as e:  # noqa: BLE001 — a damaged file
        _set_vault_state(False, True, type(e).__name__)
        return {}
    for source, key in _key_candidates():
        try:
            out = json.loads(Fernet(key).decrypt(token))
        except Exception:  # noqa: BLE001 — not this key
            continue
        if key != _vault_key and source == "dotfile" and _operator_vault_key_quiet():
            logger.warning("PAWPOLLER_VAULT_KEY is set, but the vault opened with the .vault_key file instead.")
        _vault_key, _vault_key_source = key, source
        _set_vault_state(False, False)
        return out
    _vault_key = None
    if _keyring_state in ("answered", "no_backend") or _operator_vault_key_quiet():
        # Nothing on this computer opens it: today's unreadable path. An operator-supplied key (a server) is the
        # key by choice; the keyring is never waited for there.
        _set_vault_state(False, True)
    else:
        _set_vault_state(True, False)        # the keyring hasn't answered: locked, never set aside
    return {}


def _operator_vault_key_quiet() -> bytes | None:
    try:
        return _operator_vault_key()
    except RuntimeError:
        return None


# ── Settings.json helpers ─────────────────────────────────────
# settings.json is the single source of truth for user preferences and
# credentials once the app has been configured through the UI.  It uses a
# simple merge-on-write strategy: save_settings() reads the current file,
# overlays the new keys, and writes back, so callers only need to pass the
# keys they want to change.  A threading lock serialises all reads and writes
# to prevent race conditions when multiple routes access settings concurrently.

_settings_lock = threading.Lock()


def _load_settings() -> dict:
    """Load settings.json if it exists, else return empty dict.

    Returns an empty dict (rather than raising) on corrupt/missing files so
    the app can always start with sensible defaults.

    When credential_mode is "local", credential fields are stored in an
    encrypted vault file rather than plaintext settings.json.  This method
    transparently merges decrypted vault contents into the returned dict so
    the rest of the app sees a unified view.

    NOTE: Callers must hold _settings_lock before calling this function.
    """
    return _load_settings_state()[0]


def _load_settings_state() -> tuple[dict, bool]:
    """_load_settings() plus whether the vault was unavailable on THIS read (BGSTART: a decision about sign-in or
    a write uses the state of its own read, never a second look). Caller holds _settings_lock."""
    if SETTINGS_PATH.exists():
        try:
            settings = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            settings = {}  # Corrupt file -- treat as empty and let next save fix it; the vault's logins still merge
    else:
        settings = {}
    # The vault is ALWAYS ON (2.101.0) — merge unconditionally. Cheap when
    # no vault file exists (_decrypt_vault returns {} on a missing file).
    # Plaintext values win nothing here: ensure_vault() migrates them out
    # at startup, and save_settings never writes secrets to plaintext.
    vault_creds = _decrypt_vault()
    if vault_creds:
        settings.update(vault_creds)
    return settings, vault_unavailable()


_cred_generation = 0


def credentials_generation() -> int:
    """Bumped by save_settings whenever a credential changes (4.54.2, WSKEY). A poster built
    under an older number holds a stale key: Weasyl kept posting as the OLD account after
    its key was replaced, because the poster and its client lived until a restart."""
    return _cred_generation


# ── Hosted-seat poll intervals (4.74.0, spec 039) ───────────────────────────
# Seats on the operator's home box share one internet address, so they poll at one of a short
# list of intervals. The box sets the list (PAWPOLLER_HOSTED_INTERVALS, minutes, the first is the
# default); `homebox.sh intervals` changes it for every seat without a release.
HOSTED_INTERVALS_DEFAULT = (240, 360, 480, 720, 1440)


def hosted_folder_ok(key: str, path) -> bool:
    """On a hosted seat a folder setting stays inside the seat's own data folder; the backup folder may also be
    the one the box set (PAWPOLLER_AUTO_BACKUP_DIR). Anywhere else (desktop, self-hosted): always True.

    SEATFOLDERS: else a seat owner points the artwork folder at the container's root and reads it back through
    the mirror routes, or at the turn folder every seat shares."""
    if os.environ.get("PAWPOLLER_HOSTED") != "1" or path in (None, ""):
        return True
    if not isinstance(path, str):
        return False
    roots = [Path(DATA_DIR)]
    box_backups = (os.environ.get("PAWPOLLER_AUTO_BACKUP_DIR") or "").strip()
    if key == "auto_backup_dir" and box_backups:
        roots.append(Path(box_backups))
    try:
        p = Path(path.strip()).resolve()
        return any(p == r.resolve() or r.resolve() in p.parents for r in roots)
    except (OSError, ValueError, RuntimeError):
        return False


def hosted_intervals() -> list[int] | None:
    """The allowed intervals on a hosted seat, or None anywhere else (desktop, self-hosted)."""
    if os.environ.get("PAWPOLLER_HOSTED") != "1":
        return None
    try:
        got = sorted({int(x) for x in os.environ.get("PAWPOLLER_HOSTED_INTERVALS", "").split(",") if x.strip()})
    except ValueError:
        got = []
    got = [m for m in got if 60 <= m <= 10080][:8]   # the same bounds homebox.sh checks
    return got or list(HOSTED_INTERVALS_DEFAULT)


def allowed_interval(minutes) -> int:
    """*minutes* rounded up to the next allowed choice on a hosted seat (the largest if it's over them all)."""
    try:
        m = int(minutes)
    except (TypeError, ValueError, OverflowError):
        m = 0
    choices = hosted_intervals()
    if choices is None:
        return m
    return next((c for c in choices if c >= m), choices[-1])


def _round_intervals(current: dict, touched) -> None:
    """Round every ``*poll_interval_minutes`` key in *touched* (in place, in *current*).

    A value that had to change leaves ``interval_changed_from`` for the polling page to show once;
    a save that needed no rounding clears an older notice.
    """
    if hosted_intervals() is None:
        return
    keys = [k for k in touched if k.endswith("poll_interval_minutes")]
    changed = None
    for k in keys:
        if current.get(k) is None:
            continue
        r = allowed_interval(current[k])
        try:
            same = int(current[k]) == r       # "240" stored as text is the same choice, not a change
        except (TypeError, ValueError, OverflowError):
            same = False
        if not same and (k == "poll_interval_minutes" or changed is None):
            changed = current[k]
        current[k] = r
    if changed is not None:
        current["interval_changed_from"] = changed
    elif keys:
        current.pop("interval_changed_from", None)


_RENEWED_KEEP = 8


def _spent_mark(value) -> str:
    """What `renewed_from` keeps of a login a site replaced: enough to know the old one again, never the login."""
    import hashlib
    return hashlib.sha256(str(value).strip().encode("utf-8")).hexdigest()[:24]


def save_settings(data: dict, refresh: bool = False, expect: dict | None = None, renewed: bool = False,
                  from_peer: bool = False) -> bool:
    """Merge *data* into settings.json and write.

    Uses read-merge-write so that keys not present in *data* are preserved.
    Thread-safe: acquires _settings_lock for the entire read-modify-write cycle.

    *refresh*=True marks a machine save (a client storing a session it already holds, renewed by the site,
    PATSESSIONDROP): it does not re-stamp ``credential_set_at``, because a renewal is not a new sign-in.
    *renewed*=True marks logins the site itself replaced (a rotated token, a renewed cookie): the value replaced is
    spent, so a sync from a paired install that still holds it never puts it back (``merge_synced_settings``).
    *from_peer*=True is that sync's save: it drops a spent login, inside the same lock take.
    *expect* makes the save a compare-and-set inside that same lock take: it writes only while each named key still
    holds that value (compared as trimmed text) and otherwise writes nothing and returns False.

    Credential fields are ALWAYS routed to the encrypted vault — plaintext
    settings.json never holds a secret (vault always-on as of 2.101.0).

    Write is atomic: data goes to a temp file first, then os.replace() swaps it
    in.  os.replace() is atomic on the same filesystem, so a crash mid-write
    cannot leave a truncated/corrupt settings.json.
    """
    with _settings_lock:
        current = _load_settings()
        if expect and any(str(current.get(k) or "").strip() != str(v or "").strip() for k, v in expect.items()):
            return False
        _before = dict(current)               # snapshot for credential-age stamping
        if from_peer:
            spent = current.get("renewed_from") or {}
            data = {k: v for k, v in data.items() if not (v and k in spent and _spent_mark(v) in spent[k])}
        if renewed:
            marks = {k: list(v) for k, v in (current.get("renewed_from") or {}).items()}
            for k, v in data.items():
                if current.get(k) and is_credential_key(k) and str(current[k]).strip() != str(v or "").strip():
                    marks[k] = (marks.get(k, []) + [_spent_mark(current[k])])[-_RENEWED_KEEP:]
            data = {**data, "renewed_from": marks}
        current.update(data)  # Overlay new values on top of existing ones
        _round_intervals(current, data)       # hosted seats: only the allowed intervals (spec 039)

        # Proactive credential-age (W): stamp when a platform's credentials are
        # (re)connected, so the UI can warn before a finite-lifetime cookie/token
        # goes stale. credential_set_at is a plain (non-secret) dict → plaintext.
        # Any credential value changed (any account) → cached posters holding the old one
        # must be rebuilt (posting.manager._get_poster compares this counter).
        global _cred_generation
        if any(is_credential_key(k) and (data.get(k) or "") != (_before.get(k) or "") for k in data):
            _cred_generation += 1
        _changed_creds = [] if refresh else _platforms_with_changed_creds(_before, data)
        if _changed_creds:
            from datetime import datetime as _dt, timezone as _tz
            _stamps = dict(current.get("credential_set_at") or {})
            _now = _dt.now(_tz.utc).strftime("%Y-%m-%d %H:%M:%S")
            for _p in _changed_creds:
                _stamps[_p] = _now
            current["credential_set_at"] = _stamps

        # Split credentials into vault vs plaintext (is_credential_key() also catches account-namespaced secrets,
        # so extra accounts are encrypted like the default) and write both atomically.
        _write_all_locked(current, data)

    # Keep the log scrubber's secret list current (2.193.2). PUSHED from here
    # rather than pulled from inside the logging path on purpose: a filter that
    # calls get_settings() does file I/O + a Fernet decrypt per log record, and
    # taking the filter's lock then _settings_lock deadlocks against a thread
    # holding them the other way round. See log_redaction's module docstring.
    _push_log_secrets(current)

    # Fire a debounced push to the cloud server (no-op when not configured
    # or when this save originated from a pull merge — auto_sync handles both).
    _schedule_auto_sync_push()
    return True


def _push_log_secrets(settings: dict) -> None:
    """Hand the current secret values to the log scrubber. Never raises."""
    try:
        import log_redaction
        log_redaction.set_secrets(
            log_redaction.secrets_from_settings(settings, is_credential_key, _datamap.is_identity_key))
    except Exception:  # noqa: BLE001 — redaction bookkeeping is never fatal
        pass


def refresh_log_secrets() -> None:
    """Re-read settings and refresh the log scrubber's secret list.

    Called once at startup by the entry points, after logging is configured.
    """
    try:
        _push_log_secrets(get_settings())
    except Exception:  # noqa: BLE001
        pass


def delete_settings_keys(keys: list[str]) -> None:
    """Remove *keys* from settings.json (and vault if in local mode) and write.

    Thread-safe: acquires _settings_lock for the entire read-modify-write cycle.
    Keys that do not exist are silently ignored.
    Uses the same atomic write pattern as save_settings().
    """
    with _settings_lock:
        current = _load_settings()
        for key in keys:
            current.pop(key, None)
        _write_all_locked(current, keys)

    _schedule_auto_sync_push()


def replace_settings(full: dict) -> None:
    """Write *full* as the whole of the settings: nothing of the current ones survives (spec 035).

    For a move brought in from another install: the caller has already merged in what this
    install keeps. Secrets go to the vault under THIS install's key. No auto-sync push: a move
    is not an edit to mirror to a paired install.
    """
    global _cred_generation
    full = dict(full)
    _round_intervals(full, list(full))    # a move-in can carry any interval (spec 039)
    with _settings_lock:
        _load_settings()               # the vault state of this write, not of some earlier read
        _write_all_locked(full, full)
        _cred_generation += 1          # posters built on the old logins rebuild (no restart off a container)
    _push_log_secrets(full)


def _write_all_locked(current: dict, touched) -> None:
    """Split *current* into vault vs plaintext and write both atomically. Caller holds _settings_lock and has read
    the settings in the same locked section; *touched* are the keys this write was asked to change.

    Unconditional vault rewrite while the vault is open: deleting the LAST credential must clear the vault too, or
    the stale ciphertext resurrects it on the next load. While it can't be opened (BGSTART), a write that touches
    no credential leaves the vault alone, and one that does raises VaultLocked (locked) or sets the vault aside
    (unreadable, 4.44.2). By key, not by value: clearing a login is a credential write too.
    """
    import tempfile
    cred_touched = any(is_credential_key(k) for k in touched)
    if cred_touched or not (VAULT_PATH.exists() and vault_unavailable()):
        vault_creds = {k: v for k, v in current.items()
                       if is_credential_key(k) and v}
        _encrypt_vault(vault_creds)
    plaintext = {k: v for k, v in current.items()
                 if not is_credential_key(k)}
    plaintext["credential_mode"] = "local"

    fd, tmp_path = tempfile.mkstemp(dir=SETTINGS_PATH.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(plaintext, f, indent=2)
        _replace(tmp_path, SETTINGS_PATH)
        _secure_file_permissions(SETTINGS_PATH)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _schedule_auto_sync_push() -> None:
    """Trigger a debounced auto-sync push if available.

    Imported lazily and exception-swallowed so config.py stays usable when
    auto_sync isn't importable (e.g. unit tests that stub modules).
    """
    try:
        import auto_sync
        auto_sync.schedule_push()
    except Exception:
        pass


def get_settings() -> dict:
    """Public read accessor -- thin wrapper kept separate from the private
    _load_settings() so callers have a clean API and internal helpers can
    evolve independently.  Thread-safe: acquires _settings_lock."""
    with _settings_lock:
        settings = _load_settings()
    _after_read()
    return settings


def _get_settings_state() -> tuple[dict, bool]:
    """get_settings() plus whether the vault was unavailable on that same read (BGSTART)."""
    with _settings_lock:
        got = _load_settings_state()
    _after_read()
    return got


# ── Credentials (cascading: settings.json > .env > empty) ────
# Credentials are resolved with a three-tier fallback:
#   1. settings.json  -- written by the UI's settings page at runtime
#   2. .env file      -- developer convenience for local testing
#   3. empty string   -- safe default; pollers skip when creds are blank
# This lets users configure everything through the GUI while still
# allowing developers to drop in a .env for quick local runs.

_BASE_DIR = Path(__file__).resolve().parent
load_dotenv(_BASE_DIR / ".env")  # Load .env as fallback for dev environments

# Why these module-level reads exist alongside get_settings():
# These reads happen once at import time and provide backward compatibility
# for code that imports config.INKBUNNY_USERNAME directly.  Pollers that run
# later should call get_settings() for fresh reads — these module-level values
# are stale snapshots that won't reflect runtime changes made through the UI.
_settings = _load_settings()
# `or` short-circuits: if settings.json has the value, .env is never read
INKBUNNY_USERNAME = _settings.get("username") or os.getenv("INKBUNNY_USERNAME", "")
INKBUNNY_PASSWORD = _settings.get("password") or os.getenv("INKBUNNY_PASSWORD", "")

# ── FurAffinity settings ──
FA_BASE = "https://www.furaffinity.net"          # Main FA website for scraping
FAEXPORT_BASE = "https://faexport.spangle.org.uk"  # Third-party FA API proxy
FA_POLL_INTERVAL_HOURS = 1       # Default hours between FA poll cycles
FA_REQUEST_DELAY_SECONDS = 1.5   # Delay between consecutive FA API requests (rate limiting)
FA_USERNAME = _settings.get("fa_username", "")
# FA uses session cookies (cookie_a and cookie_b) instead of username/password auth
FA_COOKIE_A = _settings.get("fa_cookie_a", "")
FA_COOKIE_B = _settings.get("fa_cookie_b", "")

# ── Weasyl settings ──
WS_REQUEST_DELAY_SECONDS = 1.0  # Rate-limit delay between Weasyl API calls

# ── SoFurry settings ──
SF_REQUEST_DELAY_SECONDS = 1.5  # Rate-limit delay between SoFurry page scrapes (slightly higher for scraping)

# ── SquidgeWorld settings ──
SQW_REQUEST_DELAY_SECONDS = 2.0  # Rate-limit delay between SquidgeWorld page scrapes (higher due to anti-bot)

# ── AO3 settings ──
# Why 12 seconds: 2.22.4 bumped 3s → 6s based on kenalba/ao3-scraper's
# baseline. First live test still hit `Retry-After: 349s` because we'd
# already cooked the per-IP bucket with earlier cycles that day. AO3's
# throttle escalates the longer you're inside the punishment window.
# 12s is "be aggressively generous" — double the external-tool baseline,
# which makes us slower than every comparable scraper and gives the
# bucket comfortable headroom to drain between requests.
# Cost: ~60s extra wall time per ten-work cycle. Still invisible at the
# 240-min polling cadence.
# Bumped 6.0 → 12.0 in 2.22.5 after observing 349s throttle escalation
# on a 6s-pacing cycle.
AO3_REQUEST_DELAY_SECONDS = 12.0

# ── DeviantArt settings ──
DA_REQUEST_DELAY_SECONDS = 2.0  # Rate-limit delay between DeviantArt API requests

# ── Wattpad settings ──
WP_REQUEST_DELAY_SECONDS = 1.0  # Rate-limit delay between Wattpad API requests

# ── Itaku settings ──
IK_REQUEST_DELAY_SECONDS = 1.0  # Rate-limit delay between Itaku API requests

# ── Bluesky settings ──
BSKY_REQUEST_DELAY_SECONDS = 1.0  # Bluesky AT Protocol — generous rate limits

# ── X/Twitter settings ──
TW_REQUEST_DELAY_SECONDS = 2.0  # X GraphQL — aggressive rate limiting, needs higher delay
# The X poll path prefers the gallery-dl CLI (invoked as a separate subprocess —
# see clients/tw/gallerydl.py) and falls back to the built-in GraphQL scrape when
# gallery-dl is absent. This caps how long we wait on that subprocess per cycle.
# 480s (8 min): from a datacenter IP X often 429s the timeline endpoint and
# gallery-dl correctly waits for X's reset (~6 min observed) before fetching. The
# cap must exceed that wait, else we kill gallery-dl mid-wait and fall back to a
# GraphQL path that 429s on the same rate limit. 4.77.5: 8 min was not enough — a seat
# killed a wait at 480 s and the fallback saved 11 of 23 tweets. X's window is 15 min,
# so 16 lets a full wait finish; a timeout still skips the GraphQL fallback (client.py).
TW_GALLERYDL_TIMEOUT_SECONDS = 960
# Shared cross-account cap for X requests PawPoller makes directly (GraphQL scrape
# + official API), enforced as a sliding window by polling/rate_limit.py. X's
# timeline rate limit is per-IP and shared across accounts, so polling several
# back-to-back must stay under it globally. 15 req / 30 s == 1 req / 2 s averaged.
TW_RATE_LIMIT_REQUESTS = 15
TW_RATE_LIMIT_WINDOW_SECONDS = 30
# Round-robin cap for X polling: poll only the N least-recently-polled X
# accounts per cycle, rotating the rest to later cycles (polling/roundrobin.py).
# The datacenter IP throttles after ~2 X account-scrapes per window, so a
# back-to-back poll of 3+ accounts 429s the tail; batch 2 stays inside that
# budget. 0 disables (poll all). Overridable per-user via the tw_roundrobin_batch
# setting. Only X is round-robined — other platforms poll every account.
TW_ROUNDROBIN_BATCH = 2
# X account STAGGER (polling/rate_limit.py): when polling ALL X accounts in one
# cycle (tw_roundrobin_batch=0), space them so the per-IP throttle never trips.
# The IP tolerates ~2 account-scrapes per window then needs a >8-min reset, so we
# poll in bursts of TW_ACCOUNT_STAGGER_EVERY (2) and sleep TW_ACCOUNT_STAGGER_SECONDS
# (480 = 8 min) between bursts — long enough for a fresh window, so every account
# stays on the free gallery-dl path instead of the paid fallback. The first burst
# has no wait, so a 1–2 account cycle (or round-robin batch 2) is never slowed.
# 0 disables. Overridable per-user via tw_account_stagger_seconds. X-only.
TW_ACCOUNT_STAGGER_SECONDS = 480
TW_ACCOUNT_STAGGER_EVERY = 2

# ── Mastodon settings ──
MAST_REQUEST_DELAY_SECONDS = 0.5  # Mastodon REST — per-instance limits are generous

# ── Tumblr settings ──
TUM_REQUEST_DELAY_SECONDS = 0.5  # Tumblr v2 API — generous rate limits for read

# ── Pixiv settings ──
PIX_REQUEST_DELAY_SECONDS = 1.0  # Pixiv app-API — be gentle, it rate-limits hard

# ── Threads settings ──
THR_REQUEST_DELAY_SECONDS = 1.0  # Threads Graph API — per-post insights, go gentle

# ── Instagram settings ──
IG_REQUEST_DELAY_SECONDS = 1.0  # Instagram Graph API — one /insights call per post, go gentle

# ── Instagram image host for installs with no public address (4.7.0) ─────────
# Meta fetches a post's image from a public URL. A desktop has none, so a publish
# climbs a ladder (posting/ig_host.py): this instance's public base → a paired
# server → the PawPoller relay (any PawPoller server with `ig_relay_open` on; the
# project's public instance by default) → a temporary Cloudflare quick tunnel to
# a tiny local image server (posting/ig_tunnel.py).
IG_RELAY_DEFAULT_URL = "https://pawpoller.syncopates.app/api/ig/relay"
IG_RELAY_MAX_BYTES = 12 * 1024 * 1024
IG_RELAY_MAX_VIDEO_BYTES = 100 * 1024 * 1024   # 4.20.1: a Reel's video through the relay / paired host
IG_RELAY_PER_IP = (10, 600)        # uploads per window (seconds) from one address
IG_RELAY_MAX_PENDING = 300         # hosted images at once, all callers — then 503
IG_RELAY_MAX_PENDING_BYTES = 256 * 1024 * 1024   # 054: and in bytes, so 300 large files can't fill the disk
IG_RELAY_MAX_PIXELS = 40_000_000  # 054: open relay refuses bigger images before decoding them
# The tunnel helper is downloaded on request, pinned by version AND digest; a
# download that does not match is deleted, never installed. Bump both together.
IG_TUNNEL_HELPER_VERSION = "2026.8.3"
IG_TUNNEL_HELPER_URL = "https://github.com/cloudflare/cloudflared/releases/download/{version}/{asset}"
IG_TUNNEL_HELPER_ASSETS = {         # (platform.system(), platform.machine()) → (asset, sha256)
    ("Windows", "AMD64"): ("cloudflared-windows-amd64.exe",
                           "83e726ed18ea78c5ad5213c4c3a3a27051393950d2bc8ed4de69bec12d14eaae"),
    ("Linux", "x86_64"): ("cloudflared-linux-amd64",
                          "f29324fe934d1e100617484c78deef803c4dc2cd351d645bbde42e96b4fccc5e"),
    ("Linux", "aarch64"): ("cloudflared-linux-arm64",
                           "4bcfd35521a7cbc545ebfd5d57334a71ee180e2a64874981f374c81472118391"),
}

# ── e621 settings ──
E621_REQUEST_DELAY_SECONDS = 1.0  # e621 REST API — hard limit 2 req/s, docs ask ~1 req/s

# ── Settings sync (Phase 7a) ────────────────────────────────

# The settings kept in the encrypted vault. Since 4.44.0 (spec 011) the list lives in
# datamap.py, the data classification registry, so one edit there protects a new secret
# everywhere at once: the vault, the log redactor, error reports and the public copy. The
# notes on why each field is (or isn't) a secret moved there with it.
CREDENTIAL_FIELDS = _datamap.vault_fields()

SYNC_EXCLUDE = frozenset({
    "credential_mode",
    "renewed_from",          # the logins THIS install saw a site replace
    # 056: per-device and checked on their own routes. A sync push would store them unchecked, and
    # operator_tools (the operator's testing tools) is set on one box, never carried to another.
    "setup_progress", "operator_tools",
    "minimize_to_tray",
    # Desktop-only — never leak to the server settings dump
    "run_on_startup",
    # BGSTART (096): when THIS computer was asked the background question. Another computer still asks its own.
    "bgstart_asked",
    # Setup mode is decided per-device (server is always "server"; desktop
    # is "standalone" or "paired_desktop"). Syncing it would let one side
    # overwrite the other's mode, which is exactly what we don't want.
    "setup_mode",
    # Spec 079 (FR-SEC-001): consent is given per install. A paired push used to replace the other side's whole
    # consent_records, turning check-ins on there; the old flat answers and the ask's own state stay put too.
    # Move's KEEP_HERE is built from this set, so a move keeps them as well.
    "consent_records", "tech_reports", "tech_usage", "ig_relay_enabled", "first_poll_ok_at", "usage_ask",
    # Spec 089: which Platforms alerts were closed is about THIS install's own sites and checks. Each
    # side forgets a record when its own alert goes, so a synced copy would be pruned against the
    # wrong list. (Closed announcements and the announcements switch do travel: they are choices.)
    "alerts_closed",
    # Which instance this is, for the Trello board claim (spec 005). The `trello`
    # block itself DOES sync -- both sides must agree which board and who owns it
    # -- but the tag naming *this* box must not, or every instance would read as
    # the owner and they would fight over every field on the board.
    "trello_instance_tag",
    # ── Who may log in: NEVER syncs, in either direction (3.5.3) ──
    # These decide *access to the instance*, so they must stay per-device.
    # `auth_session_secret` was already excluded — the session secret was
    # recognised as per-device, but the credentials it protects were not,
    # which left the actual hole:
    #
    #   * `auth_api_keys` — a paired desktop's push replaced the SERVER's key
    #     list with its own stale copy, silently revoking the key the sync was
    #     authenticating with. Observed live: pairing worked, the desktop
    #     pushed, and every subsequent request 401'd with the UI still
    #     reporting "nothing newer to pull". It is also a persistence vector,
    #     since a push could ADD a key granting ongoing server access.
    #   * `auth_password_hash` / `auth_username` — a push would overwrite the
    #     server's dashboard login with the desktop's, locking the operator
    #     out of their own server (or silently changing who can get in).
    #
    # Credentials for third-party PLATFORMS deliberately still sync — that is
    # the whole point of pairing. What must not sync is who can log in HERE.
    "auth_api_keys",
    "auth_password_hash",
    "auth_username",
    "auth_session_secret",
    "auth_2fa_secret",
    "auth_2fa_enabled",
    "auth_backup_codes",
    # 4.67.0: the three above never matched anything — 2FA has always been stored under
    # `auth_totp_*`, so a paired desktop's push could replace the server's 2FA secret.
    "auth_totp_secret",
    "auth_totp_pending_secret",
    "auth_totp_enabled",
    "auth_totp_backup_codes",
    # 4.67.0 (spec 033): the account's email and this install's Terms acceptance.
    "auth_email",
    "auth_email_pending",
    "legal_accepted",
    "legal_history",
    "auth_code_confirm",
    "auth_code_reset",
    "auth_mail_log",
    # 4.92.4 (STAYSIGNEDIN, release review Medium): how long a remembered sign-in lasts is set here with
    # this install's password; a paired device's push (or a stolen session's) must not stretch it.
    "auth_remember_days",
    # 059: "allow sign-in over plain http on my home network" is the owner's own risk choice,
    # made with their password; a paired desktop's push must never switch it on.
    "signin_helper_allow_http",
    # 059: a desktop's own yes to plain http for a server address. Per device by definition.
    "signin_helper_http_ok",
    # ── Filesystem locations: they describe THIS box, not the install ──
    # `C:\Users\...\Archives` means nothing on a Linux VM and `/app/data/artwork`
    # means nothing on Windows, yet all four of these cross the sync today. The
    # only thing stopping a synced foreign path from taking effect is that the
    # os.path.isdir() check downstream happens to fail on it — luck, not design,
    # and the failure mode when the luck runs out is that a machine writes its
    # archive somewhere nobody looks. `auto_backup_dir` is the worst of them:
    # a wrong value there points the nightly backup at a path that may not exist.
    "posting_story_archive_path",
    "artwork_archive_path",
    "auto_backup_dir",
    # A program PawPoller runs (clients/tw/gallerydl.py). From another box (a sync, a moving file, a backup
    # restore, 074 review) it would name a file to execute; it's set by hand on the computer it runs on.
    "tw_gallerydl_path",
    # Public base URL used to build image links for Instagram's fetcher — it is
    # whatever THIS instance is reachable at, so a desktop's value (typically
    # localhost) would make the server hand Meta an unfetchable URL.
    "ig_public_base_url",
    # Whether THIS server hosts Instagram images for other installs (4.7.0) —
    # a decision about this box, never something a desktop should push here.
    "ig_relay_open",
    # SEC069 (3): account ids are numbered per install, so a synced Never post list lands on the
    # wrong accounts at the other end (it can lift the guard on the friend's account there).
    "never_post_account_ids",
    # SEC072 (1): which server THIS desktop is paired with. The server's own (blank) copy, pulled
    # down, would unpair the desktop; a push would point the server at itself.
    "posting_server_url", "posting_server_api_key",
})


# ── Multi-account credential resolution ───────────────────────
# Each platform's *default* account keeps using the legacy flat settings keys
# (``username``/``password``, ``fa_username``/``fa_cookie_a``…) so existing
# installs need zero credential migration. Additional accounts store the SAME
# canonical fields under an ``acct_<account_id>_<field>`` prefix. The resolver
# below hands callers a creds dict keyed by the canonical field names regardless
# of which account it is, so clients/posters don't care whether they're the
# default account or the fifth one.
#
# PLATFORM_CREDENTIAL_FIELDS lists, per platform, the canonical settings keys
# that make up an account's identity + secrets. Secret-ness (vault routing) is
# still decided by membership in CREDENTIAL_FIELDS above — non-secret identity
# fields like ``fa_username`` stay in plaintext exactly as they do today.
PLATFORM_CREDENTIAL_FIELDS = {
    "ib": ["username", "password"],
    "fa": ["fa_username", "fa_cookie_a", "fa_cookie_b"],
    "ws": ["ws_username", "ws_api_key"],
    "sf": ["sf_api_token", "sf_display_name"],
    "sqw": ["sqw_username", "sqw_password", "sqw_target_user",
            "sqw_author_username", "sqw_author_password"],
    "ao3": ["ao3_username", "ao3_password", "ao3_target_user", "ao3_session_cookie", "ao3_remember_token"],
    "da": ["da_cookie", "da_target_user",
           "da_client_id", "da_client_secret", "da_refresh_token"],
    "wp": ["wp_target_user"],
    "ik": ["ik_target_user", "ik_auth_token"],
    "bsky": ["bsky_identifier", "bsky_app_password"],
    "tw": ["tw_auth_token", "tw_ct0", "tw_target_user", "tw_api_bearer_token"],
    "mast": ["mast_instance_url", "mast_access_token"],
    "tum": ["tum_api_key", "tum_blog", "tum_consumer_secret",
            "tum_oauth_token", "tum_oauth_token_secret",
            # The Connect sign-in (4.60.0, spec 024): OAuth 2 wins over the pasted OAuth 1 pair.
            "tum_oauth2_access_token", "tum_oauth2_refresh_token", "tum_oauth2_expires_at", "tum_oauth2_user"],
    "pix": ["pix_refresh_token", "pix_user_id"],
    "thr": ["thr_access_token", "thr_user_id"],
    "ig": ["ig_access_token", "ig_user_id"],
    # Facebook Page (spec 022, 4.57.0). The never-expiring Page token + which Page; post-only for now.
    "fb": ["fb_page_token", "fb_page_id", "fb_page_name"],
    "e621": ["e621_username", "e621_api_key"],
    # Telegram channel (Posts-module broadcast target; post-only, not polled).
    "tg": ["tg_bot_token", "tg_channel"],
    # Trello (spec 005). Not a posting platform -- a work-tracking board the
    # commissions module syncs with. Listed here so it inherits the credential
    # vault, the log scrubber and the per-account Test button (4.30.0) rather
    # than growing its own of each.
    "trello": ["trello_api_key", "trello_token", "trello_secret"],
    "pod": ["pod_feed_slug"],                     # 4.21.1: the feed this account publishes to (not a secret)
    # FurryNetwork (poll+post gallery). Email + password → OAuth token/refresh.
    "fn": ["fn_username", "fn_password", "fn_refresh_token", "fn_access_token"],
    # SoundCloud (4.22.0, MEDIAPLATS §3). The operator's registered app + the OAuth 2.1 pair
    # from the browser approval; sc_username is the approved handle (identity, not a secret).
    "sc": ["sc_client_id", "sc_client_secret", "sc_access_token", "sc_refresh_token",
           "sc_token_expires_at", "sc_username"],
    # Newgrounds (4.23.0, MEDIAPLATS §5). No API: the browser session's cookie string + the username.
    "ng": ["ng_username", "ng_cookie"],
    # Toyhouse (spec 062). No API: the browser sign-in's cookie string + the username.
    "th": ["th_username", "th_cookie"],
    # Patreon (spec 084). No post API: the browser sign-in's cookie string + the page name the owner types.
    # pat_campaign_id / pat_is_nsfw / pat_tiers are NOT here: they come only from PawPoller's own read of
    # Patreon, never from a sign-in request (FR-SEC-006).
    "pat": ["pat_username", "pat_cookie"],
    # YouTube (4.24.0, MEDIAPLATS §6). The operator's Google project + the OAuth pair; the channel handle
    # and its long-uploads status are identity, not secrets.
    "yt": ["yt_client_id", "yt_client_secret", "yt_access_token", "yt_refresh_token",
           "yt_token_expires_at", "yt_username", "yt_long_uploads"],
    # Furbooru (Philomena booru; poll-only). Username + optional API key.
    "fbr": ["fbr_username", "fbr_api_key"],
    # Rule34.xxx (4.65.0, spec 028 US6; tracking only). The API key + user id from Rule34's account options.
    "r34": ["r34_username", "r34_api_key", "r34_user_id"],
    # Picarto (4.46.0, spec 013; poll-only). The public channel name — an identity, not a secret.
    "pic": ["pic_channel"],
    # Twitch (spec 045; watched, never posted to). The channel + its permanent id are identity; the app secret and
    # the streamer's Connect tokens are secrets. The app pair may instead come from the environment (ttv_app_creds).
    "ttv": ["ttv_channel", "ttv_user_id", "ttv_client_id", "ttv_client_secret", "ttv_access_token",
            "ttv_refresh_token", "ttv_token_expires_at", "ttv_login"],
}

# ── Proactive credential-age tracking (backlog W) ──────────────────
# Cookie/token logins that expire on a schedule AND don't auto-refresh benefit
# from a heads-up BEFORE they die (today's status only goes red once a poll/post
# has already failed). Values are conservative soft lifetimes in DAYS — we warn
# as the stored credential's age approaches them. Deliberately narrow:
#   • Instagram / Threads are OMITTED — their tokens auto-refresh on the session-
#     check cadence, so a 'valid' session is the truth; age would cry wolf.
#   • Mastodon / Tumblr / Bluesky / e621 tokens/app-passwords/keys don't expire.
# Only cookie sessions with no refresh path are tracked, so a warning is real.
CREDENTIAL_SOFT_TTL_DAYS = {
    "tw": 30,   # X (Twitter) auth_token / ct0 cookie session
    "fa": 45,   # FurAffinity cookies (a, b)
    "da": 45,   # DeviantArt cookie
}


def _platforms_with_changed_creds(before: dict, data: dict) -> list:
    """Platforms whose credential fields were just SET/changed to a non-empty
    value in this save (i.e. a (re)connect) — for credential-age stamping.
    Only the default account's bare fields are considered; that's the account
    whose expiry the proactive warning is about."""
    out = []
    for platform, fields in PLATFORM_CREDENTIAL_FIELDS.items():
        for f in fields:
            if f in data and data.get(f) and (data.get(f) or "") != (before.get(f) or ""):
                out.append(platform)
                break
    return out


def _credential_configured(code: str, settings: dict) -> bool:
    """A tracked platform is 'configured' if any of its credential fields is set."""
    return any(settings.get(f) for f in PLATFORM_CREDENTIAL_FIELDS.get(code, []))


def backfill_credential_stamps(settings: dict | None = None) -> bool:
    """Give every configured-but-unstamped tracked platform a set_at of NOW, once.

    Existing installs connected their accounts before credential-age tracking
    existed, so they have no stamp. We can't know the real age, and assuming
    'old' would cry wolf — so we start the clock at now (idempotent; only fills
    gaps). Returns True if anything was written. Called lazily by the report
    endpoint so tracking begins the first time the user looks."""
    s = settings if settings is not None else get_settings()
    stamps = dict(s.get("credential_set_at") or {})
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    changed = False
    for code in CREDENTIAL_SOFT_TTL_DAYS:
        if code not in stamps and _credential_configured(code, s):
            stamps[code] = now
            changed = True
    if changed:
        save_settings({"credential_set_at": stamps})
    return changed


def credential_age_report(settings: dict | None = None) -> list:
    """Per-platform credential-age report for the tracked (finite-lifetime, no-
    refresh) platforms. Each entry: ``{code, set_at, age_days, ttl_days, level}``.

    level: 'ok' (<70% of ttl) · 'aging' (70–99%) · 'stale' (>=100%). Only
    CONFIGURED platforms appear."""
    from datetime import datetime, timezone
    s = settings if settings is not None else get_settings()
    stamps = s.get("credential_set_at") or {}
    now = datetime.now(timezone.utc)
    out = []
    for code, ttl in CREDENTIAL_SOFT_TTL_DAYS.items():
        if not _credential_configured(code, s):
            continue
        set_at = stamps.get(code)
        age_days, level = None, "ok"
        if set_at:
            try:
                dt = datetime.strptime(set_at, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                age_days = max(0, int((now - dt).total_seconds() // 86400))
                frac = (age_days / ttl) if ttl else 0
                level = "stale" if frac >= 1 else ("aging" if frac >= 0.7 else "ok")
            except ValueError:
                pass
        out.append({"code": code, "set_at": set_at, "age_days": age_days,
                    "ttl_days": ttl, "level": level})
    return out


# Matches an account-namespaced settings key: acct_<id>_<canonical_field>.
_ACCT_KEY_RE = re.compile(r"^acct_(\d+)_(.+)$")


def is_credential_key(key: str) -> bool:
    """True if *key* names a secret that belongs in the encrypted vault.

    Covers both the legacy flat keys (membership in CREDENTIAL_FIELDS) and the
    account-namespaced form ``acct_<id>_<field>`` whose underlying canonical
    field is itself a secret. This keeps extra-account secrets encrypted exactly
    like the default account's, while leaving non-secret identity fields (and
    their namespaced variants, e.g. ``acct_5_fa_username``) in plaintext.
    """
    if key in CREDENTIAL_FIELDS:
        return True
    m = _ACCT_KEY_RE.match(key)
    return bool(m and m.group(2) in CREDENTIAL_FIELDS)


def account_setting_key(account_id: int, field: str, is_default: bool) -> str:
    """Return the settings key holding *field* for the given account.

    The default account uses the bare canonical field; others are namespaced.
    """
    return field if is_default else f"acct_{account_id}_{field}"


# Fields naming a registered *app* rather than an account. Several accounts can
# share one app, so an extra account with none of its own uses the default
# account's (DAAPPFALLBACK, 2026-10-07: a second DeviantArt account authorised
# against the default app, then its poster said "OAuth not configured" because
# only the authorise route fell back).
SHARED_APP_FIELDS = {
    "da": ("da_client_id", "da_client_secret"),
    "ttv": ("ttv_client_id", "ttv_client_secret"),   # spec 045: one Twitch app serves every channel
}


def resolve_account_credentials(platform: str, account_id: int,
                                is_default: bool, settings: dict | None = None) -> dict:
    """Return {canonical_field: value} for one account, no DB access.

    Pollers/posters that already hold the account row should call this directly.
    """
    fields = PLATFORM_CREDENTIAL_FIELDS.get(platform, [])
    if settings is None:
        settings = get_settings()
    creds = {f: settings.get(account_setting_key(account_id, f, is_default), "")
             for f in fields}
    if not is_default:
        for f in SHARED_APP_FIELDS.get(platform, ()):
            if not creds.get(f):
                creds[f] = settings.get(f, "")
    return creds


def get_account_credentials(account_id: int) -> dict:
    """Return {canonical_field: value} for *account_id*, looking up its row.

    Convenience wrapper around :func:`resolve_account_credentials` for callers
    that have only an account_id. Returns {} for an unknown account.
    """
    try:
        from database import db as _db, accounts as _accts
        conn = _db.get_connection()
        try:
            acct = _accts.get_account(conn, account_id)
        finally:
            conn.close()
    except Exception as e:
        logger.warning("get_account_credentials(%s) lookup failed: %s", account_id, e)
        return {}
    if not acct:
        return {}
    return resolve_account_credentials(
        acct["platform"], account_id, bool(acct["is_default"]))


# ── Setup mode + polling ownership ────────────────────────────
# `setup_mode` tells each instance what role it plays. Three values:
#
#   "standalone"     — Desktop only; no server. Polls locally.
#   "paired_desktop" — Desktop running alongside a remote server; pulls
#                      settings from the server, defers polling to it,
#                      but can still post stories from the local archive.
#   "server"         — Headless container. Always polls.
#
# When `setup_mode` is unset (existing installs upgraded from < 2.14.6),
# we infer from runtime + presence of `posting_server_url` so behaviour
# matches what the user already had.

SETUP_MODE_STANDALONE = "standalone"
SETUP_MODE_PAIRED = "paired_desktop"
SETUP_MODE_SERVER = "server"
# 4.13.0: a connected desktop is a window onto its server plus a local agent — no database,
# no pollers, no scheduler here (docs/specs/server_truth_sync.md). paired_desktop stays as the
# legacy mirror mode until its installs have migrated.
SETUP_MODE_CONNECTED = "connected"
VALID_SETUP_MODES = frozenset({SETUP_MODE_STANDALONE, SETUP_MODE_PAIRED, SETUP_MODE_SERVER, SETUP_MODE_CONNECTED})


# ── Trusted transports for pairing (HOSTFREE, 4.11.0) ───────────────────────
# A bearer token (and, on the sync channel, decrypted platform credentials) may only
# travel where it cannot be read on the wire: HTTPS anywhere, plain HTTP only to the
# loopback or over Tailscale, whose WireGuard tunnel already encrypts end to end.
# Tailscale hands out 100.64.0.0/10 (the CGNAT range) and fd7a:115c:a1e0::/48, and
# MagicDNS names end in .ts.net. `tailscale serve` gives HTTPS anyway; the exception is
# for people who skip that step, not a reason to skip it.
_TAILSCALE_V4 = "100.64.0.0/10"
_TAILSCALE_V6 = "fd7a:115c:a1e0::/48"


def is_trusted_transport(url: str) -> tuple[bool, str]:
    """(ok, reason) — may a bearer token be sent to *url*?"""
    import ipaddress
    from urllib.parse import urlsplit
    try:
        parts = urlsplit((url or "").strip())
    except ValueError:
        return False, "not a URL"
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False, "must start with http:// or https://"
    if parts.scheme == "https":
        return True, "https"
    host = parts.hostname.lower()
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    # 059 (L-r2-3): the parsed address, not `host.startswith("127.")`, which trusted 127.evil.example.
    if host == "localhost" or (ip is not None and ip.is_loopback):
        return True, "loopback"
    if host.endswith(".ts.net"):
        return True, "tailscale name"
    if ip is not None and (ip in ipaddress.ip_network(_TAILSCALE_V4) or ip in ipaddress.ip_network(_TAILSCALE_V6)):
        return True, "tailscale address"
    return False, ("plain http:// is only allowed to localhost or over Tailscale "
                   "(100.64.0.0/10 addresses, *.ts.net names) — use https://")


def get_polling_owner(runtime: str) -> str:
    """Return ``"local"`` if this process should run the poll loop, else ``"server"``.

    ``runtime`` is the entry point: ``"desktop"`` (main.py) or
    ``"server"`` (server.py). The server is always the polling owner on
    its own box — there's no other PawPoller that could run there. The
    desktop is the polling owner only when it knows it's standalone.

    Inference rules for unset ``setup_mode`` (back-compat with installs
    that predate the mode setting):

    * Desktop with ``posting_server_url`` set → assume paired; server polls.
    * Desktop with no server URL → assume standalone; desktop polls.
    """
    if runtime == "server":
        return "local"  # this process *is* the server, it polls
    settings, unavailable = _get_settings_state()
    mode = settings.get("setup_mode")
    if mode in (SETUP_MODE_PAIRED, SETUP_MODE_CONNECTED):
        return "server"
    if mode == SETUP_MODE_STANDALONE:
        return "local"
    if mode == SETUP_MODE_SERVER:
        # Defensive: a desktop install shouldn't have mode=server, but if
        # it somehow does we don't want it polling and racing the real one.
        return "server"
    # No mode set — fall back to the implicit pairing signal. The API key is in the vault: while it can't be opened
    # the answer is unknown, so this copy doesn't poll (BGSTART: an older paired desktop must not poll beside its
    # server; main.py starts the pollers once the vault opens and the answer is "local").
    if unavailable:
        return "server"
    if settings.get("posting_server_url") and settings.get("posting_server_api_key"):
        return "server"
    return "local"


def get_credential_mode() -> str:
    """Always 'local' — the credential vault is unconditional as of 2.101.0.

    Kept (rather than deleted) because callers report it for display and a
    downgraded build reads the stored key; there is no longer a 'cloud'
    plaintext mode to return.
    """
    return "local"


# Keys the in-app self-tests left in real settings before 4.44.0, with the exact values
# they wrote. The vault test swapped VAULT_PATH to a temp file while the app ran, so a
# save in that window merged its payload into settings.json; the settings test blanked
# its marker instead of deleting it. Found by the Privacy page's "Unclassified" list.
_SELF_TEST_LEFTOVERS = {"sample": ("diagnostic",), "n": (42,),
                        "_diagnostics_test_marker": ("", "diagnostic-roundtrip-token")}


def _drop_self_test_leftovers() -> None:
    """Delete those keys — only while they still hold the self-test's own values. Never raises."""
    try:
        s = get_settings()
        stale = [k for k, vals in _SELF_TEST_LEFTOVERS.items() if k in s and s[k] in vals]
        if "n" in stale and "sample" not in stale:
            stale.remove("n")               # a lone "n" = 42 could be someone's; only drop the pair
        if stale:
            delete_settings_keys(stale)
    except Exception:  # noqa: BLE001 — housekeeping must never block start-up
        pass


def ensure_vault() -> int:
    """Startup guard: the credential vault is ALWAYS ON (2.101.0).

    If settings.json still holds plaintext credential values — a pre-2.101.0
    install upgrading, a hand-edited file, or a restore from an old backup —
    migrate them into the vault now. Also stamps ``credential_mode: local``
    on files that predate the vault so downgraded builds keep working.
    Idempotent; costs one raw file read when there is nothing to do.

    Returns the number of fields migrated (0 when already clean). Waits (returns 0) while the vault can't be
    opened: the first read that opens it runs this again (_after_read).
    """
    _drop_self_test_leftovers()
    with _settings_lock:
        _decrypt_vault()
        if vault_unavailable():
            return 0
        raw = {}
        if SETTINGS_PATH.exists():
            try:
                raw = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                return 0  # unreadable — let the normal load path handle it
        plaintext_secrets = any(is_credential_key(k) and v for k, v in raw.items())
        stamped = raw.get("credential_mode") == "local"
    if plaintext_secrets or not stamped:
        # Outside the lock: migrate_to_local_vault() takes _settings_lock itself.
        try:
            return migrate_to_local_vault()
        except VaultLocked:
            return 0                     # locked in between: the unlock runs it again
    return 0


def migrate_to_local_vault() -> int:
    """Move any plaintext credentials from settings.json into the vault.

    The always-on migration path (called via ensure_vault() at startup).
    Returns count of fields migrated.
    """
    with _settings_lock:
        settings = _load_settings()
        creds = {k: v for k, v in settings.items() if is_credential_key(k) and v}
        if not creds:
            # Still switch mode even if no creds to migrate
            settings["credential_mode"] = "local"
            import tempfile
            fd, tmp = tempfile.mkstemp(dir=SETTINGS_PATH.parent, suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fp:
                    json.dump(settings, fp, indent=2)
                _replace(tmp, str(SETTINGS_PATH))
                _secure_file_permissions(SETTINGS_PATH)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            return 0
        _encrypt_vault(creds)
        # Remove credential fields from plaintext settings
        for k in creds:
            settings.pop(k, None)
        settings["credential_mode"] = "local"
        # Write cleaned settings
        import tempfile
        fd, tmp = tempfile.mkstemp(dir=SETTINGS_PATH.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fp:
                json.dump(settings, fp, indent=2)
            _replace(tmp, str(SETTINGS_PATH))
            _secure_file_permissions(SETTINGS_PATH)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return len(creds)


def migrate_to_cloud() -> int:
    """BREAK-GLASS ONLY: decrypt the vault back into plaintext settings.json.

    No longer reachable from the UI or API — the vault is always-on. Kept as
    a console escape hatch for key-store emergencies (e.g. the OS keyring is
    about to be lost and you want to dump credentials while they still
    decrypt): ``python -c "import config; config.migrate_to_cloud()"``.
    Note the app will re-encrypt everything via ensure_vault() on next start.

    Returns count of fields migrated. Refuses (VaultLocked) while the vault can't be opened (BGSTART): its delete
    below would otherwise remove the only copy of logins it never read.
    """
    ask_keyring_now()
    with _settings_lock:
        creds = _decrypt_vault()
        if vault_unavailable():
            raise VaultLocked("The credential vault can't be opened on this computer, so nothing was changed.")
        settings = _load_settings()
        if creds:
            settings.update(creds)
        settings["credential_mode"] = "cloud"
        import tempfile
        fd, tmp = tempfile.mkstemp(dir=SETTINGS_PATH.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fp:
                json.dump(settings, fp, indent=2)
            _replace(tmp, str(SETTINGS_PATH))
            _secure_file_permissions(SETTINGS_PATH)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        # Remove vault file — but never one we couldn't read: that would destroy the
        # only copy of the logins this break-glass exists to rescue (4.44.2). Inside the
        # lock (4.45.2), so no other save can change the answer in between.
        if VAULT_PATH.exists() and not vault_unavailable():
            VAULT_PATH.unlink()
    return len(creds) if creds else 0


def get_settings_for_sync() -> tuple[dict, float]:
    """Return (settings_dict, mtime) for the sync endpoint.

    Excludes keys in SYNC_EXCLUDE.
    """
    with _settings_lock:
        data = _load_settings()
    mtime = SETTINGS_PATH.stat().st_mtime if SETTINGS_PATH.exists() else 0
    out = {k: v for k, v in data.items() if k not in SYNC_EXCLUDE}
    # Carry the account registry (DB state, not a setting) so desktop↔server
    # agree on which accounts exist. Guarded — never break sync over this.
    try:
        from database import db as _db, accounts as _accts, personas as _personas
        conn = _db.get_connection()
        try:
            out["_accounts_manifest"] = _accts.get_manifest(conn)
            out["_personas_manifest"] = _personas.get_manifest(conn)
        finally:
            conn.close()
    except Exception as e:
        logger.debug("accounts/personas manifest export skipped: %s", e)
    return out, mtime


def merge_synced_settings(incoming: dict, client_timestamp: float | None = None) -> dict:
    """Merge incoming settings from a sync push.

    Applies SYNC_EXCLUDE filtering, then merges into current settings.
    Returns the merged result.
    """
    filtered = {k: v for k, v in incoming.items() if k not in SYNC_EXCLUDE}
    # The account registry rides the sync channel but is DB state, not a
    # setting — apply it to the accounts table (additive, never deletes) and
    # strip it so it isn't persisted into settings.json.
    personas_manifest = filtered.pop("_personas_manifest", None)
    accounts_manifest = filtered.pop("_accounts_manifest", None)
    if personas_manifest is not None or accounts_manifest is not None:
        try:
            from database import db as _db, accounts as _accts, personas as _personas
            conn = _db.get_connection()
            try:
                # Personas BEFORE accounts so account→persona references land
                # after the persona rows exist. Both additive, never delete.
                if personas_manifest is not None:
                    _personas.apply_manifest(conn, personas_manifest)
                if accounts_manifest is not None:
                    _accts.apply_manifest(conn, accounts_manifest)
            finally:
                conn.close()
        except Exception as e:
            logger.warning("accounts/personas manifest import skipped: %s", e)
    if not filtered:
        return get_settings()
    save_settings(filtered, from_peer=True)
    return get_settings()


# ── App metadata ──
APP_VERSION = "4.93.10"
# Shown after the version wherever people read it ("4.76.0 Beta"): screens, installer, release title,
# site, Discord. Never part of APP_VERSION: the updater compares plain numbers, and GitHub's
# releases/latest skips anything marked pre-release. "" at 5.0, the launch (release conventions, 4.76.0).
RELEASE_STAGE = "Beta"


def version_label(v: str | None = None) -> str:
    return f"{v or APP_VERSION} {RELEASE_STAGE}".strip()


def _app_commit() -> str:
    """The exact commit this build is (4.43.2) — one version can span several commits.

    A Docker build gets it baked in (``GIT_SHA`` build arg → ``PAWPOLLER_COMMIT``; the image
    has no .git). A source checkout reads .git directly. '' when neither is available."""
    env = os.environ.get("PAWPOLLER_COMMIT", "").strip()
    if env:
        return env[:12]
    try:
        git = Path(__file__).resolve().parent / ".git"
        head = (git / "HEAD").read_text(encoding="utf-8").strip()
        if head.startswith("ref: "):
            ref = head[5:]
            p = git / ref
            if p.is_file():
                return p.read_text(encoding="utf-8").strip()[:7]
            for line in (git / "packed-refs").read_text(encoding="utf-8").splitlines():
                if line.endswith(" " + ref):
                    return line.split()[0][:7]
            return ""
        return head[:7]
    except OSError:
        return ""


APP_COMMIT = _app_commit()


def _asset_tag() -> str:
    """The `?v=` on every CSS/JS URL and the service-worker cache name: the version plus a
    fingerprint of the frontend's own bytes. The version alone let a rebuild at the same version
    (a seat's test image, a hotfix) keep serving old files from the phone's cache and from
    Cloudflare's edge, which keys on the full URL. pwa.js compares it with /api/health's `asset`."""
    h = hashlib.sha1()
    root = Path(__file__).resolve().parent / "frontend"
    for p in sorted([*root.glob("js/*.js"), *root.glob("css/*.css")]):
        h.update(p.read_bytes())
    return f"{APP_VERSION}-{h.hexdigest()[:8]}"


ASSET_TAG = _asset_tag()

# ── Inkbunny API settings ──
INKBUNNY_API_BASE = "https://inkbunny.net"     # Inkbunny API root URL
POLL_INTERVAL_HOURS = 1                        # Default hours between IB poll cycles
REQUEST_DELAY_SECONDS = 1.0                    # Delay between general IB API requests
FAVE_REQUEST_DELAY_SECONDS = 0.5               # Shorter delay for fave lookups (lighter endpoint)
COMMENT_REQUEST_DELAY_SECONDS = 1.0            # Delay between comment-fetching requests
SUBMISSION_BATCH_SIZE = 100                    # Max submissions fetched per API page request

# ── Dashboard (local web server) ──
DASHBOARD_HOST = "127.0.0.1"  # Localhost only -- not exposed to the network
DASHBOARD_PORT = 8420          # Arbitrary high port unlikely to conflict

# Trusted proxy IPs for uvicorn's X-Forwarded-* handling. Default 127.0.0.1
# (safe for desktop / direct binding). Behind a reverse proxy that terminates TLS,
# widen it to the PROXY'S OWN address — loopback plus that address or its range,
# e.g. `127.0.0.1,172.16.0.0/12` for a proxy reaching a Docker container. The
# dashboard session cookie's Secure flag (routes/dashboard_auth.py) and per-client
# rate limiting both depend on the forwarded headers being honoured.
#
# ⚠ NEVER `*`. uvicorn trusts every hop then, which makes it take the LEFTMOST
# X-Forwarded-For entry — and proxies append, so that entry is whatever the visitor
# sent. A forged `X-Forwarded-For: 127.0.0.1` then reads as loopback, which is the
# only gate on first-run password setup and the sensitive-when-open endpoints
# (dashboard.py::_client_is_loopback), and it sidesteps the per-address login
# lockout. A named address or CIDR is safe: uvicorn walks the chain from the right
# and returns the first untrusted host, so a prepended fake is ignored.
# tests/test_proxy_trust.py pins all of this; docs/setup/ADVANCED.md says the same.
DASHBOARD_FORWARDED_IPS = os.environ.get("PAWPOLLER_FORWARDED_IPS", "127.0.0.1")

# ── Stat offsets ──
# Optional manual reconciliation for the Inkbunny "All accounts" totals. The IB
# API only returns data for *public* submissions, so if YOU personally have
# deleted or private submissions, the API totals read lower than your real IB
# dashboard. Bump these to close that gap for your own instance — but they must
# ship at 0, otherwise every fresh install shows phantom stats (e.g. "301 views"
# with nothing uploaded). Applied only to the aggregate view (database/queries.py).
VIEWS_OFFSET = 0
FAVORITES_OFFSET = 0
COMMENTS_OFFSET = 0


# ── Dashboard Auth Helpers ────────────────────────────────────
# Bcrypt password hashing, session cookie signing, and API key validation
# for the self-hosted dashboard authentication system.  These are used by
# routes/dashboard_auth.py and the session middleware in dashboard.py.

def hash_password(password: str) -> str:
    """Hash a password with bcrypt.  Returns the hash as a UTF-8 string."""
    import bcrypt
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, hashed: str) -> bool:
    """Check a plaintext password against a bcrypt hash."""
    import bcrypt
    try:
        return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False


_session_secret_cache: str | None = None
_THROWAWAY_SESSION_SECRET = secrets.token_hex(32)


def get_or_create_session_secret() -> str:
    """Return the session signing secret, creating one on first call.

    The secret is a 32-byte hex string stored in settings.json.  It is
    generated once and reused across restarts so that existing session
    cookies remain valid.  Regenerating it would log out all users.
    Cached in memory since it never changes after creation.
    """
    global _session_secret_cache
    if _session_secret_cache is not None:
        return _session_secret_cache
    settings, unavailable = _get_settings_state()
    if unavailable:
        # BGSTART: the real secret is in the vault. A throwaway for this process, never saved or cached: saving one
        # now would replace the real secret, or fail.
        return _THROWAWAY_SESSION_SECRET
    secret = settings.get("auth_session_secret")
    if not secret:
        secret = secrets.token_hex(32)
        save_settings({"auth_session_secret": secret})
    _session_secret_cache = secret
    return secret


def rotate_session_secret() -> None:
    """Generate a new session signing secret, invalidating ALL existing sessions.

    Called after a password change so that any other logged-in sessions (and a
    stolen session cookie) are terminated — the stateless signed cookie can't be
    revoked individually, so rotating the signing key is how we force re-auth
    everywhere (ASVS 5.0 V7.4.3). The caller's own cookie is invalidated too, so
    the client must log in again.
    """
    global _session_secret_cache
    new_secret = secrets.token_hex(32)
    save_settings({"auth_session_secret": new_secret})
    _session_secret_cache = new_secret


_SESSION_MAX_AGE_SHORT = 86400        # 24 hours (default)
# How long "Remember me" lasts, picked in Settings → Security (4.92.4, STAYSIGNEDIN); 30 days unless chosen.
# A year is the most: browsers drop a cookie after 400 days whatever it asks for.
REMEMBER_DAYS = (30, 90, 365)
_remember_cache: tuple[tuple, int] | None = None   # ((settings path, mtime_ns), days)


def remember_days() -> int:
    """The chosen "Remember me" length in days; anything not on the list reads as 30.

    Cached against settings.json's mtime: the session check runs on every request and get_settings()
    decrypts the vault, while a change from anywhere (the endpoint, a restore, the console) still shows.
    """
    global _remember_cache
    try:
        stamp = (str(SETTINGS_PATH), SETTINGS_PATH.stat().st_mtime_ns)
    except OSError:
        stamp = (str(SETTINGS_PATH), 0)
    if _remember_cache is None or _remember_cache[0] != stamp:
        d = get_settings().get("auth_remember_days")
        _remember_cache = (stamp, d if type(d) is int and d in REMEMBER_DAYS else REMEMBER_DAYS[0])
    return _remember_cache[1]


def set_remember_days(days: int) -> None:
    global _remember_cache
    if type(days) is not int or days not in REMEMBER_DAYS:
        raise ValueError(f"not one of {REMEMBER_DAYS}: {days!r}")
    save_settings({"auth_remember_days": days})
    _remember_cache = None


def sign_session(payload: dict) -> str:
    """Sign a session payload and return the cookie value.

    The payload should include a ``"r": True`` flag for "remember me"
    sessions so verify_session() can apply the correct max_age.
    """
    from itsdangerous import URLSafeTimedSerializer
    s = URLSafeTimedSerializer(get_or_create_session_secret())
    return s.dumps(payload)


def verify_session(cookie: str) -> dict | None:
    """Verify a signed session cookie.  Returns the payload dict or None.

    Tries the short max_age first, then the long max_age.  The ``"r"``
    (remember) flag in the payload determines which expiry applies:
    sessions without ``"r": True`` expire after 24 hours; sessions with
    it after ``remember_days()``, measured from sign-in. The server decides,
    not the cookie, so shortening it signs older remembered sessions out at once.
    """
    from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
    s = URLSafeTimedSerializer(get_or_create_session_secret())
    # First try with the long max_age (universal upper bound)
    try:
        payload = s.loads(cookie, max_age=remember_days() * 86400)
    except (BadSignature, SignatureExpired):
        return None
    # A remembered sign-in lasts the shorter of its own length (4.92.4; `True` is an older cookie, 30 days)
    # and today's setting, so raising the setting can't bring back one that had already run out.
    r = payload.get("r")
    if r:
        own = r if type(r) is int and r in REMEMBER_DAYS else REMEMBER_DAYS[0]
        limit = min(own, remember_days()) * 86400
    else:
        limit = _SESSION_MAX_AGE_SHORT
    if limit < remember_days() * 86400:
        try:
            s.loads(cookie, max_age=limit)
        except (BadSignature, SignatureExpired):
            return None
    return payload


_auth_required_cache: bool | None = None


def is_dashboard_auth_required() -> bool:
    """Return True if dashboard authentication is configured.

    Auth is required when either:
      - A bcrypt password hash exists (new system), or
      - A legacy plaintext dashboard_password is set (pre-migration)

    Result is cached; call ``invalidate_auth_required_cache()`` after
    dashboard-setup or migration changes the auth state.
    """
    global _auth_required_cache
    if _auth_required_cache is not None:
        return _auth_required_cache
    settings, unavailable = _get_settings_state()
    if unavailable:
        return True    # BGSTART: the password hash is in the vault; "no hash" here means locked, not "no account"
    if settings.get("auth_password_hash"):
        _auth_required_cache = True
        return True
    if settings.get("dashboard_password"):
        _auth_required_cache = True
        return True
    if os.environ.get("DASHBOARD_PASSWORD"):
        _auth_required_cache = True
        return True
    _auth_required_cache = False
    return False


def invalidate_auth_required_cache() -> None:
    """Clear the cached auth-required flag so it's re-evaluated."""
    global _auth_required_cache
    _auth_required_cache = None


def validate_api_key(key: str) -> bool:
    """Check an API key against stored SHA-256 hashes in settings.json.

    API keys are stored as a list of {hash, name, prefix, created} dicts.
    The key format is ``pp_`` + 48 hex chars.  We hash the full key with
    SHA-256 and compare against stored hashes.  SHA-256 is sufficient here
    because API keys are high-entropy random tokens (not user passwords).
    """
    if not key or not key.startswith("pp_"):
        return False
    key_hash = hashlib.sha256(key.encode("utf-8")).hexdigest()
    settings = get_settings()
    api_keys = settings.get("auth_api_keys", [])
    # Constant-time compare (gap-wave-4) — evaluate every key so a match can't be
    # timed. compare_digest over the two hex digests avoids the `==` short-circuit.
    import hmac as _hmac
    matched = False
    for k in api_keys:
        if _hmac.compare_digest(str(k.get("hash", "")), key_hash):
            matched = True
    return matched


def migrate_dashboard_auth() -> None:
    """Hash legacy plaintext dashboard_password to bcrypt if not already migrated.

    Called on startup from both server.py (headless) and dashboard.py (desktop).
    Safe to call multiple times — no-ops if already migrated or no auth configured. Waits while the vault can't
    be opened (the first read that opens it runs this again).
    """
    settings, unavailable = _get_settings_state()
    if unavailable:
        return
    if settings.get("auth_password_hash"):
        # Already migrated. _seed_settings_from_env can re-write the legacy
        # plaintext keys back into settings.json on every restart from the
        # DASHBOARD_PASSWORD/USER env vars (Docker compose), so scrub them
        # here too — otherwise the plaintext sits next to the bcrypt hash and
        # defeats the migration. (BUG-004 in 2.14.6.)
        if settings.get("dashboard_password") or settings.get("dashboard_user"):
            delete_settings_keys(["dashboard_password", "dashboard_user"])
        return

    legacy_pw = settings.get("dashboard_password") or os.environ.get("DASHBOARD_PASSWORD", "")
    if not legacy_pw:
        return  # No auth configured

    legacy_user = settings.get("dashboard_user") or os.environ.get("DASHBOARD_USER", "admin")
    hashed = hash_password(legacy_pw)
    save_settings({
        "auth_username": legacy_user,
        "auth_password_hash": hashed,
    })
    # Remove plaintext password from settings (env var remains but is ignored
    # once the hash exists)
    delete_settings_keys(["dashboard_password", "dashboard_user"])
    invalidate_auth_required_cache()
    logger.info("Migrated dashboard password to bcrypt hash for user '%s'", legacy_user)


# Legacy SoFurry login fields, dead since 3.4.0. The suffix match below also
# catches the per-account variants, which are keyed "acct_<N>_<field>"
# (see account_setting_key).
_SF_LEGACY_CRED_KEYS = ("sf_username", "sf_password", "sf_totp_code",
                        "sf_session_cookies")


# Browser-login form fields that were saved under a key nothing reads, and
# the canonical credential field each should have written (4.3.3).
_BROWSER_LOGIN_KEY_FIXES = {"tw_username": "tw_target_user", "da_username": "da_target_user"}


# The Meta Graph settings keys that must hold a NUMERIC user id, and the
# handle field each one's contents belong in when it does not (4.3.6).
_META_ID_KEYS = {"ig_user_id": "ig_username", "thr_user_id": "thr_username"}


def migrate_meta_user_ids() -> int:
    """Take a handle out of ``ig_user_id`` / ``thr_user_id`` (4.3.6).

    Instagram's and Threads' Graph APIs want the NUMERIC user id, and PawPoller
    drops that value into the URL path (``/{user_id}/media``). Both Settings
    boxes were labelled "User ID (optional)", so a handle typed there was
    accepted, stored, and then 400d every poll and every post with ``Object
    with ID '<handle>' does not exist`` — logged as an auth error against a
    working token.

    Anything non-numeric in those fields is therefore not an id. It IS the
    user's handle, so it moves to the matching ``*_username`` key when that is
    empty (nothing is thrown away) and the id field is cleared, which makes the
    client resolve the real numeric id from ``/me`` on the next connect or
    poll. Per-account copies (``acct_3_ig_user_id``) too. Never invents an id.

    Called on startup from server.py (headless) and dashboard.py (desktop).
    Idempotent — a numeric id, or an empty field, is left alone. Waits while the vault can't be opened.
    """
    settings, unavailable = _get_settings_state()
    if unavailable:
        return 0
    fixed = {}
    for key, value in settings.items():
        if not value:
            continue
        base = next((b for b in _META_ID_KEYS
                     if key == b or (key.startswith("acct_") and key.endswith("_" + b))), None)
        if base is None:
            continue
        text = str(value).strip().lstrip("@")
        if text.isdigit():
            continue
        name_key = key[: -len(base)] + _META_ID_KEYS[base]
        if not settings.get(name_key):
            fixed[name_key] = text
        fixed[key] = ""
    if not fixed:
        return 0
    save_settings(fixed)
    cleared = sum(1 for k in fixed if k.endswith("_user_id") or k in _META_ID_KEYS)
    logger.info("Meta Graph: cleared %d user-id field(s) holding a handle rather than a "
                "numeric id — the id will be read from the access token instead", cleared)
    return cleared


def migrate_browser_login_usernames() -> int:
    """Move a browser-login username onto the key the app actually reads (4.3.3).

    The X and DeviantArt browser-login forms declared their username field as
    ``tw_username`` / ``da_username``. The id doubles as the settings key, and
    the canonical fields are ``tw_target_user`` / ``da_target_user`` — so the
    username the user typed was saved somewhere nothing has ever read. Cookies
    landed correctly, the username did not, and polling then validated against
    an empty screen name and reported the cookies as invalid.

    Anyone who used browser login before 4.3.3 has the value sitting in the
    stale key; this moves it rather than making them type it again. Per-account
    copies (``acct_3_tw_username``) are migrated too. Never overwrites a
    canonical value that is already set, and leaves the stale key in place —
    it holds nothing secret and a later downgrade should not lose it.

    Called on startup from both server.py (headless) and dashboard.py (desktop).
    Safe to call repeatedly — no-ops once every value has a home. Waits while the vault can't be opened.
    """
    settings, unavailable = _get_settings_state()
    if unavailable:
        return 0
    moved = {}
    for key, value in settings.items():
        if not value:
            continue
        for stale, canonical in _BROWSER_LOGIN_KEY_FIXES.items():
            if key == stale:
                target = canonical
            elif key.endswith("_" + stale) and key.startswith("acct_"):
                target = key[: -len(stale)] + canonical
            else:
                continue
            if not settings.get(target):
                moved[target] = value
    if not moved:
        return 0
    save_settings(moved)
    logger.info("Browser login: moved %d stranded username(s) onto the field the "
                "app reads (%s) — X/DeviantArt polling could not have worked without it",
                len(moved), ", ".join(sorted(moved)))
    return len(moved)


def migrate_sofurry_credentials() -> None:
    """Scrub the dead SoFurry email/password/cookie credentials (3.4.0).

    SoFurry shipped an official API, so PawPoller authenticates with a Personal
    Access Token and never logs in. The old fields are not merely unused — leaving
    a real password and a session cookie sitting in the vault is a standing
    liability for a credential nothing can spend any more.

    This cannot migrate anything *into* the token: a PAT is minted by the user on
    SoFurry, so a password cannot be exchanged for one. The user has to reconnect
    once. The scrub is therefore unconditional, and deliberately runs even when no
    token is configured yet — the dead credential should not survive on the theory
    that it might be needed, because it cannot be.

    Called on startup from both server.py (headless) and dashboard.py (desktop).
    Safe to call repeatedly — no-ops once the keys are gone. Waits while the vault can't be opened.
    """
    settings, unavailable = _get_settings_state()
    if unavailable:
        return
    stale = [k for k in settings
             if any(k == base or k.endswith("_" + base) for base in _SF_LEGACY_CRED_KEYS)]
    if not stale:
        return
    delete_settings_keys(stale)
    logger.info(
        "SoFurry: cleared %d legacy login field(s) — the official API uses a "
        "Personal Access Token (reconnect SoFurry in Settings if you have not yet)",
        len(stale),
    )


# ── Run-on-startup (the sign-in entry) ────────────────────────
# Per-OS implementation behind one get/set pair:
#
#   Windows: HKCU\Software\Microsoft\Windows\CurrentVersion\Run value. Per-user, no admin needed. The system's own
#            switch (Task Manager → Startup apps) lives in Explorer\StartupApproved\Run under the same name.
#   Linux:   ~/.config/autostart/PawPoller.desktop (XDG autostart). Per-user. Honoured by GNOME, KDE, XFCE,
#            Cinnamon, MATE, LXQt.
#   macOS:   not implemented.
#
# BGSTART (spec 096, research R5/R6/R10): the entry runs this copy's program with `--signin-start`, so a start at
# sign-in opens to the tray (bgstart.py). It is written only by a packaged build on its normal data folder (never a
# source checkout or a copy pointed at another data folder), never for a program in a temporary folder or an
# AppImage's mount, and never from a path that can't be quoted safely. Turning it OFF always works.

_STARTUP_REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_STARTUP_APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
_STARTUP_REG_NAME = "PawPoller"  # Windows registry value name
from bgstart import SIGNIN_ARG  # noqa: E402  one definition (bgstart imports nothing from config at module level)
STARTUP_WRITE_FAILED = ("PawPoller couldn't set itself to open when you sign in on this computer. "
                        "You can still open it yourself from the Start menu or your apps list.")


def _linux_autostart_path() -> Path:
    """Return the XDG autostart .desktop path for the current user.

    Honours $XDG_CONFIG_HOME if set (rare), else ~/.config/autostart.
    """
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "autostart" / "PawPoller.desktop"


def appimage_path() -> str | None:
    """The AppImage file this copy runs from, or None.

    $APPIMAGE counts only when it names an existing file AND sys.executable is under $APPDIR (the AppImage runtime
    sets both). $APPIMAGE alone can be inherited from another AppImage app that started this one, and the updater,
    the uninstaller and the sign-in entry must never act on someone else's file (R5, R10)."""
    img = os.environ.get("APPIMAGE", "").strip()
    appdir = os.environ.get("APPDIR", "").strip()
    if not img or not appdir or not os.path.isfile(img):
        return None
    try:
        if Path(appdir).resolve() in Path(sys.executable).resolve().parents:
            return img
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def _startup_program() -> str | None:
    if not getattr(sys, "frozen", False):
        return None
    if sys.platform.startswith("linux"):
        return appimage_path() or sys.executable
    return sys.executable


def _in_temp_folder(path: str) -> bool:
    import tempfile
    if "/.mount_" in path.replace("\\", "/").lower():
        return True                          # an AppImage's mount: gone after the app exits
    # realpath on both sides: a short-form TEMP (C:\Users\LONGNA~1\...) must still match the long-form exe path
    norm = os.path.realpath(path).replace("\\", "/").lower()
    roots = {tempfile.gettempdir()}
    roots.update(os.environ.get(v, "") for v in ("TEMP", "TMP"))
    if sys.platform != "win32":
        roots.update({"/tmp", "/var/tmp"})
    for root in filter(None, roots):
        r = os.path.realpath(root).replace("\\", "/").rstrip("/").lower()
        if r and (norm == r or norm.startswith(r + "/")):
            return True
    return False


def _quote_exec_arg(path: str) -> str:
    """A desktop-entry Exec= program in double quotes: `"`, backquote, `$` and `\\` backslash-escaped, then every
    `\\` doubled again for the file's string escaping, and `%` doubled (field codes)."""
    q = path.replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$")
    return '"' + q.replace("\\", "\\\\").replace("%", "%%") + '"'


def _startup_command(signin: bool = True) -> tuple[str | None, str]:
    """(the entry's value, "") or (None, why it can't be written). Turning the entry on uses this; off never does."""
    if not getattr(sys, "frozen", False):
        return None, "a source checkout"
    if os.environ.get("PAWPOLLER_APPDATA_DIR", "").strip():
        return None, "a copy pointed at another data folder"
    prog = _startup_program()
    if not prog:
        return None, "no program path"
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in prog):
        return None, "a control character or line break in the program path"
    try:
        prog.encode("utf-8")
    except UnicodeEncodeError:
        return None, "a program path that isn't valid text"
    if _in_temp_folder(prog):
        return None, "a program in a temporary folder"
    arg = f" {SIGNIN_ARG}" if signin else ""
    if sys.platform == "win32":
        if "%" in prog or '"' in prog:
            return None, "a % or quote in the program path"
        return f'"{prog}"{arg}', ""
    if sys.platform.startswith("linux"):
        return _quote_exec_arg(prog) + arg, ""
    return None, "this system"


def startup_command() -> str | None:
    """The background sign-in entry's value, or None when this copy may not write one."""
    return _startup_command(True)[0]


def _unescape_desktop_string(v: str) -> str:
    out, i = [], 0
    while i < len(v):
        ch = v[i]
        if ch == "\\" and i + 1 < len(v):
            nxt = v[i + 1]
            out.append({"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}.get(nxt, "\\" + nxt))
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _split_command(value: str, desktop: bool) -> tuple[str, list[str], bool]:
    """(program, args, unquoted-with-a-space) from a stored entry. Desktop-entry rules when *desktop*."""
    v = _unescape_desktop_string(value) if desktop else value
    v = v.strip()
    if v.startswith('"'):
        prog, i = [], 1
        while i < len(v) and v[i] != '"':
            if desktop and v[i] == "\\" and i + 1 < len(v) and v[i + 1] in '"`$\\':
                prog.append(v[i + 1])
                i += 2
                continue
            prog.append(v[i])
            i += 1
        program, rest, spaced = "".join(prog), v[i + 1:], False
    else:
        # Unquoted: everything before the first " --" is the program (an old value may be a bare path with spaces).
        cut = v.find(" --")
        program = v if cut < 0 else v[:cut]
        rest = "" if cut < 0 else v[cut:]
        spaced = " " in program.strip()
        if desktop:
            program = program.split(" ")[0]
    if desktop:
        program = program.replace("%%", "%")
    return program.strip(), rest.split(), spaced


def _read_entry() -> dict | None:
    """The stored entry: {"program", "args", "spaced", "disabled"}, or None when there is none."""
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _STARTUP_REG_KEY, 0, winreg.KEY_READ) as key:
                value, _kind = winreg.QueryValueEx(key, _STARTUP_REG_NAME)
        except OSError:
            return None
        disabled = False
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _STARTUP_APPROVED_KEY, 0, winreg.KEY_READ) as key:
                flag, _kind = winreg.QueryValueEx(key, _STARTUP_REG_NAME)
            disabled = bool(flag) and bool(bytes(flag)[0] & 1)
        except (OSError, TypeError, ValueError):
            pass
        program, args, spaced = _split_command(str(value), desktop=False)
        return {"program": program, "args": args, "spaced": spaced, "disabled": disabled}
    if sys.platform.startswith("linux"):
        try:
            text = _linux_autostart_path().read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError):
            return {"program": "", "args": [], "spaced": False, "disabled": False}
        fields = {}
        for line in text.splitlines():
            k, sep, v = line.partition("=")
            if sep and k.strip() not in fields:
                fields[k.strip()] = v.strip()
        disabled = (fields.get("Hidden", "").lower() == "true"
                    or fields.get("X-GNOME-Autostart-enabled", "").lower() == "false")
        program, args, spaced = _split_command(fields.get("Exec", ""), desktop=True)
        return {"program": program, "args": args, "spaced": spaced, "disabled": disabled}
    return None


def startup_entry_state() -> str:
    """"off" | "background" | "window" | "broken" (R6). The system's own off switch wins over broken."""
    e = _read_entry()
    if e is None or e["disabled"]:
        return "off"
    prog = e["program"]
    if (not prog or e["spaced"] or "/.mount_" in prog.replace("\\", "/")
            or not os.path.isfile(prog)):
        return "broken"
    return "background" if SIGNIN_ARG in e["args"] else "window"


def get_run_on_startup() -> bool:
    """True when a working sign-in entry exists (a stale one reads as off, so the switch shows the truth)."""
    return startup_entry_state() in ("background", "window")


def _write_entry(value: str) -> None:
    if sys.platform == "win32":
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _STARTUP_REG_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, _STARTUP_REG_NAME, 0, winreg.REG_SZ, value)
        _delete_approved_flag()              # turning it on here also turns the system's switch back on
        return
    path = _linux_autostart_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    content = ("[Desktop Entry]\n"
               "Type=Application\n"
               "Name=PawPoller\n"
               "Comment=Multi-platform story publishing + analytics\n"
               f"Exec={value}\n"
               "Terminal=false\n"
               "X-GNOME-Autostart-enabled=true\n")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    _replace(tmp, path)


def _delete_approved_flag() -> None:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _STARTUP_APPROVED_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, _STARTUP_REG_NAME)
    except FileNotFoundError:
        pass


def _remove_entry() -> None:
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _STARTUP_REG_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, _STARTUP_REG_NAME)
        except FileNotFoundError:
            pass
        _delete_approved_flag()
        return
    try:
        _linux_autostart_path().unlink()
    except FileNotFoundError:
        pass


def set_run_on_startup(enabled: bool) -> bool:
    """Turn the sign-in entry on (a background start) or off. True when the entry then reads back as asked.

    Turning on is refused (False, nothing written) where _startup_command() says no. Turning off always tries.
    Logs the outcome, never the path (it carries the home folder)."""
    if not (sys.platform == "win32" or sys.platform.startswith("linux")):
        logger.warning("Open-at-sign-in isn't supported on this system (%s)", sys.platform)
        return False
    try:
        if enabled:
            value, why = _startup_command(True)
            if value is None:
                logger.warning("Open-at-sign-in not turned on: %s.", why)
                return False
            _write_entry(value)
        else:
            _remove_entry()
    except OSError as e:
        logger.error("Couldn't change the open-at-sign-in entry (%s).", type(e).__name__)
        return False
    ok = startup_entry_state() == ("background" if enabled else "off")
    if ok:
        logger.info("Open-at-sign-in turned %s.", "on (in the background)" if enabled else "off")
    else:
        logger.error("The open-at-sign-in entry didn't read back as %s.", "on" if enabled else "off")
    return ok


def repair_startup_entry() -> str:
    """A broken entry (missing program, an AppImage mount, an unquoted spaced path) rewritten as the SAME kind it
    was, pointed at this copy and quoted, or removed when this copy can't write one (R6, FR-SEC-001). A working or
    switched-off entry is never touched. Returns what was done: "" | "repaired" | "removed". Callers run it only
    after the running-copy lock is won, on a packaged build on its normal data folder."""
    if startup_entry_state() != "broken":
        return ""
    e = _read_entry() or {"args": []}
    value, why = _startup_command(SIGNIN_ARG in e["args"])
    try:
        if value is None:
            _remove_entry()
            logger.warning("Removed an open-at-sign-in entry that couldn't work (%s).", why)
            return "removed"
        _write_entry(value)
    except OSError as err:
        logger.error("Couldn't repair the open-at-sign-in entry (%s).", type(err).__name__)
        return ""
    logger.info("Repaired an open-at-sign-in entry that couldn't work.")
    return "repaired"


# XPLEVELS (4.84.0, spec 050): what each action earns, the daily caps, and the level curve
# (reaching level L takes 25·L·(L−1) XP with a step of 50). Counts actions, never audience
# size (FR-002). Tune here only; xp.py reads nothing else. Guide §177 publishes the table.
XP_TABLE = {
    "work": 20,             # a work posted, once per work
    "site": 10,             # each site it goes up on, once per work per site
    "words_per_1000": 15,   # each whole 1,000 words of a chapter, once per chapter
    "streak_week": 25,      # each week with at least one post
    "reply": 5,             # a comment replied to from the Inbox
    "tidy": 3,              # tags, artist or alt text filled in on a work
    "cap_site_day": 60,     # live site XP per site per day
    "cap_day": 300,         # live XP per day, everything together
    "level_step": 50,
}

# WORKLEVELS (spec 052): levels for works and accounts, audience XP and "your usual". score =
# views + 5·faves + 20·comments (a booru's net score sits with faves); level = 1 + log2(score / 10),
# min 1. Per-site columns come from database/platform_metrics.py. Guide §178 publishes all of it.
PROGRESS_TABLE = {
    "weights": {"views": 1, "faves": 5, "comments": 20},
    "level_base": 10,
    "audience_xp_per_level": 10,       # 10 × L for each new level of a work (FR-006)
    "perf_windows_h": [48, 168, 720],  # 2 days, 7 days, 30 days after posting
    "perf_tolerance_h": 12,            # a snapshot this close to the age counts as "at" it
    "perf_min_history": 5,             # fewer earlier pieces on a site = "not enough history yet"
    "perf_history_cap": 50,
    "perf_share_days": 90,             # audience share window for the blend
    "medals": {                        # per-work medals, research R6
        "sites": [3, 5, 8],
        "views": [100, 1000, 10000],
        "breakout_ratio": 3.0, "breakout_min_sites": 2,
        "slow_burn_growth": 0.25, "slow_burn_min_score": 20,
        "found_depth_x": 2.0, "found_min_response": 5,
    },
}

# LVLREWARDS (spec 051): what each level gives. Titles come from the level alone; one item
# per gold level; surprises are fixed checks over xp_ledger (rewards.py). Cosmetic only —
# nothing reads these to gate a feature (test_rewards_gate_nothing). Ids are never reused:
# an unlocked id dropped from here stays usable as "retired". Research R1/R4.
REWARD_TABLE = {
    "titles": {1: "Newcomer", 5: "Sketcher", 10: "Regular", 15: "Inker", 20: "Colourist",
               25: "Storyteller", 30: "Curator", 35: "Old Hand", 40: "Headliner", 45: "Maestro",
               50: "Legend"},
    "items": [
        {"id": "ring_copper",  "kind": "ring",  "name": "Copper ring", "level": 5},
        {"id": "lv_ink",       "kind": "style", "name": "Ink splash",  "level": 10},
        {"id": "theme_dusk",   "kind": "theme", "name": "Dusk",        "level": 15},
        {"id": "theme_ember",  "kind": "theme", "name": "Ember",       "level": 20},
        {"id": "ring_silver",  "kind": "ring",  "name": "Silver ring", "level": 25},
        {"id": "lv_fireworks", "kind": "style", "name": "Fireworks",   "level": 30},
        {"id": "theme_aurora", "kind": "theme", "name": "Aurora",      "level": 35},
        {"id": "ring_gold",    "kind": "ring",  "name": "Gold ring",   "level": 40},
        {"id": "lv_starfall",  "kind": "style", "name": "Starfall",    "level": 45},
        {"id": "theme_gilded", "kind": "theme", "name": "Gilded",      "level": 50},
    ],
    "surprises": [
        {"id": "s_streak4",  "kind": "ring",  "name": "Flame ring",    "hint": "Keep showing up",  "rule": ("streak_weeks", 4)},
        {"id": "s_sites5",   "kind": "ring",  "name": "Compass ring",  "hint": "Go wide",          "rule": ("distinct_sites", 5)},
        {"id": "s_reply100", "kind": "style", "name": "Chorus",        "hint": "Talk back",        "rule": ("replies", 100)},
        {"id": "s_tidy50",   "kind": "ring",  "name": "Polished ring", "hint": "Keep things neat", "rule": ("tidies", 50)},
    ],
}


def display_zone():
    """The operator's time zone (Settings → General → display_timezone) as a tzinfo; UTC
    when unset or unloadable. Server-side calendar maths — analytics months/weeks, drip slots —
    use it so a "day" is the operator's day, daylight saving included (4.50.0, spec 016)."""
    from datetime import timezone
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(get_settings().get("display_timezone") or "UTC")
    except Exception:
        return timezone.utc
