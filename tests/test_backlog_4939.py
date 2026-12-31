"""4.93.9: the backlog's small faults, one check each."""
import json
import logging
import os
import shutil
import subprocess

import pytest

from database import posting_queries as pq
from database.db import get_connection
from posting import artist_credit, discord, story_reader, sync
from posting.platforms.base import StoryUploadPackage
from tests.test_rating_gate import _SfwSite


@pytest.fixture
def conn():
    c = get_connection()
    yield c
    c.close()


def test_each_version_of_a_piece_keeps_its_own_may_be_there(conn):
    """A second version that posts later, or a try refused before sending, doesn't hide the first one's doubt."""
    def pub(key, status):
        pq.upsert_publication(conn, "Sample", 0, "ws", account_id=3, status=status, content_type="artwork", variant_key=key)
        return pq.get_publication_by_story(conn, "Sample", 0, "ws", 3, "artwork", key)["pub_id"]

    def log(status, pub_id=None, msg=None):
        pq.log_posting_action(conn, "ws", "Sample", 0, action="post", status=status, account_id=3, content_type="artwork",
                              pub_id=pub_id, error_message=msg)
    first, second = pub("", "failed"), pub("soft", "posted")
    log("unconfirmed", first)
    log("success", second)
    log("failed", None, "Rejected before sending: no tags")
    assert pq.maybe_there(conn, "Sample", "artwork") == {(0, "ws")}
    log("failed", first)                    # the same version, tried again and refused by the site: no doubt left
    assert pq.maybe_there(conn, "Sample", "artwork") == set()


def test_one_submission_is_claimed_once(conn, monkeypatch, story_archive):
    monkeypatch.setattr(story_reader, "list_stories", lambda: [{"name": "Sample_Story"}])
    monkeypatch.setattr(story_reader, "load_story", lambda n: type("S", (), {"chapters": [
        story_reader.ChapterInfo(index=1, title="The River", filename="", word_count=1, files={})]})())
    conn.execute("INSERT INTO ws_submissions (submission_id, title) VALUES (77, 'Sample Story The River')")
    conn.commit()
    pq.upsert_publication(conn, "Sample_Story", 0, "ws", external_id="77", status="posted")
    assert [r["status"] for r in sync.claim_existing_submissions(["ws"])] == ["already_claimed"]
    assert conn.execute("SELECT COUNT(*) FROM publications WHERE external_id = '77'").fetchone()[0] == 1


def test_names_on_e621_are_never_markup():
    for name in (":https://evil.example/x", '" :https://evil.example/x', "` :https://evil.example/x"):
        line = artist_credit.render({"name": name, "handles": {"fa": "inkwolf"}}, "e621", prefix="")
        assert '":https://evil' not in line and '":https://www.furaffinity.net/user/inkwolf' in line
    bare = artist_credit.render({"name": '"click":https://evil.example/x [b]y'}, "e621", prefix="")     # no account saved
    assert "click" in bare and '"' not in bare and "[b]" not in bare
    owner = {"role": "owner", "person": {"name": "SecondFur"}, "character": "Rex `x` [b]y[/b] {{z}} thumb #12"}
    out = artist_credit.featuring([owner], "e621")
    assert "Rex" in out and not any(t in out for t in ("`", "[b]", "[/b]", "{{", '"', "#12"))
    assert "[b]" in artist_credit.featuring([owner], "tw")          # only e621 reads those


def test_not_rated_is_adult_on_discord_and_a_refusal_says_no_rating():
    for word in ("Not Rated", "something new"):
        assert discord.resolve_options(None, {}, word)["spoiler"] is True
    assert discord.resolve_options(None, {}, "General Audiences".split()[0])["spoiler"] is False
    pkg = StoryUploadPackage("S", 0, "", "x", "S", "d", rating="adult", unrated=True)
    assert "no rating yet" in _SfwSite().rating_refusal(pkg)


def _story(root, headings, info):
    d = root / "Sample"
    (d / "Markdown").mkdir(parents=True, exist_ok=True)
    (d / "Markdown" / "MASTER.md").write_text("# Sample\n\n" + "\n\n".join(f"# {h}\n\nWords." for h in headings), encoding="utf-8")
    (d / "story.json").write_text(json.dumps({"title": "Sample", "chapter_info": info}), encoding="utf-8")
    return story_reader._load_from_story_json("Sample", d, d / "story.json")


def test_a_title_taken_from_the_heading_follows_a_rename(tmp_path):
    s = _story(tmp_path, ["Chapter 1: New", "Chapter 2: Also New"], [
        {"index": 1, "title": "Chapter 1: Old", "title_from_master": True}, {"index": 2, "title": "My own"}])
    assert [c.title for c in s.chapters] == ["Chapter 1: New", "My own"]


def test_the_exact_chapter_file_wins_over_an_older_longer_name(tmp_path):
    s = _story(tmp_path, ["Chapter 1: Tip"], [{"index": 1, "title": "Chapter 1: Tip", "filename": "Chapter_1_Tip"}])
    d = s.path / story_reader.PLATFORM_FORMAT_MAP["ib"][0][0]
    d.mkdir(parents=True)
    ext = story_reader.PLATFORM_FORMAT_MAP["ib"][0][1].rsplit(".", 1)[-1]
    for n in ("Chapter_1_Tip", "Chapter_1_Tip (old)", "Chapter_1_Tip off"):
        (d / f"{n}.{ext}").write_text(n, encoding="utf-8")
    s.chapters[0].filename = "Chapter_1_tip"
    assert story_reader._resolve_format_file(s, 1, "ib")[0].endswith(f"Chapter_1_Tip.{ext}")


