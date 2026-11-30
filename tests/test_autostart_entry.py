"""BGSTART (spec 096, R5/R6/R10): the open-at-sign-in entry. Pure: a stand-in registry and a temp autostart folder,
never the real registry or the real ~/.config."""
from __future__ import annotations

import re
import sys
import tempfile
import types
from pathlib import Path

import pytest

import bgstart  # noqa: E402
import config

ROOT = Path(__file__).resolve().parent.parent


class _Reg:
    """A stand-in winreg: {key path: {name: value}} under HKCU only."""
    HKEY_CURRENT_USER, KEY_READ, KEY_SET_VALUE, REG_SZ, REG_BINARY = "HKCU", 1, 2, 1, 3

    def __init__(self):
        self.keys = {}

    class _Handle:
        def __init__(self, reg, path):
            self.reg, self.path = reg, path

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def OpenKey(self, root, path, reserved=0, access=1):
        return self._Handle(self, path)

    def QueryValueEx(self, h, name):
        try:
            return self.keys[h.path][name], self.REG_SZ
        except KeyError:
            raise FileNotFoundError(name) from None

    def SetValueEx(self, h, name, reserved, kind, value):
        self.keys.setdefault(h.path, {})[name] = value

    def DeleteValue(self, h, name):
        try:
            del self.keys[h.path][name]
        except KeyError:
            raise FileNotFoundError(name) from None


