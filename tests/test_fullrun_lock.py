"""FULLRUNLOCK: a second full test run refuses to start while one is going; a targeted run never takes the lock."""
import os
import subprocess
import sys
from pathlib import Path

from tests import fullrun_lock as fl

ROOT = Path(__file__).resolve().parent.parent


def test_only_a_run_of_the_whole_suite_counts_as_full(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("", encoding="utf-8")
    assert fl.is_full_run([], tmp_path, tmp_path)
    assert fl.is_full_run(["tests"], tmp_path, tmp_path)
    assert fl.is_full_run(["."], tmp_path / "tests", tmp_path)          # started inside tests/
    assert not fl.is_full_run(["tests/test_a.py"], tmp_path, tmp_path)
    assert not fl.is_full_run(["tests/test_a.py::test_x"], tmp_path, tmp_path)
    assert not fl.is_full_run(["tests"], tmp_path, tmp_path, keyword="lock")
    assert not fl.is_full_run(["tests"], tmp_path, tmp_path, markexpr="routes")
    assert not fl.is_full_run(["tests"], tmp_path, tmp_path, last_failed=True)
    assert not fl.is_full_run(["tests"], tmp_path, tmp_path, collect_only=True)


def test_the_second_taker_is_refused_until_the_first_lets_go(tmp_path):
    lock = tmp_path / "fullrun.lock"
    fd = fl.acquire(lock, {"pid": 1, "cwd": "first", "started": "then"})
    assert fd is not None
    try:
        assert fl.acquire(lock, {"pid": 2, "cwd": "second", "started": "now"}) is None
        assert fl.holder(lock) == "started then in first (process 1)"
    finally:
        os.close(fd)
    again = fl.acquire(lock, {"pid": 3, "cwd": "third", "started": "later"})
    assert again is not None
    os.close(again)


def test_a_lock_file_that_cannot_be_made_lets_the_run_go_unguarded(tmp_path):
    """The release image's user may have no home folder it can write: the suite there must still run."""
    assert fl.acquire(tmp_path / "no-such-folder" / "fullrun.lock", {}) == -1


def test_a_full_run_refuses_to_start_while_another_holds_the_lock(tmp_path):
    """The real hook, end to end: a child pytest asked for the whole suite stops at once with the holder named.
    HOME points the lock at tmp_path, so this never meets the lock of the run it is part of."""
    env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    env.pop("PAWPOLLER_FULLRUN_LOCK", None)
    hold = ("import sys; sys.path.insert(0, sys.argv[1]); from pathlib import Path; from tests import fullrun_lock as f;"
            "fd=f.acquire(Path.home()/'.pawpoller_fullrun.lock', {'pid':0,'cwd':'the holder','started':'earlier'});"
            "print('held' if fd is not None else 'busy', flush=True); sys.stdin.read()")
    holder = subprocess.Popen([sys.executable, "-c", hold, str(ROOT)], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        # timeout: should the hook ever stop refusing, this child would start the whole suite
        r = subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", "-o", "addopts=", "tests"],
                           cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
        assert r.returncode != 0
        assert "Another full test run is going: started earlier in the holder" in r.stdout + r.stderr
    finally:
        holder.kill()
        holder.wait(10)
