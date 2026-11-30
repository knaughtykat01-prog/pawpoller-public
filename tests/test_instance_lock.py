"""BGSTART (spec 096, FR-SEC-004): one running copy per data folder, decided before anything else loads."""
from __future__ import annotations

import errno
import os
import subprocess
import sys
import threading
import time

import pytest

import bgstart


@pytest.fixture(autouse=True)
def _fresh_lock():
    bgstart._release()
    yield
    bgstart._release()


def _hold(path) -> int:
    """Another handle on the lock file, holding byte 0 (as a second copy would)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    bgstart._try_lock(fd)
    return fd


def test_a_second_start_takes_no_lock_and_asks_to_show(tmp_path):
    fd = _hold(tmp_path / bgstart.LOCK_NAME)
    try:
        assert bgstart.instance_lock(tmp_path) == "held"
        assert bgstart.claim([], tmp_path, wait=0) == "held"
        assert (tmp_path / bgstart.SHOW_NAME).exists()
    finally:
        os.close(fd)


def test_a_second_signin_start_exits_without_the_show_file(tmp_path):
    fd = _hold(tmp_path / bgstart.LOCK_NAME)
    try:
        assert bgstart.claim([bgstart.SIGNIN_ARG], tmp_path, wait=0) == "held"
        assert not (tmp_path / bgstart.SHOW_NAME).exists()
    finally:
        os.close(fd)


@pytest.mark.parametrize("code, expected", [
    (sorted(bgstart._HELD_ERRNOS)[0], "held"),
    (errno.EROFS, "unguarded"),     # a lock that can't be tried at all starts anyway (R10 L7)
    (errno.EIO, "unguarded"),
])
def test_a_real_second_handle_is_held_not_an_error(tmp_path, monkeypatch, code, expected):
    def refuse(fd):
        raise OSError(code, os.strerror(code))
    monkeypatch.setattr(bgstart, "_try_lock", refuse)
    assert bgstart.instance_lock(tmp_path) == expected
    assert bgstart._lock_fd is None


_HOLDER = r"""
import os, sys, time
path = sys.argv[1]
fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
if sys.platform == "win32":
    import msvcrt; msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
else:
    import fcntl; fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
print("locked", flush=True)
sys.stdin.readline()   # held until the test kills it
"""


def test_a_killed_holder_does_not_block_the_next_start(tmp_path):
    env = dict(os.environ, PAWPOLLER_APPDATA_DIR=str(tmp_path))
    child = subprocess.Popen([sys.executable, "-I", "-c", _HOLDER, str(tmp_path / bgstart.LOCK_NAME)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)
    try:
        assert child.stdout.readline().strip() == "locked"
        assert bgstart.instance_lock(tmp_path) == "held"
        child.kill()
        child.wait(10)
        assert bgstart.claim([], tmp_path, wait=5) == "won"
    finally:
        if child.poll() is None:
            child.kill()
        child.stdout.close()
        child.stdin.close()


def test_a_relaunch_wins_once_the_old_copy_exits(tmp_path):
    fd = _hold(tmp_path / bgstart.LOCK_NAME)
    threading.Timer(1.0, os.close, args=(fd,)).start()
    t0 = time.monotonic()
    assert bgstart.claim([], tmp_path, wait=10) == "won"
    assert time.monotonic() - t0 < 10


def test_the_winner_clears_an_old_show_file(tmp_path):
    (tmp_path / bgstart.SHOW_NAME).write_text("left over")
    assert bgstart.claim([], tmp_path, wait=0) == "won"
    assert not (tmp_path / bgstart.SHOW_NAME).exists()


def test_the_show_file_only_shows_the_window(tmp_path):
    tmp_path = tmp_path / "watched"   # the test's own folder (conftest keeps its data in tmp_path)
    tmp_path.mkdir()
    shown, seen = [], threading.Semaphore(0)
    bgstart.watch_show(tmp_path, lambda: (shown.append(1), seen.release()), interval=0.05)
    (tmp_path / bgstart.SHOW_NAME).write_text("import os; os.remove('everything')")   # content is never read
    assert seen.acquire(timeout=3)
    assert shown == [1]
    assert not (tmp_path / bgstart.SHOW_NAME).exists()   # used up, so it can't show again
    (tmp_path / bgstart.SHOW_NAME).write_text("")
    assert seen.acquire(timeout=3)
    assert shown == [1, 1]              # once per file, not once per poll
    assert sorted(p.name for p in tmp_path.iterdir()) == []


class _Stop(BaseException):
    """main() catches Exception around the update gate; this goes straight through."""


def test_the_lock_is_taken_before_the_update_gate(monkeypatch):
    import main
    import update_gate
    order = []

    def claim(argv, data_dir, wait=10.0):
        order.append("claim")
        raise _Stop()

    def gate(*a, **k):
        order.append("gate")
        raise _Stop()

    def mode(*a, **k):
        order.append("mode")
        raise _Stop()

    monkeypatch.setattr(bgstart, "claim", claim)
    monkeypatch.setattr(update_gate, "run", gate)
    monkeypatch.setattr(main, "run_standalone", mode)
    monkeypatch.setattr(main, "run_connected", mode)
    monkeypatch.setattr(sys, "argv", ["PawPoller"])
    with pytest.raises(_Stop):
        main.main()
    assert order == ["claim"]


def test_a_held_lock_exits_before_anything_starts(monkeypatch):
    import main
    import update_gate
    started = []
    monkeypatch.setattr(bgstart, "claim", lambda argv, data_dir, wait=10.0: "held")
    monkeypatch.setattr(update_gate, "run", lambda *a, **k: started.append("gate"))
    monkeypatch.setattr(main, "run_standalone", lambda *a, **k: started.append("standalone"))
    monkeypatch.setattr(main, "run_connected", lambda *a, **k: started.append("connected"))
    monkeypatch.setattr(sys, "argv", ["PawPoller", bgstart.SIGNIN_ARG])
    with pytest.raises(SystemExit) as e:
        main.main()
    assert e.value.code == 0 and started == []
