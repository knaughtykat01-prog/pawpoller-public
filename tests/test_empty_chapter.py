"""EMPTYCHAPTER and NEWSTORYWORDS on 4.x: a chapter with no words is not posted, and a new story has no placeholder
words in what is posted.

The check reads MASTER.md's body and refuses only when it can tell: no `@body` anchor, words before the first chapter
heading, or a chapter count unlike the story's own leave everything as it was. Stand-in names only.
"""
from types import SimpleNamespace

import pytest

import config
from database.db import get_connection, init_db
from posting import manager, story_reader
from posting.platforms.base import PostResult

HEAD = "<!-- @title -->\n# Sample Story\n\n<!-- @body -->\n\n"
END = "<!-- @story-end -->\n"


def _story(tmp_path, body, total=0):
    (tmp_path / "Markdown").mkdir(exist_ok=True)
    (tmp_path / "Markdown" / "MASTER.md").write_text(HEAD + body + END, encoding="utf-8")
    return SimpleNamespace(path=tmp_path, total_chapters=total)


@pytest.mark.parametrize("body,total,empty", [
    ("", 1, [1]),                                                                  # a new one-chapter story
    ("# Chapter 1: Untitled\n\n# Chapter 2: Untitled\n\n", 2, [1, 2]),             # a new two-chapter story
    ("# Chapter 1: A\n\nWords.\n\n# Chapter 2: B\n\n## Interlude\n\n---\n\n<!-- @scene -->\n\n", 2, [2]),
    ("# Chapter 1: A\n\nWords.\n\n# Chapter 2: B\n\nMore #hashtag words.\n", 2, []),
    ("Just prose, no headings.\n", 1, []),
    ("Prose first.\n\n# Chapter 2: B\n\n", 2, []),                                 # which chapter is the prose? can't tell
    ("# Chapter 1: A\n\n# Chapter 2: B\n\n", 3, []),                               # the story says 3 chapters
    ("# Chapter 1: A\n\n   ---   \n\t<!-- @scene -->  \n  * * *\n", 1, [1]),       # indented markers are not words
])
def test_which_chapters_have_no_words(tmp_path, body, total, empty):
    assert story_reader.empty_chapters(_story(tmp_path, body, total)) == empty


def test_a_long_run_of_spaces_is_read_at_once(tmp_path):
    """WORDSREGEX: the pattern took 0.29 s for 8,000 spaces before a word, growing with the square of the run, and it
    runs inside a post or an update."""
    import time
    body = "# Chapter 1: A\n\n" + " " * 40_000 + "x\n\n# Chapter 2: B\n\n" + " " * 40_000 + "\n"
    t = time.perf_counter()
    assert story_reader.empty_chapters(_story(tmp_path, body, 2)) == [2]
    assert time.perf_counter() - t < 1.0


def test_no_anchor_or_no_file_refuses_nothing(tmp_path):
    assert story_reader.empty_chapters(SimpleNamespace(path=tmp_path, total_chapters=1)) == []
    (tmp_path / "Markdown").mkdir()
    (tmp_path / "Markdown" / "MASTER.md").write_text("# Sample Story\n\n# Chapter 2: B\n\n", encoding="utf-8")
    assert story_reader.empty_chapters(SimpleNamespace(path=tmp_path, total_chapters=2)) == []


def test_the_sentence_names_the_chapters():
    assert story_reader.empty_refusal([2], 1, whole=False) is None
    assert story_reader.empty_refusal([2], 2, whole=False) == "Chapter 2 has no words yet, so it isn't posted. Write it first."
    assert story_reader.empty_refusal([2, 3, 5], 0, whole=False).startswith("Chapters 2, 3 and 5 have no words yet.")
    assert story_reader.empty_refusal([3], 1, whole=True).startswith("Chapter 3 has no words yet. This post carries")
    assert story_reader.empty_refusal([], 0, whole=True) is None


class _Stub:
    requires_mode = "any"

    def __init__(self, code):
        self.platform_id, self.posted, self.edited = code, [], []

    def validate(self, package):
        return []

    async def post(self, package):
        self.posted.append(package.chapter_index)
        return PostResult(success=True, external_id=f"{self.platform_id}{len(self.posted)}",
                          external_url=f"https://example.org/{self.platform_id}/{len(self.posted)}")

    async def edit(self, ext_id, package):
        self.edited.append(package.chapter_index)
        return PostResult(success=True, external_id=ext_id, external_url="https://example.org/e")

    supports_edit = True

    async def _rate_limit(self):
        pass


@pytest.fixture
def stubs(story_archive, monkeypatch):
    init_db()
    conn = get_connection()
    for t in ("posting_log", "posting_queue", "publications"):
        conn.execute(f"DELETE FROM {t}")
    conn.commit()
    conn.close()
    (story_archive / "Test_Story" / "Markdown" / "MASTER.md").write_text(
        HEAD + "# Chapter 1: Beginning\n\nOnce upon a time...\n\n# Chapter 2: The End\n\n" + END, encoding="utf-8")
    config.save_settings({"posting_story_archive_path": str(story_archive)})
    made = {}
    monkeypatch.setattr(manager, "_get_poster", lambda plat, acct=None: made.setdefault(plat, _Stub(plat)))
    return made


