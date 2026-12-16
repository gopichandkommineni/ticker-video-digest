"""Pulling a topic: read its subreddits and users, keep what is about it.

No database here — this turns topics and a time window into matched
`ContentItem`s plus an honest account of what was read (`ingest` stores them).

How a subreddit is read, given what the archive is like (see `archive`):

- An **own** subreddit (every post counts) is listed: its posts over the
  window, newest first, up to `max_scan`.
- A **search** subreddit (only posts that mention a term count) is listed too
  when that is affordable: one peek at its newest page tells how busy it is,
  and if the window holds at most `max_scan` posts they are all read and the
  terms matched here. Listing is reliable; the archive's text search is not.
- When a search subreddit is too busy to list (r/stocks over a year), the
  archive's text search is tried one `search_chunk_days` slice at a time,
  per term; a slice the archive refuses is listed instead while the
  `max_scan` budget lasts. Whatever could not be read is reported.

- A listing the archive cuts short (its timeouts outlast the retries) gets one
  slower **recovery pass** from where it stopped before it is reported.
- A topic's **users** are read directly: their posts and comments over the
  window, all of them or (with terms) those that mention one.
- **Comments** that mention a term are found in each of the topic's
  subreddits with the archive's comment text search, which (unlike post
  search) answers reliably. Off for stock topics (`match_comments`).

A listing is read once per subreddit and window and shared by every topic
that needs it, so 64 stock topics searching the same five big subreddits cost
five listings, not 640 searches. User reads and comment searches are shared
the same way.

Every candidate is matched locally with whole-word patterns
(`Topic.match`), so the archive's substring hits never leak through.
"""
import logging
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field

from core.sources.models import ContentItem
from core.sources.reddit.archive import ArchiveClient, PagedRead, created
from core.sources.reddit.topics import Topic

logger = logging.getLogger(__name__)

PEEK = 100   # posts in the newest page, used to judge how busy a subreddit is


class PullConfig(BaseModel):
    """How hard a pull reads. Defaults keep a daily run to ~10 minutes."""

    max_scan: int = Field(default=3_000, ge=100)   # posts read per subreddit per window
    search_chunk_days: int = Field(default=30, ge=1)
    search_retry_delays: tuple[float, ...] = (3.0,)  # text search fails fast, then lists
    search_give_up: int = Field(default=3, ge=1)   # refused slices in a row, nothing found → list the rest
    recovery_delays: tuple[float, ...] = (20.0, 40.0)  # a listing cut short: one slower pass
    user_max_items: int = Field(default=2_000, ge=100)   # posts, and comments, per user
    comment_chunk_days: int = Field(default=30, ge=1)    # comment text search, per slice
    comment_min_days: float = Field(default=2.0, gt=0)   # a timed-out slice is halved down to this
    comment_split_reads: int = Field(default=8, ge=0)    # extra reads a slice may take by halving
    comment_max_items: int = Field(default=2_000, ge=100)  # per subreddit and term
    body_chars: int = 10_000
    comment_chars: int = 2_000


Role = Literal["own", "search", "user", "comments"]


class SubredditRead(BaseModel):
    """What was read from one place for one topic: a subreddit's posts (own or
    search), a user's posts and comments, or a subreddit's comments searched."""

    subreddit: str                  # the subreddit, or the user for role 'user'
    role: Role
    method: Literal["listing", "search", "mixed", "none"] = "listing"
    posts_read: int = 0             # items read: posts, or posts + comments
    complete: bool = True
    failed: bool = False            # nothing at all could be read
    note: str = ""

    @property
    def label(self) -> str:
        if self.role == "user":
            return f"u/{self.subreddit}"
        if self.role == "comments":
            return f"r/{self.subreddit} comments"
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


def _slices(after: datetime, before: datetime, days: int) -> list[tuple[datetime, datetime]]:
    """[after, before) cut into slices of *days*, newest first."""
    out = []
    end = before
    while end > after:
        start = max(after, end - timedelta(days=days))
        out.append((start, end))
        end = start
    return out