@pytest.fixture
def packaged(tmp_path, monkeypatch):
    """A packaged build on its normal data folder, with a program outside any temp folder."""
    systemp = tmp_path / "systemp"
    systemp.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(systemp))
    monkeypatch.setenv("TEMP", str(systemp))
    monkeypatch.setenv("TMP", str(systemp))
    monkeypatch.delenv("PAWPOLLER_APPDATA_DIR", raising=False)
    monkeypatch.delenv("APPIMAGE", raising=False)
    monkeypatch.delenv("APPDIR", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    prog_dir = tmp_path / "Program Files" / "PawPoller"
    prog_dir.mkdir(parents=True)
    exe = prog_dir / "PawPoller.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(exe))
    return exe


@pytest.fixture
def windows(monkeypatch, packaged):
    reg = _Reg()
    monkeypatch.setitem(sys.modules, "winreg", reg)
    monkeypatch.setattr(sys, "platform", "win32")
    return reg


@pytest.fixture
def linux(monkeypatch, packaged):
    monkeypatch.setattr(sys, "platform", "linux")
    return packaged


def _run_value(reg):
    return reg.keys.get(config._STARTUP_REG_KEY, {}).get(config._STARTUP_REG_NAME)


def _exec_line(path: Path) -> str:
    return next(l[5:] for l in path.read_text(encoding="utf-8").splitlines() if l.startswith("Exec="))


# ── the command ─────────────────────────────────────────────────────────────────────────────────────────────
def test_windows_command_is_the_quoted_exe_and_the_argument(windows, packaged):
    assert config.startup_command() == f'"{packaged}" --signin-start'
    assert config.set_run_on_startup(True) is True
    assert _run_value(windows) == f'"{packaged}" --signin-start'
    assert config.startup_entry_state() == "background" and config.get_run_on_startup()


@pytest.mark.parametrize("name", ['Paw Poller', 'Paw"Poller', "Paw`Poller", "Paw$HOME", "Paw%fPoller", "Paw\\x"])
def test_paths_with_spaces_quotes_dollar_percent_round_trip(linux, monkeypatch, name):
    prog = "/opt/my apps/" + name            # a Linux path: `"` and `\` can't be in a file name on this test's disk
    real_isfile = config.os.path.isfile
    monkeypatch.setattr(config.os.path, "isfile", lambda p: p == prog or real_isfile(p))
    monkeypatch.setattr(sys, "executable", prog)
    assert config.set_run_on_startup(True) is True
    line = _exec_line(config._linux_autostart_path())
    assert line.endswith(" --signin-start") and line.startswith('"')
    assert "%f" not in line.replace("%%", "")                        # no live field code
    assert config._read_entry()["program"] == prog
    assert config.startup_entry_state() == "background"


def test_the_exec_escaping_is_the_spec_order():
    # `"`, backquote, `$`, `\` backslash-escaped; then every `\` doubled; then `%` doubled (R5).
    assert config._quote_exec_arg('/a b/"x"/$y/`z`/%u/\\w') == r'"/a b/\\"x\\"/\\$y/\\`z\\`/%%u/\\\\w"'


@pytest.mark.parametrize("bad", ["Paw\nPoller", "Paw\rPoller", "Paw\x07Poller", "Paw\udcffPoller"])
def test_a_path_with_a_line_break_is_never_written(linux, monkeypatch, bad):
    monkeypatch.setattr(sys, "executable", "/opt/" + bad)
    assert config.startup_command() is None
    assert config.set_run_on_startup(True) is False
    assert not config._linux_autostart_path().exists()


def test_a_percent_or_quote_on_windows_is_never_written(windows, monkeypatch, tmp_path):
    for name in ("Paw%TEMP%", 'Paw"x'):
        monkeypatch.setattr(sys, "executable", str(tmp_path / name))
        assert config.set_run_on_startup(True) is False
    assert _run_value(windows) is None


@pytest.mark.parametrize("where", ["temp", "/tmp/PawPoller", "/var/tmp/x/PawPoller", "/tmp/.mount_PawAbc/PawPoller"])
def test_no_entry_for_a_program_in_a_temp_folder(linux, monkeypatch, where):
    prog = str(Path(tempfile.gettempdir()) / "PawPoller") if where == "temp" else where
    monkeypatch.setattr(sys, "executable", prog)
    assert config.startup_command() is None
    assert config.set_run_on_startup(True) is False


# ── AppImage ────────────────────────────────────────────────────────────────────────────────────────────────
def test_appimage_uses_the_appimage_file_not_its_mount(linux, tmp_path, monkeypatch):
    img = tmp_path / "apps" / "PawPoller.AppImage"
    img.parent.mkdir()
    img.write_bytes(b"")
    mount = tmp_path / "mnt" / "app"
    (mount / "usr" / "bin").mkdir(parents=True)
    inner = mount / "usr" / "bin" / "PawPoller"
    inner.write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(inner))
    monkeypatch.setenv("APPIMAGE", str(img))
    monkeypatch.setenv("APPDIR", str(mount))
    monkeypatch.setattr(config, "_in_temp_folder", lambda p: False)  # tmp_path is under /tmp on Linux; this is about which file
    assert config.appimage_path() == str(img)
    assert config.set_run_on_startup(True) is True
    assert config._read_entry()["program"] == str(img)


def test_an_inherited_appimage_variable_is_ignored(linux, tmp_path, monkeypatch, packaged):
    other = tmp_path / "Other.AppImage"
    other.write_bytes(b"")
    monkeypatch.setenv("APPIMAGE", str(other))                       # left by another app that started this one
    monkeypatch.setenv("APPDIR", str(tmp_path / "somewhere-else"))
    assert config.appimage_path() is None
    monkeypatch.delenv("APPDIR")
    assert config.appimage_path() is None
    monkeypatch.setenv("APPDIR", str(packaged.parent))
    monkeypatch.setenv("APPIMAGE", str(tmp_path / "missing.AppImage"))
    assert config.appimage_path() is None                            # not a file


def test_destructive_callers_ignore_an_inherited_appimage(linux, tmp_path, monkeypatch):
    import uninstall
    import updater
    other = tmp_path / "Other.AppImage"
    other.write_bytes(b"")
    monkeypatch.setenv("APPIMAGE", str(other))
    monkeypatch.setenv("APPDIR", str(tmp_path / "not-ours"))
    assert str(other) not in uninstall.detect().app_path
    with pytest.raises(RuntimeError):
        updater._apply_update_linux(tmp_path / "new.AppImage")      # refuses before touching anything
    assert other.exists()


