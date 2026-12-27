"""An in-memory X for the X source's tests — no network, no cost.

`tweet()` builds a provider tweet object as GetXAPI / twitterapi.io return it
(the id encodes its time, as X's do). `FakeX` answers `search()` like
`XClient`: the window, newest-first or most-liked order, the cap, and a
`conversation_id:` search for replies. It can be told to fail a query.
"""
from datetime import UTC, datetime, timedelta

from core.sources.x.client import SearchResult, tweet_time

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)
_EPOCH_MS = 1288834974657
_seq = 0


def tweet_id(when: datetime) -> str:
    """An X-style id for a tweet posted at *when* (unique per call)."""
    global _seq
    _seq = (_seq + 1) % 4096
    return str(((int(when.timestamp() * 1000) - _EPOCH_MS) << 22) | _seq)


def tweet(text: str, *, author: str = "someone", hours_ago: float = 5, likes: int = 0,
          retweets: int = 0, replies: int = 0, views: int = 0, reply_to: str | None = None,
          conversation: str | None = None, lang: str = "en", tid: str | None = None) -> dict:
    when = NOW - timedelta(hours=hours_ago)
    tid = tid or tweet_id(when)
    return {
        "type": "tweet", "id": tid, "url": f"https://x.com/{author}/status/{tid}",
        "text": text, "retweetCount": retweets, "replyCount": replies, "likeCount": likes,
        "quoteCount": 0, "viewCount": views, "bookmarkCount": 0, "lang": lang,
        "createdAt": when.strftime("%a %b %d %H:%M:%S +0000 %Y"),
        "isReply": reply_to is not None, "inReplyToId": reply_to,
        "conversationId": conversation or tid,
        "author": {"type": "user", "userName": author, "name": author.title(),
                   "id": str(abs(hash(author)) % 10**9), "followers": 100},
    }


class FakeX:
    """Answers `search` from the tweets it is given."""

    provider = "getxapi"

    def __init__(self, tweets: list[dict] | None = None) -> None:
        self.tweets = list(tweets or [])
        self.fail: dict[str, str] = {}       # query substring → error
        self.log: list[dict] = []
        self.calls = 0

    def search(self, query: str, *, after: datetime, before: datetime, sort: str = "latest",
               max_items: int = 500) -> SearchResult:
        self.log.append({"query": query, "after": after, "before": before, "sort": sort,
                         "max_items": max_items})
        self.calls += 1
        for needle, error in self.fail.items():
            if needle in query:
                return SearchResult(status=429, error=error, pages=1)
        if query.startswith("conversation_id:"):
            conv = query.split(":", 1)[1].split()[0]
            pool = [t for t in self.tweets if t["conversationId"] == conv]
        else:
            pool = [t for t in self.tweets if not t["isReply"]]
        pool = [t for t in pool if after <= tweet_time(t) < before]
        if sort == "top":
            pool.sort(key=lambda t: t["likeCount"], reverse=True)
        else:
            pool.sort(key=lambda t: tweet_time(t), reverse=True)
        capped = len(pool) > max_items
        self.calls += max(0, (min(len(pool), max_items) - 1) // 20)   # ~20 a page
        return SearchResult(status=200, items=pool[:max_items], complete=not capped,
                            capped=capped, pages=1)
