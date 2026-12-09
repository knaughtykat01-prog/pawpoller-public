"""Self-updater source-dir resolution (2.162.1).

Regression guard for the update that shipped a corrupted, non-launching install
(missing `_internal/database/schema.sql`). The release zip wrapped the build in a
top-level `PawPoller/` folder, but the updater robocopy-/MIR'd the extract ROOT
onto the install dir — nesting the new build AND purging the real `_internal`.
`_resolve_source_dir` descends into a lone wrapper so the mirror lands correctly,
and refuses a payload with no executable rather than purge a working install.
"""
import shutil
import subprocess
import sys

import pytest

from updater import _resolve_source_dir, _build_update_bat, _UPDATE_EXIT_GRACE_SECONDS

EXE = "PawPoller.exe"


def test_update_bat_waits_for_exit_relaunches_and_spares_user_data():
    """The self-update .bat must (a) wait long enough for this process to exit
    and release its exe/DLL locks — the 3.0.0 incident was robocopy running
    against a still-running, locked PawPoller.exe — (b) never touch data/logs,
    and (c) relaunch + self-delete."""
    bat = _build_update_bat("C:\\src", "C:\\app", EXE)
    assert _UPDATE_EXIT_GRACE_SECONDS >= 3, "grace must outlast the app's ~1.5s self-exit"
    assert f'"%SystemRoot%\\System32\\timeout.exe" /t {_UPDATE_EXIT_GRACE_SECONDS} /nobreak' in bat   # UPDTIMEOUTPATH
    # UPDMIRSCOPE: only PawPoller's own _internal is mirrored; the rest is copied, never purged, data/logs untouched
    assert 'robocopy "C:\\src\\_internal" "C:\\app\\_internal" /MIR ' in bat
    assert 'robocopy "C:\\src" "C:\\app" /E /XD _internal data logs ' in bat
    assert sum("/MIR" in line for line in bat.splitlines()) == 1
    assert 'start "" "C:\\app\\PawPoller.exe"' in bat                  # relaunch the updated exe
    assert 'del "%~f0"' in bat                                          # script cleans itself up


@pytest.mark.skipif(sys.platform != "win32" or not shutil.which("robocopy"), reason="robocopy is Windows-only")
def test_an_update_keeps_a_setup_copys_uninstaller(tmp_path):
    """The zip carries no Inno uninstaller, so /MIR deleted it on a Setup copy's first update: Apps & features
    could no longer uninstall it, and the Start menu repair (keyed on it then) skipped it (4.92.5, UPDUNINS)."""
    src, app = tmp_path / "new", tmp_path / "Program Files & co"
    for d, body in ((src, b"new build"), (app, b"old")):   # sizes differ: robocopy skips same size + time
        d.mkdir()
        (d / EXE).write_bytes(body)
    for name in ("unins000.exe", "unins000.dat", "data/db"):
        (app / name).parent.mkdir(exist_ok=True)
        (app / name).write_bytes(b"keep")
    (src / "_internal").mkdir()
    _run_robocopy(src, app)
    assert (app / EXE).read_bytes() == b"new build"
    assert all((app / n).read_bytes() == b"keep" for n in ("unins000.exe", "unins000.dat", "data/db"))


def _run_robocopy(src, app):
    """The script's robocopy lines, run as a .bat (cmd reads `%%` there, not on a command line)."""
    bat = src.parent / "copy_only.bat"
    lines = [ln for ln in _build_update_bat(str(src), str(app), EXE).splitlines() if ln.startswith("robocopy")]
    bat.write_text("@echo off\r\n" + "\r\n".join(f"{ln}\r\nif errorlevel 8 exit /b 8" for ln in lines) + "\r\n",
                   encoding="utf-8")
    assert subprocess.run(["cmd", "/c", str(bat)], capture_output=True, timeout=60).returncode < 8   # <8 = ok


@pytest.mark.skipif(sys.platform != "win32" or not shutil.which("robocopy"), reason="robocopy is Windows-only")
def test_an_update_into_a_folder_with_a_percent_in_its_name(tmp_path):
    """SEC096 (3): cmd expands `%OS%` even inside quotes, so an undoubled path copied into the wrong folder."""
    src, app = tmp_path / "new", tmp_path / "art %OS% 100%"
    for d, body in ((src, b"new build"), (app, b"old")):
        (d / "_internal").mkdir(parents=True)
        (d / EXE).write_bytes(body)
    _run_robocopy(src, app)
    assert (app / EXE).read_bytes() == b"new build"


