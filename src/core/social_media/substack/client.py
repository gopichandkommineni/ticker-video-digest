"""Read Substack: search posts, look up writers, list their posts, fetch a post.

Substack has no documented API. These are the JSON endpoints the substack.com
website itself calls, all on the one host `substack.com`
(docs/specs/substack-ingestion-v1.md §3). They can change without notice, so
every field is read defensively and a missing one becomes a default, never a
crash.

Parsing (`parse_*`) is separate from fetching so tests can feed it fixtures.
"""
import html
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any

import requests
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

BASE_URL = "https://substack.com/api/v1"
_USER_AGENT = "casino-dashboard/0.1 (+https://github.com/gopichandkommineni/ticker-video-digest)"
_RATE_LIMIT_BACKOFF = 10.0


class SubstackError(RuntimeError):
    """A request to Substack failed (transport error or non-200 status)."""


class Publication(BaseModel):
    publication_id: int
    name: str = ""
    subdomain: str = ""
    custom_domain: str = ""
    base_url: str = ""


class SubstackPost(BaseModel):
    post_id: int
    title: str = ""
    subtitle: str = ""
    url: str = ""
    published_at: datetime
    audience: str = "everyone"          # everyone | only_paid | founding | …
    wordcount: int = 0
    reaction_count: int = 0
    comment_count: int = 0
    preview: str = ""                   # Substack's own short excerpt
    tags: list[str] = Field(default_factory=list)
    author: str = ""
    publication: Publication | None = None

    @property
    def is_paid(self) -> bool:
        return self.audience != "everyone"


class Writer(BaseModel):
    """A Substack profile: the person behind one or more newsletters."""

    user_id: int
    handle: str = ""
    name: str = ""
    bio: str = ""
    publication: Publication | None = None


# --- parsing -----------------------------------------------------------------------

def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def parse_publication(raw: Any) -> Publication | None:
    if not isinstance(raw, dict) or raw.get("id") is None:
        return None
    subdomain = raw.get("subdomain") or ""
    custom = raw.get("custom_domain") or ""
    base = raw.get("base_url") or (
        f"https://{custom}" if custom else f"https://{subdomain}.substack.com" if subdomain else ""
    )
    return Publication(
        publication_id=_int(raw["id"]), name=raw.get("name") or "",
        subdomain=subdomain, custom_domain=custom, base_url=base,
    )


def parse_post(raw: Any, publications: dict[int, Publication] | None = None) -> SubstackPost | None:
    """One post dict → SubstackPost, or None when it lacks an id or a date."""
    if not isinstance(raw, dict) or raw.get("id") is None:
        return None
    published = _dt(raw.get("post_date"))
    if published is None:
        return None
    bylines = raw.get("publishedBylines") or []
    author = ", ".join(b.get("name", "") for b in bylines if isinstance(b, dict) and b.get("name"))
    tags = [t.get("name", "") for t in raw.get("postTags") or [] if isinstance(t, dict) and t.get("name")]
    pub_id = _int(raw.get("publication_id"))
    pub = (publications or {}).get(pub_id) if pub_id else None
    reactions = raw.get("reaction_count")
    if reactions is None and isinstance(raw.get("reactions"), dict):
        reactions = sum(_int(v) for v in raw["reactions"].values())
    return SubstackPost(
        post_id=_int(raw["id"]),
        title=raw.get("title") or "",
        subtitle=raw.get("subtitle") or "",
        url=raw.get("canonical_url") or "",
        published_at=published,
        audience=raw.get("audience") or "everyone",
        wordcount=_int(raw.get("wordcount")),
        reaction_count=_int(reactions),
        comment_count=_int(raw.get("comment_count")),
        preview=raw.get("truncated_body_text") or raw.get("description") or "",
        tags=tags,
        author=author,
        publication=pub or (Publication(publication_id=pub_id) if pub_id else None),
    )


def parse_search(payload: Any) -> tuple[list[SubstackPost], list[Writer], str | None]:
    """A /top/search page → (posts, writers, next cursor)."""
    posts: list[SubstackPost] = []
    writers: list[Writer] = []
    if not isinstance(payload, dict):
        return posts, writers, None
    for item in payload.get("items") or []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "post":
            pub = parse_publication(item.get("publication"))
            post = parse_post(item.get("post"), {pub.publication_id: pub} if pub else None)
            if post:
                posts.append(post)
        elif item.get("type") == "profileSearchResults":
            for prof in item.get("results") or []:
                writer = parse_writer(prof)
                if writer:
                    writers.append(writer)
    return posts, writers, payload.get("nextCursor") or None


