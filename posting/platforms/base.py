"""Abstract base class for platform posting implementations.

Each platform poster wraps the existing PawPoller client (e.g. InkbunnyClient,
BskyClient) and adds upload/edit/replace methods. The base class enforces a
consistent interface so the PostingManager can treat all platforms the same.
"""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)


@contextmanager
def naming_chapter(index: int):
    """UPDATEFAIL: a chapter step that fails stops the update and says which chapter."""
    try:
        yield
    except Exception as e:
        raise RuntimeError(f"Chapter {index} didn't update: {e}") from e


@dataclass
class PostResult:
    """Result of a posting operation (upload, edit, or file replace)."""
    success: bool
    external_id: str = ""
    external_url: str = ""
    error: str | None = None
    duration_seconds: float = 0.0
    # 4.60.0 (spec 024): done as far as PawPoller can, but the owner must finish it on the site — e.g.
    # Tumblr kept a Mature post as a draft because the label didn't stick. Used with success=True; the
    # manager shows it amber on the result row and in the bell, and records the publication as 'draft'.
    needs_attention: str = ""
    # 055: the site said OK but gave back no id and no link, so the upload may or may not exist.
    # Always with success=False; never retried (a retry could post twice). SEC489 (2): also a first post that is up
    # without every chapter (`partly_posted`), with its id and link kept.
    unconfirmed: bool = False
    # 055: per-site extras for the result row, e.g. "tags_left_out": [{"tag", "rule"}].
    extra: dict = field(default_factory=dict)


def partly_posted(site: str, missing: list[int] | None = None, drafts: int = 0) -> str:
    """SEC489 (2), the operator 9 Dec: the error for a first post that went up without all of it. The result is failed
    and unconfirmed (never retried: a retry posts a second copy), and keeps the work's link."""
    if missing:
        names = (f"chapter {missing[0]}" if len(missing) == 1 else
                 "chapters " + ", ".join(map(str, missing[:-1])) + f" and {missing[-1]}")
        gap = f"{names} didn't go up"
    else:
        gap = (f"{drafts} chapter{'s are' if drafts != 1 else ' is'} still a draft there" if drafts
               else "some chapters may still be drafts there")
    return f"Failed, partly posted: {site} has the work, but {gap}. Its link is kept, so check it on {site}."


# STORYRATING / AO3RATING (spec 066 R19): every rating word a story can carry, in three levels. Not Rated and
# anything unknown count as adult: a post may be rated too high, never too low.
_GENERAL_WORDS = frozenset({"general", "general audiences", "g", "safe", "sfw", "clean"})
_MATURE_WORDS = frozenset({"teen", "teen and up audiences", "t", "mature", "m", "questionable", "q"})


def effective_rating(word: str | None) -> str:
    """``general`` / ``mature`` / ``adult`` for any rating word. Unknown, empty and Not Rated → ``adult``."""
    w = (word or "").strip().lower()
    if w in _GENERAL_WORDS:
        return "general"
    if w in _MATURE_WORDS:
        return "mature"
    return "adult"


@dataclass
class StoryUploadPackage:
    """Everything needed to post one chapter/story to one platform."""
    story_name: str
    chapter_index: int              # 0 = full story, 1+ = chapter number
    chapter_title: str
    platform: str                   # 'ib', 'fa', 'ws', 'sf', 'bsky'
    title: str
    description: str
    tags: list[str] = field(default_factory=list)
    rating: str = ""                # Platform-specific rating value
    file_path: str | None = None    # Absolute path to format file
    file_type: str = ""             # 'bbcode', 'pdf', 'html', 'text'
    word_count: int = 0
    thumbnail_path: str | None = None
    extra: dict = field(default_factory=dict)
    # 4.18.0 (MEDIATYPES): the primary's kind ('' for a story) and what the browser measured, so a
    # poster can check a site's duration / size cap without decoding. The poster image of a
    # video / audio piece travels as thumbnail_path, exactly like a story's cover.
    media_kind: str = ""
    duration_s: float | None = None
    width: int = 0
    height: int = 0
    # Spec 084: Patreon's resolved files ({piece_dir, pictures: [(path, rating)], cover: (path, rating) | None,
    # files: [path], problems: [sentence]}). Set only by the readers (posting/pat_choices.py), never from `extra`,
    # so a value saved on a piece can't become a path the poster uploads.
    pat_files: dict = field(default_factory=dict)
    # Spec 087: marks on the piece itself, set only by the readers (never from `extra`, a per-send option or a
    # default). needs_rating: no rating could be learned at import, so nothing may send this piece until the person
    # rates it. pat_pick_needed: its Patreon audience couldn't be matched, so Patreon waits for one saved on it.
    needs_rating: bool = False
    pat_pick_needed: bool = False
    # The work itself has no rating, so `rating` says adult: a refusal says that, not "rated adult".
    unrated: bool = False
    # LOSTANSWER: the site's own id for this post, from a try that got one and didn't finish. Set only by the manager,
    # for a poster with `carries_on`: it finishes that one and never sends the file again.
    begun: str = ""


