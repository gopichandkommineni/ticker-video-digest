"""The X search client: one paid reseller of X data, behind one call.

X's own API costs about $200 a month, so tweets are bought from resellers that
run X's own search for us. Both speak X's search syntax (`$RKLB`, `from:name`,
`"carbon fiber"`, `since_time:`/`until_time:`) and return the same tweet
objects, so one `search()` covers both:

    getxapi      api.getxapi.com    GETXAPI_KEY        $0.001 a page (~20 tweets)
    twitterapi   api.twitterapi.io  TWITTERAPI_IO_KEY  ~$0.15 per 1,000 tweets

TWEET_PROVIDER picks one (default getxapi). Every page is a paid request, so a
search always has a cap (`max_items`), and the report says whether it stopped
at the cap or reached the end of the window.

Results come newest first ("latest") or as X ranks them by engagement ("top").
A "latest" read is complete when it pages past the window's start; a "top"
read is X's own top results, so complete means X had no more to give.
"""
import logging
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal

import requests
from pydantic import BaseModel, Field

from core.sources import error_log

logger = logging.getLogger(__name__)

Provider = Literal["getxapi", "twitterapi"]
Sort = Literal["latest", "top"]

PROVIDERS: dict[str, dict[str, str]] = {
    "getxapi": {"url": "https://api.getxapi.com/twitter/tweet/advanced_search",
                "key_env": "GETXAPI_KEY", "query": "q", "sort": "product"},
    "twitterapi": {"url": "https://api.twitterapi.io/twitter/tweet/advanced_search",
                   "key_env": "TWITTERAPI_IO_KEY", "query": "query", "sort": "queryType"},
}
DEFAULT_PROVIDER: Provider = "getxapi"
RETRY_DELAYS: tuple[float, ...] = (5.0, 20.0, 60.0)   # seconds before each retry
MAX_QUERY_CHARS = 512                                  # X's limit; longer → HTTP 400

# X's tweet ids encode their creation time (ms since this epoch, shifted 22 bits).
_TWITTER_EPOCH_MS = 1288834974657


class SearchResult(BaseModel):
    """One search, paged: the tweets read and how the read ended."""

    status: int = 0                  # of the last request; 0 = never answered
    items: list[dict] = Field(default_factory=list)
    complete: bool = False           # reached the end (or the window start)
    capped: bool = False             # stopped at max_items with more to read
    error: str = ""
    pages: int = 0

    @property
    def ok(self) -> bool:
        return self.status == 200


def tweet_time(raw: dict) -> datetime | None:
    """When a tweet was posted, decoded from its id (exact, unlike the
    providers' createdAt strings). None for an id that isn't one."""
    try:
        ms = (int(str(raw.get("id"))) >> 22) + _TWITTER_EPOCH_MS
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(ms / 1000, tz=UTC)


def _retryable(status: int) -> bool:
    return status in (0, 429) or status >= 500


def _reason(resp: Any) -> str:
    """The provider's own reason for refusing, short enough for a report."""
    try:
        body = resp.json()
        if isinstance(body, dict):
            msg = body.get("message") or body.get("error") or body.get("msg") or body.get("detail")
            hint = body.get("hint")
            if msg:
                return (f"{msg} ({hint})" if hint else str(msg))[:200]
    except (ValueError, AttributeError, TypeError):
        pass
    text = getattr(resp, "text", "")
    return text.strip()[:200] if isinstance(text, str) else ""


def resolve_provider(provider: str | None = None) -> Provider:
    name = (provider or os.environ.get("TWEET_PROVIDER", "") or DEFAULT_PROVIDER).strip().lower()
    if name not in PROVIDERS:
        raise ValueError(f"unknown tweet provider {name!r}: use getxapi or twitterapi")
    return name  # type: ignore[return-value]