class SubredditReader:
    """Reads subreddits for topics, sharing each listing between topics."""

    def __init__(self, client: ArchiveClient, cfg: PullConfig | None = None) -> None:
        self.client = client
        self.cfg = cfg or PullConfig()
        self._listings: dict[str, _Listing] = {}
        self._peeks: dict[str, PagedRead] = {}
        self._users: dict[tuple, tuple[list[dict], list[dict], SubredditRead]] = {}
        self._comment_hits: dict[tuple, tuple[list[dict], list[tuple[datetime, datetime]], bool]] = {}

    # The newest page, once per subreddit and run: how busy is it?
    def _peek(self, sub: str, before: datetime) -> PagedRead:
        key = sub.lower()
        if key not in self._peeks:
            self._peeks[key] = self.client.posts(subreddit=sub, before=before, max_items=PEEK)
        return self._peeks[key]

    def affordable(self, sub: str, after: datetime, before: datetime) -> bool | None:
        """Would listing [after, before) stay within max_scan? None if unknown
        (the peek failed)."""
        peek = self._peek(sub, before)
        if not peek.ok:
            return None
        if peek.complete or len(peek.items) < PEEK:
            return True
        times = [t for t in (created(i) for i in peek.items) if t is not None]
        if not times or min(times) <= after:
            return True
        span = (max(times) - min(times)).total_seconds() or 1.0
        expected = PEEK * (before - after).total_seconds() / span
        return expected <= self.cfg.max_scan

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
                lambda a, b, n, delays=None: self.client.comment_search(
                    author=name, after=a, before=b, max_items=n, retry_delays=delays),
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

    def _comment_slice(self, sub: str, query: str, after: datetime, before: datetime,
                       ) -> tuple[list[dict], list[tuple[datetime, datetime]], bool]:
        """One slice of a comment text search. The archive times out on a
        long span of a busy subreddit, so a span it cuts short is halved and
        each half tried again, down to *comment_min_days* (the last try there
        gets the slower recovery pass) or until the slice has used its
        *comment_split_reads*. Returns (items, spans left unread, capped)."""
        items: list[dict] = []
        gaps: list[tuple[datetime, datetime]] = []
        capped = False
        budget = self.cfg.comment_split_reads
        floor = timedelta(days=self.cfg.comment_min_days)
        todo = [(after, before)]
        while todo:
            a, b = todo.pop(0)
            small = (b - a) <= floor
            want = self.cfg.comment_max_items - len(items)
            if want <= 0:
                capped = True
                break
            if small or budget <= 0:
                read = self._recovering(
                    lambda x, y, n, delays=None: self.client.comment_search(
                        subreddit=sub, body=query, after=x, before=y, max_items=n,
                        retry_delays=delays), a, b, want)
            else:
                read = self.client.comment_search(subreddit=sub, body=query, after=a,
                                                  before=b, max_items=want)
            items += read.items
            capped = capped or read.capped
            if read.complete or read.capped:
                continue
            times = [t for t in (created(i) for i in read.items) if t is not None]
            rest = (a, min(times) if times else b)          # newest first: the gap is older
            if small or budget <= 0 or rest[1] <= rest[0]:
                gaps.append(rest)
                continue
            mid = rest[0] + (rest[1] - rest[0]) / 2
            logger.info("Comment search r/%s '%s' timed out over %s–%s; trying halves",
                        sub, query, f"{rest[0]:%Y-%m-%d}", f"{rest[1]:%Y-%m-%d}")
            todo = [(mid, rest[1]), (rest[0], mid), *todo]
            budget -= 2
        gaps.sort()
        return items, gaps, capped

    def comment_hits(self, sub: str, terms: list[str], after: datetime,
                     before: datetime) -> tuple[list[dict], SubredditRead]:
        """Comments in *sub* over [after, before) whose text the archive finds
        for any of *terms*, slice by slice. Matched locally afterwards."""
        found: dict[str, dict] = {}
        unread: list[str] = []
        capped = False
        attempted = 0
        for term in terms:
            query = term.lstrip("$")
            for start, end in _slices(after, before, self.cfg.comment_chunk_days):
                attempted += 1
                ckey = (sub.lower(), query.lower(), start, end)
                if ckey not in self._comment_hits:
                    self._comment_hits[ckey] = self._comment_slice(sub, query, start, end)
                items, gaps, hit_cap = self._comment_hits[ckey]
                for it in items:
                    found.setdefault(str(it.get("id")), it)
                capped = capped or hit_cap
                if gaps:
                    unread.append(f"'{query}' {gaps[0][0]:%Y-%m-%d}–{gaps[-1][1]:%Y-%m-%d}")
        note = ""
        if unread:
            note = (f"comment search failed for {len(unread)} of {attempted} slices "
                    f"({', '.join(unread[:3])}{'…' if len(unread) > 3 else ''})")
        elif capped:
            note = f"comment search stopped at the {self.cfg.comment_max_items:,} cap for a term"
        failed = bool(unread) and len(unread) == attempted
        return list(found.values()), SubredditRead(
            subreddit=sub, role="comments", method="none" if failed else "search",
            posts_read=len(found), complete=not unread and not capped, failed=failed, note=note)

    def search(self, sub: str, terms: list[str], after: datetime,
               before: datetime) -> tuple[list[dict], str, bool, str]:
        """Posts in [after, before) the archive's text search finds for *terms*,
        slice by slice; refused slices are listed while the budget lasts.
        Returns (items, method, complete, note)."""
        found: dict[str, dict] = {}
        failed: list[tuple[datetime, datetime]] = []
        refused_in_a_row = 0
        for start, end in _slices(after, before, self.cfg.search_chunk_days):
            if not found and refused_in_a_row >= self.cfg.search_give_up:
                failed.append((start, end))   # the archive can't search this one; list it
                continue
            for term in terms:
                query = term.lstrip("$")
                read = self.client.posts(subreddit=sub, query=query, after=start, before=end,
                                         max_items=self.cfg.max_scan,
                                         retry_delays=self.cfg.search_retry_delays)
                for it in read.items:
                    found.setdefault(str(it.get("id")), it)
                if not read.complete:
                    failed.append((start, end))
                    refused_in_a_row += 1
                    break           # this slice gets listed; no need for its other terms
            else:
                refused_in_a_row = 0
        method = "search"
        unread: list[str] = []
        budget = self.cfg.max_scan
        for start, end in failed:
            method = "mixed"
            if budget <= 0:
                unread.append(f"{start:%Y-%m-%d}–{end:%Y-%m-%d}")
                continue
            read = self._recovering(
                lambda a, b, n, delays=None: self.client.posts(
                    subreddit=sub, after=a, before=b, max_items=n, retry_delays=delays),
                start, end, budget)
            budget -= len(read.items)
            for it in read.items:
                found.setdefault(str(it.get("id")), it)
            if not read.complete:
                unread.append(f"{start:%Y-%m-%d}–{end:%Y-%m-%d}")
        note = ""
        if unread:
            note = (f"text search refused and listing incomplete for {len(unread)} of "
                    f"{len(_slices(after, before, self.cfg.search_chunk_days))} slices "
                    f"({', '.join(unread[:3])}{'…' if len(unread) > 3 else ''})")
        return list(found.values()), method, not unread, note


