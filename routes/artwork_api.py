"""Artwork hub API — PostyBirb-style image posting.

Mirrors routes/posting_api.py but for single-image artwork submissions. The
heavy lifting (posting, registry, polling) is reused: publishing calls
``manager.post_artwork`` (same posters/registry as stories, tagged
content_type='artwork'); analytics are free because pollers auto-discover the
posted art. This module only adds the artwork-specific surface: list/detail,
image upload (browser) + create-from-local-path (desktop), publish, settings,
artwork-scoped publications/log, image serving, and desktop⇄server media sync.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import shutil
import tarfile
import threading
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, UploadFile, File, Form
from fastapi.responses import FileResponse, JSONResponse

import config
import desktop_gate
from database.db import get_connection
from database import posting_queries
from mirror import core as mirror_core
from posting import artwork_reader

logger = logging.getLogger(__name__)

artwork_router = APIRouter(prefix="/api/artwork")

# Generous archive cap — the per-platform posters enforce each site's real
# limit; this just stops a runaway upload filling the disk.
_MAX_UPLOAD_BYTES = 50 * 1024 * 1024

_IMAGE_MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


def _parse_metadata(raw: str) -> dict:
    """Parse the JSON metadata blob sent alongside an upload."""
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        raise HTTPException(400, detail="metadata must be a JSON object")


def _validate_media_name(filename: str) -> str:
    """4.18.0: the primary may be an image, a video or an audio file. Returns the kind."""
    from posting import media_kinds
    kind = media_kinds.kind_of(filename or "")
    if not kind:
        raise HTTPException(415, detail=(
            f"Unsupported file type: {Path(filename or '').suffix.lower() or '(none)'}. "
            f"Images: {', '.join(media_kinds.IMAGE_EXTENSIONS)} · video: {', '.join(media_kinds.VIDEO_EXTENSIONS)} "
            f"· audio: {', '.join(media_kinds.AUDIO_EXTENSIONS)}"))
    return kind


def _cap_check(data: bytes, filename: str, what: str = "File") -> None:
    from posting import media_kinds
    cap = media_kinds.max_bytes_for(filename)
    if len(data) > cap:
        raise HTTPException(413, detail=f"{what} exceeds the {cap // (1024 * 1024)} MB archive cap for {media_kinds.kind_of(filename) or 'image'}")


def _validate_image_name(filename: str) -> None:
    ext = Path(filename or "").suffix.lower()
    if ext not in artwork_reader.IMAGE_EXTENSIONS:
        raise HTTPException(
            415, detail=f"Unsupported image type: {ext or '(none)'}. "
            f"Allowed: {', '.join(artwork_reader.IMAGE_EXTENSIONS)}")


# ── Listing + detail ──────────────────────────────────────────

@artwork_router.get("/images")
def list_artworks():
    """List all artworks in the archive (card grid source)."""
    return {"artworks": artwork_reader.list_artworks()}


@artwork_router.get("/images/{name:path}")
def get_artwork_detail(name: str):
    """One artwork's metadata + its publications enriched with live stats."""
    try:
        artwork = artwork_reader.load_artwork(name)
    except FileNotFoundError:
        raise HTTPException(404, detail=f"Artwork not found: {name}")

    # Variants (2.190.0) — the declared renders (SFW/NSFW/rough/…) live on the
    # masterpiece.json, un-cascaded. `images` is every image file in the folder,
    # so the detail can show a strip even for pieces with only undeclared alts.
    raw = artwork_reader.read_raw_metadata(name) or {}
    variants = [v for v in (raw.get("variants") or [])
                if isinstance(v, dict) and v.get("image")]
    images = sorted(f.name for f in artwork.path.iterdir()
                    if f.suffix.lower() in artwork_reader.IMAGE_EXTENSIONS)
    # Hero first (2.193.0) — matches GET /api/masterpieces/{name}. The unified
    # detail page renders the strip in payload order, so an unordered list put
    # the hero in the middle of its own gallery.
    if artwork.image in images:
        images.remove(artwork.image)
        images.insert(0, artwork.image)

    conn = get_connection()
    try:
        pubs = posting_queries.get_publications_with_stats(
            conn, story_name=name, content_type="artwork")
        # Per-variant rollups (2.193.0), so this payload is interchangeable with
        # the masterpiece one. Guarded: a folder with no members rolls up to
        # zeroes rather than failing the whole detail read.
        try:
            from database import masterpiece_queries as _mq
            variants = [
                {**v, "totals": _mq.rollup_members(conn, name, v.get("key", ""))["totals"],
                 "member_count": len(_mq.rollup_members(
                     conn, name, v.get("key", ""))["members"])}
                for v in variants]
        except Exception:  # noqa: BLE001 — stats are a nicety, the page is not
            pass
    finally:
        conn.close()

    return {
        "name": artwork.name,
        "title": artwork.title,
        "description": artwork.description,
        "author": artwork.author,
        "rating": artwork.rating,
        "image": artwork.image,
        "thumbnail": artwork.thumbnail or "",
        "tags": artwork.tags_by_platform,
        "titles": artwork.titles_by_platform,
        "descriptions": artwork.descriptions_by_platform,
        "categories": artwork.categories_by_platform,
        "platforms": artwork.platforms,
        "alt_text": artwork.alt_text,
        "variants": variants,
        "images": images,
        "created_at": artwork.created_at,
        "publications": pubs,
    }


@artwork_router.delete("/images/{name:path}")
def delete_artwork(name: str):
    """Delete the local artwork folder. Leaves any upstream posts + their
    publication rows intact (the art still exists on each platform)."""
    try:
        artwork = artwork_reader.load_artwork(name)
    except FileNotFoundError:
        raise HTTPException(404, detail=f"Artwork not found: {name}")
    shutil.rmtree(artwork.path)
    return {"status": "deleted", "name": name}