# Spec 087: said by every send, announce and merge of a piece marked "Needs rating". One constant: the manager's
# no-retry list and the tests import it.
NEEDS_RATING = "Rate this piece first: it has no rating yet."
PAT_PICK_NEEDED = "Pick who sees this on Patreon first."


# The three-step rating ladder every poster maps its own vocabulary onto (4.21.0). The
# words are the app's canonical ratings; the aliases are what packages have carried
# historically (each poster's _rating_to_* accepts the same set).
RATING_WORD = ("general", "mature", "adult")
_RATING_ALIASES = {
    # SEC084 (1), the operator 9 Dec: no rating counts as adult (as AO3's `effective_rating` already did), and `e` is
    # e621's explicit, so neither is an alias for general any more.
    "general": 0, "safe": 0, "sfw": 0, "g": 0, "s": 0, "everyone": 0,
    "mature": 1, "questionable": 1, "m": 1, "q": 1, "teen": 1, "t": 1,
    "adult": 2, "explicit": 2, "nsfw": 2, "x": 2, "a": 2, "porn": 2,
}


def rating_rank(rating: str | None) -> int:
    """0 general · 1 mature · 2 adult; an unknown word is treated as adult (never leaks
    something explicit onto an SFW site by mislabelling)."""
    key = str(rating or "").strip().lower()
    if key in _RATING_ALIASES:
        return _RATING_ALIASES[key]
    return 2


