"""One full test run at a time on this computer (FULLRUNLOCK).

A full run is ~14,000 tests and close to an hour. Two at once (two sessions, or a session and the release check)
slow each other down and can run the computer out of memory. Sessions used to tell each other by message before a
full run; this makes the rule hold without anyone reading a message.

The lock is an OS lock on one byte of a file in the home folder, so every worktree and session shares it, whatever
TEMP points at. The OS drops it when the process ends, even after a crash, so a lock can never go stale.
A run with test files, -k, -m or --lf named is not a full run and never takes it. PAWPOLLER_FULLRUN_LOCK=off skips it.
"""
import json
import os
import sys
import time
from pathlib import Path

LOCK = Path.home() / ".pawpoller_fullrun.lock"


def is_full_run(args: list[str], invocation_dir: Path, root: Path, *, keyword: str = "", markexpr: str = "",
                last_failed: bool = False, collect_only: bool = False) -> bool:
    """True when the run takes the whole suite: only the repo or tests/ named, no -k, -m or --lf."""
    if keyword or markexpr or last_failed or collect_only:
        return False
    whole = {root.resolve(), (root / "tests").resolve()}
    return all((invocation_dir / a).resolve() in whole for a in args)


def acquire(path: Path, note: dict) -> int | None:
    """Take the lock. -> the open file descriptor (keep it open while the run lasts), or None when it is held.
    -1 when the lock file cannot be made (a home folder that cannot be written, as in a container): run unguarded."""
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT)
    except OSError:
        return -1
    try:
        if sys.platform == "win32":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    try:
        path.with_suffix(".info").write_text(json.dumps(note), encoding="utf-8")
    except OSError:
        pass                                             # the lock holds without its note
    return fd


def holder(path: Path) -> str:
    """Who holds the lock, from the note the holder wrote."""
    try:
        n = json.loads(path.with_suffix(".info").read_text(encoding="utf-8"))
        return f"started {n['started']} in {n['cwd']} (process {n['pid']})"
    except (OSError, ValueError, KeyError):
        return "by a run that left no note"


def take(config) -> None:
    """Called from conftest's pytest_configure: refuse a second full run while one is going."""
    if hasattr(config, "workerinput") or os.environ.get("PAWPOLLER_FULLRUN_LOCK", "").lower() == "off":
        return                                           # an xdist worker: the controller holds it for the run
    opt = config.option
    if not is_full_run(list(config.args), Path(config.invocation_params.dir), Path(config.rootpath),
                       keyword=opt.keyword or "",
                       markexpr=opt.markexpr or "", last_failed=bool(getattr(opt, "lf", False)),
                       collect_only=bool(opt.collectonly)):
        return
    fd = acquire(LOCK, {"pid": os.getpid(), "cwd": str(config.invocation_params.dir),
                        "started": time.strftime("%Y-%m-%d %H:%M:%S")})
    if fd is None:
        import pytest
        raise pytest.UsageError(
            f"Another full test run is going: {holder(LOCK)}. Run one full run at a time: two at once slow each "
            "other and can run this computer out of memory. Wait for it to end, or run only the test files you "
            "changed. To run anyway, set PAWPOLLER_FULLRUN_LOCK=off.")
    if fd >= 0:
        config._fullrun_lock_fd = fd


def release(config) -> None:
    fd = getattr(config, "_fullrun_lock_fd", None)
    if fd is not None:
        os.close(fd)                                     # closing the file drops the OS lock
        config._fullrun_lock_fd = None