# ── Creation: browser upload + desktop local-path ─────────────

@artwork_router.post("/upload")
async def upload_artwork(
    file: UploadFile = File(...),
    metadata: str = Form("{}"),
    thumbnail: UploadFile | None = File(None),
):
    """Create an artwork from a browser upload (works on desktop + server).

    The image bytes are written into a new archive folder along with an
    artwork.json built from the metadata blob. Returns the new artwork name.
    """
    kind = _validate_media_name(file.filename or "")
    image_bytes = await file.read()
    _cap_check(image_bytes, file.filename or "")
    if not image_bytes:
        raise HTTPException(400, detail="Empty upload")

    thumb_bytes = None
    thumb_name = None
    if thumbnail is not None and thumbnail.filename:
        _validate_image_name(thumbnail.filename)
        thumb_bytes = await thumbnail.read()
        if len(thumb_bytes) > _MAX_UPLOAD_BYTES:
            raise HTTPException(413, detail="Thumbnail exceeds the 50 MB archive cap")
        thumb_name = thumbnail.filename

    meta = _parse_metadata(metadata)
    if kind != "image" and not thumb_bytes:
        raise HTTPException(400, detail=f"A {kind} piece needs a poster image — the page makes one when you pick the file")
    try:
        name = await asyncio.to_thread(artwork_reader.create_artwork,
        title=meta.get("title", ""),
        image_filename=file.filename or "image.png",
        image_bytes=image_bytes,
        description=meta.get("description", ""),
        author=meta.get("author", ""),
        rating=meta.get("rating", ""),
        tags=meta.get("tags"),
        titles=meta.get("titles"),
        descriptions=meta.get("descriptions"),
        categories=meta.get("categories"),
        platforms=meta.get("platforms"),
        thumbnail_filename=thumb_name,
        thumbnail_bytes=thumb_bytes,
        alt_text=meta.get("alt_text", ""),
        media=meta.get("media") if isinstance(meta.get("media"), dict) else None,
        )
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    art = artwork_reader.load_artwork(name)
    return {"status": "created", "name": name, "file": art.image, "media_kind": art.media_kind}


@artwork_router.post("/create-from-path")
def create_artwork_from_path(body: dict):
    """Create an artwork from a local filesystem path (desktop native picker).

    The desktop app's native file dialog returns a real path; rather than
    round-tripping the bytes through the browser, copy the file straight into
    the archive. Server instances have no such path, so they use /upload.

    Body: { "path": "C:/.../art.png", "metadata": {...} }
    """
    # Desktop-only: this reads an arbitrary server-side path, which on a server
    # instance would be a local-file-read gadget. The server uses /upload.
    from posting.scheduler import detect_runtime_mode
    if detect_runtime_mode() != "desktop":
        raise HTTPException(403, detail="create-from-path is desktop-only; use /upload")
    raw = body.get("path")
    if not isinstance(raw, str) or not raw.strip():
        raise HTTPException(400, detail="path is required")
    path = raw.strip()
    # 074 FR-SEC-006: only a file the desktop picker returned this run, once. Checked before anything is read,
    # with one answer whether or not the file exists.
    if not desktop_gate.take_pick(path):
        raise HTTPException(400, detail=desktop_gate.MSG_NOT_PICKED)
    try:
        return _create_from_picked(path, body)
    except Exception:
        desktop_gate.remember_pick(path)   # a failed save keeps the pick, so Save can be pressed again
        raise


def _create_from_picked(path: str, body: dict):
    src = Path(path)
    if not src.is_file():
        raise HTTPException(404, detail=f"File not found: {path}")
    kind = _validate_media_name(src.name)
    try:
        image_bytes = src.read_bytes()
    except OSError as e:
        raise HTTPException(500, detail=f"Cannot read file: {e}")
    _cap_check(image_bytes, src.name)

    meta = body.get("metadata") or {}
    if not isinstance(meta, dict):
        raise HTTPException(400, detail="metadata must be an object")

    # 4.18.0: the desktop path cannot measure in the browser; a video / audio primary gets a
    # placeholder poster here and the page replaces it (POST /poster) once it has measured the file.
    # (074: a second file named by path, `thumbnail_path`, is no longer read; no page sent one.)
    thumb_bytes, thumb_name = (_PLACEHOLDER_POSTER, "poster-pending.png") if kind != "image" else (None, None)
    try:
        name = artwork_reader.create_artwork(
        title=meta.get("title", "") or src.stem.replace("_", " "),
        image_filename=src.name,
        image_bytes=image_bytes,
        description=meta.get("description", ""),
        author=meta.get("author", ""),
        rating=meta.get("rating", ""),
        tags=meta.get("tags"),
        titles=meta.get("titles"),
        descriptions=meta.get("descriptions"),
        categories=meta.get("categories"),
        platforms=meta.get("platforms"),
        thumbnail_filename=thumb_name,
        thumbnail_bytes=thumb_bytes,
        alt_text=meta.get("alt_text", ""),
        media=meta.get("media") if isinstance(meta.get("media"), dict) else None,
        )
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    art = artwork_reader.load_artwork(name)
    return {"status": "created", "name": name, "file": art.image, "media_kind": art.media_kind,
            "poster_pending": art.media_kind != "image" and art.thumbnail == "poster-pending.png"}


# A 1×1 transparent PNG: the poster a desktop-picked video / audio piece carries until the page
# has measured the file and sent the real one (4.18.0).
_PLACEHOLDER_POSTER = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478da63f8ff"
    "ff3f0300050001fea3d3c60000000049454e44ae426082")


