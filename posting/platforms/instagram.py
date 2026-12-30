"""Instagram artwork poster — 2.139.0.

Makes Instagram a first-class *artwork* publish target (previously IG could only
be reached through the Posts / microblog module). It posts a single image via the
Graph API Content Publishing flow, reusing the exact public-image-hosting trick
the Posts module already uses (``posting.ig_media``): Instagram never accepts raw
image bytes — you hand Meta a **public image URL** and its servers cURL it. So we

  • Server:  stash a web-safe JPEG on the data volume and serve it at
             ``/api/ig/pubmedia/<token>`` (needs ``IG_PUBLIC_BASE_URL``), or
  • Desktop: relay the image to a paired server which hosts it,

publish the container, then delete the stash. Same public-address constraint as
IG Posts — hence a clear validate() error when no host is configured.

Caption = the artwork description (falling back to the title), with the tag set
appended as sanitised hashtags (Instagram's discovery mechanism; capped at 30).
IG has no photo edit/replace API, so this poster is post-only (like Bluesky /
e621 / Itaku) — no sync-in-place.
"""
from __future__ import annotations

import logging
import os

import config
from clients.otw_forms import MaybeCreated
from posting.platforms.base import PlatformPoster, PostResult, StoryUploadPackage

logger = logging.getLogger(__name__)

_MAX_HASHTAGS = 30