def test_a_renamed_x_handle_is_said_in_the_log(caplog):
    from clients.tw.gallerydl import _parse_dump_json
    raw = json.dumps([[2, {"tweet_id": 5, "author": {"name": "newname"}, "content": "x"}]])
    with caplog.at_level(logging.WARNING):
        assert _parse_dump_json(raw, "oldname") == []
    assert "belongs to another account" in caplog.text and "newname" not in caplog.text


def test_opening_the_chapters_panel_keeps_inkbunny_tags_and_marks_heading_titles(tmp_path):
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    js = r"""
    const fs = require('fs'), vm = require('vm');
    const ctx = { window: {}, document: { addEventListener() {} }, console, localStorage: { getItem() { return null; } } };
    ctx.window = ctx; vm.createContext(ctx);
    vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), ctx);
    const ME = ctx.window.MetaEditor;
    ME.metadata = { chapter_info: [{ index: 1, title: 'Old', title_from_master: true, tags: { inkbunny: ['a'] } }, { index: 2, title: 'Mine', tags: {} }] };
    ME._syncChapterInfoFromLoad({ chapters: [{ index: 1, title_from_md: 'New' }, { index: 2, title_from_md: 'Two' }] });
    process.stdout.write(JSON.stringify(ME.metadata.chapter_info.map(c => [c.title, c.title_from_master, c.tags.inkbunny || null])));
    """
    script = tmp_path / "check.js"
    script.write_text(js, encoding="utf-8")
    res = subprocess.run(["node", str(script), os.path.abspath("frontend/js/metadata_editor.js")],
                         capture_output=True, text=True, encoding="utf-8")
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout) == [["New", True, ["a"]], ["Mine", False, None]]


def test_a_renewed_login_is_not_put_back_by_the_other_install():
    import config
    config.save_settings({"fn_refresh_token": "first"})
    config.save_settings({"fn_refresh_token": "second"}, renewed=True)
    config.save_settings({"fn_refresh_token": "third"}, renewed=True)
    for old in ("first", "second"):
        config.merge_synced_settings({"fn_refresh_token": old, "poll_interval_minutes": 42})
        assert config.get_settings()["fn_refresh_token"] == "third" and config.get_settings()["poll_interval_minutes"] == 42
    config.merge_synced_settings({"fn_refresh_token": "signed in again"})      # a login typed there still arrives
    assert config.get_settings()["fn_refresh_token"] == "signed in again"
    assert "renewed_from" in config.SYNC_EXCLUDE and "second" not in str(config.get_settings()["renewed_from"])


def test_the_digest_does_not_count_a_score_as_views(monkeypatch):
    from polling import email_digest, telegram
    conn = get_connection()
    monkeypatch.setattr(telegram, "_get_platform_totals", lambda c, sub, code, **k: {"subs": 1, "views": 5, "faves": 0, "comments": 0} if code in ("e621", "fa") else {})
    monkeypatch.setattr(telegram, "_get_digest_deltas", lambda *a, **k: {"views_delta": 2, "faves_delta": 0, "comments_delta": 0, "top_gainers": []})
    try:
        d = email_digest.build_weekly_digest_data(conn)
    finally:
        conn.close()
    assert (d["combined"]["views_total"], d["combined"]["views_delta"]) == (5, 2)
    assert {p["code"]: p["unit"] for p in d["platforms"]} == {"e621": "score", "fa": "views"}
    assert "5 score" in email_digest.render_weekly_digest_text(d)


def test_import_all_leaves_out_replies_and_x_rows_with_no_known_handle():
    from routes.submissions_api import _held_back
    assert _held_back("bsky", "reply", {}) and _held_back("mast", "Reply", {})
    assert not _held_back("mast", "post", {}) and not _held_back("bsky", "post", {})
    assert _held_back("tw", "tweet", {"username": "inkwolf", "_tracked_handle": ""})
    assert not _held_back("tw", "tweet", {"username": "Inkwolf", "_tracked_handle": "@inkwolf"})


def test_a_heading_never_names_another_chapters_file(tmp_path):
    """A chapter was added, or two were swapped, and the files are still the old split's: the stored title stands."""
    old = [{"index": 1, "title": "Chapter 1: Old", "title_from_master": True}, {"index": 2, "title": "Chapter 2: Rest", "title_from_master": True}]
    s = _story(tmp_path, ["Chapter 1: Added", "Chapter 1: Old", "Chapter 2: Rest"], old)
    (s.path / "Chapters").mkdir(exist_ok=True)
    manifest = s.path / "Chapters" / "split_manifest.json"
    manifest.write_text(json.dumps({"chapters": [{"number": c["index"], "title": c["title"]} for c in old]}), encoding="utf-8")
    assert [c.title for c in story_reader._load_from_story_json("Sample", s.path, s.path / "story.json").chapters] == ["Chapter 1: Old", "Chapter 2: Rest"]
    manifest.unlink()
    (s.path / "Chapters" / "BBCode").mkdir(exist_ok=True)
    for i in (1, 2):
        (s.path / "Chapters" / "BBCode" / f"Chapter_{i}_x.txt").write_text("words", encoding="utf-8")
    assert [c.title for c in story_reader._load_from_story_json("Sample", s.path, s.path / "story.json").chapters] == ["Chapter 1: Old", "Chapter 2: Rest"]