def test_a_short_form_temp_still_counts_as_temp(monkeypatch):
    """Security review (implement): TEMP in 8.3 form (long or spaced user names) vs the long-form exe path."""
    import os
    import tempfile
    long_, short = r"C:\Users\Long Name\AppData\Local\Temp", r"C:\Users\LONGNA~1\AppData\Local\Temp"
    real = os.path.realpath
    monkeypatch.setattr(os.path, "realpath", lambda p, *a, **k: real(str(p).replace(short, long_), *a, **k))
    monkeypatch.setattr(tempfile, "gettempdir", lambda: short)
    monkeypatch.setenv("TEMP", short)
    monkeypatch.setenv("TMP", short)
    assert config._in_temp_folder(long_ + r"\x\PawPoller.exe")
    assert not config._in_temp_folder(r"C:\Users\Long Name\Apps\PawPoller\PawPoller.exe")


# ── reading the entry back ──────────────────────────────────────────────────────────────────────────────────
def test_entry_state_reads_off_background_window_broken_windows(windows, packaged):
    run, approved = config._STARTUP_REG_KEY, config._STARTUP_APPROVED_KEY
    name = config._STARTUP_REG_NAME
    assert config.startup_entry_state() == "off"
    windows.keys[run] = {name: f'"{packaged}" --signin-start'}
    assert config.startup_entry_state() == "background"
    windows.keys[run] = {name: f'"{packaged}"'}
    assert config.startup_entry_state() == "window"
    windows.keys[run] = {name: str(packaged)}                        # unquoted, with a space (Program Files)
    assert config.startup_entry_state() == "broken" and not config.get_run_on_startup()
    windows.keys[run] = {name: '"C:\\gone\\PawPoller.exe" --signin-start'}
    assert config.startup_entry_state() == "broken"
    windows.keys[run] = {name: f'"{packaged}"'}
    for first, state in ((b"\x03", "off"), (b"\x07", "off"), (b"\x02", "window"), (b"\x06", "window")):
        windows.keys[approved] = {name: first + b"\x00" * 11}
        assert config.startup_entry_state() == state
    windows.keys[run] = {name: '"C:\\gone\\PawPoller.exe"'}
    windows.keys[approved] = {name: b"\x03" + b"\x00" * 11}
    assert config.startup_entry_state() == "off"                      # the system's off wins over broken


def test_entry_state_reads_off_background_window_broken_linux(linux, packaged):
    path = config._linux_autostart_path()
    path.parent.mkdir(parents=True)
    q = config._quote_exec_arg(str(packaged))

    def write(exec_line, extra=""):
        path.write_text(f"[Desktop Entry]\nType=Application\nExec={exec_line}\n{extra}", encoding="utf-8")
    write(q + " --signin-start")
    assert config.startup_entry_state() == "background"
    write(q)
    assert config.startup_entry_state() == "window"
    write(q, "Hidden=true\n")
    assert config.startup_entry_state() == "off"
    write(q, "X-GNOME-Autostart-enabled=false\n")
    assert config.startup_entry_state() == "off"
    write('"/tmp/.mount_PawXYZ/usr/bin/PawPoller"')
    assert config.startup_entry_state() == "broken"
    write('"/nowhere/PawPoller"')
    assert config.startup_entry_state() == "broken"


def test_turning_it_on_clears_the_systems_own_off_switch(windows, packaged):
    windows.keys[config._STARTUP_APPROVED_KEY] = {config._STARTUP_REG_NAME: b"\x03" + b"\x00" * 11}
    windows.keys[config._STARTUP_REG_KEY] = {config._STARTUP_REG_NAME: f'"{packaged}"'}
    assert config.startup_entry_state() == "off"
    assert config.set_run_on_startup(True) is True                   # an explicit "on" in the app wins
    assert config.startup_entry_state() == "background"
    assert config.set_run_on_startup(False) is True
    assert windows.keys[config._STARTUP_REG_KEY] == {} and windows.keys[config._STARTUP_APPROVED_KEY] == {}


