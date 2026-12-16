"""Exporting a topic for the analysis layer: top posts with their comments,
and the top comments elsewhere that are about the topic.

Reads reddit.db only. `build` returns a `TopicExport` (normalized
`ContentItem`s), written as JSON for programs or Markdown for reading or
pasting into an LLM. Ranking is local and deterministic: the archive has no
relevance order of its own.
"""
import json
import sqlite3
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from core.sources.models import ContentItem
from core.sources.reddit import store
from core.sources.reddit.pull import rank

SortOrder = Literal["top", "comments", "new"]

DISCLAIMER = ("Aggregated public commentary from Reddit, for research. "
              "Not investment advice.")


class ExportPost(BaseModel):
    post: ContentItem
    via: str                     # 'subreddit' | 'user' | 'search'
    matched: str
    comments: list[ContentItem] = Field(default_factory=list)


class ExportComment(BaseModel):
    """A comment about the topic — it mentions a term, or a followed user wrote
    it — with the thread it is in."""

    comment: ContentItem
    via: str                     # 'search' | 'user'
    matched: str
    thread_title: str = ""
    thread_url: str = ""


class TopicExport(BaseModel):
    topic: str
    label: str = ""
    spec: dict = Field(default_factory=dict)
    since: datetime | None = None
    until: datetime | None = None
    sort: SortOrder = "top"
    posts_total: int = 0                 # matched posts in the window
    posts: list[ExportPost] = Field(default_factory=list)
    comments_total: int = 0              # matched comments in the window
    comments: list[ExportComment] = Field(default_factory=list)
    last_pull: dict | None = None        # status and notes of the latest pull
    disclaimer: str = DISCLAIMER


def _post_item(row: sqlite3.Row) -> ContentItem:
    return ContentItem(
        source="reddit", item_id=row["post_id"], kind="post", url=row["url"],
        author=row["author"], title=row["title"], text=row["body"],
        published_at=datetime.fromisoformat(row["created_at"]), community=row["subreddit"],
        score=row["score"], comment_count=row["num_comments"],
    )


def _comment_item(row: sqlite3.Row, subreddit: str) -> ContentItem:
    return ContentItem(
        source="reddit", item_id=row["comment_id"], kind="comment", author=row["author"],
        text=row["body"], published_at=datetime.fromisoformat(row["created_at"]),
        community=subreddit, score=row["score"], parent_id=row["parent_id"],
        url=f"https://reddit.com/comments/{row['post_id']}/_/{row['comment_id']}",
        extra={"post_id": row["post_id"]},
    )


def _matched_comment(row: sqlite3.Row) -> ExportComment:
    item = _comment_item(row, row["thread_subreddit"] or "")
    return ExportComment(
        comment=item, via=row["via"], matched=row["matched"],
        thread_title=row["thread_title"] or "",
        thread_url=row["thread_url"] or f"https://reddit.com/comments/{row['post_id']}",
    )


def build(
    conn: sqlite3.Connection, topic: str, *, since: datetime | None = None,
    until: datetime | None = None, top: int | None = 10, comments: int = 10,
    sort: SortOrder = "top", top_comments: int | None = None,
) -> TopicExport:
    """The topic's posts in the window, ranked, each with its top comments;
    then its matched comments, ranked the same way. *top* None exports every
    post (and every matched comment); *top_comments* defaults to *top*."""
    meta = conn.execute("SELECT * FROM topics WHERE name=?", (topic,)).fetchone()
    rows = store.topic_posts(conn, topic, since=since, until=until)
    by_id = {r["post_id"]: r for r in rows}
    ranked = rank((_post_item(r) for r in rows), sort)
    chosen = ranked if top is None else ranked[:top]
    last = conn.execute(
        "SELECT mode, started_at, window_start, window_end, status, posts_matched, "
        "comments_matched, notes FROM topic_pulls WHERE topic=? ORDER BY pull_id DESC LIMIT 1",
        (topic,),
    ).fetchone()
    crows = store.topic_comments(conn, topic, since=since, until=until)
    cbest = sorted((_matched_comment(r) for r in crows),
                   key=(lambda c: c.comment.published_at) if sort == "new"
                   else (lambda c: c.comment.score), reverse=True)
    n_comments = top if top_comments is None else top_comments
    if n_comments is not None:
        cbest = cbest[:n_comments]
    return TopicExport(
        topic=topic, label=meta["label"] if meta else "",
        spec=json.loads(meta["spec"]) if meta else {},
        since=since, until=until, sort=sort, posts_total=len(rows),
        posts=[ExportPost(post=p, via=by_id[p.item_id]["via"], matched=by_id[p.item_id]["matched"],
                          comments=[_comment_item(c, p.community)
                                    for c in store.post_comments(conn, p.item_id, comments)])
               for p in chosen],
        comments_total=len(crows), comments=cbest,
        last_pull=dict(last) if last else None,
    )


