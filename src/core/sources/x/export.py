"""Exporting a topic for the analysis layer: its top tweets with their best
replies.

Reads x.db only. `build` returns a `TopicExport` (normalized `ContentItem`s),
written as JSON for programs or Markdown for reading or pasting into an LLM.
Ranking is local and deterministic (`pull.rank`).
"""
import json
import sqlite3
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from core.sources.models import ContentItem
from core.sources.x import store
from core.sources.x.pull import rank

SortOrder = Literal["top", "likes", "replies", "new"]

DISCLAIMER = "Aggregated public commentary from X, for research. Not investment advice."


class ExportTweet(BaseModel):
    tweet: ContentItem
    via: str                     # 'search' | 'account'
    matched: str
    replies: list[ContentItem] = Field(default_factory=list)


class TopicExport(BaseModel):
    topic: str
    label: str = ""
    spec: dict = Field(default_factory=dict)
    since: datetime | None = None
    until: datetime | None = None
    sort: SortOrder = "top"
    tweets_total: int = 0                # tweets about the topic in the window
    tweets: list[ExportTweet] = Field(default_factory=list)
    last_pull: dict | None = None        # status, cost and notes of the latest pull
    disclaimer: str = DISCLAIMER


def row_item(row: sqlite3.Row) -> ContentItem:
    """A stored tweet as a ContentItem."""
    is_reply = bool(row["is_reply"])
    return ContentItem(
        source="x", item_id=row["tweet_id"], kind="comment" if is_reply else "post",
        url=row["url"], author=row["author"], text=row["text"],
        published_at=datetime.fromisoformat(row["created_at"]), score=row["likes"],
        comment_count=row["replies"], parent_id=row["in_reply_to_id"],
        extra={"retweets": row["retweets"], "quotes": row["quotes"], "views": row["views"],
               "bookmarks": row["bookmarks"], "conversation_id": row["conversation_id"],
               "is_reply": is_reply, "lang": row["lang"], "author_name": row["author_name"],
               "author_followers": row["author_followers"], "quoted_id": row["quoted_id"]},
    )


def build(conn: sqlite3.Connection, topic: str, *, since: datetime | None = None,
          until: datetime | None = None, top: int | None = 10, replies: int = 10,
          sort: SortOrder = "top") -> TopicExport:
    """The topic's tweets in the window, ranked, each with its best stored
    replies. *top* None exports every tweet."""
    meta = conn.execute("SELECT * FROM topics WHERE name=?", (topic,)).fetchone()
    rows = store.topic_tweets(conn, topic, since=since, until=until)
    by_id = {r["tweet_id"]: r for r in rows}
    ranked = rank((row_item(r) for r in rows), sort)
    chosen = ranked if top is None else ranked[:top]
    last = store.last_pull(conn, topic)
    return TopicExport(
        topic=topic, label=meta["label"] if meta else "",
        spec=json.loads(meta["spec"]) if meta else {}, since=since, until=until, sort=sort,
        tweets_total=len(rows),
        tweets=[ExportTweet(tweet=t, via=by_id[t.item_id]["via"],
                            matched=by_id[t.item_id]["matched"],
                            replies=[row_item(r) for r in
                                     store.tweet_replies(conn, by_id[t.item_id], replies)])
                for t in chosen],
        last_pull=dict(last) if last else None,
    )


def _quote(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def stats(t: ContentItem) -> str:
    """'♥ 120 · 🔁 30 · 💬 12 · 👁 45,000'."""
    parts = [f"♥ {t.score:,}", f"🔁 {int(t.extra.get('retweets') or 0):,}",
             f"💬 {t.comment_count:,}"]
    views = int(t.extra.get("views") or 0)
    if views:
        parts.append(f"👁 {views:,}")
    return " · ".join(parts)


def _why(via: str, matched: str) -> str:
    return f"by {matched}" if via == "account" else f"matched: {matched}"


def to_markdown(exp: TopicExport, text_chars: int = 1_200, reply_chars: int = 400) -> str:
    """A readable document: header, then each tweet and its best replies."""
    lines = [f"# X — {exp.label or exp.topic}", "", f"_{exp.disclaimer}_", ""]
    window = (f"{exp.since:%Y-%m-%d}" if exp.since else "the beginning") + " → " + \
             (f"{exp.until:%Y-%m-%d}" if exp.until else "now")
    lines.append(f"- Window: {window}")
    lines.append(f"- Tweets about this topic in the window: **{exp.tweets_total}**; "
                 f"showing the top {len(exp.tweets)} by {exp.sort}")
    spec = exp.spec or {}
    if spec.get("terms"):
        lines.append(f"- Terms: {', '.join(spec['terms'])}")
    if spec.get("accounts"):
        lines.append(f"- Accounts: {', '.join('@' + a for a in spec['accounts'])}")
    if exp.last_pull:
        lp = exp.last_pull
        lines.append(f"- Last pull: {lp['started_at'][:16]} UTC ({lp['mode']}, {lp['sort']}, "
                     f"{lp['status']}, {lp['requests']} requests via {lp['provider']})")
        if lp.get("notes"):
            lines += [f"  - ⚠️ {n}" for n in lp["notes"].split("\n")]
    for i, et in enumerate(exp.tweets, 1):
        t = et.tweet
        name = t.extra.get("author_name") or t.author
        lines += ["", f"## {i}. @{t.author} ({name}) · {t.published_at:%Y-%m-%d}", "",
                  f"{stats(t)} · {_why(et.via, et.matched)}", "", t.url, "",
                  "> " + _quote(t.text, text_chars)]
        if et.replies:
            lines += ["", f"**Top replies ({len(et.replies)})**", ""]
            for r in et.replies:
                lines.append(f"- ♥ {r.score:,} @{r.author}: {_quote(r.text, reply_chars)}")
    return "\n".join(lines) + "\n"