# ── who may write it ────────────────────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("why", ["source", "moved"])
def test_never_written_from_source_or_a_moved_folder(windows, packaged, monkeypatch, why):
    windows.keys[config._STARTUP_REG_KEY] = {config._STARTUP_REG_NAME: f'"{packaged}"'}
    if why == "source":
        monkeypatch.setattr(sys, "frozen", False)
    else:
        monkeypatch.setenv("PAWPOLLER_APPDATA_DIR", str(packaged.parent / "elsewhere"))
    assert config.startup_command() is None
    assert config.set_run_on_startup(True) is False
    assert _run_value(windows) == f'"{packaged}"'                    # nothing written
    assert config.set_run_on_startup(False) is True                  # turning off still works
    assert _run_value(windows) is None


def test_entry_name_and_place_are_unchanged(monkeypatch, tmp_path):
    assert config._STARTUP_REG_KEY == r"Software\Microsoft\Windows\CurrentVersion\Run"
    assert config._STARTUP_REG_NAME == "PawPoller"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "x"))
    assert config._linux_autostart_path() == tmp_path / "x" / "autostart" / "PawPoller.desktop"


def test_a_failed_write_reports_false_and_logs_no_path(windows, packaged, monkeypatch, caplog):
    def refuse(*a, **k):
        raise PermissionError(5, "denied", str(packaged))
    monkeypatch.setattr(windows, "SetValueEx", refuse)
    with caplog.at_level("INFO"):
        assert config.set_run_on_startup(True) is False
    assert str(packaged) not in caplog.text and "Program Files" not in caplog.text


def test_repair_rewrites_a_broken_entry_as_the_same_kind(windows, packaged):
    run, name = config._STARTUP_REG_KEY, config._STARTUP_REG_NAME
    windows.keys[run] = {name: str(packaged)}                        # an old unquoted window entry
    assert config.repair_startup_entry() == "repaired"
    assert _run_value(windows) == f'"{packaged}"'                     # still a window entry, now quoted
    windows.keys[run] = {name: '"C:\\gone\\PawPoller.exe" --signin-start'}
    assert config.repair_startup_entry() == "repaired"
    assert _run_value(windows) == f'"{packaged}" --signin-start'
    assert config.repair_startup_entry() == ""                        # a working entry is never rewritten


# ── uninstall and the installer ─────────────────────────────────────────────────────────────────────────────
def test_uninstall_reports_a_failed_removal(monkeypatch):
    import uninstall
    monkeypatch.setattr(bgstart, "packaged_normal_folder", lambda: True)
    monkeypatch.setattr(config, "set_run_on_startup", lambda enabled: False)
    out = uninstall.execute(remove_data=False, remove_autostart=True, remove_app=False)
    assert "autostart removal failed" in out["actions"] and "autostart removed" not in out["actions"]


def _uninstall_with_stubs(monkeypatch, *, installed: bool) -> tuple[list, str]:
    """execute() with nothing real removed: what it called, and the cleanup script it would have run."""
    import uninstall
    calls: list = []
    monkeypatch.setattr(bgstart, "packaged_normal_folder", lambda: installed)
    win = sys.platform == "win32"     # an installed build's plan, so the program lines can show up (never run)
    monkeypatch.setattr(uninstall, "detect", lambda: uninstall.UninstallPlan(
        install_type=uninstall.InstallType.WINDOWS_INSTALLER if win else uninstall.InstallType.LINUX_APPIMAGE,
        app_path="C:/nowhere/PawPoller" if win else "/nowhere/PawPoller.AppImage",
        data_dir="C:/nowhere/data" if win else "/nowhere/data", autostart_target="", has_keyring_key=True))
    monkeypatch.setattr(config, "set_run_on_startup", lambda enabled: calls.append("entry") or True)
    monkeypatch.setattr(uninstall, "_remove_keyring_entry", lambda: calls.append("keyring"))
    spawned: list = []
    monkeypatch.setattr(uninstall, "_spawn_detached", spawned.append)       # never run the script in a test
    uninstall.execute(remove_data=True, remove_autostart=True, remove_app=True)
    return calls, Path(spawned[0]).read_text(encoding="utf-8")