@artwork_router.post("/poster/{name:path}")
async def set_poster(name: str, file: UploadFile = File(...), media: str = Form("{}")):
    """Set (or replace) a piece's poster image and, when sent, its measured ``media`` block (4.18.0).

    The desktop create-from-path route cannot measure a video in the browser, so the page fetches
    the file back through /media, measures it, renders a poster and posts both here. Also the way
    a person swaps the generated poster for a picture of their own.
    """
    from posting import media_kinds
    _validate_image_name(file.filename or "")
    data = await file.read()
    if not data:
        raise HTTPException(400, detail="Empty poster upload")
    _cap_check(data, file.filename or "", "Poster")
    try:
        art = artwork_reader.load_artwork(name)
    except FileNotFoundError:
        raise HTTPException(404, detail=f"Artwork not found: {name}")
    folder = Path(art.path)
    ext = Path(file.filename or "").suffix.lower()
    target = folder / f"poster{ext}"
    n = 1
    while target.exists():
        target = folder / f"poster_v{n}{ext}"
        n += 1
    await asyncio.to_thread(target.write_bytes, data)
    updates = {"thumbnail": target.name}
    meta = _parse_metadata(media)
    if art.media_kind != "image":
        size = (folder / art.image).stat().st_size if (folder / art.image).is_file() else 0
        updates["media"] = media_kinds.normalise_media({**(art.media or {}), **meta}, art.media_kind, size)
    artwork_reader.save_artwork_metadata(name, updates)
    if art.thumbnail == "poster-pending.png" and (folder / "poster-pending.png").is_file():
        try:
            (folder / "poster-pending.png").unlink()
        except OSError:
            pass
    return {"status": "ok", "name": name, "thumbnail": target.name, "media": updates.get("media", art.media)}


@artwork_router.get("/media")
def get_artwork_media(name: str = Query(...), file: str = Query(...)):
    """Serve any media file from an artwork folder — image, video or audio (4.18.0).

    Same guarding as /image; the MIME comes from media_kinds, and FileResponse honours Range so a
    <video> can seek. /image stays image-only so nothing that links to it changes.
    """
    from posting import media_kinds
    if not name or not file:
        raise HTTPException(400, detail="name and file query params are required")
    try:
        artwork = artwork_reader.load_artwork(name)
    except FileNotFoundError:
        raise HTTPException(404, detail=f"Artwork not found: {name}")
    root = artwork.path.resolve()
    requested = (root / file).resolve()
    try:
        requested.relative_to(root)
    except ValueError:
        raise HTTPException(403, detail="Path escapes artwork directory")
    if not requested.is_file():
        raise HTTPException(404, detail="File not found")
    if not media_kinds.kind_of(requested.name):
        raise HTTPException(415, detail="Unsupported media type")
    return FileResponse(
        path=str(requested),
        media_type=media_kinds.mime_for(requested.name),
        headers={"Cache-Control": "public, max-age=3600", "Accept-Ranges": "bytes"},
    )


@artwork_router.patch("/images/{name:path}")
def update_artwork(name: str, body: dict):
    """Merge metadata updates into an existing artwork.json (edit flow)."""
    allowed = {"title", "description", "author", "rating", "tags",
               "titles", "descriptions", "categories", "platforms", "alt_text"}
    updates = {k: v for k, v in (body or {}).items() if k in allowed}
    try:
        art = artwork_reader.save_artwork_metadata(name, updates)
    except FileNotFoundError:
        raise HTTPException(404, detail=f"Artwork not found: {name}")
    # Spec 087: a piece that needs rating keeps needing it through a details save (the reply says so).
    return {"status": "saved", "name": name, "needs_rating": art.needs_rating}


# ── Import (gallery → local artwork; Phase 3) ─────────────────

# NOTE: route order matters. Starlette matches in registration order, so the
# specific `/import/bulk/{platform}` MUST be declared before the generic
# `/import/{platform}/{submission_id}` — otherwise `/import/bulk/bsky` is
# captured by the generic route as platform="bulk" (→ "Unknown platform: bulk").
# Spec 087 (FR-SEC-005): one import run at a time in this process. A second answers 409 instead of doubling the
# requests a site sees.
_IMPORT_RUN = threading.Lock()


def _import_many(items: list[dict]) -> tuple[list, list, list, dict]:
    """Import each found item; one bad item never aborts the run. Patreon (spec 087): at most
    ``pat_import.RUN_CAP`` posts a run, and once Patreon turns PawPoller away (a bot check, a rate limit, signed
    out, a read in progress) its remaining posts are not tried while other sites carry on."""
    from posting import artwork_importer, pat_import
    if not _IMPORT_RUN.acquire(blocking=False):
        raise HTTPException(409, detail="An import is already running. Wait for it to finish.")
    imported, skipped, failed = [], [], []
    pat_done = not_tried = left = 0
    pat_stopped = False
    held_back = [it for it in items if it.get("bulk") is False]    # build_discovered's `_held_back`: one at a time
    pat_import.run_begins()         # Patreon's renewed sign-in is stored once, at the end of the run
    try:
        for it in items:
            if it.get("bulk") is False:
                continue
            plat, sid = it["platform"], it["submission_id"]
            if plat == "pat":
                if pat_stopped:
                    not_tried += 1
                    continue
                if pat_done >= pat_import.RUN_CAP:
                    left += 1
                    continue
                pat_done += 1
            try:
                res = artwork_importer.import_artwork(plat, sid)
                (imported if res.get("status") == "imported" else skipped).append(
                    {"platform": plat, "submission_id": sid, "name": res.get("name"), "status": res.get("status")})
            except Exception as e:  # one bad item must not abort the batch
                failed.append({"platform": plat, "submission_id": sid, "title": it.get("title"),
                               "error": str(e)[:160]})
                if plat == "pat" and getattr(e, "stop", False):
                    pat_stopped = str(e)[:200]
    finally:
        pat_import.run_ends()
        _IMPORT_RUN.release()
    pat: dict[str, object] = {}
    if not_tried or left:
        pat = {"pat_not_tried": not_tried, "pat_left": left}
    if pat_stopped:
        pat["pat_stopped"] = pat_stopped        # the fixed sentence, for the screen to show
    if held_back:
        pat["held_back"] = len(held_back)
    return imported, skipped, failed, pat