@pytest.mark.asyncio
async def test_the_empty_chapter_is_not_posted_and_the_rest_goes(stubs):
    results = await manager.post_story("Test_Story", ["ib", "ao3"])
    assert stubs["ib"].posted == [1], "chapter 1 goes, chapter 2 has no words"
    assert stubs["ao3"].posted == [], "a whole-work site gets nothing while a chapter is empty"
    errs = {(r["platform"], r["chapter_index"]): r.get("error") for r in results if not r["success"]}
    assert errs[("ib", 2)] == "Chapter 2 has no words yet, so it isn't posted. Write it first."
    assert errs[("ao3", 0)].startswith("Chapter 2 has no words yet. This post carries every chapter")


@pytest.mark.asyncio
async def test_an_update_doesnt_resend_an_empty_chapter_but_details_still_go(stubs):
    conn = get_connection()
    for ch in (1, 2):
        conn.execute("INSERT INTO publications (story_name, chapter_index, platform, external_id, status, account_id) "
                     "VALUES ('Test_Story', ?, 'ib', ?, 'posted', 1)", (ch, f"ib{ch}"))
    conn.commit()
    conn.close()
    res = await manager._update_story("Test_Story", ["ib"])
    assert stubs["ib"].edited == [1]
    assert [r["error"] for r in res if not r["success"]] == ["Chapter 2 has no words yet, so it isn't posted. Write it first."]
    stubs["ib"].edited.clear()
    await manager._update_story("Test_Story", ["ib"], extras={"skip_content_refresh": True})
    assert stubs["ib"].edited == [1, 2], "a details-only update sends no text, so it isn't held"


def test_a_new_story_has_no_placeholder_words(tmp_path):
    from fastapi.testclient import TestClient

    from dashboard import app
    config.save_settings({"posting_story_archive_path": str(tmp_path)})
    c = TestClient(app, client=("127.0.0.1", 50000))
    assert c.post("/api/editor/stories/create", json={"name": "Sample_A", "title": "Sample A", "chapters": 2}).status_code == 200
    assert c.post("/api/editor/stories/create", json={"name": "Sample_B", "title": "Sample B",
                                                      "author": "Inkwolf"}).status_code == 200
    a = (tmp_path / "Sample_A" / "Markdown" / "MASTER.md").read_text(encoding="utf-8")
    b = (tmp_path / "Sample_B" / "Markdown" / "MASTER.md").read_text(encoding="utf-8")
    for text in (a, b):
        assert not any(w in text for w in ("Author Name", "goes here", "Your story begins", "Continue your story"))
    assert "@byline" not in a and "by Inkwolf" in b
    assert "# Chapter 1: Untitled" in a and "# Chapter 2: Untitled" in a


def test_new_story_makes_at_most_20_chapters(tmp_path):
    """NEWSTORYCAP: the count is held to 1..20, so a huge number can't fill the memory."""
    from fastapi.testclient import TestClient

    from dashboard import app
    config.save_settings({"posting_story_archive_path": str(tmp_path)})
    c = TestClient(app, client=("127.0.0.1", 50000))
    assert c.post("/api/editor/stories/create", json={"name": "Sample_D", "title": "Sample D",
                                                      "chapters": 10**12}).status_code == 200
    text = (tmp_path / "Sample_D" / "Markdown" / "MASTER.md").read_text(encoding="utf-8")
    assert text.count("# Chapter ") == 20


@pytest.mark.asyncio
async def test_a_story_made_by_new_story_posts_each_chapter(stubs, story_archive):
    """New story stored an empty chapter list, so a two-chapter story read as 0 chapters: only the whole story could
    be posted, and per chapter, nothing. Its chapters follow MASTER.md: one added later is posted, and a renamed
    heading names its chapter (stored at create, the count went stale and "Untitled" stuck: security review)."""
    from fastapi.testclient import TestClient

    from dashboard import app
    c = TestClient(app, client=("127.0.0.1", 50000))
    assert c.post("/api/editor/stories/create", json={"name": "Sample_C", "title": "Sample C", "chapters": 2}).status_code == 200
    md = story_archive / "Sample_C" / "Markdown" / "MASTER.md"
    md.write_text(md.read_text(encoding="utf-8").replace("Untitled\n\n", "Untitled\n\nSome words.\n\n")
                  .replace("# Chapter 1: Untitled", "# Chapter 1: The Storm")
                  .replace(END, "# Chapter 3: After\n\nMore words.\n\n" + END), encoding="utf-8")
    story = story_reader.load_story("Sample_C")
    assert [c.title for c in story.chapters] == ["Chapter 1: The Storm", "Chapter 2: Untitled", "Chapter 3: After"]
    await manager.post_story("Sample_C", ["ib"])
    assert stubs["ib"].posted == [1, 2, 3]


