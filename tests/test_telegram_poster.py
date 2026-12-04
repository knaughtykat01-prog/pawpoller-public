"""TelegramPoster — artwork and story announcements to a channel.

Telegram could previously only be reached from the Posts module (2.198.0),
which left PawPoller able to publish a piece to nine sites with no way to tell
the channel about it.

Two things this poster does differently from its neighbours, both pinned here
because both look like mistakes until you know why:

1. ``supports_edit = False`` even though the Bot API *has* edit methods. They
   refuse any message older than 48 hours, so declaring edit support would make
   Masterpiece sync attempt an edit on an old post, fail, and stamp
   ``status='failed'`` on a live, correct message — the exact failure
   ``supports_artwork_edit`` exists to prevent.
2. No 30-hashtag cap. That is Instagram's rule; Telegram has none, and copying
   it would silently drop tags. The real ceiling is caption length, which
   ``validate()`` REPORTS rather than truncating — a broadcast goes to real
   subscribers, so mangling it silently is worse than refusing it.

Network is faked here. The live path was exercised against a real bot and a
real private channel during development: story announcement, artwork, and an
NSFW spoiler-blurred post all landed, and every failure branch was walked.
"""
from __future__ import annotations

import pytest

from posting.platforms.base import StoryUploadPackage
from posting.platforms.telegram import (
    CAPTION_LIMIT,
    MESSAGE_LIMIT,
    TelegramPoster,
    _build_caption,
    _hashtags,
)


def pkg(**kw) -> StoryUploadPackage:
    base = dict(story_name="", chapter_index=0, chapter_title="", platform="tg",
                title="T", description="D", tags=[], rating="general",
                file_path=None, file_type="")
    base.update(kw)
    return StoryUploadPackage(**base)


class TestDeclarations:
    def test_post_only_despite_the_api_having_an_edit(self):
        """The 48-hour window makes edit support a liability, not a feature."""
        p = TelegramPoster()
        assert p.supports_edit is False
        assert p.supports_file_replace is False

    def test_requires_mode_is_any(self):
        """api.telegram.org is reachable from the server. Declaring 'desktop'
        would strand jobs in the queue — see base.py's FurAffinity warning."""
        assert TelegramPoster().requires_mode == "any"

    def test_registered_in_the_poster_registry(self):
        from posting.manager import _get_poster
        assert type(_get_poster("tg")).__name__ == "TelegramPoster"

    def test_offered_as_an_artwork_target_in_the_ui(self):
        """A poster nothing can select is invisible. The picker and the
        registry must agree, and they live in different languages."""
        js = open("frontend/js/artwork.js", encoding="utf-8").read()
        line = next(l for l in js.splitlines() if "_PLATFORMS:" in l)
        assert "'tg'" in line, "Telegram missing from the artwork picker"

    def test_marked_post_only_for_masterpiece_sync(self):
        """Sync must SKIP tg, not attempt an edit that would fail and record a
        healthy post as failed."""
        js = open("frontend/js/masterpieces.js", encoding="utf-8").read()
        line = next(l for l in js.splitlines() if "_POST_ONLY:" in l)
        assert "'tg'" in line

    def test_included_in_the_story_tag_cascade(self):
        """A platform missing from story_reader's list gets NO tags at all —
        the default cascade skips it silently."""
        src = open("posting/story_reader.py", encoding="utf-8").read()
        line = next(l for l in src.splitlines() if "all_poster_ids = [" in l)
        assert '"tg"' in line