@artwork_router.post("/import/bulk/{platform}")
def import_all_for_platform(platform: str):
    """Import every discovered (unlinked) submission for one platform.

    Per-item failures (e.g. a row with no direct image URL) are collected, not
    fatal — so one bad submission doesn't abort the batch.
    """
    from posting import artwork_importer
    from routes.submissions_api import get_discovered_unlinked

    conn = get_connection()
    try:
        items = get_discovered_unlinked(conn, platform_filter=platform)
    finally:
        conn.close()

    imported, skipped, failed, pat = _import_many(items)
    return {
        "platform": platform,
        "imported": len(imported),
        "skipped": len(skipped),
        "failed": len(failed),
        **pat,
        "results": {"imported": [{k: v for k, v in r.items() if k != "platform"} for r in imported],
                    "skipped": [{k: v for k, v in r.items() if k != "platform"} for r in skipped],
                    "failed": [{k: v for k, v in r.items() if k != "platform"} for r in failed]},
    }


@artwork_router.post("/import/discovered-art")
def import_all_discovered_art():
    """Import every discovered submission classified as ART, across all platforms.

    One-click "bring my polled art into the library": enumerates the discovered
    bucket, keeps art-kind items that carry a downloadable image, and imports
    each (downloads image + creates a managed artwork + links the publication).
    Per-item failures are collected, not fatal — notably FA's full-res CDN
    refuses datacenter IPs, so FA art imported from a server lands in ``failed``
    (run those from the desktop app).
    """
    from posting import artwork_importer
    from routes.submissions_api import get_discovered_unlinked

    conn = get_connection()
    try:
        items = [it for it in get_discovered_unlinked(conn)
                 if it.get("kind") == "art" and (it.get("thumbnail_url") or it.get("has_pictures"))]
    finally:
        conn.close()

    imported, skipped, failed, pat = _import_many(items)
    return {
        "total_art": len(items),
        "imported": len(imported),
        "skipped": len(skipped),
        "failed": len(failed),
        **pat,
        "failures": failed[:25],
    }


@artwork_router.post("/import/{platform}/{submission_id}/video")
def import_source_video(platform: str, submission_id: str):
    """Spec 047: bring the real video into a piece first imported from this post as its cover
    still. The video becomes the main file; the still stays in the folder as its poster."""
    from posting import artwork_importer
    try:
        return artwork_importer.attach_source_video(platform, submission_id)
    except LookupError as e:
        raise HTTPException(404, detail=str(e))
    except artwork_importer.AlreadyVideo as e:
        raise HTTPException(409, detail=str(e))
    except Exception as e:
        logger.error("Video attach failed for %s/%s: %s", platform, submission_id, e)
        raise HTTPException(400, detail=str(e))


# Generic single-item import — declared LAST so its two-segment path pattern
# doesn't shadow the specific `/import/bulk/{platform}` route above.
@artwork_router.post("/import/{platform}/{submission_id}")
def import_artwork_from_platform(platform: str, submission_id: str):
    """Import a discovered platform submission as a local artwork and link it.

    Reuses the metadata the pollers already stored (title/description/keywords/
    rating + image URL), downloads the image, creates the artwork, and writes a
    publication so it folds into the Submissions hub.
    """
    from posting import artwork_importer
    try:
        return artwork_importer.import_artwork(platform, submission_id)
    except Exception as e:
        logger.error("Artwork import failed for %s/%s: %s", platform, submission_id, e)
        raise HTTPException(400, detail=str(e))


# ── Publish ───────────────────────────────────────────────────

def _store_comments(name: str, platforms, body: dict) -> None:
    """Paired comments for this piece (spec 021): `comments` in the body is exactly what is
    stored (a cleared box = none); no `comments` key → each reply site's default template."""
    from posting import paired_comment
    try:
        paired_comment.store_piece_comments(
            "artwork", name, platforms, body["comments"] if "comments" in body else None)
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    if body.get("journal"):                   # spec 027: the dialog's journal box, posted after the piece
        from posting import artwork_reader, journals
        try:
            rating = artwork_reader.load_artwork(name).rating
        except Exception:
            rating = ""                       # unreadable: store_piece_journal counts it as adult
        try:
            journals.store_piece_journal("artwork", name, body["journal"], rating, body.get("account_ids"))
        except ValueError as e:
            raise HTTPException(400, detail=str(e))


@artwork_router.post("/publish/check")
def publish_check(body: dict):
    """What each ticked site would refuse or leave out — sends nothing, logs nothing (055).

    Body: the /publish fields minus confirm_live and background. Returns
    {problems: {site: [sentence]}, left_out: {site: [{tag, rule}]}, tag_counts: {site: n}}."""
    from posting import manager
    name, platforms = body.get("artwork_name"), body.get("platforms") or []
    if not name or not isinstance(name, str):
        raise HTTPException(400, detail="artwork_name is required")
    if not platforms or not isinstance(platforms, list) or not all(isinstance(p, str) for p in platforms):
        raise HTTPException(400, detail="platforms list is required")
    if body.get("account_ids") is not None and not isinstance(body.get("account_ids"), dict):
        raise HTTPException(400, detail="account_ids must be {site: account id}")
    renders = body.get("renders") or None
    if renders is not None and (not isinstance(renders, list) or len(renders) > 32
                                or not all(isinstance(r, str) for r in renders)):
        raise HTTPException(400, detail="renders must be a list of render names")
    try:
        return manager.publish_check(
            name, platforms, account_ids=body.get("account_ids"),
            persona_id=body.get("persona_id"), renders=renders,
            variant_overrides=body.get("variant_overrides") or None)
    except FileNotFoundError as e:
        raise HTTPException(404, detail=str(e))


