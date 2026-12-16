"""Arctic Shift — the free public Reddit archive this source reads.

Reddit closed its public API in 2026; Arctic Shift (a community successor to
Pushshift) still serves posts, comments and subreddit metadata over plain
HTTPS, with no key. What it is like in practice (measured 2026-12-16):

- **Fresh**: the newest posts are a few hours old. Scores and comment counts
  of new posts fill in over the next day or so.
- **Flaky**: about 30% of requests are answered
  `422 "Timeout. Maybe slow down a bit"`, on small subreddits as much as big
  ones. Retrying after a few seconds recovered every one we tried, so every
  call here retries those (and transport errors, 429 and 5xx).
- **Reading is reliable, post text search is not**: listing a subreddit's or
  a user's posts works; a keyword search of posts inside a big subreddit times
  out most of the time (even one week at a time), and a keyword search across
  all of Reddit is refused outright (400: it needs a subreddit or an author).
  Searching *comments* by text inside a subreddit does work. The pull layer
  is built around that.
- **No relevance or score ordering**: results come newest first only.

Every call returns a result that says whether it worked and, for paged reads,
whether the read is *complete* — a read cut short by a failed page or a cap is
reported as such, never passed off as everything there was.
"""
import logging
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import requests
from pydantic import BaseModel, Field

from core.sources import error_log

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://arctic-shift.photon-reddit.com"
USER_AGENT = "casino-dashboard/0.2 (+https://github.com/gopichandkommineni/ticker-video-digest)"
PAGE_SIZE = 100                     # the archive's per-request cap for posts/comments
RETRY_DELAYS: tuple[float, ...] = (3.0, 6.0, 12.0)   # seconds before each retry


class ArchiveResponse(BaseModel):
    """One call: HTTP status (0 = never answered), items, and the archive's reason."""

    status: int
    items: list[dict] = Field(default_factory=list)
    error: str = ""
    attempts: int = 1

    @property
    def ok(self) -> bool:
        return self.status == 200


class PagedRead(BaseModel):
    """A read that pages past the 100-item cap, newest first."""

    status: int                      # of the first page; 0 = never answered
    items: list[dict] = Field(default_factory=list)
    complete: bool = False           # False: cut short by a failed page or the cap
    error: str = ""
    pages: int = 0
    capped: bool = False             # stopped at max_items with more remaining

    @property
    def ok(self) -> bool:
        return self.status == 200


def _retryable(status: int, error: str) -> bool:
    if status in (0, 429) or status >= 500:
        return True
    return status == 422 and "timeout" in error.lower()


def _reason(resp: Any) -> str:
    """The archive's own reason for refusing a request, short enough for a report."""
    try:
        body = resp.json()
        if isinstance(body, dict):
            msg = body.get("error") or body.get("message") or body.get("detail")
            if msg:
                return str(msg)[:200]
    except (ValueError, AttributeError, TypeError):
        pass
    text = getattr(resp, "text", "")
    return text.strip()[:200] if isinstance(text, str) else ""


def epoch(value: datetime | None) -> int | None:
    return int(value.timestamp()) if value is not None else None


def created(item: dict) -> datetime | None:
    """An archive item's creation time, or None when it has none."""
    raw = item.get("created_utc", item.get("created"))
    try:
        return datetime.fromtimestamp(float(raw), tz=UTC)
    except (TypeError, ValueError, OSError):
        return None