# --- pulling topics -----------------------------------------------------------------

def _read_for_topic(reader: SubredditReader, topic: Topic, sub: str, after: datetime,
                    before: datetime) -> tuple[list[dict], SubredditRead]:
    role: Literal["own", "search"] = "own" if topic.is_own(sub) else "search"
    if role == "own" or reader.affordable(sub, after, before) is not False:
        items, complete, note = reader.listing(sub, after, before)
        failed = not items and not complete and note.startswith("could not")
        return items, SubredditRead(subreddit=sub, role=role, method="none" if failed else "listing",
                                    posts_read=len(items), complete=complete, failed=failed,
                                    note=note)
    items, method, complete, note = reader.search(sub, topic.terms, after, before)
    return items, SubredditRead(subreddit=sub, role=role, method=method, posts_read=len(items),
                                complete=complete, note=note)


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
        if shared > 1 and reader.affordable(name, a, b):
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
        m = topic.match_comment(item.community, item.text, item.author)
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
    if topic.match_comments and topic.terms:
        for sub in topic.subreddits():
            raw, read = reader.comment_hits(sub, topic.terms, after, before)
            result.reads.append(read)
            for it in raw:
                add_comment(it)
    logger.info("%s: %d posts, %d comments matched (%s)", topic.name,
                len(result.matches), len(result.comment_matches), result.status)
    return result


def pull_topic(topic: Topic, after: datetime, before: datetime, client: ArchiveClient,
               cfg: PullConfig | None = None) -> TopicResult:
    """One topic over one window."""
    return pull_topics([(topic, after, before)], client, cfg)[0]