@artwork_router.post("/publish")
async def publish_artwork(body: dict):
    """Publish an artwork to one or more platforms immediately.

    Body: {
        "artwork_name": "Autumn_Study",
        "platforms": ["ib", "fa", "bsky"],
        "account_ids": {"fa": 5},  // optional, {platform: account_id}
        "persona_id": 2,           // optional: persona-first — a platform with no
                                   // account of this persona's is refused, not defaulted
        "description_overrides": {"tg": "…"}   // optional: this post only (4.3.0)
        "variant_overrides": {"fa": "alt"}     // optional: post a named render (4.33.0)
        "renders": ["", "alt"]                 // optional: one submission per render (4.34.0)
        "discord": true                        // optional: announce to Discord this time (4.41.0);
                                               // absent = the announce-on-publish switch
    }
    """
    from posting import manager

    artwork_name = body.get("artwork_name")
    platforms = body.get("platforms", [])
    account_ids = body.get("account_ids")
    persona_id = body.get("persona_id")
    description_overrides = body.get("description_overrides") or None
    # {platform: variant_key} — post a NAMED render there, '__primary__' for the
    # piece's own image (4.33.0). The rating gate still runs on whatever is chosen.
    variant_overrides = body.get("variant_overrides") or None
    # A LIST of renders, each posted as its own submission (4.34.0). Outranks
    # variant_overrides, which names one render per site.
    renders = body.get("renders") or None
    # This publish's Discord choice (spec 008). Only a real bool counts; anything else
    # is "not said", which follows the Settings switch rather than guessing.
    announce_discord = body.get("discord") if isinstance(body.get("discord"), bool) else None
    if renders is not None:
        if not isinstance(renders, list):
            raise HTTPException(400, detail="renders must be a list of render names")
        # Valid keys are bounded by the piece's own variants (the publish loop
        # de-duplicates on key), but UNKNOWN ones are not: each appends a refusal row
        # per platform BEFORE the de-duplication, so a 10k-element list × 19 sites is
        # ~190k result dicts. No piece has 32 renders.
        if len(renders) > 32:
            raise HTTPException(400, detail="too many renders (32 max)")
        if not all(isinstance(r, str) for r in renders):
            # `null` would otherwise match any variant dict lacking a "key" and quietly
            # mean "the primary" — a silent reading of a malformed request.
            raise HTTPException(400, detail="every render must be a name")

    if not artwork_name:
        raise HTTPException(400, detail="artwork_name is required")
    if not platforms:
        raise HTTPException(400, detail="platforms list is required")
    # Live-publish safety guard — mirrors posting_api.post_story so a UI
    # regression can't fire a real, publicly-visible post without an explicit
    # acknowledgement. The story endpoints have carried this since they were
    # written; the artwork/posts/sync ones never did (4.0.11).
    if not body.get("confirm_live"):
        raise HTTPException(
            400, detail="publish requires confirm_live=true (live-publish safety guard)")

    _store_comments(artwork_name, platforms, body)

    if body.get("background"):
        from posting import activity      # spec 017 — see posting_api.post_story

        def _run(sites, pending=None):
            return manager.post_artwork(
                artwork_name, sites, account_ids=account_ids, persona_id=persona_id,
                description_overrides=description_overrides,
                variant_overrides=variant_overrides, renders=renders,
                announce_discord=announce_discord, pending=pending)
        # One `pending` row per site, committed before this returns (055): a restart that
        # kills the job leaves "not sent" in the bell instead of nothing at all.
        from posting.artwork_reader import load_artwork
        try:
            load_artwork(artwork_name)
        except FileNotFoundError as e:
            raise HTTPException(404, detail=str(e))
        activity.check_twin("publish", artwork_name.replace("_", " "), platforms, {"artwork": artwork_name})
        pending = manager.write_pending(artwork_name, platforms, account_ids)
        jid = activity.launch("publish", artwork_name.replace("_", " "), platforms,
                              lambda: _run(platforms, pending), ref={"artwork": artwork_name},
                              retry=lambda site: _run([site]))
        return {"status": "started", "job_id": jid}

    try:
        results = await manager.post_artwork(
            artwork_name, platforms, account_ids=account_ids, persona_id=persona_id,
            description_overrides=description_overrides,
            variant_overrides=variant_overrides, renders=renders,
            announce_discord=announce_discord)
        successes = sum(1 for r in results if r.get("success"))
        return {
            "status": "completed",
            "total": len(results),
            "successes": successes,
            "failures": len(results) - successes,
            "results": results,
        }
    except FileNotFoundError as e:
        raise HTTPException(404, detail=str(e))
    except Exception as e:
        logger.error("Artwork publish failed: %s", e, exc_info=True)
        raise HTTPException(500, detail=str(e))


# ── Batch: post several pieces, each on its own (4.43.0, spec 010) ─────────────

def _batch_args(body: dict) -> dict:
    return dict(
        platforms=body.get("platforms") or [], persona_id=body.get("persona_id"),
        account_ids=body.get("account_ids") or {}, start=body.get("start"),
        gap_minutes=body.get("gap_minutes", 360), order=body.get("order") or "oldest",
        announce=bool(body.get("announce")), renders=body.get("renders"))


@artwork_router.post("/batch/plan")
def batch_plan(body: dict):
    """What a batch would do — no side effects. Body: {names, platforms, persona_id,
    account_ids {site: id}, start (ISO), gap_minutes (0 = all now), order
    (oldest|newest|selected), announce (bool), renders {piece: ["__auto__" | "__primary__" |
    version key, …]} — per piece, which versions to post, each as its own submission}."""
    from posting import batch
    try:
        out = batch.plan(body.get("names") or [], **_batch_args(body))
    except batch.BatchError as e:
        raise HTTPException(400, detail=str(e))
    if isinstance(out, dict):
        out["notices"] = _paid_notices(body.get("names") or [])
    return out


