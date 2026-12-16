"""Storing pulls: one-off research pulls and the daily run, into reddit.db.

    pull_once(topic, after, before)   research: read a window (a year, say),
                                      store every matching post, fetch the top
                                      comments on the top posts
    run_daily(topics)                 follow: for each topic, read from its
                                      last good pull (minus an overlap, since
                                      the archive fills scores in late) to
                                      now, store, fetch comments, trim

A topic's posts are linked to it in `item_topics`; a stock topic's also in
`post_tickers`, which the daily digest reads. Comments that matched a topic
are linked in `comment_topics`, and the threads they are in are stored too, so
each reads in context.
"""
import logging
import math
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from core.sources.models import ContentItem
from core.sources.reddit import store
from core.sources.reddit.archive import ArchiveClient
from core.sources.reddit.pull import (
    Match,
    PullConfig,
    SubredditRead,
    TopicResult,
    comment_item,
    pull_topics,
    rank,
    to_item,
)
from core.sources.reddit.topics import Topic

logger = logging.getLogger(__name__)


class IngestConfig(BaseModel):
    """Every tunable of storing. Defaults keep reddit.db small enough to commit daily."""

    pull: PullConfig = Field(default_factory=PullConfig)
    # A research pull reads deeper than the daily run: a year of a mid-size
    # subreddit is a few thousand posts.
    once_max_scan: int = 10_000
    overlap_days: int = 3            # re-read: the archive fills posts and scores in late
    max_window_days: int = 14        # a long outage doesn't become one enormous run
    # Comments.
    top_comments: int = 10           # comments kept per post
    comment_chars: int = 2_000
    once_comment_posts: int = 10     # a research pull: comments on its top N posts
    daily_comment_posts: int = 3     # a daily pull: comments on each topic's top N new posts
    comment_min_score: int = 20      # plus every notable post (score or comments) …
    comment_min_comments: int = 15
    comment_fresh_days: int = 3      # … refetched while young
    comment_refetch_hours: int = 20
    comment_posts_per_run: int = 150
    # Retention of stock-topic posts (kept topics are never trimmed).
    keep_days: int = 90
    quiet_days: int = 14
    quiet_score: int = 5
    quiet_comments: int = 3


class PullReport(BaseModel):
    """One topic, pulled once."""

    topic: str
    mode: Literal["once", "daily"]
    window_start: datetime
    window_end: datetime
    status: Literal["ok", "partial", "failed"]
    posts_matched: int = 0
    posts_new: int = 0
    posts_updated: int = 0
    own_posts: int = 0
    search_posts: int = 0
    user_posts: int = 0
    comments_matched: int = 0        # comments about the topic (mention a term, or a user's)
    comments_new: int = 0
    comments_saved: int = 0          # top comments fetched for the topic's top posts
    reads: list[SubredditRead] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class DailyReport(BaseModel):
    run_id: int
    status: str
    topics: list[PullReport] = Field(default_factory=list)
    posts_new: int = 0
    posts_updated: int = 0
    comments_saved: int = 0
    pruned: int = 0
    errors: list[str] = Field(default_factory=list)
    requests: int = 0
    db_bytes: int = 0


# --- storing ------------------------------------------------------------------------

def _save_topic(conn: sqlite3.Connection, topic: Topic, now: datetime) -> None:
    store.save_topic(conn, topic.name, topic.title,
                     topic.model_dump(mode="json", exclude={"follow"}), topic.keep, now)


def _store_matches(conn: sqlite3.Connection, topic: Topic, matches: list[Match],
                   now: datetime) -> tuple[int, int]:
    new = updated = 0
    for m in matches:
        it = m.item
        is_new = store.upsert_post(
            conn, post_id=it.item_id, subreddit=it.community, author=it.author,
            title=it.title, body=it.text, url=it.url, created_at=it.published_at,
            score=it.score, num_comments=it.comment_count, now=now,
        )
        store.link_topic(conn, it.item_id, topic.name, m.via, m.matched, now)
        if topic.ticker:
            store.link_ticker(conn, it.item_id, topic.ticker, m.via, m.matched)
        new += is_new
        updated += not is_new
    return new, updated


