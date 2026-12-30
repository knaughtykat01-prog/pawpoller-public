"""X (Twitter) poster — artwork and story announcements (4.3.7).

X could be polled, and posted to from the Posts / microblog hub, but it was
not in the artwork picker: ``Artwork._PLATFORMS`` listed eleven sites and X
was not one of them, so "Publish to more" could send a piece to Telegram and
Bluesky and had no row for the third announcer. This is that row.

**Same client as polling, same cookies** (``clients/tw/client.py``): one
``upload_media`` per image, one ``create_tweet``. Nothing new is learned about
X here; the poster is the thin part. What it adds over the Posts-module branch
is the announcement shape — description, links to where the piece already
lives, hashtags — fitted to X's *weighted* 280 (``announce.tweet_length``), and
the per-piece options the Telegram panel already had: **sensitive** (follows
the rating unless set), **hashtags**, **caption**, **alt text**, and the link
picker.

⚠ **X refuses posts it thinks are automated (error 226)**, and 4.3.5 could not
prove the ``x-twitter-auth-type`` header clears it (BACKLOG ``TWAUTO``). This
poster inherits that exactly: when X refuses, ``client.last_error`` says so in
X's own words, and nothing here can force it through. Post-only, like
Telegram: a tweet cannot be edited, so ``supports_edit`` stays False and
Masterpiece sync skips X rather than failing against a live post.
"""

from __future__ import annotations

import logging
import os

import config
from clients.otw_forms import MaybeCreated
from posting import announce
from posting.platforms.base import PlatformPoster, PostResult, StoryUploadPackage

logger = logging.getLogger(__name__)

# X's image cap for the simple upload path. GIFs are 15 MB on X but go through
# the chunked uploader, which the client does not implement; the same 5 MB
# applies to them here and validate() says so rather than letting X 413.
_IMAGE_LIMIT = 5 * 1024 * 1024