class InstagramPoster(PlatformPoster):

    platform_id = "ig"
    platform_name = "Instagram"
    supports_edit = False
    supports_file_replace = False
    min_post_interval = 5
    # IG's photo cap is 8 MB, but ig_media downscales the long edge to 1440px and
    # re-encodes JPEG q88 before hosting, so the stashed image is always in range.
    # We therefore don't reject a large source in validate() — it'll be shrunk.
    max_file_size = 0
    # mp4 / mov (MEDIATYPES phase 3, 4.20.1): published as a Reel. Meta fetches the
    # video from a public URL exactly like an image, so the same hosting ladder
    # carries it — and the ladder's caps (100 MB through the relay / a paired
    # host) are the practical limit, said in the ladder's own error.
    max_video_size = 1024 * 1024 * 1024
    max_video_seconds = 15 * 60
    accepted_file_types = ["jpg", "jpeg", "png", "webp", "mp4", "mov"]
    requires_mode = "any"     # works everywhere: the image-host ladder (4.7.0) finds Meta a URL
    # Instagram's Community Guidelines forbid nudity and sexual content (spec 031, 4.61.1): general only, like
    # Facebook and Threads. It had no cap before, so a mature piece could be sent.
    max_rating = "general"

    async def post(self, package: StoryUploadPackage) -> PostResult:
        """Publish one image to Instagram."""
        _t = self._start_timer()
        stashed: list = []          # Hosted objects to close in `finally`
        try:
            settings = config.get_settings()
            creds = self._resolve_creds("ig", settings)
            token = creds.get("ig_access_token", "")
            if not token:
                return PostResult(success=False, error="Instagram account isn't connected",
                                  duration_seconds=self._elapsed(_t))

            # Instagram fetches the image from a public URL — climb the ladder
            # (posting/ig_host.py): this instance's public base → paired server →
            # the PawPoller relay → a temporary tunnel. The same ladder serves the
            # Posts module, so both paths fail with the same actionable sentence.
            from posting import ig_host
            from clients.ig.client import IgClient

            path = package.file_path or ""
            is_video = _is_video(package)
            # A Reel hosts the video AND its poster (the cover frame) — 4.20.1.
            to_host = [path] + ([package.thumbnail_path] if is_video and package.thumbnail_path
                                and os.path.isfile(package.thumbnail_path) else [])  # noqa: ASYNC240
            from posting import activity   # spec 017: Instagram's real stages (no-ops outside a job)
            activity.step("ig", "Uploading", "Putting the file where Instagram can fetch it")
            try:
                hosted = await ig_host.host_images(to_host, settings)
            except ig_host.NoPublicHost as e:
                return PostResult(success=False, error=str(e), duration_seconds=self._elapsed(_t))
            stashed.append(hosted)
            image_urls = hosted.urls
            logger.info("Instagram: %s hosted via %s", "video" if is_video else "image", hosted.how)

            caption = _build_caption(package)
            client = IgClient(access_token=token, user_id=creds.get("ig_user_id", ""))
            activity.step("ig", "Publishing", "Instagram is processing the video" if is_video else None)
            try:
                if is_video:
                    r = await client.create_video_post(caption, image_urls[0],
                                                       cover_url=image_urls[1] if len(image_urls) > 1 else None)
                else:
                    r = await client.create_post(caption, image_urls)
            finally:
                await client.close()

            if r and r.get("id"):
                return PostResult(success=True, external_id=str(r["id"]),
                                  external_url=r.get("url", ""),
                                  duration_seconds=self._elapsed(_t))
            return PostResult(success=False,
                              error="Instagram rejected the post (check the token / logs)",
                              duration_seconds=self._elapsed(_t))
        except Exception as e:
            logger.error("Instagram artwork post failed: %s", e, exc_info=True)
            return PostResult(success=False, error=str(e), unconfirmed=isinstance(e, MaybeCreated),
                              duration_seconds=self._elapsed(_t))
        finally:
            # Release whatever the rung set up (local stash, tunnel). Relayed
            # images self-expire on the host's TTL sweep.
            for hosted in stashed:
                await hosted.close()

    async def edit(self, external_id: str, package: StoryUploadPackage) -> PostResult:
        return PostResult(success=False, error="Instagram does not support editing via API")

    async def replace_file(self, external_id: str, file_path: str) -> PostResult:
        return PostResult(success=False, error="Instagram does not support file replacement")

    def validate(self, package: StoryUploadPackage) -> list[str]:
        errors: list[str] = []
        if not package.file_path:
            errors.append("Instagram requires an image or video file")
        else:
            if not os.path.isfile(package.file_path):
                errors.append(f"File not found: {package.file_path}")
            elif _is_video(package):
                # 4.20.1: Reels' own caps, from the Library's measurements.
                if os.path.getsize(package.file_path) > self.max_video_size:
                    errors.append("Video is over 1 GB — Instagram Reels take up to 1 GB")
                if package.duration_s and package.duration_s > self.max_video_seconds:
                    errors.append(f"Video runs {package.duration_s / 60:.1f} min — Instagram Reels take up to 15 minutes")
        # Fail fast (before any stash) when NO rung of the image-host ladder can serve
        # this post — the same question ig_host.host_images() will ask, asked once here.
        from posting import ig_host
        if not ig_host.first_available_rung(config.get_settings()):
            errors.append("Instagram needs a public address to fetch the image from, and none is "
                          "available: turn on the PawPoller relay or the temporary tunnel in "
                          "Settings → Posting → Instagram image host, pair this app with your "
                          "server, or set IG_PUBLIC_BASE_URL on a server")
        return errors


_IG_VIDEO_TYPES = ("mp4", "mov")


def _is_video(package: StoryUploadPackage) -> bool:
    """A package Instagram publishes as a Reel (4.20.1): kind video and mp4 / mov."""
    return bool(package.file_path) and package.media_kind == "video" \
        and (package.file_type or "").lower() in _IG_VIDEO_TYPES

def _build_caption(package: StoryUploadPackage) -> str:
    """Instagram caption: the description (or title) + hashtagged tags below it."""
    parts: list[str] = []
    body = (package.description or package.title or "").strip()
    if body:
        parts.append(body)
    tags = _hashtags(package.tags)
    if tags:
        parts.append(tags)
    return "\n\n".join(parts)


def _hashtags(tags: list[str]) -> str:
    """Turn a tag list into Instagram hashtags — alnum/underscore only, deduped,
    capped at Instagram's 30-hashtag ceiling."""
    seen: set[str] = set()
    out: list[str] = []
    for t in tags or []:
        h = "".join(ch for ch in t if ch.isalnum() or ch == "_")
        if not h or h.lower() in seen:
            continue
        seen.add(h.lower())
        out.append("#" + h)
        if len(out) >= _MAX_HASHTAGS:
            break
    return " ".join(out)