def _store_comment_matches(conn: sqlite3.Connection, client: ArchiveClient, topic: Topic,
                           matches: list[Match], now: datetime,
                           cfg: IngestConfig) -> tuple[int, list[str]]:
    """Store matched comments, link them, and fetch the threads they are in
    that aren't stored yet. Returns (new comments, errors)."""
    new = 0
    for m in matches:
        c = m.item
        row = {**_comment_row(c), "post_id": str(c.extra.get("post_id") or ""),
               "post_title": str(c.extra.get("post_title") or "")}
        new += store.upsert_comment(conn, row, now)
        store.link_comment(conn, c.item_id, topic.name, m.via, m.matched, now)
    conn.commit()
    errors: list[str] = []
    missing = store.missing_posts(conn, [str(m.item.extra.get("post_id")) for m in matches])
    if missing:
        # Runs straight after a burst of searches, so it gets the patient retries.
        resp = client.posts_by_ids(missing, retry_delays=cfg.pull.recovery_delays or None)
        for raw in resp.items:
            it = to_item(raw, cfg.pull.body_chars)
            if it is not None:
                store.upsert_post(conn, post_id=it.item_id, subreddit=it.community,
                                  author=it.author, title=it.title, body=it.text, url=it.url,
                                  created_at=it.published_at, score=it.score,
                                  num_comments=it.comment_count, now=now)
        conn.commit()
        if not resp.ok:
            errors.append(f"threads of matched comments: {resp.error or f'HTTP {resp.status}'} "
                          "(the comments are stored with their thread titles)")
    return new, errors


def fetch_comments(conn: sqlite3.Connection, client: ArchiveClient, post_ids: list[str],
                   cfg: IngestConfig, now: datetime) -> tuple[int, list[str]]:
    """Fetch and store the top comments of each post. Returns (saved, errors)."""
    saved, errors = 0, []
    for post_id in post_ids:
        resp = client.comments(post_id)
        if not resp.ok:
            errors.append(f"comments {post_id}: {resp.error or f'HTTP {resp.status}'}")
            continue
        items = [c for c in (comment_item(r, post_id, cfg.comment_chars) for r in resp.items) if c]
        items = rank(items, "top")[: cfg.top_comments]
        saved += store.save_comments(conn, post_id, [_comment_row(c) for c in items], now)
        conn.commit()
    return saved, errors


def _comment_row(c: ContentItem) -> dict:
    return {"comment_id": c.item_id, "parent_id": c.parent_id, "author": c.author,
            "body": c.text, "score": c.score, "created_at": store.iso(c.published_at),
            "subreddit": c.community}


def _top_posts_due(conn: sqlite3.Connection, matches: list[Match], n: int, cfg: IngestConfig,
                   now: datetime) -> list[str]:
    """The topic's top *n* posts whose comments are missing or stale."""
    out = []
    for item in rank((m.item for m in matches), "top"):
        if len(out) >= n:
            break
        if store.comments_due(conn, item.item_id, now=now, fresh_days=cfg.comment_fresh_days,
                              refetch_hours=cfg.comment_refetch_hours):
            out.append(item.item_id)
    return out


def _report(topic: Topic, result: TopicResult, mode: Literal["once", "daily"],
            new: int, updated: int) -> PullReport:
    return PullReport(
        topic=topic.name, mode=mode, window_start=result.window_start,
        window_end=result.window_end, status=result.status,
        posts_matched=len(result.matches), posts_new=new, posts_updated=updated,
        own_posts=sum(m.via == "subreddit" for m in result.matches),
        search_posts=sum(m.via == "search" for m in result.matches),
        user_posts=sum(m.via == "user" for m in result.matches),
        comments_matched=len(result.comment_matches),
        reads=result.reads, notes=result.notes,
    )


# --- research: once -------------------------------------------------------------------

def pull_once(
    topic: Topic,
    after: datetime,
    before: datetime | None = None,
    *,
    db_path: Path | None = None,
    client: ArchiveClient | None = None,
    cfg: IngestConfig | None = None,
    now: datetime | None = None,
    comment_posts: int | None = None,
) -> PullReport:
    """Pull *topic* over [after, before) once and store it: matching posts and
    comments, and the top comments on the top posts."""
    cfg = cfg or IngestConfig()
    client = client or ArchiveClient()
    now = now or datetime.now(tz=UTC)
    before = before or now
    pull_cfg = cfg.pull.model_copy(update={"max_scan": max(cfg.pull.max_scan, cfg.once_max_scan)})
    conn = store.connect(db_path)
    try:
        result = pull_topics([(topic, after, before)], client, pull_cfg)[0]
        _save_topic(conn, topic, now)
        new, updated = _store_matches(conn, topic, result.matches, now)
        conn.commit()
        report = _report(topic, result, "once", new, updated)
        report.comments_new, errors = _store_comment_matches(
            conn, client, topic, result.comment_matches, now, cfg)
        report.notes += errors
        n = cfg.once_comment_posts if comment_posts is None else comment_posts
        due = _top_posts_due(conn, result.matches, n, cfg, now)
        report.comments_saved, errors = fetch_comments(conn, client, due, cfg, now)
        report.notes += errors
        store.record_pull(conn, run_id=None, topic=topic.name, mode="once", started_at=now,
                          window_start=after, window_end=before, status=report.status,
                          posts_matched=report.posts_matched, posts_new=new,
                          comments_saved=report.comments_saved, notes=report.notes,
                          comments_matched=report.comments_matched)
        conn.commit()
        return report
    finally:
        conn.close()


