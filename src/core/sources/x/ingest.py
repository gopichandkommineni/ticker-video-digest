"""Storing pulls: one-off research pulls and the daily run, into x.db.

    pull_once(topic, after, before)   research: search the window (X's top
                                      tweets by default), store what is about
                                      the topic, fetch the top tweets' replies
    run_daily(topics)                 follow: for each topic, search from its
                                      last good pull (minus a day, so likes
                                      and replies catch up) to now, newest
                                      first, store, fetch replies, trim

Every page is a paid request, so each pull records how many it made.
"""
import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from core.sources.x import store
from core.sources.x.client import Sort, XClient
from core.sources.x.pull import (
    Match,
    PullConfig,
    QueryRead,
    TopicResult,
    fetch_replies,
    pull_topic,
    rank,
)
from core.sources.x.topics import Topic

logger = logging.getLogger(__name__)


class IngestConfig(BaseModel):
    """Every tunable of storing. Defaults keep a day's cost to cents."""

    once_sort: Sort = "top"
    once_max_items: int = 500        # tweets read per search, research pull
    daily_max_items: int = 300       # tweets read per search, daily pull
    overlap_days: int = 1            # re-read: likes and replies keep arriving
    max_window_days: int = 7         # a long outage doesn't become one enormous run
    text_chars: int = 4_000
    # Replies.
    top_replies: int = 10            # replies kept per tweet
    reply_max_items: int = 100       # replies read per tweet (5 paid pages)
    reply_chars: int = 2_000
    once_reply_posts: int = 10       # a research pull: replies to its top N tweets
    daily_reply_posts: int = 3       # a daily pull: replies to each topic's top N tweets
    reply_fresh_days: int = 2        # replies refetched while the tweet is young …
    reply_refetch_hours: int = 20    # … and the last fetch is this old
    # Size of x.db.
    keep_days: int = 90              # topics that aren't kept
    quiet_days: int = 14             # tweets nobody engaged with


class PullReport(BaseModel):
    """One topic, pulled once."""

    topic: str
    mode: Literal["once", "daily"]
    sort: Sort
    provider: str
    window_start: datetime
    window_end: datetime
    status: Literal["ok", "partial", "failed"]
    tweets_matched: int = 0
    tweets_new: int = 0
    tweets_updated: int = 0
    search_tweets: int = 0
    account_tweets: int = 0
    replies_saved: int = 0
    requests: int = 0                # paid requests this pull made
    reads: list[QueryRead] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class DailyReport(BaseModel):
    run_id: int
    status: str
    topics: list[PullReport] = Field(default_factory=list)
    tweets_new: int = 0
    tweets_updated: int = 0
    replies_saved: int = 0
    pruned: int = 0
    requests: int = 0
    errors: list[str] = Field(default_factory=list)
    db_bytes: int = 0


def _status(result: TopicResult, reply_errors: list[str]) -> Literal["ok", "partial", "failed"]:
    status = result.status
    if status == "ok" and reply_errors:
        return "partial"                 # the tweets are in, some replies are not
    return status


def _store(conn: sqlite3.Connection, topic: Topic, matches: list[Match],
           now: datetime) -> tuple[int, int]:
    store.save_topic(conn, topic.name, topic.title,
                     topic.model_dump(mode="json", exclude={"follow"}), topic.keep, now)
    new = 0
    for m in matches:
        new += store.upsert_tweet(conn, m.item, now)
        store.link_topic(conn, m.item.item_id, topic.name, m.via, m.matched, now)
    conn.commit()
    return new, len(matches) - new


def fetch_top_replies(conn: sqlite3.Connection, client: XClient, matches: list[Match], n: int,
                      cfg: IngestConfig, now: datetime) -> tuple[int, list[str]]:
    """Fetch and store the best replies of the topic's top *n* tweets whose
    replies are missing or stale. Returns (replies saved, errors)."""
    saved, errors, done = 0, [], 0
    for item in rank(m.item for m in matches):
        if done >= n:
            break
        if not store.replies_due(conn, item.item_id, now=now, fresh_days=cfg.reply_fresh_days,
                                 refetch_hours=cfg.reply_refetch_hours):
            continue
        done += 1
        replies, error = fetch_replies(client, item, max_items=cfg.reply_max_items,
                                       keep=cfg.top_replies, now=now,
                                       text_chars=cfg.reply_chars)
        if error and not replies:
            errors.append(f"replies to {item.item_id}: {error}")
            continue
        if error:
            errors.append(f"replies to {item.item_id}: stopped early ({error})")
        saved += store.save_replies(conn, item.item_id, replies, now)
        conn.commit()
    return saved, errors


def _report(topic: Topic, result: TopicResult, mode: Literal["once", "daily"], sort: Sort,
            provider: str, new: int, updated: int) -> PullReport:
    return PullReport(
        topic=topic.name, mode=mode, sort=sort, provider=provider,
        window_start=result.window_start, window_end=result.window_end, status=result.status,
        tweets_matched=len(result.matches), tweets_new=new, tweets_updated=updated,
        search_tweets=sum(m.via == "search" for m in result.matches),
        account_tweets=sum(m.via == "account" for m in result.matches),
        reads=result.reads, notes=result.notes,
    )


