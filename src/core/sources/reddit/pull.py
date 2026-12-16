"""Pulling a topic: read its subreddits and users, keep what is about it.

No database here — this turns topics and a time window into matched
`ContentItem`s plus an honest account of what was read (`ingest` stores them).

How things are read, given what the archive is like (see `archive`):

- Every subreddit is **listed**: all its posts over the window, newest first,
  up to `max_scan`, and the terms matched here. The archive's text search
  times out too often to rely on, and listing is cheap: four days of
  r/wallstreetbets is under 500 posts.
- A listing the archive cuts short (its timeouts outlast the retries) gets one
  slower **recovery pass** from where it stopped before it is reported.
- A topic's **users** are read directly: their posts and comments over the
  window, all of them or (with terms) those that mention one.
- Other comments are not searched for: they come with the posts they are
  under (`ingest` fetches the top posts' comments).

A listing is read once per subreddit and shared by every topic that needs it,
so 64 stock topics reading the same five big subreddits cost five listings.

Every candidate is matched locally with whole-word patterns
(`Topic.match`), so the archive's substring hits never leak through.
"""
import logging
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from core.sources.models import ContentItem
from core.sources.reddit.archive import ArchiveClient, PagedRead, created
from core.sources.reddit.topics import Topic

logger = logging.getLogger(__name__)


class PullConfig(BaseModel):
    """How hard a pull reads. Defaults keep a daily run to ~10 minutes."""

    max_scan: int = Field(default=3_000, ge=100)   # posts read per subreddit per window
    recovery_delays: tuple[float, ...] = (20.0, 40.0)  # a listing cut short: one slower pass
    user_max_items: int = Field(default=2_000, ge=100)   # posts, and comments, per user
    body_chars: int = 10_000
    comment_chars: int = 2_000


Role = Literal["own", "search", "user"]


class SubredditRead(BaseModel):
    """What was read from one place for one topic: a subreddit's posts (own or
    search), or a user's posts and comments."""

    subreddit: str                  # the subreddit, or the user for role 'user'
    role: Role
    method: Literal["listing", "none"] = "listing"
    posts_read: int = 0             # items read: posts, or posts + comments
    complete: bool = True
    failed: bool = False            # nothing at all could be read
    note: str = ""

    @property
    def label(self) -> str:
        if self.role == "user":
            return f"u/{self.subreddit}"
        return f"r/{self.subreddit}"


class Match(BaseModel):
    """A post or comment that is about the topic, and why."""

    item: ContentItem
    via: Literal["subreddit", "search", "user"]
    matched: str                    # the subreddit, the user, or the terms that hit


class TopicResult(BaseModel):
    topic: str
    window_start: datetime
    window_end: datetime
    matches: list[Match] = Field(default_factory=list)          # posts
    comment_matches: list[Match] = Field(default_factory=list)  # comments
    reads: list[SubredditRead] = Field(default_factory=list)

    @property
    def status(self) -> Literal["ok", "partial", "failed"]:
        if self.reads and all(r.failed for r in self.reads):
            return "failed"
        if any(not r.complete for r in self.reads):
            return "partial"
        return "ok"

    @property
    def notes(self) -> list[str]:
        return [f"{r.label}: {r.note}" for r in self.reads if r.note]


# --- archive item → ContentItem --------------------------------------------------

def to_item(raw: dict, body_chars: int = 10_000) -> ContentItem | None:
    """An archive post as a ContentItem; None when it lacks an id or a time."""
    post_id = raw.get("id") or raw.get("name")
    published = created(raw)
    if not post_id or published is None:
        return None
    permalink = raw.get("permalink") or ""
    body = raw.get("selftext") or ""
    if body in ("[removed]", "[deleted]"):
        body = ""
    extra: dict = {}
    for key in ("link_flair_text", "upvote_ratio", "over_18"):
        if raw.get(key) is not None:
            extra[key] = raw[key]
    if raw.get("url") and not raw.get("is_self", True):
        extra["link_url"] = str(raw["url"])
    return ContentItem(
        source="reddit", item_id=str(post_id), kind="post",
        url=f"https://reddit.com{permalink}" if permalink else f"https://reddit.com/comments/{post_id}",
        author=str(raw.get("author") or "[unknown]"), title=str(raw.get("title") or ""),
        text=str(body)[:body_chars], published_at=published,
        community=str(raw.get("subreddit") or ""),
        score=int(raw.get("score") or 0), comment_count=int(raw.get("num_comments") or 0),
        extra=extra,
    )