PAID_NOTICE = "was a paid post on Patreon."


def _paid_notices(names) -> list[dict]:
    """Spec 087 (FR-SEC-007): one line per piece that was a paid post on Patreon when it was imported, shown where
    many pieces are about to go out at once. A notice never blocks and never changes the plan."""
    out = []
    for n in dict.fromkeys(x for x in names if isinstance(x, str) and x):
        try:
            raw = artwork_reader.read_raw_metadata(n)
        except Exception:
            continue
        if raw.get("pat_paid") is True:
            out.append({"name": n, "title": str(raw.get("title") or n)[:200], "notice": PAID_NOTICE})
    return out


@artwork_router.post("/batch")
def batch_queue(body: dict):
    """Queue a batch. Same body as /batch/plan plus ``confirm_live: true`` and ``expect``
    — the [piece, site] pairs the person saw. The plan is recomputed here; if it no longer
    matches (a piece got posted meanwhile, an account changed) nothing is queued and the
    fresh plan comes back with 409, to be shown again rather than queued blindly."""
    from posting import batch
    if not body.get("confirm_live"):
        raise HTTPException(400, detail="a batch requires confirm_live=true (live-publish safety guard)")
    try:
        p = batch.plan(body.get("names") or [], **_batch_args(body))
    except batch.BatchError as e:
        raise HTTPException(400, detail=str(e))
    try:
        expect = sorted([str(x[0]), str(x[1]), str(x[2]) if len(x) > 2 else ""]
                        for x in (body.get("expect") or []))
    except (TypeError, IndexError, KeyError):
        raise HTTPException(400, detail="expect must be a list of [piece, site, version] entries")
    if expect != batch.post_set(p):
        return JSONResponse(status_code=409, content={
            "detail": "The plan changed since the preview — check it again before queuing.", "plan": p})
    if not p["totals"]["posts"]:
        raise HTTPException(400, detail="Nothing to post — every piece was skipped")
    for name in sorted({str(x[0]) for x in expect}):
        _store_comments(name, body.get("platforms") or [], body)
    return {**batch.queue(p), "plan": p}


# ── Scheduling (deferred publish via posting_queue) ───────────
# Mirrors the story scheduler (routes/editor_api.py) but for artwork. Rows go
# into the SAME posting_queue with content_type='artwork'; the posting-scheduler
# daemon already knows how to fire them (posting/scheduler.py). The artwork name
# rides in the body/query rather than the path — nesting under the greedy
# /images/{name:path} route risks the detail GET swallowing '.../scheduled'.

def _to_utc_sql(scheduled_at: str) -> str:
    """Parse an ISO 8601 string → UTC 'YYYY-MM-DD HH:MM:SS' (SQLite shape).

    Naive datetimes are treated as UTC; a time more than 30s in the past is
    rejected (30s grace for clock skew). Raises HTTPException on bad input.
    """
    from datetime import datetime, timezone
    try:
        dt = datetime.fromisoformat(scheduled_at)
    except ValueError:
        raise HTTPException(400, detail="Invalid datetime format — use ISO 8601")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    if (dt - datetime.now(timezone.utc)).total_seconds() < -30:
        raise HTTPException(400, detail="Scheduled time must be in the future")
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _scheduled_version(artwork, raw) -> str:
    """The version a scheduled post will carry (spec 063): ``""`` Automatic, ``"__primary__"``
    the original, or a key declared on the piece. Checked now, not when the post fires hours
    later with nobody watching. Only matched against the piece's own list, never used as a
    path (its file is resolved, anchored, by ``variant_image_path`` at posting time)."""
    if raw is None or raw == "":
        return ""
    if not isinstance(raw, str) or len(raw) > 32:          # no declared key is longer (4.33.0 rule)
        raise HTTPException(400, detail="That isn't a version name.")
    if raw == "__primary__":
        return raw
    if any(isinstance(v, dict) and v.get("key") and v.get("key") == raw
           for v in (getattr(artwork, "variants", None) or [])):
        return raw
    raise HTTPException(400, detail=f"This piece has no version called '{raw}'.")


@artwork_router.post("/schedule")
async def schedule_artwork(body: dict):
    """Schedule an artwork to publish to one platform at a future time.

    Body: {
        "artwork_name": "Autumn_Study",
        "platform": "ib",
        "scheduled_at": "2026-07-25T20:00:00.000Z",   // ISO 8601
        "account_id": 5,                               // optional
        "variant_key": "clean"                         // optional (spec 063): which version.
                                                       //   absent / "" = Automatic (the rating's pick),
                                                       //   "__primary__" = the original, else a key
                                                       //   declared on the piece
    }

    One row per platform, so "post Friday 8pm to these five sites" is five
    schedule calls (same as the immediate multi-platform publish fans out).
    """
    from posting.manager import get_platform_requires

    name = body.get("artwork_name")
    platform = body.get("platform")
    scheduled_at = body.get("scheduled_at")
    account_id = body.get("account_id")
    persona_id = body.get("persona_id")
    # This post only; the queue row carries it and the scheduler forwards it (4.3.0).
    description_override = (body.get("description_override") or "").strip() or None
    if not name:
        raise HTTPException(400, detail="artwork_name is required")
    if not platform:
        raise HTTPException(400, detail="platform is required")
    if not scheduled_at:
        raise HTTPException(400, detail="scheduled_at is required")
    if persona_id is not None:
        # Persona-first schedules are checked NOW, not when the queue fires:
        # a refusal at 3am with nobody watching is a silent non-post.
        from database import personas as personas_db
        conn = get_connection()
        try:
            err = personas_db.persona_account_error(conn, platform, account_id, persona_id)
        finally:
            conn.close()
        if err:
            raise HTTPException(400, detail=err)

    # Artwork must exist (load_artwork raises if it doesn't).
    try:
        artwork = artwork_reader.load_artwork(name)
    except Exception as e:
        raise HTTPException(404, detail=f"Artwork not found: {e}")
    variant_key = _scheduled_version(artwork, body.get("variant_key"))

    scheduled_str = _to_utc_sql(scheduled_at)

    conn = get_connection()
    try:
        from posting.batch import owner_mismatch
        own = owner_mismatch(conn, artwork, platform, account_id)
        if own:                     # PERSONAOWN (4.88.9): said now, not as a failure at 3am
            raise HTTPException(400, detail=own[0].upper() + own[1:] + ".")
        if not body.get("again"):   # SCHEDTWICE (4.88.8): ask before queuing it twice
            when = posting_queries.pending_post_at(conn, "artwork", name, 0, platform, account_id, variant_key)
            if when is not None:
                raise HTTPException(409, detail={"already_scheduled": [{"platform": platform,
                                                                        "scheduled_at": when}]})
        _store_comments(name, [platform], body)   # after the refusals: a refused schedule keeps the comment (BUGHUNT 3)
        queue_id = posting_queries.add_to_queue(
            conn, name, 0, platform, action="post",
            account_id=account_id,
            content_type="artwork",
            scheduled_at=scheduled_str,
            description_override=description_override,
            requires=get_platform_requires(platform),
            persona_id=persona_id,
            variant_key=variant_key,
        )
    finally:
        conn.close()

    logger.info("Scheduled artwork queue item #%d: %s on %s at %s",
                queue_id, name, platform, scheduled_str)
    return {"ok": True, "queue_id": queue_id,
            "scheduled_at": scheduled_str, "platform": platform}