class PlatformPoster(ABC):
    """Base class for all platform posting implementations."""

    platform_id: str = ""
    platform_name: str = ""
    supports_edit: bool = False
    # Whether ``edit()`` can push ARTWORK metadata, not only story/literature.
    #
    # Split out from `supports_edit` because DeviantArt's edit is literature
    # ONLY: its API exposes `deviation/literature/update/{id}` and nothing
    # equivalent for an image deviation. `supports_edit = True` was therefore
    # true of stories and quietly wrong for every artwork sync — `edit()` fell
    # through to the literature path and tried to read a JPEG as UTF-8 text.
    #
    # Default True: for every other editable poster the same call carries both
    # content types. `manager.update_artwork` checks this and reports a False
    # as skipped/post-only rather than attempting an edit that cannot work —
    # which matters because a failed edit records `status='failed'` against a
    # live, correctly-posted submission.
    supports_artwork_edit: bool = True
    supports_file_replace: bool = False
    min_post_interval: int = 5      # Seconds between consecutive posts
    max_file_size: int = 0          # Bytes (0 = no limit)
    accepted_file_types: list[str] = []
    # 4.18.0: what this site takes per media kind — {'image': [...], 'video': [...], 'audio': [...]}.
    # Derived from accepted_file_types unless the poster declares it. Read by media_refusal()
    # (the manager's pre-network gate) and by GET /api/platforms/media (the pickers grey out).
    accepted_media: dict | None = None
    # 4.21.0 (MEDIAPLATS §2): the highest rating this site takes — "general", "mature" or
    # "adult". A piece rated above it is refused by rating_refusal() before the network and
    # greyed in the pickers with the reason, which is what makes an SFW-only site (YouTube,
    # SoundCloud) honest rather than hidden. Every art site takes adult work, so the default
    # changes nothing for the existing posters.
    max_rating: str = "adult"
    # 4.60.0 (spec 024): per-kind size caps, e.g. {"image": 20 MB, "gif": 10 MB, "video": …}. A "gif" key
    # applies to .gif before "image" does. Served by GET /api/platforms/media so the publish dialog greys
    # the site out before upload. Empty = no per-kind cap (max_file_size still applies).
    max_bytes_by_kind: dict = {}
    # "any", "desktop", or "server" — which instance may execute this platform's
    # posts. The scheduler filters on it in SQL (posting_queries.get_pending_queue),
    # and manager re-queues a job with requires='desktop' when the server can't do
    # it, so a wrong value here doesn't just misroute — it can strand work in the
    # queue forever. Default "any" is inherited SILENTLY, so an override is a
    # deliberate statement that a platform is unreachable from the other side,
    # NOT merely slower or flakier there.
    #
    # ⚠ **No platform declares "desktop" any more (3.26.0).** FurAffinity was
    # the last, on the grounds that its "datacenter-IP block is absolute (even
    # /controls/ pages come back as an empty shell with valid cookies)". That
    # empty shell was the LOGGED-OUT shell — an expired session, not an IP block
    # — and a server-side FA post has since completed in full (view/66103446).
    #
    # ⚠ Before setting this to "desktop" again, note it does TWO jobs, and the
    # second is easy to miss: besides the manager's post-failure handoff, it is
    # the value stamped into `posting_queue.requires` when a job is SCHEDULED,
    # and the scheduler filters on that in SQL. So "desktop" does not mean "try
    # the server, fall back" for scheduled work — it means the server never
    # looks at the job at all. That stranded twelve FA jobs, one for a month.
    # Platforms that are *sometimes* blocked from a datacenter IP — AO3,
    # SoFurry, DeviantArt — stay "any" and route through the CF Worker proxy
    # instead (polling/cf_proxy.py).
    requires_mode: str = "any"
    # Which account to post as. Set by manager._get_poster; None = the
    # platform's default account. Account-aware posters (IB, FA) read it in
    # _ensure_client to authenticate as the right account.
    account_id: int | None = None

    def _resolve_creds(self, platform: str, settings: dict | None = None) -> dict:
        """Return this poster's account's credentials, keyed by canonical field.

        Resolves ``self.account_id`` (set by manager._get_poster; None → the
        platform's default account) to its credential set via
        ``config.resolve_account_credentials``. Posters call this in
        ``_ensure_client`` instead of reading flat ``settings.get(...)`` so they
        authenticate as the selected account.
        """
        import config
        from database.db import get_connection
        from database import accounts as _accts
        conn = get_connection()
        try:
            acct_id = self.account_id
            if acct_id is None:
                acct_id = _accts.get_default_account_id(conn, platform, create=True)
                self.account_id = acct_id
            acct = _accts.get_account(conn, acct_id)
            is_default = bool(acct["is_default"]) if acct else True
        finally:
            conn.close()
        return config.resolve_account_credentials(platform, acct_id, is_default, settings)

    def _save_creds(self, platform: str, values: dict[str, str], was: dict[str, str] | None = None) -> bool:
        """Persist credential fields for THIS poster's account.

        The write-side mirror of :meth:`_resolve_creds`, and the only correct
        way for a poster to store a rotated OAuth token.

        Refresh tokens are single-use. The call that hands back an access token
        also consumes the refresh token it was given and issues a replacement,
        so *where that replacement is written* decides whether the account can
        ever authenticate again. It has to go back to the key it was read from:
        the default account's bare ``da_refresh_token``, or another account's
        ``acct_<id>_da_refresh_token``.

        Writing the bare key unconditionally is not a cosmetic slip — it kills
        BOTH accounts at once. The non-default account's own key keeps the
        now-consumed token, so it can never refresh again; the default
        account's key is overwritten with a token belonging to a *different*
        OAuth application, so it either fails to refresh or, while the stolen
        token is briefly alive, authenticates as the other account and posts
        into ITS gallery. Both DeviantArt accounts died exactly this way on
        2026-08-19, and publication 173 — recorded against account 7 — landed
        in account 27's gallery on the way down.

        *was*: the field(s) as this poster read them. A sign-in saved since then wins: nothing is written, and the
        answer is False.
        """
        if not values:
            return False
        import config
        from database.db import get_connection
        from database import accounts as _accts
        conn = get_connection()
        try:
            acct_id = self.account_id
            if acct_id is None:
                acct_id = _accts.get_default_account_id(conn, platform, create=True)
                assert acct_id is not None      # create=True: there is always one
                self.account_id = acct_id
            acct = _accts.get_account(conn, acct_id)
            is_default = bool(acct["is_default"]) if acct else True
        finally:
            conn.close()
        if not config.save_settings({
            config.account_setting_key(acct_id, field, is_default): value
            for field, value in values.items()
        }, renewed=True, expect={config.account_setting_key(acct_id, f, is_default): v for f, v in (was or {}).items()}):
            logger.info("%s: a newer sign-in was saved meanwhile, so the renewed one was not stored (account %s)",
                        platform, acct_id)
            return False
        self._push_rotated_creds(platform)
        return True

    @staticmethod
    def _push_rotated_creds(platform: str) -> None:
        """Send a just-rotated credential to the paired server (4.34.1, DATOKENROTSYNC).

        The same defect class as the incident above — *a rotated secret not written back
        to where it was read from* — but across MACHINES rather than across accounts, so
        writing the right local key does not reach it.

        Refresh tokens are single-use and DA's `requires_mode` is `"any"`, so either
        install may post. Settings auto-sync is **pull-only**: the desktop pulls every
        five minutes and `push_now()` is a manual button. So a desktop post rotated the
        token locally, the server never learned, and the server's copy was a spent token
        — dead. Worse, the next pull then overwrote the desktop's fresh one with the
        server's spent one, killing the account on both machines from one post.

        Pushing here closes both halves: the server gets the live token, so the next pull
        hands back what the desktop already has instead of clobbering it.

        Deliberately best-effort and off-thread. A credential has ALREADY been saved
        locally by the time this runs, so the post must not fail, stall or roll back
        because a server was unreachable — `push_now()` does synchronous HTTP and this
        is called from an async posting path. It self-gates: unpaired installs (and the
        server itself) have no sync target and it returns immediately.
        """
        def _go():
            try:
                import auto_sync
                n = auto_sync.push_now()
                if n >= 0:
                    logger.info("%s: pushed the rotated credential to the paired "
                                "server (%d key(s) merged)", platform, n)
            except Exception as e:                 # never break a post over this
                logger.warning("%s: could not push the rotated credential to the "
                               "paired server — it still has the spent one and will "
                               "need re-authorising there: %s", platform, e)

        import threading
        threading.Thread(target=_go, daemon=True,
                         name=f"cred-push-{platform}").start()

    @abstractmethod
    async def post(self, package: StoryUploadPackage) -> PostResult:
        """Upload a new submission to the platform."""
        ...

    @abstractmethod
    async def edit(self, external_id: str, package: StoryUploadPackage) -> PostResult:
        """Edit metadata on an existing submission."""
        ...

    @abstractmethod
    async def replace_file(self, external_id: str, file_path: str) -> PostResult:
        """Replace the file on an existing submission."""
        ...

    async def probe_exists(self, external_id: str) -> bool | None:
        """Check whether a previously-posted submission still exists on the platform.

        Returns:
            True  — confirmed still present
            False — confirmed deleted / missing
            None  — probe not implemented for this platform, caller should
                    not draw conclusions from the result
        """
        return None

    async def probe_draft_state(self, external_id: str) -> bool | None:
        """Check whether a previously-posted submission is sitting as a draft.

        "Draft" semantics vary by platform: FA has no real drafts, so its
        implementation reads the Scraps flag (hidden from gallery/browse/
        search but still on the profile + visible to watchers). IB exposes
        an explicit visibility/hold state. SF flags works as published or
        unpublished. AO3/SQW have a `posted: false` state.

        Returns:
            True  — confirmed draft / not publicly listed
            False — confirmed live / publicly listed
            None  — probe not implemented for this platform
        """
        return None

    def media_accepts(self) -> dict:
        from posting import media_kinds
        return self.accepted_media or media_kinds.accepted_from_types(self.accepted_file_types)

    def media_refusal(self, package: StoryUploadPackage) -> str | None:
        """One sentence when this site does not take the package's media kind / extension, else
        None. Stories (media_kind '') are never refused here. Checked by the manager BEFORE
        validate() and before any network call (4.18.0)."""
        from posting import media_kinds
        kind = (package.media_kind or "").lower()
        if not kind or not package.file_path:
            return None
        accepts = self.media_accepts()
        ok = {str(t).lower() for t in accepts.get(kind, [])}
        if (package.file_type or "").lower() in ok:
            return None
        return media_kinds.refusal(self.platform_name or self.platform_id, accepts, kind, (package.file_type or "").lower())

    def rating_refusal(self, package: StoryUploadPackage) -> str | None:
        """One sentence when the package's rating is above what this site takes (4.21.0),
        else None. Checked by the manager beside media_refusal(), before any network call."""
        have = rating_rank(package.rating)
        allowed = rating_rank(self.max_rating)
        if have <= allowed:
            return None
        if package.unrated or not str(package.rating or "").strip():     # SEC084 (1): say why, not "rated adult"
            return (f"{self.platform_name or self.platform_id} takes work up to {RATING_WORD[allowed]}, and this has no "
                    f"rating yet, so it counts as adult. Rate it first.")
        return (f"{self.platform_name or self.platform_id} doesn't take {RATING_WORD[have]} work — "
                f"this piece is rated {RATING_WORD[have]}; it takes work up to {RATING_WORD[allowed]}.")

    def refusal(self, package: StoryUploadPackage) -> str | None:
        """The pre-network gate the manager runs (4.21.0): the under-18 lock (LEGALPAGES, 4.58.0),
        else the media-kind refusal, else the rating refusal, else None."""
        import age_gate
        if package.needs_rating:            # spec 087: before anything else, whatever rating this send carries
            return NEEDS_RATING
        return (age_gate.refusal(self.platform_id, package.rating,
                                 site_name=self.platform_name or self.platform_id)
                or self.media_refusal(package) or self.rating_refusal(package))

    def validate(self, package: StoryUploadPackage) -> list[str]:
        """Validate a package before posting. Returns list of errors (empty = OK)."""
        errors = []
        refusal = self.media_refusal(package) or self.rating_refusal(package)
        if refusal:
            errors.append(refusal)
        if not package.title:
            errors.append("Title is required")
        if not package.tags:
            errors.append("At least one tag is required")
        if package.file_path:
            import os
            if not os.path.isfile(package.file_path):
                errors.append(f"File not found: {package.file_path}")
            elif self.max_file_size > 0:
                size = os.path.getsize(package.file_path)
                if size > self.max_file_size:
                    errors.append(
                        f"File too large: {size / 1024 / 1024:.1f}MB "
                        f"(max {self.max_file_size / 1024 / 1024:.1f}MB)"
                    )
        return errors

    async def _rate_limit(self) -> None:
        """Sleep for the platform's minimum post interval."""
        import asyncio
        await asyncio.sleep(self.min_post_interval)

    @staticmethod
    def _start_timer() -> float:
        """Start a timer. Call _elapsed(start) to get seconds elapsed."""
        return time.monotonic()

    # LOSTANSWER: makes a post in two requests, and can carry on from the first one's id (`package.begun`).
    carries_on = False

    def _cant_finish(self, why: Exception, start: float) -> PostResult:
        """The site won't finish the post it holds. It may be up already, so nothing is sent again until a person looked."""
        return PostResult(success=False, unconfirmed=True, extra={"forget": True}, duration_seconds=self._elapsed(start),
                          error=f"{self.platform_name} wouldn't finish the post an earlier try began ({why}). It may be there "
                                f"already. Look on {self.platform_name} before you post it again.")

    @staticmethod
    def _elapsed(start: float) -> float:
        """Return seconds elapsed since _start_timer()."""
        return time.monotonic() - start