# --- follow: daily ------------------------------------------------------------------

def daily_window(conn: sqlite3.Connection, topic: Topic, now: datetime, cfg: IngestConfig,
                 window_days: int | None = None) -> datetime:
    """Where a topic's daily pull starts reading."""
    if window_days:
        return now - timedelta(days=window_days)
    last = store.last_good_pull_start(conn, topic.name)
    if last is None and topic.ticker:
        last = store.last_good_run_start(conn)      # stock topics before topic_pulls existed
    if last is None:
        return now - timedelta(days=topic.first_days)
    return max(last - timedelta(days=cfg.overlap_days), now - timedelta(days=cfg.max_window_days))


def run_daily(
    topics: list[Topic],
    *,
    db_path: Path | None = None,
    client: ArchiveClient | None = None,
    cfg: IngestConfig | None = None,
    now: datetime | None = None,
    window_days: int | None = None,
) -> DailyReport:
    """Pull every topic from where it left off, store, fetch comments, trim."""
    cfg = cfg or IngestConfig()
    client = client or ArchiveClient()
    now = now or datetime.now(tz=UTC)
    path = db_path or store.default_db_path()
    conn = store.connect(path)

    windows = [(t, daily_window(conn, t, now, cfg, window_days), now) for t in topics]
    earliest = min((a for _, a, _ in windows), default=now)
    run_id = store.start_run(conn, earliest, len(topics), now)
    report = DailyReport(run_id=run_id, status="running")
    days = max(1, math.ceil((now - earliest).total_seconds() / 86400))
    logger.info("Reddit daily: %d topics, up to %d days back", len(topics), days)

    results = pull_topics(windows, client, cfg.pull)
    due: list[str] = []
    for topic, result in zip(topics, results):
        try:
            _save_topic(conn, topic, now)
            new, updated = _store_matches(conn, topic, result.matches, now)
            conn.commit()
        except sqlite3.Error as exc:            # one topic failing must not sink the run
            conn.rollback()
            report.errors.append(f"{topic.name}: {exc}")
            continue
        pr = _report(topic, result, "daily", new, updated)
        if result.comment_matches:
            pr.comments_new, errors = _store_comment_matches(
                conn, client, topic, result.comment_matches, now, cfg)
            pr.notes += errors
        report.topics.append(pr)
        report.posts_new += new
        report.posts_updated += updated
        report.errors += [f"{topic.name} {n}" for n in pr.notes]
        for post_id in _top_posts_due(conn, result.matches, cfg.daily_comment_posts, cfg, now):
            if post_id not in due:
                due.append(post_id)

    for post_id in store.posts_needing_comments(
        conn, now=now, min_score=cfg.comment_min_score, min_comments=cfg.comment_min_comments,
        fresh_days=cfg.comment_fresh_days, refetch_hours=cfg.comment_refetch_hours,
        limit=cfg.comment_posts_per_run,
    ):
        if post_id not in due:
            due.append(post_id)
    report.comments_saved, errors = fetch_comments(
        conn, client, due[: cfg.comment_posts_per_run], cfg, now)
    report.errors += errors

    for pr in report.topics:
        store.record_pull(conn, run_id=run_id, topic=pr.topic, mode="daily", started_at=now,
                          window_start=pr.window_start, window_end=pr.window_end,
                          status=pr.status, posts_matched=pr.posts_matched,
                          posts_new=pr.posts_new, comments_saved=0, notes=pr.notes,
                          comments_matched=pr.comments_matched)
    conn.commit()

    report.pruned = store.prune(conn, now=now, keep_days=cfg.keep_days,
                                quiet_days=cfg.quiet_days, quiet_score=cfg.quiet_score,
                                quiet_comments=cfg.quiet_comments)
    if not report.errors:
        report.status = "ok"
    elif report.posts_new + report.posts_updated or report.comments_saved:
        report.status = "partial"
    else:
        report.status = "failed"
    report.requests = client.calls
    store.finish_run(conn, run_id, report.status, datetime.now(tz=UTC),
                     report.posts_new, report.posts_updated, report.comments_saved,
                     report.pruned, report.errors)
    conn.execute("VACUUM")
    conn.close()
    report.db_bytes = path.stat().st_size if path.exists() else 0
    return report