class TwitterPoster(PlatformPoster):
    platform_id = "tw"
    platform_name = "X"
    supports_edit = False
    supports_artwork_edit = False
    supports_file_replace = False
    min_post_interval = 10
    max_file_size = _IMAGE_LIMIT
    accepted_file_types = list(announce.IMAGE_TYPES)
    # 4.18.0: an announcer — an audio piece goes out as its poster + caption + links.
    # 4.19.4: a VIDEO piece is uploaded itself (mp4 / mov — X's own formats — through
    # the chunked media/upload, ≤ 512 MB, ≤ 140 s); webm / m4v are not X formats and
    # are refused before the network rather than announced with a still.
    accepted_media = {"image": list(announce.IMAGE_TYPES),
                      "video": ["mp4", "mov"],
                      "audio": ["mp3", "wav", "flac", "ogg", "m4a", "aac", "opus"]}

    def _creds(self, settings: dict | None = None) -> tuple[str, str, str]:
        """(auth_token, ct0, target_user) for THIS poster's account.

        _resolve_creds falls back to the platform's default account itself, so
        a single-account install reads the flat keys as before.
        """
        try:
            creds = self._resolve_creds("tw", settings)
        except Exception:          # no DB (fresh install) — flat keys only
            s = settings or config.get_settings()
            creds = {k: s.get(k, "") for k in ("tw_auth_token", "tw_ct0", "tw_target_user")}
        return (creds.get("tw_auth_token", ""), creds.get("tw_ct0", ""),
                creds.get("tw_target_user", ""))

    def _account_handle(self) -> str:
        """The handle on THIS poster's account row, or '' when there is none
        (a fresh install with no rows, or a test without a database)."""
        if self.account_id is None:
            return ""
        try:
            from database.db import get_connection
            from database import accounts as _accts
            conn = get_connection()
            try:
                acct = _accts.get_account(conn, self.account_id)
            finally:
                conn.close()
            return str((acct or {}).get("handle") or "").strip().lstrip("@")
        except Exception:
            return ""

    async def _wrong_session(self, client) -> str:
        """'' when the cookies are (or might be) this account's; otherwise the
        refusal, naming both handles and what to do. Unknown is NOT a refusal:
        if X stops answering the who-am-I endpoint (its predecessors did), a
        refusal here would silence every X post — so it posts with a warning
        in the log, as every version before 4.6.3 did without one."""
        handle = self._account_handle()
        if not handle:
            return ""
        owners = await client.session_owner()
        if not owners:
            logger.warning("TW: could not verify whose session account %s (@%s) holds — posting anyway",
                           self.account_id, handle)
            return ""
        if handle.lower() in {o.lower() for o in owners}:
            return ""
        return (f"Not posted: the X cookies stored for @{handle} belong to @{owners[0]}. "
                f"Log into X as @{handle} in a browser, copy that session's auth_token and ct0 "
                f"into Accounts → @{handle} → Credentials, then post again.")

    async def post(self, package: StoryUploadPackage) -> PostResult:
        _t = self._start_timer()
        auth_token, ct0, target_user = self._creds()
        if not (auth_token and ct0):
            return PostResult(success=False, duration_seconds=self._elapsed(_t),
                              error="X isn't connected for this account — Settings → X, or Browser login")

        # Bound once: the link defaults need it too, and two get_settings() calls
        # in one post path is a re-read of the same file.
        _settings = config.get_settings()
        opts = _resolve_options(package, _settings)
        is_video = _is_video(package)
        is_art = bool(package.file_path
                      and (package.file_type.lower() in announce.IMAGE_TYPES or package.media_kind in ("video", "audio")))
        # An image is the tweet's media; a video is uploaded itself (4.19.4); audio is
        # announced with its poster (4.18.0).
        image = None if is_video else (
            package.file_path if (is_art and package.file_type.lower() in announce.IMAGE_TYPES) else package.thumbnail_path)
        text = (announce.compose(package, is_art=is_art, with_tags=opts["tags"],
                                 limit=announce.TWEET_LIMIT, measure=announce.tweet_length,
                                 settings=_settings, platform="tw")
                if opts["caption"] else "")
        if not text and not image and not is_video:
            return PostResult(success=False, duration_seconds=self._elapsed(_t),
                              error="Nothing to post: no image and the caption is switched off")

        from clients.tw.client import TWClient
        client = TWClient(auth_token=auth_token, ct0=ct0, target_user=target_user)
        try:
            # Whose session is this? (4.6.3) A post goes out AS the cookies'
            # owner, whatever the account row says — so an account whose stored
            # cookies belong to someone else is refused BY NAME, not posted and
            # discovered on the wrong profile. Refuse, don't guess (4.2.0).
            refusal = await self._wrong_session(client)
            if refusal:
                logger.warning("TW: %s", refusal)
                return PostResult(success=False, duration_seconds=self._elapsed(_t), error=refusal)
            media_ids: list[str] = []
            if is_video:
                mid = await client.upload_video(package.file_path)
                if not mid:
                    return PostResult(success=False, duration_seconds=self._elapsed(_t),
                                      error=client.last_error or
                                      "X rejected the video upload (check logs)")
                media_ids.append(mid)
            elif image:
                mid = await client.upload_media(image)
                if not mid:
                    return PostResult(success=False, duration_seconds=self._elapsed(_t),
                                      error=client.last_error or
                                      "X rejected the image upload (check logs)")
                media_ids.append(mid)
                alt = str((package.extra or {}).get("alt_text") or "").strip()
                if alt and opts["alt"]:
                    # Best-effort: alt text is worth having and never worth
                    # failing the post over. set_media_alt logs its own refusal.
                    await client.set_media_alt(mid, alt)
            # Photo tags (4.43.1): images only — X has no people tags on video. Only the
            # handles whose X mention switch is on reach the package (artwork_reader).
            tagged: list[str] = []
            if image and not is_video and opts["phototags"]:
                for h in list((package.extra or {}).get("tw_photo_tags") or [])[:10]:
                    uid = await client.user_id_for(h)
                    if uid:
                        tagged.append(uid)
                    else:
                        logger.warning("TW: @%s not found — not tagged in the photo", h)
            # Passed only when there are tags: with the option off the call is exactly as before.
            r = await client.create_tweet(text, media_ids=media_ids or None, sensitive=opts["sensitive"],
                                          **({"tagged_user_ids": tagged} if tagged else {}))
        except Exception as e:
            logger.error("TW post failed: %s", e, exc_info=True)
            return PostResult(success=False, error=str(e), unconfirmed=isinstance(e, MaybeCreated), duration_seconds=self._elapsed(_t))
        finally:
            await client.close()

        if r and r.get("id"):
            logger.info("TW: posted %s", r["id"])    # every other poster logs its success; X was silent
            return PostResult(success=True, external_id=str(r["id"]),
                              external_url=r.get("url", ""), duration_seconds=self._elapsed(_t))
        # What X actually said (4.3.4/4.3.5), never a guess.
        logger.warning("TW: the post was refused: %s", client.last_error or "no reason given")
        return PostResult(success=False, duration_seconds=self._elapsed(_t),
                          error=client.last_error or "X rejected the post and gave no reason (check logs)")

    async def edit(self, external_id: str, package: StoryUploadPackage) -> PostResult:
        return PostResult(success=False, error="X does not support editing a post")

    async def replace_file(self, external_id: str, file_path: str) -> PostResult:
        return PostResult(success=False, error="X does not support replacing a post's image")

    def validate(self, package: StoryUploadPackage) -> list[str]:
        """Refuse before anything reaches X. Length is NOT an error here: the
        caption is fitted to 280 by announce.compose (hashtags first, then the
        body), because a gallery description was never going to be a tweet and
        the per-piece text box exists for the short version."""
        errors: list[str] = []
        auth_token, ct0, _ = self._creds()
        if not (auth_token and ct0):
            errors.append("X isn't connected (Settings → X, or Browser login)")
        is_art = bool(package.file_path and (package.file_type.lower() in announce.IMAGE_TYPES or package.media_kind in ("video", "audio")))
        if _is_video(package):
            # 4.19.4: the video itself — X's caps, checked here from the Library's
            # measurements so nothing is uploaded that X would reject at FINALIZE.
            from clients.tw.client import TWClient
            if not os.path.isfile(package.file_path):
                errors.append(f"File not found: {package.file_path}")
            else:
                if os.path.getsize(package.file_path) > TWClient.VIDEO_MAX_BYTES:
                    mb = os.path.getsize(package.file_path) / (1024 * 1024)
                    errors.append(f"Video is {mb:.0f} MB — X takes videos up to 512 MB")
                if package.duration_s and package.duration_s > TWClient.VIDEO_MAX_SECONDS:
                    errors.append(f"Video runs {package.duration_s:.0f} s — X takes videos up to 140 s (2 min 20 s)")
            return errors
        image = package.file_path if (is_art and package.file_type.lower() in announce.IMAGE_TYPES) else package.thumbnail_path
        if package.file_path and not is_art:
            errors.append(f"X takes {', '.join(announce.IMAGE_TYPES)} images — not {package.file_type or 'this file'}")
        if image and not os.path.isfile(image):
            errors.append(f"File not found: {image}")
        elif image and os.path.getsize(image) > self.max_file_size:
            mb = os.path.getsize(image) / (1024 * 1024)
            errors.append(f"Image is {mb:.1f} MB — X's limit here is 5 MB")
        return errors