class ArchiveClient:
    """The archive's endpoints, with retries. Construct one per run.

    *http_get* and *sleep* are injectable so tests never touch the network or
    wait; *retry_delays* sets how many retries and how far apart.
    """

    def __init__(
        self,
        base_url: str | None = None,
        http_get: Callable[..., Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        retry_delays: tuple[float, ...] = RETRY_DELAYS,
        page_pause: float = 0.3,
        timeout: float = 30.0,
    ) -> None:
        env_base = os.environ.get("ARCTIC_SHIFT_BASE_URL", "").strip().rstrip("/")
        self.base_url = (base_url or env_base or DEFAULT_BASE_URL).rstrip("/")
        self._get = http_get or requests.get
        self._sleep = sleep
        self.retry_delays = retry_delays
        self.page_pause = page_pause
        self.timeout = timeout
        self.calls = 0                 # requests actually sent, for run reports

    # --- one request -----------------------------------------------------------

    def call(self, endpoint: str, params: dict,
             retry_delays: tuple[float, ...] | None = None) -> ArchiveResponse:
        """GET /api/<endpoint>, retrying what is worth retrying."""
        delays = self.retry_delays if retry_delays is None else retry_delays
        url = f"{self.base_url}/api/{endpoint}"
        status, error = 0, ""
        for attempt in range(1, len(delays) + 2):
            self.calls += 1
            try:
                resp = self._get(url, params=params, headers={"User-Agent": USER_AGENT},
                                 timeout=self.timeout)
                status = int(resp.status_code)
            except Exception as exc:  # noqa: BLE001 — network, proxy, any transport error: retried
                status, error = 0, str(exc)[:200]
            else:
                if status == 200:
                    try:
                        payload = resp.json()
                    except ValueError:
                        payload = {}
                    data = payload.get("data", []) if isinstance(payload, dict) else payload
                    return ArchiveResponse(status=200, items=data if isinstance(data, list) else [],
                                           attempts=attempt)
                error = _reason(resp)
            if attempt > len(delays) or not _retryable(status, error):
                break
            logger.debug("Archive %s %s: HTTP %d %s — retry in %.0fs",
                         endpoint, params, status, error, delays[attempt - 1])
            self._sleep(delays[attempt - 1])
        logger.warning("Archive %s failed after %d attempt(s): HTTP %d %s %s",
                       endpoint, attempt, status, error or "(no reason given)", params)
        self._record(endpoint, params, status, error)
        return ArchiveResponse(status=status, error=error, attempts=attempt)

    @staticmethod
    def _record(endpoint: str, params: dict, status: int, reason: str) -> None:
        context = {k: params.get(k) for k in ("subreddit", "author", "query", "link_id",
                                              "after", "before")}
        for k in ("after", "before"):
            if isinstance(context[k], (int, float)):
                context[k] = datetime.fromtimestamp(context[k], tz=UTC).strftime(
                    "%Y-%m-%d %H:%M")
        error_log.record("arctic_shift", status, reason, endpoint=endpoint, **context)

    # --- paged reads ---------------------------------------------------------------

    def _paged(self, endpoint: str, params: dict, after: datetime | None,
               before: datetime | None, max_items: int,
               retry_delays: tuple[float, ...] | None) -> PagedRead:
        """*endpoint* newest → oldest in [after, before), paging with a `before`
        cursor. Stops when the window is exhausted (complete), when *max_items*
        is reached with more remaining (capped), or when a page fails after its
        retries (incomplete)."""
        out: list[dict] = []
        seen: set[str] = set()
        cursor = before
        first_status: int | None = None
        pages = 0
        while True:
            page = {**params, "limit": PAGE_SIZE, "sort": "desc"}
            if after is not None:
                page["after"] = epoch(after)
            if cursor is not None:
                page["before"] = epoch(cursor)
            resp = self.call(endpoint, page, retry_delays=retry_delays)
            if first_status is None:
                first_status = resp.status
            if not resp.ok:
                return PagedRead(status=first_status, items=out, complete=False,
                                 error=resp.error or f"HTTP {resp.status}", pages=pages)
            pages += 1
            oldest: datetime | None = None
            progressed = False
            for it in resp.items:
                ts = created(it)
                if ts is not None:
                    oldest = ts if oldest is None else min(oldest, ts)
                iid = str(it.get("id") or it.get("name") or "")
                if not iid or iid in seen:
                    continue
                seen.add(iid)
                out.append(it)
                progressed = True
                if len(out) >= max_items:
                    more = len(resp.items) >= PAGE_SIZE
                    return PagedRead(status=first_status, items=out, complete=not more,
                                     pages=pages, capped=more)
            if len(resp.items) < PAGE_SIZE:
                return PagedRead(status=first_status, items=out, complete=True, pages=pages)
            if not progressed or oldest is None:
                # The cursor cannot advance (a page of one second's items, or no
                # timestamps): say so rather than loop.
                return PagedRead(status=first_status, items=out, complete=False, pages=pages,
                                 error="page cursor could not advance")
            cursor = oldest
            if self.page_pause:
                self._sleep(self.page_pause)

    # --- posts -----------------------------------------------------------------

    def posts(
        self,
        *,
        subreddit: str | None = None,
        author: str | None = None,
        query: str | None = None,
        after: datetime | None = None,
        before: datetime | None = None,
        max_items: int = 500,
        retry_delays: tuple[float, ...] | None = None,
    ) -> PagedRead:
        """Posts newest → oldest in [after, before).

        *subreddit* or *author* is required by the archive; *query* adds its
        (unreliable) full-text search on top.
        """
        params: dict = {}
        if subreddit:
            params["subreddit"] = subreddit
        if author:
            params["author"] = author
        if query:
            params["query"] = query
        return self._paged("posts/search", params, after, before, max_items, retry_delays)

    def posts_by_ids(self, ids: list[str],
                     retry_delays: tuple[float, ...] | None = None) -> ArchiveResponse:
        """Posts by id (with or without t3_), up to 100 per call: the threads
        that matched comments belong to."""
        bare = sorted({i.removeprefix("t3_") for i in ids if i})
        items: list[dict] = []
        status, error, attempts = 200, "", 0
        for i in range(0, len(bare), PAGE_SIZE):
            resp = self.call("posts/ids", {"ids": ",".join(bare[i:i + PAGE_SIZE])},
                             retry_delays=retry_delays)
            attempts += resp.attempts
            if not resp.ok:
                status, error = resp.status, resp.error
                continue
            items += resp.items
        return ArchiveResponse(status=status, items=items, error=error, attempts=attempts)

    # --- comments ----------------------------------------------------------------

    def comments(self, post_id: str, limit: int = 100) -> ArchiveResponse:
        """Comments on one post (any depth), by the post's id, with or without t3_.

        The archive has taken both id forms at different times: the bare id is
        tried first, then t3_<id> if that comes back empty.
        """
        bare = post_id.removeprefix("t3_")
        params = {"limit": min(max(limit, 1), PAGE_SIZE)}
        resp = self.call("comments/search", {**params, "link_id": bare})
        if resp.ok and not resp.items:
            resp = self.call("comments/search", {**params, "link_id": f"t3_{bare}"})
        return resp

    def comment_search(
        self,
        *,
        subreddit: str | None = None,
        author: str | None = None,
        body: str | None = None,
        after: datetime | None = None,
        before: datetime | None = None,
        max_items: int = 1_000,
        retry_delays: tuple[float, ...] | None = None,
    ) -> PagedRead:
        """Comments newest → oldest in [after, before): a subreddit's or a
        user's, optionally only those whose text contains *body*. Unlike post
        text search, comment text search answers reliably (measured 2026-12-16)."""
        params: dict = {}
        if subreddit:
            params["subreddit"] = subreddit
        if author:
            params["author"] = author
        if body:
            params["body"] = body
        return self._paged("comments/search", params, after, before, max_items, retry_delays)

    # --- subreddits -----------------------------------------------------------

    def subreddit(self, name: str) -> dict | None:
        """One subreddit's metadata (members, description, NSFW…), or None."""
        resp = self.call("subreddits/search", {"subreddit": name, "limit": 1})
        if not resp.ok:
            return None
        for it in resp.items:
            if str(it.get("display_name", "")).lower() == name.lower():
                return it
        return resp.items[0] if resp.items else None

    def subreddits_by_prefix(self, prefix: str, limit: int = 15) -> ArchiveResponse:
        """Subreddits whose name starts with *prefix*, biggest first."""
        return self.call("subreddits/search", {"subreddit_prefix": prefix, "limit": limit})