def test_only_new_storys_mark_reads_an_empty_list_from_master(tmp_path):
    """Read for every story, an empty list would split a work posted whole to AO3 on its next update, the added
    chapters hidden as drafts (security review, Medium)."""
    import json
    (tmp_path / "Markdown").mkdir()
    md = tmp_path / "Markdown" / "MASTER.md"
    md.write_text(HEAD + "# Chapter 1: A\r\n\r\nWords.\r\n\r\n# Chapter 2: B\r\n\r\n" + END, encoding="utf-8", newline="")

    def titles(**extra):
        (tmp_path / "story.json").write_text(json.dumps({"title": "Sample Story", **extra}), encoding="utf-8")
        return [c.title for c in story_reader._load_from_story_json("Sample_Story", tmp_path, tmp_path / "story.json").chapters]

    assert titles(chapter_info=[]) == []
    assert titles(chapter_info=[], chapters_from_master="yes") == [], "the mark is true or nothing"
    assert titles(chapter_info=[], chapters_from_master=True) == ["Chapter 1: A", "Chapter 2: B"]
    assert titles(chapter_info=[{"index": 1, "title": "Kept"}], chapters_from_master=True) == ["Kept"], \
        "a list the details filled is the story's own"
    md.write_text(HEAD + "# Chapter 1: A\rWords.\r# Chapter 2: B\r" + END, encoding="utf-8", newline="")
    assert titles(chapters_from_master=True) == ["Chapter 1: A", "Chapter 2: B"], "an old Mac file's CRs end lines"
    md.unlink()
    assert titles(chapters_from_master=True) == []


def test_new_story_marks_only_a_story_with_chapters(tmp_path):
    """A one-piece story stays one piece: headings added after a whole post would split it on AO3 (security review)."""
    import json

    from fastapi.testclient import TestClient

    from dashboard import app
    config.save_settings({"posting_story_archive_path": str(tmp_path)})
    c = TestClient(app, client=("127.0.0.1", 50000))
    assert c.post("/api/editor/stories/create", json={"name": "Sample_E", "title": "Sample E"}).status_code == 200
    assert c.post("/api/editor/stories/create", json={
        "name": "Sample_D", "title": "Sample D", "file_format": "txt",
        "file_content": "# Chapter 1: A\rWords.\r\r# Chapter 2: B\rMore words.\r"}).status_code == 200
    assert c.post("/api/editor/stories/create", json={
        "name": "Sample_G", "title": "Sample G", "file_format": "md", "file_content": "# Chapter 1: Only\n\nWords.\n"}).status_code == 200
    assert "chapters_from_master" not in json.loads((tmp_path / "Sample_G" / "story.json").read_text(encoding="utf-8")), \
        "one heading is one piece: AO3 posts it whole, so a heading added later would split it"
    one = json.loads((tmp_path / "Sample_E" / "story.json").read_text(encoding="utf-8"))
    two = json.loads((tmp_path / "Sample_D" / "story.json").read_text(encoding="utf-8"))
    assert "chapters_from_master" not in one and one["chapter_info"] == []
    assert two["chapters_from_master"] is True and two["chapter_info"] == []
    assert [c.title for c in story_reader.load_story("Sample_D").chapters] == ["Chapter 1: A", "Chapter 2: B"]
    assert "\r" not in (tmp_path / "Sample_D" / "Markdown" / "MASTER.md").read_text(encoding="utf-8")


def test_a_marked_story_posts_the_file_its_heading_names(tmp_path):
    """A rebuild keeps older chapter files. Matched by number, a rebuild made before the rename left
    `Chapter_2_Untitled`, which IB (first by name) and AO3 (shortest name) took over the new file (security re-pass)."""
    import asyncio

    from fastapi.testclient import TestClient

    from dashboard import app
    from posting.platforms.ao3 import AO3Poster
    from routes import editor_api
    config.save_settings({"posting_story_archive_path": str(tmp_path)})
    c = TestClient(app, client=("127.0.0.1", 50000))
    assert c.post("/api/editor/stories/create", json={"name": "Sample_F", "title": "Sample F", "chapters": 2}).status_code == 200
    md = tmp_path / "Sample_F" / "Markdown" / "MASTER.md"
    md.write_text(md.read_text(encoding="utf-8").replace("Untitled\n\n", "Untitled\n\nOld words.\n\n"), encoding="utf-8")

    def rebuild():
        asyncio.run(editor_api.regenerate("Sample_F", editor_api.RegenerateRequest(formats=["chapters", "sqw"], skip_pdf=True)))

    rebuild()
    md.write_text(md.read_text(encoding="utf-8").replace("# Chapter 2: Untitled\n\nOld words.",
                                                         "# Chapter 2: Wildfire Night\n\nNew words."), encoding="utf-8")
    rebuild()
    assert (tmp_path / "Sample_F" / "Chapters" / "BBCode" / "Chapter_2_Untitled.txt").is_file(), "the stale file stays"
    story = story_reader.load_story("Sample_F")
    assert story.chapters[1].filename == "Chapter_2_Wildfire_Night"
    path, _ = story_reader._resolve_format_file(story, 2, "ib")
    assert path.endswith("Chapter_2_Wildfire_Night.txt")
    assert "New words." in AO3Poster._read_chapter_content(story, 2)