class XClient:
    """Searches X through a reseller. Construct one per run.

    *http_get* and *sleep* are injectable so tests never touch the network or
    wait. Raises ValueError when the provider's key is not set.
    """

    def __init__(
        self,
        provider: str | None = None,
        api_key: str | None = None,
        *,
        http_get: Callable[..., Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        retry_delays: tuple[float, ...] = RETRY_DELAYS,
        timeout: float = 30.0,
    ) -> None:
        self.provider: Provider = resolve_provider(provider)
        spec = PROVIDERS[self.provider]
        key = (api_key or os.environ.get(spec["key_env"], "")).strip()
        if not key:
            raise ValueError(f"{spec['key_env']} is not set: the {self.provider} key is needed "
                             "to search X (or set TWEET_PROVIDER to the other provider)")
        self._headers = ({"Authorization": f"Bearer {key}"} if self.provider == "getxapi"
                         else {"x-api-key": key})
        self._get = http_get or requests.get
        self._sleep = sleep
        self.retry_delays = retry_delays
        self.timeout = timeout
        self.calls = 0                 # paid requests sent, for run reports

    def _page(self, query: str, sort: Sort, cursor: str) -> tuple[int, dict, str]:
        """One page, retrying rate limits, server errors and dropped connections."""
        spec = PROVIDERS[self.provider]
        params = {spec["query"]: query, spec["sort"]: "Top" if sort == "top" else "Latest"}
        if cursor:
            params["cursor"] = cursor
        status, error = 0, ""
        for attempt in range(len(self.retry_delays) + 1):
            if attempt:
                self._sleep(self.retry_delays[attempt - 1])
            self.calls += 1
            try:
                resp = self._get(spec["url"], params=params, headers=self._headers,
                                 timeout=self.timeout)
            except requests.RequestException as exc:
                status, error = 0, f"{type(exc).__name__}: {exc}"[:200]
                continue
            status = int(getattr(resp, "status_code", 0) or 0)
            if status == 200:
                try:
                    body = resp.json()
                except ValueError:
                    status, error = 0, "the answer was not JSON"
                    continue
                return 200, body if isinstance(body, dict) else {}, ""
            error = _reason(resp) or f"HTTP {status}"
            if not _retryable(status):
                break
        error_log.record(self.provider, status, error, query=query[:120], sort=sort)
        return status, {}, error

    def search(self, query: str, *, after: datetime, before: datetime,
               sort: Sort = "latest", max_items: int = 500) -> SearchResult:
        """Tweets matching *query* posted in [after, before), up to *max_items*.

        The window goes into the query as since_time/until_time, and is checked
        again here from each tweet's id. Paging stops at the cap, at the end of
        the results, or (latest) once a page reaches back past *after*.
        """
        full = f"{query} since_time:{int(after.timestamp())} until_time:{int(before.timestamp())}"
        if len(full) > MAX_QUERY_CHARS:
            return SearchResult(error=f"query is {len(full)} characters; X allows "
                                      f"{MAX_QUERY_CHARS} (use fewer terms or accounts)")
        out = SearchResult()
        seen: set[str] = set()
        cursor = ""
        while True:
            status, body, error = self._page(full, sort, cursor)
            out.status, out.pages = status, out.pages + 1
            if status != 200:
                out.error = error
                return out                       # what was read so far is kept
            batch = [t for t in (body.get("tweets") or []) if isinstance(t, dict)]
            past_start = False
            for raw in batch:
                tid = str(raw.get("id") or "")
                when = tweet_time(raw)
                if not tid or when is None or tid in seen:
                    continue
                seen.add(tid)
                if when < after:
                    past_start = sort == "latest"
                    continue
                if when >= before:
                    continue
                out.items.append(raw)
                if len(out.items) >= max_items:
                    out.capped = True
                    return out
            cursor = str(body.get("next_cursor") or "")
            more = body.get("has_next_page", body.get("has_more", bool(cursor)))
            if not batch or past_start or not cursor or not more:
                out.complete = True
                return out
