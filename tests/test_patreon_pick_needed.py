"""SEC087 (6): an imported Patreon post whose audience matched nothing PawPoller offers waits for the person to pick
one. Its panel still offered "My Patreon default", which leaves the send refused. It now asks them to choose, and
picks nothing for them."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _html(saved, ctx) -> str:
    stand_in = ("window.Utils = {time: {}, escapeHtml: (t) => t.replace(/&/g, '&amp;').replace(/</g, '&lt;')"
                ".replace(/>/g, '&gt;').replace(/\"/g, '&quot;')};")
    src = ("globalThis.window = globalThis;" + stand_in
           + (ROOT / "frontend/js/patreon_rows.js").read_text(encoding="utf-8")
           + f";process.stdout.write(window.PatreonRows.html({json.dumps(saved)}, {json.dumps(ctx)}));")
    out = subprocess.run(["node", "-e", src], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return out.stdout


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_a_piece_waiting_for_an_audience_offers_no_default():
    waiting = _html({}, {"kind": "art", "rating": "general", "pickNeeded": True})
    assert "My Patreon default" not in waiting
    assert '<option value="" disabled selected>Choose who sees it' in waiting
    picked = _html({"audience": "patrons"}, {"kind": "art", "rating": "general", "pickNeeded": True})
    assert '<option value="patrons" selected>' in picked and "disabled selected" not in picked
    assert "My Patreon default" in _html({}, {"kind": "art", "rating": "general"})