_X_VIDEO_TYPES = ("mp4", "mov")


def _is_video(package: StoryUploadPackage) -> bool:
    """A package whose video X uploads itself (4.19.4): kind video AND one of X's formats
    (the 4.18.0 gate refuses the other video formats before this is reached)."""
    return bool(package.file_path) and package.media_kind == "video" \
        and (package.file_type or "").lower() in _X_VIDEO_TYPES


def _resolve_options(package: StoryUploadPackage, settings: dict | None = None) -> dict:
    """Per-piece options from ``categories.tw`` (artwork_reader puts them in
    ``package.extra``), each falling back to the operator's default, then a built-in.

    Three rungs (4.34.0, ANNOUNCEDEF): the piece, then Settings → Posting, then the
    constant. Before this the constant was the only answer, so "I never want hashtags on
    X" had to be set on every piece for ever.

    ``sensitive`` is deliberately NOT a plain three-rung option. X requires the flag on
    adult media, and an unflagged adult image is how an account gets restricted rather
    than how a post gets refused — so the rating-derived value is a FLOOR. A setting can
    turn it on for everything; it cannot turn it off for work the rating says is adult.
    A checkbox that could do that would be a footgun, not a preference. The per-piece
    control keeps its full override, because that is a deliberate act on one piece.

    ``tags`` defaults on because compose() drops the block first when it does not fit,
    so it never costs the caption its body.
    """
    x = package.extra or {}
    settings = settings or {}
    rating_sensitive = (package.rating or "").lower() in announce.SPOILER_RATINGS
    # The floor: the rating wins over the setting, never the other way round.
    sensitive_default = rating_sensitive or announce.option_default(
        settings, "tw", "sensitive", False)
    return {
        "sensitive": announce.flag(x.get("sensitive"), sensitive_default),
        "tags": announce.flag(x.get("tags"), announce.option_default(settings, "tw", "tags", True)),
        "caption": announce.flag(x.get("caption"), announce.option_default(settings, "tw", "caption", True)),
        "alt": announce.flag(x.get("alt"), announce.option_default(settings, "tw", "alt", True)),
        # 4.43.1 (PEOPLEC): tag the piece's people on the image. Off unless set — a photo
        # tag notifies harder than a mention, and it is not proven against live X yet.
        "phototags": announce.flag(x.get("phototags"), announce.option_default(settings, "tw", "phototags", False)),
    }
