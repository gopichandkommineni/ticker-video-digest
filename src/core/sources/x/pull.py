"""Pulling a topic: search X for it, keep the tweets that are about it.

No database here — this turns a topic and a time window into matched
`ContentItem`s plus an honest account of what was read (`ingest` stores them).

A topic becomes one or more X searches (`Topic.queries`): its terms across all
of X, and its accounts. Each search is paged up to a cap — every page is a paid
request — newest first ("latest", for following a topic day by day: complete
means the whole window was read) or in X's engagement order ("top", for
research: the most-liked tweets about it). Every result is re-checked locally
with whole-word patterns (`Topic.match`), because X's search also matches
links, names and quoted tweets.

Replies are what comments are on Reddit: `fetch_replies` reads a tweet's
conversation, so the top tweets can be read with their best replies.
"""
import logging
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field

from core.sources.models import ContentItem
from core.sources.x.client import SearchResult, Sort, XClient, tweet_time
from core.sources.x.topics import Topic

logger = logging.getLogger(__name__)


class PullConfig(BaseModel):
    """How much a pull reads. Each page of ~20 tweets is one paid request."""

    sort: Sort = "latest"
    max_items: int = Field(default=500, ge=20)     # tweets read per search per window
    text_chars: int = 4_000


Role = Literal["search", "account"]


class QueryRead(BaseModel):
    """One X search made for a topic, and how it went."""

    query: str
    role: Role
    sort: Sort
    read: int = 0                   # tweets X returned in the window
    kept: int = 0                   # of those, about the topic
    complete: bool = True
    failed: bool = False            # nothing at all could be read
    note: str = ""

    @property
    def label(self) -> str:
        return "all of X" if self.role == "search" else self.query.split(" ")[0].strip("()")


class Match(BaseModel):
    """A tweet that is about the topic, and why."""

    item: ContentItem
    via: Literal["search", "account"]
    matched: str                    # the terms that hit, or the account


class TopicResult(BaseModel):
    topic: str
    window_start: datetime
    window_end: datetime
    matches: list[Match] = Field(default_factory=list)
    reads: list[QueryRead] = Field(default_factory=list)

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


# --- provider tweet → ContentItem -------------------------------------------------

def _int(value: object) -> int:
    try:
        return int(value or 0)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return 0


def to_item(raw: dict, text_chars: int = 4_000) -> ContentItem | None:
    """A provider tweet as a ContentItem; None without an id or a time.

    score is likes and comment_count is replies; retweets, quotes, views and
    the thread it belongs to go in `extra`. A reply is kind 'comment', with
    the tweet it answers as its parent.
    """
    tid = str(raw.get("id") or "")
    when = tweet_time(raw)
    if not tid or when is None:
        return None
    author = raw.get("author") if isinstance(raw.get("author"), dict) else {}
    handle = str(author.get("userName") or author.get("screen_name") or "")
    reply_to = raw.get("inReplyToId") or None
    is_reply = bool(raw.get("isReply")) or bool(reply_to)
    quoted = raw.get("quoted_tweet") if isinstance(raw.get("quoted_tweet"), dict) else {}
    extra: dict = {
        "retweets": _int(raw.get("retweetCount")),
        "quotes": _int(raw.get("quoteCount")),
        "views": _int(raw.get("viewCount")),
        "bookmarks": _int(raw.get("bookmarkCount")),
        "conversation_id": str(raw.get("conversationId") or tid),
        "is_reply": is_reply,
        "lang": str(raw.get("lang") or ""),
        "author_name": str(author.get("name") or ""),
        "author_followers": _int(author.get("followers")),
    }
    if quoted.get("id"):
        extra["quoted_id"] = str(quoted["id"])
    url = str(raw.get("url") or raw.get("twitterUrl") or "")
    if not url:
        url = f"https://x.com/{handle or 'i'}/status/{tid}"
    return ContentItem(
        source="x", item_id=tid, kind="comment" if is_reply else "post", url=url,
        author=handle, text=str(raw.get("text") or "")[:text_chars], published_at=when,
        score=_int(raw.get("likeCount")), comment_count=_int(raw.get("replyCount")),
        parent_id=str(reply_to) if reply_to else None, extra=extra,
    )


def engagement(item: ContentItem) -> int:
    """One number for "how much did people care": likes, with retweets and
    replies weighted up because they take more effort."""
    return item.score + 2 * _int(item.extra.get("retweets")) + item.comment_count


def rank(items: Iterable[ContentItem], by: str = "top") -> list[ContentItem]:
    """top: engagement · likes: likes · replies: replies · new: newest first."""
    if by == "new":
        key = lambda i: (i.published_at, 0)
    elif by == "likes":
        key = lambda i: (i.score, engagement(i))
    elif by == "replies":
        key = lambda i: (i.comment_count, engagement(i))
    else:
        key = lambda i: (engagement(i), i.score)
    return sorted(items, key=key, reverse=True)


# --- pulling -----------------------------------------------------------------------

def _read(result: SearchResult, role: Role, query: str, sort: Sort, max_items: int) -> QueryRead:
    read = QueryRead(query=query, role=role, sort=sort, read=len(result.items),
                     complete=result.complete or (sort == "top" and result.capped))
    if result.error:
        read.complete = False
        read.failed = not result.items
        read.note = (f"stopped after {len(result.items)} tweets: " if result.items
                     else "nothing read: ") + result.error
    elif result.capped and sort == "latest":
        read.note = (f"stopped at the cap of {max_items} tweets before the window's start "
                     "(raise --max to read further back)")
    return read


def pull_topic(topic: Topic, after: datetime, before: datetime, client: XClient,
               cfg: PullConfig | None = None) -> TopicResult:
    """Search X for *topic* over [after, before) and keep what is about it."""
    cfg = cfg or PullConfig()
    out = TopicResult(topic=topic.name, window_start=after, window_end=before)
    best: dict[str, Match] = {}
    for query, role in topic.queries():
        res = client.search(query, after=after, before=before, sort=cfg.sort,
                            max_items=cfg.max_items)
        read = _read(res, role, query, cfg.sort, cfg.max_items)  # type: ignore[arg-type]
        for raw in res.items:
            item = to_item(raw, cfg.text_chars)
            if item is None:
                continue
            hit = topic.match(item.text, item.author)
            if hit is None:
                continue
            read.kept += 1
            via, matched = hit
            old = best.get(item.item_id)
            if old is None or (old.via == "search" and via == "account"):
                best[item.item_id] = Match(item=item, via=via, matched=matched)  # type: ignore[arg-type]
        out.reads.append(read)
        logger.info("X %s · %s: %d read, %d about the topic%s", topic.name, read.label,
                    read.read, read.kept, "" if read.complete else " (incomplete)")
    out.matches = list(best.values())
    return out


def fetch_replies(client: XClient, tweet: ContentItem, *, max_items: int = 100,
                  keep: int = 10, now: datetime | None = None,
                  text_chars: int = 2_000) -> tuple[list[ContentItem], str]:
    """The best replies in *tweet*'s conversation (its author's own thread
    continuations included). Returns (replies by engagement, error or "")."""
    if tweet.comment_count == 0:
        return [], ""
    conversation = str(tweet.extra.get("conversation_id") or tweet.item_id)
    res = client.search(f"conversation_id:{conversation}", after=tweet.published_at,
                        before=now or datetime.now(tz=UTC), sort="latest", max_items=max_items)
    items = [i for i in (to_item(r, text_chars) for r in res.items)
             if i is not None and i.item_id != tweet.item_id]
    return rank(items, "top")[:keep], res.error
