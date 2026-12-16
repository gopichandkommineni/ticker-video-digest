"""An in-memory Arctic Shift for the Reddit source's tests — no network.

`FakeArchive` answers the same calls as `ArchiveClient` (posts, posts_by_ids,
comments, comment_search, subreddit, subreddits_by_prefix) from posts and
comments you give it, honouring windows, caps and newest-first order, and can
be told to refuse text search or a listing, or to cut a listing short, so the
fallbacks and the recovery pass get exercised.
"""
from datetime import UTC, datetime, timedelta

from core.sources.reddit.archive import ArchiveResponse, PagedRead, created

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


def post(pid: str, sub: str, title: str = "", body: str = "", *, hours_ago: float = 5,
         score: int = 1, comments: int = 0, author: str = "someone") -> dict:
    """An archive post as Arctic Shift returns it."""
    return {
        "id": pid, "subreddit": sub, "title": title, "selftext": body, "author": author,
        "score": score, "num_comments": comments, "permalink": f"/r/{sub}/comments/{pid}/x/",
        "created_utc": (NOW - timedelta(hours=hours_ago)).timestamp(), "is_self": True,
    }


def comment(cid: str, post_id: str, body: str, score: int = 1, author: str = "c", *,
            sub: str = "x", hours_ago: float = 1, link_title: str = "") -> dict:
    """An archive comment as Arctic Shift returns it."""
    return {"id": cid, "link_id": f"t3_{post_id}", "parent_id": f"t3_{post_id}", "body": body,
            "score": score, "author": author, "subreddit": sub, "link_title": link_title,
            "permalink": f"/r/{sub}/comments/{post_id}/x/{cid}/",
            "created_utc": (NOW - timedelta(hours=hours_ago)).timestamp()}


class FakeArchive:
    def __init__(self, posts: list[dict] | None = None,
                 comments: dict[str, list[dict]] | None = None,
                 subreddits: list[dict] | None = None,
                 loose_comments: list[dict] | None = None) -> None:
        self.data = list(posts or [])
        self.comment_data = comments or {}       # post id → its comment thread
        self.loose = list(loose_comments or [])  # more comments, only found by comment_search
        self.subs = subreddits or []
        self.refuse_search: set[str] = set()     # subreddits whose text search always fails
        self.refuse_listing: set[str] = set()    # subreddits that cannot be listed at all
        self.cut_short: set[str] = set()         # listings that stop halfway, unless retried slowly
        self.refuse_comment_search: set[str] = set()
        self.comment_span_days: float | None = None  # comment searches longer than this time out
        self.log: list[dict] = []                # every posts() call, for assertions
        self.calls = 0

    def posts(self, *, subreddit=None, author=None, query=None, after=None, before=None,
              max_items=500, retry_delays=None) -> PagedRead:
        self.calls += 1
        self.log.append({"subreddit": subreddit, "author": author, "query": query,
                         "after": after, "before": before, "max_items": max_items})
        key = (subreddit or "").lower()
        if query and key in self.refuse_search:
            return PagedRead(status=422, error="Timeout. Maybe slow down a bit")
        if not query and key in self.refuse_listing:
            return PagedRead(status=422, error="Timeout. Maybe slow down a bit")
        cut = not query and key in self.cut_short and retry_delays is None
        rows = []
        for p in self.data:
            ts = created(p)
            if subreddit and p["subreddit"].lower() != key:
                continue
            if author and p["author"] != author:
                continue
            if query and query.lower() not in f"{p['title']} {p['selftext']}".lower():
                continue
            if after and ts < after:
                continue
            if before and ts >= before:
                continue
            rows.append(p)
        rows.sort(key=lambda p: p["created_utc"], reverse=True)
        # Like the real archive, a read that fills its cap can't know whether
        # more was left, so it is reported as capped.
        capped = len(rows) >= max_items
        if cut and len(rows) > 1:
            return PagedRead(status=200, items=rows[: len(rows) // 2], complete=False,
                             error="Timeout. Maybe slow down a bit", pages=1)
        return PagedRead(status=200, items=rows[:max_items], complete=not capped,
                         capped=capped, pages=1)

    def posts_by_ids(self, ids: list[str], retry_delays=None) -> ArchiveResponse:
        self.calls += 1
        want = {i.removeprefix("t3_") for i in ids}
        return ArchiveResponse(status=200, items=[p for p in self.data if p["id"] in want])

    def comment_search(self, *, subreddit=None, author=None, body=None, after=None,
                       before=None, max_items=1000, retry_delays=None) -> PagedRead:
        self.calls += 1
        self.log.append({"comments": True, "subreddit": subreddit, "author": author,
                         "body": body, "after": after, "before": before})
        if subreddit and subreddit.lower() in self.refuse_comment_search:
            return PagedRead(status=422, error="Timeout. Maybe slow down a bit")
        if (self.comment_span_days and after and before
                and (before - after).total_seconds() > self.comment_span_days * 86400):
            return PagedRead(status=422, error="Timeout. Maybe slow down a bit")
        pool = self.loose + [c for thread in self.comment_data.values() for c in thread]
        rows = []
        for c in pool:
            ts = created(c)
            if subreddit and c.get("subreddit", "").lower() != subreddit.lower():
                continue
            if author and c["author"] != author:
                continue
            if body and body.lower() not in c["body"].lower():
                continue
            if (after and ts < after) or (before and ts >= before):
                continue
            rows.append(c)
        rows.sort(key=lambda c: c["created_utc"], reverse=True)
        capped = len(rows) >= max_items
        return PagedRead(status=200, items=rows[:max_items], complete=not capped,
                         capped=capped, pages=1)

    def comments(self, post_id: str, limit: int = 100) -> ArchiveResponse:
        self.calls += 1
        return ArchiveResponse(status=200, items=self.comment_data.get(post_id, []))

    def subreddit(self, name: str) -> dict | None:
        for s in self.subs:
            if s["display_name"].lower() == name.lower():
                return s
        return {"display_name": name, "subscribers": 0}

    def subreddits_by_prefix(self, prefix: str, limit: int = 15) -> ArchiveResponse:
        hits = [s for s in self.subs if s["display_name"].lower().startswith(prefix.lower())]
        return ArchiveResponse(status=200, items=hits[:limit])