@artwork_router.get("/scheduled")
def get_artwork_scheduled(name: str = Query(...)):
    """Pending queue items (scheduled or immediate) for one artwork."""
    conn = get_connection()
    try:
        items = posting_queries.get_queue(
            conn, include_completed=False, story_name=name, content_type="artwork")
    finally:
        conn.close()
    return {"ok": True, "items": items}


@artwork_router.delete("/scheduled/{queue_id}")
def cancel_artwork_scheduled(queue_id: int, name: str = Query(...)):
    """Cancel one pending item, scoped to this artwork (stops cancelling a
    stranger's queue_id by guessing the number)."""
    conn = get_connection()
    try:
        items = posting_queries.get_queue(
            conn, include_completed=False, story_name=name, content_type="artwork")
        if not any(i["queue_id"] == queue_id for i in items):
            raise HTTPException(404, detail=f"Queue item #{queue_id} not found for '{name}'")
        ok = posting_queries.cancel_queue_item(conn, queue_id)
    finally:
        conn.close()
    if not ok:
        raise HTTPException(409, detail="Item is no longer pending")
    return {"ok": True, "queue_id": queue_id}


# ── Publications + log (artwork-scoped) ───────────────────────

@artwork_router.get("/publications")
def get_artwork_publications():
    """All artwork publications, enriched with live stats from polling."""
    conn = get_connection()
    try:
        pubs = posting_queries.get_publications_with_stats(
            conn, content_type="artwork")
        return {"publications": pubs}
    finally:
        conn.close()


@artwork_router.get("/log")
def get_artwork_log(limit: int = Query(50)):
    """Artwork posting-log entries, newest first."""
    conn = get_connection()
    try:
        return {"log": posting_queries.get_posting_log(
            conn, limit=limit, content_type="artwork")}
    finally:
        conn.close()


# ── Image serving ─────────────────────────────────────────────

@artwork_router.get("/image")
def get_artwork_image(name: str = Query(...), file: str = Query(...),
                      w: int | None = Query(None)):
    """Serve an image from an artwork folder.

    Query params (not path segments) so names + nested files round-trip through
    ``encodeURIComponent``. Path-traversal guarded; only image extensions served.
    ``w`` asks for a card-sized WebP copy (``thumbs.py``) instead of the original —
    grids pass it, the viewer and posting never do.
    """
    if not name or not file:
        raise HTTPException(400, detail="name and file query params are required")
    try:
        artwork = artwork_reader.load_artwork(name)
    except FileNotFoundError:
        raise HTTPException(404, detail=f"Artwork not found: {name}")

    root = artwork.path.resolve()
    requested = (root / file).resolve()
    try:
        requested.relative_to(root)
    except ValueError:
        raise HTTPException(403, detail="Path escapes artwork directory")
    if not requested.is_file():
        raise HTTPException(404, detail="Image not found")
    if requested.suffix.lower() not in artwork_reader.IMAGE_EXTENSIONS:
        raise HTTPException(415, detail="Unsupported image type")

    if w:
        import thumbs
        small = thumbs.thumbnail(requested, w)
        if small is not None:
            return FileResponse(path=str(small), media_type="image/webp",
                                headers={"Cache-Control": "private, max-age=86400"})

    return FileResponse(
        path=str(requested),
        media_type=_IMAGE_MEDIA_TYPES.get(requested.suffix.lower(), "application/octet-stream"),
        headers={"Cache-Control": "public, max-age=3600"},
    )


# ── Settings ──────────────────────────────────────────────────

@artwork_router.get("/settings")
def get_artwork_settings():
    """Get artwork-related settings."""
    s = config.get_settings()
    return {
        "artwork_enabled": s.get("artwork_enabled", False),
        "artwork_archive_path": s.get("artwork_archive_path", ""),
        "artwork_default_platforms": s.get("artwork_default_platforms", []),
        "artwork_default_rating": s.get(
            "artwork_default_rating", s.get("posting_default_rating", "adult")),
        "artwork_fa_category": s.get("artwork_fa_category", ""),
        "artwork_fa_species": s.get("artwork_fa_species", ""),
        "artwork_fa_gender": s.get("artwork_fa_gender", ""),
        "artwork_ws_subtype": s.get("artwork_ws_subtype", ""),
        "artwork_sf_sub_type": s.get("artwork_sf_sub_type", ""),
        # Watermark on export (gap-wave-5 §1)
        "artwork_watermark_enabled": s.get("artwork_watermark_enabled", False),
        "artwork_watermark_text": s.get("artwork_watermark_text", ""),
        "artwork_watermark_position": s.get("artwork_watermark_position", "bottom-right"),
        "artwork_watermark_opacity": s.get("artwork_watermark_opacity", 0.5),
    }