def test_a_demo_or_moved_copy_leaves_the_account_alone(monkeypatch):
    """Spec 096 security review: a demo run from source deleted the account's vault key and sign-in entry."""
    calls, script = _uninstall_with_stubs(monkeypatch, installed=False)
    assert calls == []
    assert "taskkill" not in script and "pkill" not in script and ".desktop" not in script
    assert "unins000" not in script and "AppImage" not in script     # the installed program isn't its to remove either
    assert "nowhere" in script and "data" in script                    # its own data folder still goes


def test_the_installed_app_still_removes_everything(monkeypatch):
    calls, script = _uninstall_with_stubs(monkeypatch, installed=True)
    assert calls == ["entry", "keyring"]
    assert ("taskkill /F /IM PawPoller.exe" if sys.platform == "win32" else "pkill -f PawPoller") in script
    assert ("unins000" if sys.platform == "win32" else "PawPoller.AppImage") in script


@pytest.mark.parametrize("desktop,frozen", [(False, True), (True, False)])
def test_uninstall_is_refused_on_a_server_or_a_copy_run_from_source(monkeypatch, desktop, frozen):
    import asyncio
    import uninstall
    from fastapi import HTTPException
    from routes import settings_api
    monkeypatch.setattr(bgstart, "is_desktop_runtime", lambda: desktop)
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    monkeypatch.setattr(uninstall, "execute", lambda **k: pytest.fail("a refused uninstall ran"))
    with pytest.raises(HTTPException) as e:
        asyncio.run(settings_api.do_uninstall(settings_api.UninstallRequest(confirm="UNINSTALL")))
    assert e.value.status_code == 400 and "installed desktop app" in e.value.detail


def test_the_installed_app_can_still_uninstall(monkeypatch):
    """Lean review: a gate that always refused would pass the test above (a frozen build that lost pywebview)."""
    import asyncio
    import os
    import uninstall
    from routes import settings_api
    ran: list = []
    monkeypatch.setattr(bgstart, "is_desktop_runtime", lambda: True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(uninstall, "execute", lambda **k: ran.append(k) or {"actions": []})
    monkeypatch.setattr(os, "_exit", lambda code: pytest.fail("the test process was asked to exit"))
    r = asyncio.run(settings_api.do_uninstall(settings_api.UninstallRequest(confirm="UNINSTALL")))
    assert len(ran) == 1 and r["shutdown_in_seconds"] == 2


def _iss() -> str:
    return (ROOT / "installer" / "PawPoller.iss").read_text(encoding="utf-8")


def test_the_installer_never_writes_the_entry():
    iss = _iss()
    assert "startupicon" not in iss
    registry = iss.split("[Registry]", 1)[1].split("\n[", 1)[0]
    assert "ValueType: string" not in registry and "ValueData" not in registry
    assert '#define MyAppId         "{{A8E2F7B4-3D9C-4F1E-8B5A-2C7D9E1F0A6B}"' in iss   # never changes


def test_the_uninstaller_removes_the_entry_however_it_was_made():
    registry = _iss().split("[Registry]", 1)[1].split("\n[", 1)[0]
    lines = re.sub(r"\\\s*\n\s*", " ", registry).splitlines()
    for sub in (r"Software\Microsoft\Windows\CurrentVersion\Run",
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"):
        line = next(l for l in lines if f'Subkey: "{sub}";' in l)
        assert "ValueType: none" in line and 'ValueName: "{#MyAppName}"' in line
        assert "uninsdeletevalue" in line and "dontcreatekey" in line