def _quote(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def to_markdown(exp: TopicExport, body_chars: int = 1_200, comment_chars: int = 500) -> str:
    """A readable digest-ready document: header, then each post and its comments."""
    title = exp.label or exp.topic
    lines = [f"# Reddit — {title}", "", f"_{exp.disclaimer}_", ""]
    window = (f"{exp.since:%Y-%m-%d}" if exp.since else "the beginning") + " → " + \
             (f"{exp.until:%Y-%m-%d}" if exp.until else "now")
    lines.append(f"- Window: {window}")
    lines.append(f"- Posts about this topic in the window: **{exp.posts_total}**; "
                 f"showing the top {len(exp.posts)} by {exp.sort}")
    if exp.comments_total:
        lines.append(f"- Comments about it (in other threads too): **{exp.comments_total}**; "
                     f"showing the top {len(exp.comments)}")
    spec = exp.spec or {}
    if spec.get("terms"):
        lines.append(f"- Terms: {', '.join(spec['terms'])}")
    if spec.get("own_subreddits"):
        lines.append(f"- Every post in: {', '.join('r/' + s for s in spec['own_subreddits'])}")
    if spec.get("search_subreddits"):
        lines.append(f"- Term matches in: {', '.join('r/' + s for s in spec['search_subreddits'])}")
    if spec.get("users"):
        lines.append(f"- Posts and comments by: {', '.join('u/' + u for u in spec['users'])}")
    if exp.last_pull:
        lp = exp.last_pull
        lines.append(f"- Last pull: {lp['started_at'][:16]} UTC ({lp['mode']}, {lp['status']})")
        if lp.get("notes"):
            lines += [f"  - ⚠️ {n}" for n in lp["notes"].split("\n")]
    for i, ep in enumerate(exp.posts, 1):
        p = ep.post
        lines += ["", f"## {i}. {p.title or '(untitled)'}", "",
                  (f"r/{p.community} · u/{p.author} · {p.published_at:%Y-%m-%d} · "
                   f"▲ {p.score} · 💬 {p.comment_count} · "
                   f"{_why(ep.via, ep.matched)}"),
                  "", p.url]
        if p.text:
            lines += ["", "> " + _quote(p.text, body_chars)]
        if ep.comments:
            lines += ["", f"**Top comments ({len(ep.comments)})**", ""]
            for c in ep.comments:
                lines.append(f"- ▲ {c.score} u/{c.author}: {_quote(c.text, comment_chars)}")
    if exp.comments:
        lines += ["", "---", "", f"## Comments about {title}", "",
                  ("_Comments that mention the topic (or were written by a followed user), "
                   "wherever they were posted._")]
        for i, ec in enumerate(exp.comments, 1):
            c = ec.comment
            thread = ec.thread_title or "(thread)"
            lines += ["", (f"{i}. ▲ {c.score} · u/{c.author} · r/{c.community} · "
                           f"{c.published_at:%Y-%m-%d} · {_why(ec.via, ec.matched)}"),
                      f"   on “{_quote(thread, 120)}” — {ec.thread_url}",
                      f"   > {_quote(c.text, comment_chars)}"]
    return "\n".join(lines) + "\n"


def _why(via: str, matched: str) -> str:
    if via == "subreddit":
        return f"every post in r/{matched}"
    if via == "user":
        return f"by {matched}"
    return f"matched: {matched}"
