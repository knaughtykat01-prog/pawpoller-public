"""RATINGSHORT: the Metadata drawer must save a story rated with the old short forms.

Older stories and the editor's own templates say ``general`` / ``teen``; the server accepts both, but the
drawer only knew the five archive labels, so Save said "Rating must be one of: …" until one was picked.
The drawer now treats the short forms as those labels and leaves the stored word alone.
RATINGBLUR: and a story rated with the archive's General Audiences is no longer blurred in safe mode.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest

_JS = r"""
const fs = require('fs'), vm = require('vm');
const document = { querySelectorAll: () => [], querySelector: () => null, getElementById: () => null };
const ctx = { window: {}, document, console };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
const ME = ctx.window.MetaEditor;
const errs = (rating) => {
  ME.metadata = { title: 'Sample Story', rating, warnings: ['No Archive Warnings Apply'] };
  return ME._validate().map(e => e.field);
};
process.stdout.write(JSON.stringify({
  general: errs('general'), teen: errs(' Teen '), label: errs('Explicit'), unset: errs(''), bogus: errs('spicy'),
  labels: ['general', 'teen', 'Mature', ''].map(r => ME._ratingLabel(r)),
  kept: (() => { ME.metadata = { title: 'x', rating: 'general', warnings: ['x'] }; ME._validate(); return ME.metadata.rating; })(),
}));
"""


def test_the_drawer_accepts_and_keeps_the_short_ratings(tmp_path):
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    script = tmp_path / "check.js"
    script.write_text(_JS, encoding="utf-8")
    src = os.path.abspath("frontend/js/metadata_editor.js")
    res = subprocess.run(["node", str(script), src], capture_output=True, text=True, encoding="utf-8")
    assert res.returncode == 0, res.stderr
    out = json.loads(res.stdout)
    assert out["general"] == [] and out["teen"] == [] and out["label"] == [] and out["unset"] == []
    assert out["bogus"] == ["rating"]
    assert out["labels"] == ["General Audiences", "Teen And Up Audiences", "Mature", ""]
    assert out["kept"] == "general"     # shown as the label, saved as the word it already had


def test_safe_mode_spares_a_story_rated_general_audiences(tmp_path):
    """RATINGBLUR: the Library cover's data-rating maps the archive's General Audiences to `general` (the only
    word safe_mode.css spares) and widens nothing else: blank, teen and e621's `e` still blur."""
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    js = r"""
    const fs = require('fs'), vm = require('vm');
    const ctx = { window: {}, document: {}, console };
    vm.createContext(ctx);
    vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
    const B = ctx.window.Bookshelf;
    process.stdout.write(JSON.stringify(
        ['General Audiences', ' general ', 'General', '', null, 'Teen And Up Audiences', 'Explicit', 'e'].map(r => B._safeRating(r))));
    """
    script = tmp_path / "check.js"
    script.write_text(js, encoding="utf-8")
    res = subprocess.run(["node", str(script), os.path.abspath("frontend/js/bookshelf.js")],
                         capture_output=True, text=True, encoding="utf-8")
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout) == ["general", "general", "general", "", "", "teen and up audiences", "explicit", "e"]
    src = open("frontend/js/bookshelf.js", encoding="utf-8").read()
    assert src.count('data-rating="${this.esc(this._safeRating(') == 2      # both cover kinds use it