def parse_writer(raw: Any) -> Writer | None:
    if not isinstance(raw, dict) or raw.get("id") is None:
        return None
    pub = parse_publication(raw.get("primaryPublication") or raw.get("primary_publication"))
    return Writer(
        user_id=_int(raw["id"]), handle=raw.get("handle") or "", name=raw.get("name") or "",
        bio=raw.get("bio") or "", publication=pub,
    )


def parse_profile_posts(payload: Any) -> list[SubstackPost]:
    if not isinstance(payload, dict):
        return []
    pubs = {p.publication_id: p for p in map(parse_publication, payload.get("publications") or []) if p}
    return [p for p in (parse_post(r, pubs) for r in payload.get("posts") or []) if p]


_BLOCK_TAGS = re.compile(r"</?(p|div|h[1-6]|li|ul|ol|blockquote|br|tr|figure)\b[^>]*>", re.I)
_DROP = re.compile(r"<(script|style|figure|svg)\b.*?</\1>", re.I | re.S)


def html_to_text(body_html: str) -> str:
    """Post HTML → readable plain text (paragraphs kept, tags and images dropped)."""
    text = _DROP.sub(" ", body_html or "")
    text = _BLOCK_TAGS.sub("\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = (" ".join(line.split()) for line in text.splitlines())
    return "\n".join(line for line in lines if line)


# --- fetching ------------------------------------------------------------------------

def _get(path: str, params: dict | None = None, timeout: int = 20) -> Any:
    """GET a substack.com API path as JSON. Retries once after a 429."""
    url = f"{BASE_URL}/{path.lstrip('/')}"
    for attempt in (1, 2):
        try:
            resp = requests.get(url, params=params, headers={"User-Agent": _USER_AGENT},
                                timeout=timeout)
        except requests.RequestException as exc:
            raise SubstackError(f"{path}: unreachable ({exc.__class__.__name__})") from exc
        if resp.status_code == 429 and attempt == 1:
            wait = float(resp.headers.get("Retry-After") or _RATE_LIMIT_BACKOFF)
            logger.info("Substack rate limit — waiting %.0fs", wait)
            time.sleep(min(wait, 60.0))
            continue
        if resp.status_code != 200:
            raise SubstackError(f"{path}: HTTP {resp.status_code}")
        try:
            return resp.json()
        except ValueError as exc:
            raise SubstackError(f"{path}: not JSON") from exc
    raise SubstackError(f"{path}: HTTP 429")


def search(query: str, pages: int = 2, delay: float = 0.5) -> tuple[list[SubstackPost], list[Writer]]:
    """Search substack.com. Returns (posts, writers) over up to *pages* pages."""
    posts: list[SubstackPost] = []
    writers: list[Writer] = []
    cursor: str | None = None
    for page in range(pages):
        params: dict[str, Any] = {"query": query, "page": page}
        if cursor:
            params["cursor"] = cursor
        p, w, cursor = parse_search(_get("top/search", params))
        posts += p
        writers += w
        if not cursor or not (p or w):
            break
        if delay:
            time.sleep(delay)
    return posts, writers


def search_posts(query: str, pages: int = 2, delay: float = 0.5) -> list[SubstackPost]:
    return search(query, pages=pages, delay=delay)[0]


def find_writers(query: str) -> list[Writer]:
    return search(query, pages=1, delay=0)[1]


def writer_by_handle(handle: str) -> Writer:
    """Look up a writer by the @handle in their substack.com/@handle URL."""
    handle = handle.strip().lstrip("@")
    writer = parse_writer(_get(f"user/{handle}/public_profile"))
    if writer is None:
        raise SubstackError(f"@{handle}: no such Substack profile")
    return writer


def writer_posts(user_id: int, limit: int = 20) -> list[SubstackPost]:
    """A writer's most recent posts, newest first."""
    return parse_profile_posts(_get("profile/posts", {"profile_user_id": user_id, "limit": limit}))


def fetch_post_text(post_id: int) -> tuple[str, Publication | None]:
    """A post's text (full when free, the preview when paid) and its newsletter."""
    payload = _get(f"posts/by-id/{post_id}")
    if not isinstance(payload, dict):
        return "", None
    post = payload.get("post") or {}
    return html_to_text(post.get("body_html") or ""), parse_publication(payload.get("publication"))