def comment_item(raw: dict, post_id: str | None = None,
                 body_chars: int = 2_000) -> ContentItem | None:
    """An archive comment as a ContentItem; None for deleted/removed ones, or
    one whose thread is unknown. *post_id* defaults to the comment's link_id."""
    cid = raw.get("id")
    body = raw.get("body")
    published = created(raw)
    post_id = (post_id or str(raw.get("link_id") or "")).removeprefix("t3_")
    if (not cid or not post_id or published is None or not body
            or body in ("[deleted]", "[removed]")):
        return None
    permalink = raw.get("permalink") or ""
    extra: dict = {"post_id": post_id}
    if raw.get("link_title"):
        extra["post_title"] = str(raw["link_title"])[:300]
    return ContentItem(
        source="reddit", item_id=str(cid), kind="comment",
        url=f"https://reddit.com{permalink}" if permalink
            else f"https://reddit.com/comments/{post_id}/_/{cid}",
        author=str(raw.get("author") or "[unknown]"), text=str(body)[:body_chars],
        published_at=published, community=str(raw.get("subreddit") or ""),
        score=int(raw.get("score") or 0),
        parent_id=str(raw["parent_id"]) if raw.get("parent_id") else None,
        extra=extra,
    )


def rank(items: Iterable[ContentItem], by: str = "top") -> list[ContentItem]:
    """top: score then comments · comments: comments then score · new: newest first."""
    if by == "new":
        key = lambda i: i.published_at
    elif by == "comments":
        key = lambda i: (i.comment_count, i.score)
    else:
        key = lambda i: (i.score, i.comment_count)
    return sorted(items, key=key, reverse=True)


# --- reading subreddits ------------------------------------------------------------

class _Listing(BaseModel):
    items: list[dict]
    requested_after: datetime       # the window asked for: [requested_after, before)
    covered_from: datetime          # everything from here to `before` was read
    before: datetime
    error: str = ""


def _in_window(items: list[dict], after: datetime, before: datetime) -> list[dict]:
    out = []
    for it in items:
        ts = created(it)
        if ts is not None and after <= ts < before:
            out.append(it)
    return out


class SubredditReader:
    """Reads subreddits for topics, sharing each listing between topics."""

    def __init__(self, client: ArchiveClient, cfg: PullConfig | None = None) -> None:
        self.client = client
        self.cfg = cfg or PullConfig()
        self._listings: dict[str, _Listing] = {}
        self._users: dict[tuple, tuple[list[dict], list[dict], SubredditRead]] = {}

    def listing(self, sub: str, after: datetime, before: datetime) -> tuple[list[dict], bool, str]:
        """The subreddit's posts in [after, before): (items, complete, note).

        Read once and reused: a second request inside a window already asked
        for is answered from memory, even when that read was cut short (reading
        it again would only be cut short again).
        """
        key = sub.lower()
        cached = self._listings.get(key)
        if cached is None or before > cached.before or after < cached.requested_after:
            read = self._recovering(
                lambda a, b, n, delays=None: self.client.posts(
                    subreddit=sub, after=a, before=b, max_items=n, retry_delays=delays),
                after, before, self.cfg.max_scan)
            if not read.ok and not read.items:
                return [], False, f"could not be read: {read.error or f'HTTP {read.status}'}"
            times = [t for t in (created(i) for i in read.items) if t is not None]
            covered = after if read.complete else (min(times) if times else before)
            why = ""
            if read.capped:
                why = f"stopped at the {self.cfg.max_scan:,}-post cap"
            elif not read.complete:
                why = f"read cut short: {read.error}"
            cached = _Listing(items=read.items, requested_after=after, covered_from=covered,
                              before=before, error=why)
            self._listings[key] = cached
        items = _in_window(cached.items, after, before)
        complete = cached.covered_from <= after
        note = ""
        if not complete:
            note = (f"read back to {cached.covered_from:%Y-%m-%d %H:%M} only"
                    + (f" ({cached.error})" if cached.error else ""))
        return items, complete, note

    def _recovering(self, read_fn: Callable[..., PagedRead], after: datetime,
                    before: datetime, max_items: int) -> PagedRead:
        """A paged read, and if the archive cut it short (not the cap), one
        slower pass from where it stopped: its timeouts come in bursts, and
        waiting them out recovers most reads."""
        read = read_fn(after, before, max_items)
        if read.complete or read.capped or not self.cfg.recovery_delays:
            return read
        times = [t for t in (created(i) for i in read.items) if t is not None]
        resume = min(times) if times else before
        logger.info("Archive read cut short (%s); one slower pass from %s",
                    read.error, f"{resume:%Y-%m-%d %H:%M}")
        more = read_fn(after, resume, max_items - len(read.items), self.cfg.recovery_delays)
        known = {str(i.get("id")) for i in read.items}
        items = read.items + [i for i in more.items if str(i.get("id")) not in known]
        return PagedRead(status=read.status if read.ok or not more.ok else more.status,
                         items=items, complete=more.complete, error=more.error,
                         pages=read.pages + more.pages, capped=more.capped)

    def user(self, name: str, after: datetime, before: datetime) -> tuple[list[dict], list[dict], SubredditRead]:
        """A user's posts and comments in [after, before), read once per run."""
        key = (name.lower(), after, before)
        if key not in self._users:
            posts = self._recovering(
                lambda a, b, n, delays=None: self.client.posts(
                    author=name, after=a, before=b, max_items=n, retry_delays=delays),
                after, before, self.cfg.user_max_items)
            comments = self._recovering(
                lambda a, b, n, delays=None: self.client.user_comments(
                    name, after=a, before=b, max_items=n, retry_delays=delays),
                after, before, self.cfg.user_max_items)
            notes = []
            for what, read in (("posts", posts), ("comments", comments)):
                if read.capped:
                    notes.append(f"{what} stopped at the {self.cfg.user_max_items:,} cap")
                elif not read.complete:
                    notes.append(f"{what} cut short: {read.error or f'HTTP {read.status}'}")
            failed = not posts.items and not comments.items and not (posts.ok or comments.ok)
            self._users[key] = (posts.items, comments.items, SubredditRead(
                subreddit=name, role="user", method="none" if failed else "listing",
                posts_read=len(posts.items) + len(comments.items),
                complete=posts.complete and comments.complete, failed=failed,
                note="; ".join(notes)))
        return self._users[key]