def _record(conn: sqlite3.Connection, rep: PullReport, run_id: int | None,
            started: datetime) -> None:
    store.record_pull(conn, run_id=run_id, topic=rep.topic, mode=rep.mode, sort=rep.sort,
                      provider=rep.provider, started_at=started, window_start=rep.window_start,
                      window_end=rep.window_end, status=rep.status,
                      tweets_matched=rep.tweets_matched, tweets_new=rep.tweets_new,
                      replies_saved=rep.replies_saved, requests=rep.requests, notes=rep.notes)
    conn.commit()


# --- research: once -------------------------------------------------------------------

def pull_once(
    topic: Topic,
    after: datetime,
    before: datetime | None = None,
    *,
    client: XClient | None = None,
    db_path: Path | None = None,
    cfg: IngestConfig | None = None,
    now: datetime | None = None,
    sort: Sort | None = None,
    max_items: int | None = None,
    reply_posts: int | None = None,
) -> PullReport:
    """Pull *topic* over [after, before) once and store it, with the best
    replies to its top tweets."""
    cfg = cfg or IngestConfig()
    client = client or XClient()
    now = now or datetime.now(tz=UTC)
    before = before or now
    sort = sort or cfg.once_sort
    pcfg = PullConfig(sort=sort, max_items=max_items or cfg.once_max_items,
                      text_chars=cfg.text_chars)
    calls_before = client.calls
    result = pull_topic(topic, after, before, client, pcfg)
    conn = store.connect(db_path)
    try:
        new, updated = _store(conn, topic, result.matches, now)
        rep = _report(topic, result, "once", sort, client.provider, new, updated)
        n = cfg.once_reply_posts if reply_posts is None else reply_posts
        rep.replies_saved, errors = fetch_top_replies(conn, client, result.matches, n, cfg, now)
        rep.notes += errors
        rep.status = _status(result, errors)
        rep.requests = client.calls - calls_before
        _record(conn, rep, None, now)
        return rep
    finally:
        conn.close()


# --- follow: daily ------------------------------------------------------------------

def daily_window(conn: sqlite3.Connection, topic: Topic, now: datetime, cfg: IngestConfig,
                 window_days: int | None = None) -> datetime:
    """Where a topic's daily pull starts reading."""
    if window_days:
        return now - timedelta(days=window_days)
    last = store.last_good_pull_start(conn, topic.name)
    if last is None:
        return now - timedelta(days=topic.first_days)
    return max(last - timedelta(days=cfg.overlap_days),
               now - timedelta(days=cfg.max_window_days))


def run_daily(
    topics: list[Topic],
    *,
    client: XClient | None = None,
    db_path: Path | None = None,
    cfg: IngestConfig | None = None,
    now: datetime | None = None,
    window_days: int | None = None,
) -> DailyReport:
    """Pull every topic from where it left off (newest first), store, fetch
    replies, trim."""
    cfg = cfg or IngestConfig()
    client = client or XClient()
    now = now or datetime.now(tz=UTC)
    path = db_path or store.default_db_path()
    conn = store.connect(path)
    run_id = store.start_run(conn, len(topics), now)
    report = DailyReport(run_id=run_id, status="running")
    pcfg = PullConfig(sort="latest", max_items=cfg.daily_max_items, text_chars=cfg.text_chars)
    logger.info("X daily: %d topics (%s)", len(topics), client.provider)
    for topic in topics:
        calls_before = client.calls
        after = daily_window(conn, topic, now, cfg, window_days)
        result = pull_topic(topic, after, now, client, pcfg)
        try:
            new, updated = _store(conn, topic, result.matches, now)
        except sqlite3.Error as exc:            # one topic failing must not sink the run
            conn.rollback()
            report.errors.append(f"{topic.name}: {exc}")
            continue
        rep = _report(topic, result, "daily", "latest", client.provider, new, updated)
        rep.replies_saved, errors = fetch_top_replies(conn, client, result.matches,
                                                      cfg.daily_reply_posts, cfg, now)
        rep.notes += errors
        rep.status = _status(result, errors)
        rep.requests = client.calls - calls_before
        _record(conn, rep, run_id, now)
        report.topics.append(rep)
        report.tweets_new += new
        report.tweets_updated += updated
        report.replies_saved += rep.replies_saved
        report.errors += [f"{topic.name} {n}" for n in rep.notes]

    report.pruned = store.prune(conn, now=now, keep_days=cfg.keep_days,
                                quiet_days=cfg.quiet_days)
    statuses = {t.status for t in report.topics}
    if not report.topics and report.errors:
        report.status = "failed"
    elif statuses <= {"ok"} and not report.errors:
        report.status = "ok"
    elif statuses == {"failed"}:
        report.status = "failed"
    else:
        report.status = "partial"
    report.requests = client.calls
    store.finish_run(conn, run_id, status=report.status, now=datetime.now(tz=UTC),
                     tweets_new=report.tweets_new, tweets_updated=report.tweets_updated,
                     replies_saved=report.replies_saved, pruned=report.pruned,
                     requests=report.requests, errors=report.errors)
    conn.execute("VACUUM")
    conn.close()
    report.db_bytes = path.stat().st_size if path.exists() else 0
    return report
