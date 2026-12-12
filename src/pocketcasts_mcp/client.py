"""Pocket Casts client used by the MCP server.

Thin wrapper over api-pocketcasts that adds token refresh, retry on 401,
podcast-title lookup, and plain-dict results for the MCP layer.
"""

from __future__ import annotations

import difflib
import logging
import time
from collections.abc import Callable
from typing import Any, TypeVar

import httpx
from api_pocketcasts import exceptions as pc_exceptions
from api_pocketcasts.endpoints import (
    podcasts as pc_podcasts,
    user_episodes as pc_user_episodes,
)

from pocketcasts_mcp import auth

log = logging.getLogger(__name__)
T = TypeVar("T")

API = "https://api.pocketcasts.com"
# The web player's request shape; returns the ordered list format.
UP_NEXT_LIST_PAYLOAD = {"version": 2, "model": "webplayer"}
QUEUE_FIELDS = ("uuid", "title", "url", "podcast", "published")
# A podcast lookup that misses or only fuzzily matches the cached titles
# refetches the subscription list, but at most once per this many seconds
# since the last fetch or refetch attempt (#14).
TITLES_REFETCH_MIN_INTERVAL_SECONDS = 5.0
# Before #14, a lookup refetched only once the cache was this many seconds
# old. resolve_podcast no longer reads it; tests still move their fake clock
# by it to force a refetch.
TITLES_TTL_SECONDS = 60.0
# A name shorter than this is not matched as a substring of a title, since
# one or two letters occur in almost every title.
MIN_SUBSTRING_CHARS = 3


def _post(token: str, path: str, payload: dict[str, Any]) -> dict[str, Any]:
    """POST to api.pocketcasts.com and return the JSON body as a plain dict.

    Used for the up_next endpoints instead of the library's typed wrappers,
    which reject fields Pocket Casts has since added (e.g. alternateEnclosures).
    Raises httpx.HTTPStatusError on 401 so _attempt can refresh and retry.
    """
    r = httpx.post(
        f"{API}{path}",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
        timeout=15,
    )
    r.raise_for_status()
    try:
        data = r.json()
    except ValueError as e:
        raise PocketCastsError(
            f"Non-JSON reply from {path}: {r.text[:200]}"
        ) from e
    if not isinstance(data, dict):
        raise PocketCastsError(
            f"Unexpected reply shape from {path}: {str(data)[:200]}"
        )
    return data


def _up_next_post(
    token: str, path: str, payload: dict[str, Any]
) -> dict[str, Any]:
    """POSTs to an up_next endpoint; returns the reply in the list shape.

    A legacy reply (an order list plus episodes keyed by uuid) is converted
    to the ordered episodes list that _queue_rows reads.
    """
    data = _post(token, path, payload)
    episodes = data.get("episodes")
    if "order" in data and isinstance(episodes, dict):
        data = {
            "serverModified": data.get("serverModified"),
            "episodes": [
                {"uuid": u, **(episodes.get(u) or {})}
                for u in data["order"] or []
            ],
        }
    return data


def _user_episode(token: str, episode_uuid: str) -> dict[str, Any]:
    """POST /user/episode; raises PocketCastsError if the episode is unknown."""
    try:
        return _post(token, "/user/episode", {"uuid": episode_uuid})
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            raise PocketCastsError(
                f"Episode {episode_uuid} not found (404)."
            ) from e
        raise


def _queued_uuids(data: dict[str, Any]) -> list[str]:
    """Returns the uuids of a normalised up_next reply in play order."""
    episodes = data.get("episodes")
    return [str(e.get("uuid")) for e in episodes or [] if isinstance(e, dict)]


def _best_title_matches(
    podcast: str, titles: dict[str, str]
) -> tuple[float, list[tuple[str, str]]]:
    """Returns the best score and every (uuid, title) that reaches it."""
    needle = podcast.lower().strip()
    best = 0.0
    matches: list[tuple[str, str]] = []
    for uuid, title in titles.items():
        t = (title or "").lower()
        score = (
            1.0
            if needle == t
            else (
                0.95
                if len(needle) >= MIN_SUBSTRING_CHARS and needle in t
                else difflib.SequenceMatcher(None, needle, t).ratio()
            )
        )
        if not matches or score > best:
            best, matches = score, [(uuid, title)]
        elif score == best:
            matches.append((uuid, title))
    return best, matches