# --- pulling topics -----------------------------------------------------------------

def _read_for_topic(reader: SubredditReader, topic: Topic, sub: str, after: datetime,
                    before: datetime) -> tuple[list[dict], SubredditRead]:
    role: Literal["own", "search"] = "own" if topic.is_own(sub) else "search"
    items, complete, note = reader.listing(sub, after, before)
    failed = not items and not complete and note.startswith("could not")
    return items, SubredditRead(subreddit=sub, role=role, method="none" if failed else "listing",
                                posts_read=len(items), complete=complete, failed=failed,
                                note=note)


def pull_topics(
    topics: list[tuple[Topic, datetime, datetime]],
    client: ArchiveClient,
    cfg: PullConfig | None = None,
) -> list[TopicResult]:
    """Pull each (topic, after, before). Subreddits shared by several topics are
    listed once, over the widest window any of them needs."""
    cfg = cfg or PullConfig()
    reader = SubredditReader(client, cfg)

    widest: dict[str, tuple[str, datetime, datetime]] = {}
    for topic, after, before in topics:
        for sub in topic.subreddits():
            name, a, b = widest.get(sub.lower(), (sub, after, before))
            widest[sub.lower()] = (name, min(a, after), max(b, before))
    for name, a, b in widest.values():
        shared = sum(1 for t, _, _ in topics if name.lower() in {s.lower() for s in t.subreddits()})
        if shared > 1:
            reader.listing(name, a, b)

    return [_pull_one(reader, topic, after, before, cfg) for topic, after, before in topics]


def _pull_one(reader: SubredditReader, topic: Topic, after: datetime, before: datetime,
              cfg: PullConfig) -> TopicResult:
    """One topic's posts and comments, from reads the reader may already hold."""
    result = TopicResult(topic=topic.name, window_start=after, window_end=before)
    seen: set[str] = set()
    seen_comments: set[str] = set()

    def add_post(it: dict, sub: str) -> None:
        item = to_item(it, cfg.body_chars)
        if item is None or item.item_id in seen:
            return
        m = topic.match(item.community or sub, item.full_text, item.author)
        if m is not None:
            seen.add(item.item_id)
            result.matches.append(Match(item=item, via=m[0], matched=m[1]))

    def add_comment(it: dict) -> None:
        item = comment_item(it, body_chars=cfg.comment_chars)
        if item is None or item.item_id in seen_comments:
            return
        m = topic.match_comment(item.text, item.author)
        if m is not None:
            seen_comments.add(item.item_id)
            result.comment_matches.append(Match(item=item, via=m[0], matched=m[1]))

    for sub in topic.subreddits():
        raw, read = _read_for_topic(reader, topic, sub, after, before)
        result.reads.append(read)
        for it in raw:
            add_post(it, sub)
    for name in topic.users:
        posts, comments, read = reader.user(name, after, before)
        result.reads.append(read)
        for it in posts:
            add_post(it, str(it.get("subreddit") or ""))
        for it in comments:
            add_comment(it)
    logger.info("%s: %d posts, %d comments matched (%s)", topic.name,
                len(result.matches), len(result.comment_matches), result.status)
    return result


def pull_topic(topic: Topic, after: datetime, before: datetime, client: ArchiveClient,
               cfg: PullConfig | None = None) -> TopicResult:
    """One topic over one window."""
    return pull_topics([(topic, after, before)], client, cfg)[0]