@pytest.mark.skipif(sys.platform != "win32" or not shutil.which("robocopy"), reason="robocopy is Windows-only")
def test_an_update_in_a_busy_folder_deletes_only_what_the_release_dropped(tmp_path):
    """UPDMIRSCOPE: the zip is flat, so a copy unzipped straight into Downloads shares the folder with other
    files. The update used to /MIR the whole folder and delete them all; now only _internal is mirrored."""
    src, app = tmp_path / "new", tmp_path / "Downloads"
    for rel, body in ((EXE, b"new build"), ("_internal/kept.pyd", b"new kept"), ("_internal/added.pyd", b"added")):
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_bytes(body)
    for rel, body in ((EXE, b"old"), ("_internal/kept.pyd", b"old kept"), ("_internal/dropped.pyd", b"gone"),
                      ("holiday.jpg", b"mine"), ("Taxes/2026.pdf", b"mine"), ("data/pawpoller.db", b"mine"),
                      ("logs/app.log", b"mine")):
        (app / rel).parent.mkdir(parents=True, exist_ok=True)
        (app / rel).write_bytes(body)
    _run_robocopy(src, app)
    assert (app / EXE).read_bytes() == b"new build"
    assert (app / "_internal/kept.pyd").read_bytes() == b"new kept"
    assert (app / "_internal/added.pyd").read_bytes() == b"added"
    assert not (app / "_internal/dropped.pyd").exists()              # PawPoller's own folder is mirrored
    for rel in ("holiday.jpg", "Taxes/2026.pdf", "data/pawpoller.db", "logs/app.log"):
        assert (app / rel).read_bytes() == b"mine", rel              # nothing else in the folder is touched


def test_a_drive_root_copy_refuses_to_update():
    """DRIVEROOTUPD: at `E:\\` the /MIR would delete the drive's other files. Refused before anything is written
    (today's line only failed by accident: robocopy read `"E:\\"` as an escaped quote and exited 16)."""
    from pathlib import Path
    from updater import self_update_blocker
    assert "top of a drive" in self_update_blocker(Path(Path.cwd().anchor))


def test_a_folder_it_cannot_write_refuses_to_update(tmp_path):
    """ALLUSERSUPD: an all-users copy sits in Program Files, which the person can't write. robocopy then gets
    "Access is denied", changes nothing and still exits 0, so the old version relaunched as if updated."""
    import getpass
    import os
    from updater import self_update_blocker
    app = tmp_path / "app"
    app.mkdir()
    assert self_update_blocker(app) is None and list(app.iterdir()) == []      # writable: allowed, probe removed
    if sys.platform == "win32":
        user = getpass.getuser()
        subprocess.run(["icacls", str(app), "/deny", f"{user}:(OI)(CI)(W,AD)"], check=True, capture_output=True)
        undo = lambda: subprocess.run(["icacls", str(app), "/remove:d", user], capture_output=True)  # noqa: E731
    else:
        if os.geteuid() == 0:
            pytest.skip("root can write anywhere")
        app.chmod(0o555)
        undo = lambda: app.chmod(0o755)  # noqa: E731
    try:
        assert "installed for all users" in self_update_blocker(app)
    finally:
        undo()


def _extract(tmp_path, layout):
    """Build a clean 'extracted' dir under tmp_path from relative paths.

    A dedicated subdir, NOT tmp_path itself — the autouse _isolated_db fixture
    drops test.db/settings into tmp_path, and this mirrors the real updater
    (which extracts into its own `extracted/` folder) anyway.
    """
    root = tmp_path / "extracted"
    root.mkdir()
    for rel in layout:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
    return root


def test_wrapped_zip_descends_into_the_single_folder(tmp_path):
    # The broken shape: everything under one `PawPoller/` wrapper.
    root = _extract(tmp_path, ["PawPoller/PawPoller.exe",
                               "PawPoller/_internal/database/schema.sql"])
    src = _resolve_source_dir(root, EXE)
    assert src == root / "PawPoller"
    assert (src / EXE).is_file()               # mirror source now holds the exe


def test_flat_zip_used_as_is(tmp_path):
    # The fixed shape: contents at the root, no wrapper.
    root = _extract(tmp_path, ["PawPoller.exe", "_internal/database/schema.sql"])
    assert _resolve_source_dir(root, EXE) == root


def test_single_wrapper_without_exe_is_rejected(tmp_path):
    # A lone folder that ISN'T the app (no exe inside) must not be mirrored —
    # /MIR would purge the real install and replace it with junk.
    root = _extract(tmp_path, ["docs/readme.txt"])
    with pytest.raises(RuntimeError, match="missing PawPoller.exe"):
        _resolve_source_dir(root, EXE)


def test_a_payload_without_internal_is_rejected(tmp_path):
    # UPDMIRSCOPE: a new exe over the old _internal is the 3.0.0 mismatch; refuse before anything is copied.
    root = _extract(tmp_path, ["PawPoller.exe", "assets/icon.ico"])
    with pytest.raises(RuntimeError, match="missing _internal"):
        _resolve_source_dir(root, EXE)


def test_flat_payload_without_exe_is_rejected(tmp_path):
    root = _extract(tmp_path, ["_internal/database/schema.sql"])   # no exe anywhere
    with pytest.raises(RuntimeError, match="missing PawPoller.exe"):
        _resolve_source_dir(root, EXE)


def test_multiple_top_level_entries_stay_flat(tmp_path):
    # More than one top-level entry => not a wrapper; use the root (the exe is
    # here, so it's a valid flat payload).
    root = _extract(tmp_path, ["PawPoller.exe", "_internal/x.pyd", "assets/icon.ico"])
    assert _resolve_source_dir(root, EXE) == root