class PocketCastsError(RuntimeError):
    """Readable error for the MCP layer."""


class _AuthFailureError(Exception):
    """Internal: the access token was rejected; caller may refresh and retry."""

    def __init__(self, message: str, token: str) -> None:
        super().__init__(message)
        self.token = token


class PocketCasts:
    """Reads and edits one account's Up Next queue and subscriptions.

    Every call goes through _call, which supplies a fresh access token and
    retries once after a refresh when Pocket Casts rejects it. Errors reach
    the caller as PocketCastsError with a readable message.
    """

    def __init__(self) -> None:
        self._tokens = auth.TokenManager()
        self._podcast_titles: dict[str, str] | None = None
        self._titles_fetched_at = float("-inf")
        self._titles_refetch_tried_at = float("-inf")

    # -- plumbing -----------------------------------------------------------

    def _call(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        """Call fn(access_token, ...) and retry once after refreshing on 401.

        The library is inconsistent: the up_next endpoints raise
        PocketCastsAuthError on 401, but user/episode and the user lists raise
        a bare httpx error, and podcast/full wraps everything as a response
        error. Normalise all of them.
        """
        try:
            return self._attempt(fn, *args, **kwargs)
        except _AuthFailureError as first:
            log.info("access token rejected (%s); refreshing once", first)
            self._tokens.invalidate(first.token)
            try:
                return self._attempt(fn, *args, **kwargs)
            except _AuthFailureError as e:
                raise PocketCastsError(
                    "Pocket Casts rejected the session even after a refresh "
                    f"({e}). Run `pocketcasts-mcp-auth` to log in again."
                ) from e

    def _attempt(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        try:
            token = self._tokens.access_token
        except (auth.NotLoggedIn, auth.RefreshUnavailableError) as e:
            raise PocketCastsError(str(e)) from e
        try:
            return fn(token, *args, **kwargs)
        except pc_exceptions.PocketCastsAuthError as e:
            # get_subscribed_podcasts wraps every HTTP status in this type.
            status = (getattr(e, "details", None) or {}).get("status_code")
            if status is None or status == 401:
                raise _AuthFailureError(auth.brief_error(e), token) from e
            response = str(e.details.get("response") or "")
            raise PocketCastsError(
                f"Pocket Casts HTTP {status}: {response[:200]}"
            ) from e
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 401:
                raise _AuthFailureError("HTTP 401", token) from e
            raise PocketCastsError(
                f"Pocket Casts HTTP {e.response.status_code}: "
                f"{e.response.text[:200]}"
            ) from e
        except httpx.HTTPError as e:
            raise PocketCastsError(
                f"Network error talking to Pocket Casts: {e}"
            ) from e
        except pc_exceptions.PocketCastsAPIError as e:
            details = getattr(e, "details", None) or {}
            if details.get("status_code") == 401:
                raise _AuthFailureError(auth.brief_error(e), token) from e
            raise PocketCastsError(
                f"Pocket Casts API error: {auth.brief_error(e)}"
            ) from e

    def podcast_titles(self, refresh: bool = False) -> dict[str, str]:
        """Returns subscribed podcast titles by uuid, cached after first use.

        Args:
            refresh: Fetch the subscription list again even if cached.

        Returns:
            A dict mapping podcast uuid to title.
        """
        titles = self._podcast_titles
        if titles is None or refresh:
            listing = self._call(pc_podcasts.get_subscribed_podcasts)
            titles = self._store_titles(listing.podcasts)
        return titles

    def _store_titles(self, podcasts: list[Any]) -> dict[str, str]:
        """Replaces the title cache with a new dict and returns that dict."""
        titles = {p.uuid: p.title for p in podcasts}
        self._podcast_titles = titles
        self._titles_fetched_at = time.monotonic()
        return titles

    # -- reads --------------------------------------------------------------

    def subscriptions(
        self, query: str | None = None, limit: int = 50
    ) -> dict[str, Any]:
        """Lists subscribed podcasts, newest release first.

        Also refreshes the podcast-title cache.

        Args:
            query: Case-insensitive substring of the title or author; None
                or empty keeps every podcast.
            limit: Maximum number of rows returned.

        Returns:
            A dict with total_matching, returned and the podcasts rows.
        """
        listing = self._call(pc_podcasts.get_subscribed_podcasts)
        self._store_titles(listing.podcasts)
        rows = [
            {
                "uuid": p.uuid,
                "title": p.title,
                "author": p.author,
                "last_episode_published": p.lastEpisodePublished,
            }
            for p in listing.podcasts
        ]
        if query:
            q = query.lower()
            rows = [
                r
                for r in rows
                if q in (r["title"] or "").lower()
                or q in (r["author"] or "").lower()
            ]
        rows.sort(key=lambda r: r["last_episode_published"] or "", reverse=True)
        total = len(rows)
        rows = rows[:limit]
        return {
            "total_matching": total,
            "returned": len(rows),
            "podcasts": rows,
        }

    def resolve_podcast(self, podcast: str) -> tuple[str, str]:
        """Accept a podcast uuid or a (fuzzy) title; return (uuid, title).

        A title cache filled by an earlier call may predate a new
        subscription, so anything short of a uuid or exact-title hit in it
        is looked up once more in a freshly fetched list. The list is
        fetched at most once per TITLES_REFETCH_MIN_INTERVAL_SECONDS, counting
        from the last fetch or refetch attempt, so a lookup inside that
        interval uses the cache. If the refetch fails, a good enough match
        in the cache is used instead.

        Args:
            podcast: A subscribed podcast's uuid, or its title or part of it.

        Returns:
            The podcast's (uuid, title).

        Raises:
            PocketCastsError: The name is blank, no subscribed podcast
                matches well enough, or several tie for the best match.
        """
        if not podcast.strip():
            raise PocketCastsError(
                "The podcast name is empty. Pass a subscribed podcast's "
                "title or uuid."
            )
        titles = self.podcast_titles()
        if podcast in titles:
            return podcast, titles[podcast]
        score, matches = _best_title_matches(podcast, titles)
        now = time.monotonic()
        last = max(self._titles_fetched_at, self._titles_refetch_tried_at)
        due = now - last >= TITLES_REFETCH_MIN_INTERVAL_SECONDS
        if due and score < 1.0:
            # Counted before the call, so a failing list is not retried on
            # every lookup.
            self._titles_refetch_tried_at = now
            try:
                titles = self.podcast_titles(refresh=True)
            except PocketCastsError as e:
                if score < 0.6:
                    raise
                log.warning(
                    "refetching subscriptions failed (%s); using cache", e
                )
            else:
                if podcast in titles:
                    return podcast, titles[podcast]
                score, matches = _best_title_matches(podcast, titles)
        if not matches or score < 0.6:
            raise PocketCastsError(
                f"No subscribed podcast matches {podcast!r}. Use "
                "list_subscriptions to see titles, or pass the podcast uuid."
            )
        if len(matches) > 1:
            candidates = "; ".join(f"{t!r} ({u})" for u, t in matches)
            raise PocketCastsError(
                f"{podcast!r} matches more than one subscribed podcast: "
                f"{candidates}. Pass the podcast uuid."
            )
        return matches[0]

    def episodes(self, podcast: str, limit: int = 20) -> dict[str, Any]:
        """Lists a subscribed podcast's episodes, newest first.

        Args:
            podcast: Podcast uuid or title, resolved by resolve_podcast.
            limit: Maximum number of episodes returned.

        Returns:
            A dict with the podcast's uuid, title, episode_count and the
            episodes rows.
        """
        uuid, title = self.resolve_podcast(podcast)
        full = self._call(
            lambda tok, u: pc_podcasts.get_podcast_full(u, access_token=tok),
            uuid,
        )
        eps = full.episodes or []
        eps = sorted(eps, key=lambda e: e.get("published") or "", reverse=True)[
            :limit
        ]
        return {
            "podcast_uuid": uuid,
            "podcast_title": title,
            "episode_count": full.episode_count,
            "episodes": [
                {
                    "uuid": e.get("uuid"),
                    "title": e.get("title"),
                    "published": e.get("published"),
                    "duration_seconds": e.get("duration"),
                    "type": e.get("type"),
                }
                for e in eps
            ],
        }

    def _user_list(self, endpoint: str, limit: int) -> list[dict[str, Any]]:
        listing = self._call(pc_user_episodes.fetch_user_episode_list, endpoint)
        return [
            {
                "uuid": e.uuid,
                "title": e.title,
                "podcast_uuid": e.podcast_uuid,
                "podcast_title": e.podcast_title,
                "published": e.published,
                "duration_seconds": e.duration,
                "played_up_to_seconds": e.played_up_to,
            }
            for e in listing.episodes[:limit]
        ]

    def new_releases(self, limit: int = 20) -> list[dict[str, Any]]:
        """Lists episodes in the New Releases filter.

        Args:
            limit: Maximum number of episodes returned.

        Returns:
            One row per episode.
        """
        return self._user_list("/user/new_releases", limit)

    def in_progress(self, limit: int = 20) -> list[dict[str, Any]]:
        """Lists partly played episodes.

        Args:
            limit: Maximum number of episodes returned.

        Returns:
            One row per episode.
        """
        return self._user_list("/user/in_progress", limit)

    def _queue_rows(
        self, data: dict[str, Any], titles: dict[str, str] | None = None
    ) -> list[dict[str, Any]]:
        if titles is None:
            titles = self.podcast_titles()
        sync = {
            str(x.get("uuid")): x
            for x in data.get("episodeSync") or []
            if isinstance(x, dict)
        }
        rows = []
        for i, ep in enumerate(data.get("episodes") or [], start=1):
            if not isinstance(ep, dict):
                continue
            s = sync.get(str(ep.get("uuid")), {})
            rows.append(
                {
                    "position": i,
                    "uuid": ep.get("uuid"),
                    "title": ep.get("title"),
                    "podcast_uuid": ep.get("podcast"),
                    "podcast_title": titles.get(str(ep.get("podcast"))),
                    "published": ep.get("published"),
                    "played_up_to_seconds": s.get("playedUpTo"),
                    "duration_seconds": s.get("duration"),
                }
            )
        return rows

    def _queue_result(
        self, data: dict[str, Any], **extra: Any
    ) -> dict[str, Any]:
        """Builds a tool result from an up_next reply.

        Titles are decoration: a failed fetch must not fail a write that
        was already applied. The result then has null titles and a warning
        key saying why.

        Args:
            data: The up_next reply.
            **extra: Tool-specific keys, such as added or removed.
        """
        warning = None
        try:
            titles = self.podcast_titles()
        except PocketCastsError as e:
            log.warning("fetching podcast titles failed: %s", e)
            titles = {}
            warning = (
                f"Podcast titles could not be fetched ({e}), so "
                "podcast_title is null. The queue itself is current."
            )
        rows = self._queue_rows(data, titles)
        result = {
            **extra,
            "count": len(rows),
            "server_modified": data.get("serverModified"),
            "episodes": rows,
        }
        if warning:
            result["warning"] = warning
        return result

    def _unread_result(
        self, note: str, error: PocketCastsError, **extra: Any
    ) -> dict[str, Any]:
        """Result for a sent write when the queue could not be read after.

        Args:
            note: What is known about the write, for the warning.
            error: The failed read, quoted in the warning.
            **extra: Tool-specific keys, as for _queue_result.
        """
        return {
            **extra,
            "count": None,
            "server_modified": None,
            "episodes": None,
            "warning": (
                f"{note} The queue could not be read afterwards ({error}). "
                "Call get_up_next to see it."
            ),
        }

    def up_next(self) -> dict[str, Any]:
        """Returns the Up Next queue in play order.

        Returns:
            A dict with count, server_modified and the episodes rows, where
            position 1 is the episode currently playing.
        """
        data = self._call(
            _up_next_post, "/up_next/list", dict(UP_NEXT_LIST_PAYLOAD)
        )
        return self._queue_result(data)

    # -- writes -------------------------------------------------------------

    def _episode_payload(self, episode_uuid: str) -> dict[str, Any]:
        """Returns the five fields Up Next needs to queue an episode.

        Reads /user/episode as a plain dict: the library's typed
        get_user_episode also requires duration and fileType, which the
        queue does not use.
        """
        ep = self._call(_user_episode, episode_uuid)
        payload = {
            "uuid": ep.get("uuid"),
            "title": ep.get("title"),
            "url": ep.get("url"),
            "podcast": ep.get("podcastUuid"),
            "published": ep.get("published"),
        }
        missing = [k for k, v in payload.items() if not v]
        if missing:
            raise PocketCastsError(
                f"Episode {episode_uuid} is missing {', '.join(missing)}; "
                "cannot queue it."
            )
        return payload

    def add(self, episode_uuid: str, position: str = "next") -> dict[str, Any]:
        """Adds an episode to Up Next.

        Args:
            episode_uuid: The episode to queue.
            position: "next" to play after the current episode; any other
                value appends it.

        Returns:
            The new queue, with the added title and position.

        Raises:
            PocketCastsError: The episode lacks a field the queue needs, or
                the request failed.
        """
        payload = self._episode_payload(episode_uuid)
        path = (
            "/up_next/play_next" if position == "next" else "/up_next/play_last"
        )
        data = self._call(
            _up_next_post, path, {"version": 2, "episode": payload}
        )
        return self._queue_result(
            data, added=payload["title"], position=position
        )

    def remove(self, episode_uuids: list[str]) -> dict[str, Any]:
        """Removes episodes from Up Next.

        Args:
            episode_uuids: The episodes to remove.

        Returns:
            The new queue, with the removed uuids.
        """
        data = self._call(
            _up_next_post,
            "/up_next/remove",
            {"version": 2, "uuids": list(episode_uuids)},
        )
        if not data.get("episodes"):
            try:
                data = self._call(
                    _up_next_post, "/up_next/list", dict(UP_NEXT_LIST_PAYLOAD)
                )
            except PocketCastsError as e:
                # The remove was applied; only the read after it failed.
                log.warning("reading Up Next after a remove failed: %s", e)
                return self._unread_result(
                    "The remove was applied.", e, removed=list(episode_uuids)
                )
        return self._queue_result(data, removed=list(episode_uuids))

    def _play_next(
        self, body: dict[str, Any], episode_uuid: str
    ) -> tuple[dict[str, Any], list[str] | PocketCastsError]:
        """POSTs play_next; returns the queue and its uuids in play order.

        Reads /up_next/list as well when the reply does not show the episode,
        so the caller can verify where it landed.

        Returns:
            The queue and its uuids. If play_next was applied but the read
            after it failed, the read's error takes the place of the uuids.

        Raises:
            PocketCastsError: The play_next request itself failed.
        """
        data = self._call(_up_next_post, "/up_next/play_next", body)
        uuids = _queued_uuids(data)
        if episode_uuid not in uuids:
            try:
                data = self._call(
                    _up_next_post, "/up_next/list", dict(UP_NEXT_LIST_PAYLOAD)
                )
            except PocketCastsError as e:
                log.warning("reading Up Next after play_next failed: %s", e)
                return data, e
            uuids = _queued_uuids(data)
        return data, uuids

    def _readd(
        self,
        body: dict[str, Any],
        episode_uuid: str,
        removed: bool,
        remove_error: PocketCastsError | None = None,
    ) -> dict[str, Any] | PocketCastsError:
        """Queues an episode with play_next, retrying once; verifies it.

        Sends play_next at most twice. One that was accepted but could not
        be read back is not sent again until a further read shows the
        episode missing; if that read fails too, the retries stop.

        Args:
            body: The play_next request body.
            episode_uuid: The episode being put back.
            removed: True only if the episode is known to have been queued
                and then removed; otherwise the error says it may have been.
            remove_error: The failed remove call, quoted in the error.

        Returns:
            The queue showing the episode, or, if play_next was accepted but
            no read after it succeeded, the error from that read. A read
            that showed the episode missing means a 200 from play_next did
            not put it back, so a later unread attempt is not returned.

        Raises:
            PocketCastsError: The episode could not be put back.
        """
        error: PocketCastsError | None = None
        unread: PocketCastsError | None = None
        seen_missing = False
        sends = 0
        while sends < 2 or unread is not None:
            if unread is not None:
                # play_next was accepted: read again rather than resend it.
                # A second failed read ends the retries; a read showing the
                # episode missing allows another send.
                try:
                    data = self._call(
                        _up_next_post,
                        "/up_next/list",
                        dict(UP_NEXT_LIST_PAYLOAD),
                    )
                except PocketCastsError as e:
                    unread = e
                    break
                unread = None
                uuids = _queued_uuids(data)
            else:
                sends += 1
                try:
                    data, uuids = self._play_next(body, episode_uuid)
                except PocketCastsError as e:
                    log.warning("re-adding %s failed: %s", episode_uuid, e)
                    error = e
                    continue
                if isinstance(uuids, PocketCastsError):
                    unread = uuids
                    continue
            if episode_uuid in uuids:
                return data
            seen_missing = True
        if unread is not None and not seen_missing:
            return unread
        error = error or unread
        detail = f" ({error})" if error else ""
        name = f"{body['episode']['title']!r} ({episode_uuid})"
        if removed:
            raise PocketCastsError(
                f"{name} was removed from Up Next to move it but could not be "
                f"added back{detail}. Add it again with add_to_up_next."
            ) from error
        cause = (
            f" (the remove call failed: {remove_error})" if remove_error else ""
        )
        raise PocketCastsError(
            f"{name} may have been removed from Up Next to move it{cause} but "
            f"could not be added back{detail}. Check get_up_next and add it "
            "again with add_to_up_next if it is missing."
        ) from error

    def move_to_front(self, episode_uuid: str) -> dict[str, Any]:
        """Moves an episode to play next, right after the current episode.

        The API has no reorder call. This adds the episode with play_next
        first, so a failed request leaves it queued, and checks where it
        landed. Only if an existing copy stayed where it was does it remove
        the episode and add it again, retrying the re-add once and saying so
        if the episode could not be put back.

        An episode already at position 1, the one playing, is left where it
        is and nothing is written, since play_next would demote it.

        Args:
            episode_uuid: The episode to move.

        Returns:
            The new queue, with the moved title.

        Raises:
            PocketCastsError: The move failed; the message says if the
                episode is no longer in Up Next.
        """
        payload = self._episode_payload(episode_uuid)
        body = {"version": 2, "episode": payload}
        name = f"{payload['title']!r} ({episode_uuid})"
        # play_next takes the playing episode out of position 1, so check
        # first and leave it there. A failed read is no reason to refuse
        # the move: fall through to play_next as before.
        try:
            current = self._call(
                _up_next_post, "/up_next/list", dict(UP_NEXT_LIST_PAYLOAD)
            )
        except PocketCastsError as e:
            log.warning("reading Up Next before a move failed: %s", e)
        else:
            if _queued_uuids(current)[:1] == [episode_uuid]:
                return self._queue_result(
                    current, moved_to_front=payload["title"]
                )
        data, uuids = self._play_next(body, episode_uuid)
        if isinstance(uuids, PocketCastsError):
            # Where it landed is unknown, so a remove could not be checked
            # either: stop here with the episode still queued.
            return self._unread_result(
                f"play_next was accepted for {name}, but where it landed "
                "could not be checked, so it was not removed.",
                uuids,
                moved_to_front=payload["title"],
            )
        if uuids.count(episode_uuid) != 1 or uuids.index(episode_uuid) > 1:
            # play_next kept an existing copy in place: remove, then re-add.
            try:
                self._call(
                    _up_next_post,
                    "/up_next/remove",
                    {"version": 2, "uuids": [episode_uuid]},
                )
            except PocketCastsError as e:
                # The remove may have applied before failing; put it back.
                readded = self._readd(
                    body, episode_uuid, removed=False, remove_error=e
                )
                if isinstance(readded, PocketCastsError):
                    raise PocketCastsError(
                        f"{name} may have been removed from Up Next to move "
                        f"it (the remove call failed: {e}). It was sent back "
                        "with play_next, but the queue could not be read to "
                        f"check ({readded}). Check get_up_next and add it "
                        "again with add_to_up_next if it is missing."
                    ) from e
                raise
            removed = episode_uuid in uuids
            readded = self._readd(body, episode_uuid, removed=removed)
            if isinstance(readded, PocketCastsError):
                verb = "was" if removed else "may have been"
                return self._unread_result(
                    f"{name} {verb} removed from Up Next to move it and sent "
                    "back with play_next, but whether it is back could not "
                    "be checked. If it is missing, add it again with "
                    "add_to_up_next.",
                    readded,
                    moved_to_front=payload["title"],
                )
            data = readded
        return self._queue_result(data, moved_to_front=payload["title"])
