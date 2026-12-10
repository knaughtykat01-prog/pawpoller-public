"""STYLEDTEMPLATE (4.93.4): Styled HTML, the PDF and a theme save no longer need the template file that only one
archive held. Without it, every remake ended in "Some files couldn't be made" and a theme save in a 500."""
import asyncio

import pytest

from editor import styling_template
from editor.converter import convert_to_styled_html_external_css, generate_styled_css

NAME = "Sample_Story"


@pytest.fixture
def archive(tmp_path, monkeypatch):
    from posting import story_reader
    from routes import editor_api
    monkeypatch.setattr(editor_api, "get_archive_path", lambda: tmp_path)
    monkeypatch.setattr(story_reader, "get_archive_path", lambda: tmp_path)
    asyncio.run(editor_api.create_story(editor_api.CreateStoryRequest(name=NAME, title="Sample Story", chapters=2,
                                                                      rating="general")))
    return tmp_path


def _build(formats):
    from routes import editor_api
    return asyncio.run(editor_api.regenerate(NAME, editor_api.RegenerateRequest(formats=formats, skip_pdf=True)))


def test_the_default_fills_every_slot():
    css = generate_styled_css({}, styling_template.DEFAULT)
    out = convert_to_styled_html_external_css("# Chapter 1\n\nWords.\n", {}, styling_template.DEFAULT)
    assert css and "{{" not in css
    assert out.full_story and "{{" not in out.full_story.output


def test_a_story_built_with_no_template_file_gets_styled_html(archive):
    """The PDF step's error was "full-story Styled HTML missing": the Styled HTML step had been skipped, silently."""
    assert not styling_template.path(archive).exists()
    res = _build(["styled"])
    styled = (archive / NAME / "HTML" / f"{NAME}_Styled.html").read_text(encoding="utf-8")
    assert "Sample Story" in styled and "{{" not in styled
    assert (archive / NAME / "HTML" / "style.css").is_file()
    assert not res.get("errors"), res


def test_a_theme_save_with_no_template_file_works(archive):
    from routes import editor_api
    asyncio.run(editor_api.save_theme(NAME, editor_api.ThemeSaveRequest(variables={"BACKGROUND": "#101820"})))
    assert "#101820" in (archive / NAME / "HTML" / "style.css").read_text(encoding="utf-8")


def test_the_archives_own_template_still_wins(archive):
    own = styling_template.DEFAULT.replace("<style>", "<style>\n        /* the archive's own */", 1)
    styling_template.path(archive).parent.mkdir(parents=True)
    styling_template.path(archive).write_text(own, encoding="utf-8")
    _build(["styled"])
    assert "the archive's own" in (archive / NAME / "HTML" / "style.css").read_text(encoding="utf-8")