class TestCaptions:
    def test_artwork_uses_description_then_hashtags(self):
        out = _build_caption(pkg(description="A quiet piece.", tags=["sunset"]),
                             has_image=True, is_art=True)
        assert out == "A quiet piece.\n\n#sunset"

    def test_artwork_falls_back_to_the_title(self):
        out = _build_caption(pkg(title="Sunset", description=""),
                             has_image=True, is_art=True)
        assert out == "Sunset"

    def test_story_announcement_carries_title_blurb_and_links(self):
        out = _build_caption(
            pkg(story_name="Standin", chapter_title="Standin - Ch1",
                description="Chapter one is up.", tags=["mm"],
                extra={"links": ["https://ao3.org/works/1"]}),
            has_image=False, is_art=False)
        assert "Standin - Ch1" in out
        assert "Chapter one is up." in out
        assert "https://ao3.org/works/1" in out
        assert "#mm" in out

    def test_a_story_body_is_never_included(self):
        """Telegram caps a message at 4,096 characters — about 700 words
        against stories that run to 70,000. A channel announces work, it does
        not host it."""
        out = _build_caption(pkg(story_name="Standin", description="blurb"),
                             has_image=False, is_art=False)
        assert len(out) < MESSAGE_LIMIT

    def test_hashtags_dedupe_and_keep_order(self):
        assert _hashtags(["sunset", "Sunset", "cat"]) == "#sunset #cat"

    def test_no_instagram_hashtag_cap(self):
        """Instagram stops at 30. Telegram has no such rule, and inheriting it
        would silently drop a user's tags."""
        assert _hashtags([f"t{i}" for i in range(40)]).count("#") == 40


class TestValidate:
    def test_reports_an_over_long_caption_rather_than_truncating(self):
        errs = TelegramPoster().validate(
            # file_type must be an IMAGE type or this takes the text path,
            # where the limit is 4x higher and 1,074 chars is legal.
            pkg(file_path=__file__, file_type="png",
                description="x" * (CAPTION_LIMIT + 50)))
        assert any(str(CAPTION_LIMIT) in e for e in errs), errs

    def test_a_long_text_post_is_allowed_up_to_the_message_limit(self):
        """The caption cap is a QUARTER of the message cap. Applying the
        stricter one to a text-only post would reject valid content."""
        errs = TelegramPoster().validate(pkg(description="x" * (CAPTION_LIMIT + 50)))
        assert not [e for e in errs if "limit" in e], errs

    def test_missing_image_is_caught(self):
        errs = TelegramPoster().validate(pkg(file_path="nope.png", file_type="png"))
        assert any("not found" in e.lower() for e in errs)

    def test_an_empty_post_is_refused(self):
        errs = TelegramPoster().validate(pkg(title="", description=""))
        assert any("nothing to post" in e.lower() for e in errs)


class TestFailuresAreReported:
    @pytest.mark.asyncio
    async def test_an_invite_link_returns_a_result_not_an_exception(self, monkeypatch):
        """TgClient refuses invite links in __init__. A raise escaping post()
        would surface as a crash rather than a failed job."""
        import config
        p = TelegramPoster()
        monkeypatch.setattr(p, "_resolve_creds", lambda *a, **k: {
            "tg_bot_token": "tok", "tg_channel": "https://t.me/+AbCdEf"})
        monkeypatch.setattr(config, "get_settings", lambda: {
            "tg_bot_token": "tok", "tg_channel": "https://t.me/+AbCdEf"})
        res = await p.post(pkg(description="hi"))
        assert res.success is False
        assert "invite" in (res.error or "").lower()

    @pytest.mark.asyncio
    async def test_a_refusal_reports_telegrams_own_reason(self, monkeypatch):
        """The point of 4.0.3: report what Telegram said, not a guess. Verified
        live — a wrong channel returns 'bot is not a member of the channel
        chat', which is what the user needs to see."""
        import config

        class FakeClient:
            def __init__(self, **kw):
                self.channel = "@x"
                self.last_error = "Forbidden: bot is not a member of the channel chat"

            async def create_post(self, *a, **k):
                return None

        monkeypatch.setattr("clients.tg.client.TgClient", FakeClient)
        p = TelegramPoster()
        monkeypatch.setattr(p, "_resolve_creds", lambda *a, **k: {
            "tg_bot_token": "tok", "tg_channel": "@x"})
        monkeypatch.setattr(config, "get_settings", lambda: {
            "tg_bot_token": "tok", "tg_channel": "@x"})
        res = await p.post(pkg(description="hi"))
        assert res.success is False
        assert "not a member" in res.error


