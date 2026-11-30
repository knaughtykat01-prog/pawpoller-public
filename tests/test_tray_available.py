"""BGSTART (spec 096, R3): a start hides its window only where a tray icon will really show."""
from __future__ import annotations

import sys
import types

import pytest

import bgstart


def _pystray(monkeypatch, backend: str):
    icon = type("Icon", (), {})
    icon.__module__ = f"pystray.{backend}"
    monkeypatch.setitem(sys.modules, "pystray", types.SimpleNamespace(Icon=icon))


def test_windows_always_has_a_tray():
    assert bgstart._probe_tray("win32") is True


@pytest.mark.parametrize("backend", ["_gtk", "_xorg"])
def test_a_gtk_or_xorg_icon_is_no_tray_even_with_a_watcher(monkeypatch, backend):
    _pystray(monkeypatch, backend)                                    # e.g. PYSTRAY_BACKEND forced
    monkeypatch.setattr(bgstart, "_status_notifier_host", lambda: True)
    assert bgstart._probe_tray("linux") is False


def test_appindicator_with_a_watcher_is_a_tray(monkeypatch):
    _pystray(monkeypatch, "_appindicator")
    monkeypatch.setattr(bgstart, "_status_notifier_host", lambda: True)
    assert bgstart._probe_tray("linux") is True


def test_appindicator_with_no_watcher_is_no_tray(monkeypatch):
    _pystray(monkeypatch, "_appindicator")
    monkeypatch.setattr(bgstart, "_status_notifier_host", lambda: False)
    assert bgstart._probe_tray("linux") is False


def test_no_dbus_is_no_tray(monkeypatch):
    _pystray(monkeypatch, "_appindicator")

    def no_bus():
        raise RuntimeError("no session bus")
    monkeypatch.setattr(bgstart, "_status_notifier_host", no_bus)
    assert bgstart._probe_tray("linux") is False


def test_no_pystray_backend_is_no_tray(monkeypatch):
    monkeypatch.setitem(sys.modules, "pystray", None)                 # import raises ImportError
    assert bgstart._probe_tray("linux") is False


def test_other_systems_have_no_tray():
    assert bgstart._probe_tray("darwin") is False


def test_the_answer_is_worked_out_once(monkeypatch):
    calls = []
    monkeypatch.setattr(bgstart, "_tray_cache", None)
    monkeypatch.setattr(bgstart, "_probe_tray", lambda p: calls.append(p) or True)
    assert bgstart.tray_available() and bgstart.tray_available()
    assert calls == [sys.platform]
