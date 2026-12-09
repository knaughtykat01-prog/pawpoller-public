"""SETREPLACE: on Windows an antivirus scan or the indexer can hold settings.json for a moment, and the save's
os.replace raised PermissionError: the route answered 500 and the error pop-up showed."""
import os

import pytest

import config


def test_a_settings_save_waits_out_a_brief_hold(monkeypatch):
    real, held = os.replace, iter([True, True])

    def replace(src, dst):
        if next(held, False):
            raise PermissionError(5, "Access is denied")
        real(src, dst)
    monkeypatch.setattr(config.os, "replace", replace)
    monkeypatch.setattr(config.time, "sleep", lambda s: None)
    config.save_settings({"display_timezone": "Australia/Sydney"})
    assert config.get_settings()["display_timezone"] == "Australia/Sydney"


def test_a_hold_that_does_not_end_still_fails(monkeypatch):
    calls = []

    def replace(src, dst):
        calls.append(dst)
        raise PermissionError(5, "Access is denied")
    monkeypatch.setattr(config.os, "replace", replace)
    monkeypatch.setattr(config.time, "sleep", lambda s: None)
    with pytest.raises(PermissionError):
        config._replace("a", "b")
    assert len(calls) == 6