class TestPostOptions:
    """Per-post customisation.

    Overrides ride in ``package.extra``, which artwork_reader fills from
    ``categories_by_platform['tg']`` — the field that already existed for "this
    platform's submission parameters". No new plumbing was needed; an art.json
    can carry ``"categories": {"tg": {"spoiler": true, "tags": false}}`` today.

    Channel-wide defaults live in settings (``tg_protect`` and friends) and are
    overridden per piece, so a channel can protect everything by default and
    still publish one open piece.
    """

    def test_the_false_string_is_not_truthy(self):
        """The trap this helper exists for. Options arrive as JSON that a human
        may have typed, and bare bool("false") is True — which would invert
        `protect` and `spoiler` on a live broadcast, in the unsafe direction."""
        from posting.platforms.telegram import _flag
        assert _flag("false", True) is False
        assert _flag("no", True) is False
        assert _flag("0", True) is False
        assert _flag("off", True) is False
        assert _flag(None, True) is True, "unset must fall back, not default False"
        assert _flag(True, False) is True

    def test_rating_drives_the_blur_by_default(self):
        from posting.platforms.telegram import _resolve_options
        assert _resolve_options(pkg(rating="explicit"), {})["spoiler"] is True
        assert _resolve_options(pkg(rating="general"), {})["spoiler"] is False

    def test_an_artwork_can_override_its_rating_both_ways(self):
        """Show an adult piece unblurred, or hide a general one — the rating is
        a default, not a policy."""
        from posting.platforms.telegram import _resolve_options
        assert _resolve_options(pkg(rating="explicit", extra={"spoiler": False}),
                                {})["spoiler"] is False
        assert _resolve_options(pkg(rating="general", extra={"spoiler": "true"}),
                                {})["spoiler"] is True

    def test_channel_defaults_apply_and_one_piece_can_opt_out(self):
        from posting.platforms.telegram import _resolve_options
        s = {"tg_protect": True, "tg_document": True, "tg_silent": True}
        assert _resolve_options(pkg(), s)["protect"] is True
        assert _resolve_options(pkg(extra={"protect": "false"}), s)["protect"] is False
        assert _resolve_options(pkg(), s)["document"] is True

    def test_tags_can_be_dropped_globally_or_per_piece(self):
        from posting.platforms.telegram import _resolve_options
        assert _resolve_options(pkg(), {})["tags"] is True
        assert _resolve_options(pkg(), {"tg_no_tags": True})["tags"] is False
        assert _resolve_options(pkg(extra={"tags": False}), {})["tags"] is False

    def test_caption_can_be_suppressed_entirely(self):
        from posting.platforms.telegram import _resolve_options
        assert _resolve_options(pkg(extra={"caption": False}), {})["caption"] is False

    def test_with_tags_false_drops_the_hashtags(self):
        out = _build_caption(pkg(description="D", tags=["a", "b"]),
                             has_image=True, is_art=True, with_tags=False)
        assert out == "D"
        assert "#" not in out

    def test_the_announcement_blurb_is_shared_with_bluesky(self):
        """Both are broadcast surfaces. A user writing one 'this is up' blurb
        should not have to write it twice."""
        src = open("posting/artwork_reader.py", encoding="utf-8").read()
        # 4.3.7: the pair became the announcer registry when X joined. One list
        # (posting/announce.py) so the reader, the manager and the UI agree.
        assert "platform in _ANNOUNCERS and artwork.descriptions_by_platform.get(\"announcement\")" in src
        from posting.announce import ANNOUNCERS
        assert {"bsky", "tg", "tw"} <= set(ANNOUNCERS)