@artwork_router.post("/settings")
def save_artwork_settings(body: dict):
    """Save artwork-related settings."""
    allowed_keys = {
        "artwork_enabled", "artwork_archive_path", "artwork_default_platforms",
        "artwork_default_rating", "artwork_fa_category", "artwork_fa_species",
        "artwork_fa_gender", "artwork_ws_subtype", "artwork_sf_sub_type",
        "artwork_watermark_enabled", "artwork_watermark_text",
        "artwork_watermark_position", "artwork_watermark_opacity",
    }
    art_settings = {k: v for k, v in body.items() if k in allowed_keys}
    if "artwork_archive_path" in art_settings:
        art_settings["artwork_archive_path"] = desktop_gate.folder_or_400("artwork_archive_path",
                                                                          art_settings["artwork_archive_path"])
    config.save_settings(art_settings)
    return {"status": "saved"}



# ── Desktop ⇄ server media sync (tar.gz) ──────────────────────

@artwork_router.post("/sync/upload")
async def artwork_sync_upload(file: UploadFile = File(...)):
    """Receive a .tar.gz of the artwork archive and extract it in place.

    Called by the desktop instance to push artwork (image + artwork.json) to
    the server so the server's Artwork hub stays consistent and can publish the
    server-capable platforms.
    """
    archive_path = artwork_reader.get_artwork_archive_path()
    try:
        archive_path.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise HTTPException(500, detail=f"Cannot create archive directory: {e}")

    try:
        contents = await file.read()
        def _extract():   # a whole archive: off the event loop
            with tarfile.open(fileobj=io.BytesIO(contents), mode="r:gz") as tar:
                # 3.6.0: was a substring test for "/" and ".." — which passes a
                # Windows absolute path ("C:\...", no leading slash, no dots) and
                # anything that reaches outside via a link already on disk. The
                # shared helper resolves each member against the base instead.
                mirror_core.safe_extract(tar, archive_path)
        try:
            await asyncio.to_thread(_extract)
        except mirror_core.MirrorSecurityError as e:
            raise HTTPException(400, detail=str(e))
        art_dirs = [d for d in archive_path.iterdir()
                    if d.is_dir() and not d.name.startswith(".")]
        return {
            "status": "synced",
            "archive_path": str(archive_path),
            "artworks": len(art_dirs),
            "bytes_received": len(contents),
        }
    except tarfile.TarError as e:
        raise HTTPException(400, detail=f"Invalid tar.gz archive: {e}")
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Artwork sync upload failed: %s", e, exc_info=True)
        raise HTTPException(500, detail=str(e))


@artwork_router.post("/sync/push")
async def artwork_sync_push(body: dict):
    """Push the local artwork archive to a remote PawPoller server.

    Body: {"artwork_name": "Autumn_Study"}   // optional, one artwork only

    4.46.1 (release review, High — the twin of SYNCPUSH, 4.45.4): the server and key come from
    settings ONLY, and the name must be one folder directly inside the archive. The body used to
    name the server (the stored key went wherever it said) and the name wasn't confined, so
    "../.." packed and sent any folder on the machine.
    """
    import httpx as _httpx

    settings = config.get_settings()
    server_url = settings.get("posting_server_url", "")
    api_key = settings.get("posting_server_api_key", "")
    if not server_url:
        raise HTTPException(400, detail="No server URL configured (posting_server_url).")
    ok, why = config.is_trusted_transport(server_url)    # SEC4889: checked where the key is sent
    if not ok:
        raise HTTPException(400, detail=f"Server URL: {why}")

    archive_path = artwork_reader.get_artwork_archive_path()
    if not archive_path.is_dir():
        raise HTTPException(404, detail=f"Local artwork archive not found at {archive_path}")

    art_filter = body.get("artwork_name")
    try:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            if art_filter:
                if not isinstance(art_filter, str):
                    raise HTTPException(400, detail="Invalid artwork name")
                art_path = archive_path / art_filter
                if art_path.name != art_filter or art_path.resolve().parent != archive_path.resolve():
                    raise HTTPException(400, detail="Invalid artwork name")
                if not art_path.is_dir():
                    raise HTTPException(404, detail=f"Artwork not found: {art_filter}")
                tar.add(str(art_path), arcname=art_filter)
            else:
                for entry in sorted(archive_path.iterdir()):
                    if entry.is_dir() and not entry.name.startswith("."):
                        tar.add(str(entry), arcname=entry.name)
        buf.seek(0)
        tar_bytes = buf.getvalue()

        headers = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        async with _httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.post(
                f"{server_url.rstrip('/')}/api/artwork/sync/upload",
                files={"file": ("artwork-archive.tar.gz", tar_bytes, "application/gzip")},
                headers=headers,
            )
        if resp.status_code != 200:
            raise HTTPException(502, detail=f"Remote server returned {resp.status_code}: {resp.text[:200]}")
        result = resp.json()
        result["bytes_sent"] = len(tar_bytes)
        result["synced_from"] = str(archive_path)
        if art_filter:
            result["artwork_filter"] = art_filter
        return result
    except _httpx.HTTPError as e:
        raise HTTPException(502, detail=f"Failed to reach remote server: {e}")
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Artwork sync push failed: %s", e, exc_info=True)
        raise HTTPException(500, detail=str(e))
