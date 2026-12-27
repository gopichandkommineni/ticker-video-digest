"""data/x.db — where pulled X content is kept.

Tables (one row each):
    runs          one daily run: counts, status, errors
    topics        a topic that has been pulled: its spec, and whether it is kept
                  forever or trimmed
    topic_pulls   one topic pulled once: its window, what was read, how it went,
                  what it cost in requests
    tweets        one tweet (or reply), latest known likes/retweets/replies/views
    item_topics   which topic(s) a tweet was collected for, and how ('search':
                  it mentions a term; 'account': one of the topic's accounts)

Replies are tweets too: they share their thread's `conversation_id`, and the
tweet whose replies were fetched gets `replies_fetched_at`. Tweets are keyed
by X's id, so a tweet seen by several pulls or topics is one row, and every
write is an upsert: re-running is safe.

The file is committed to git by the X workflows, so it is kept small: tweets
of a topic that isn't kept are trimmed after `keep_days`, and tweets nobody
engaged with after `quiet_days` (see `prune`).
"""
import json
import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from core.sources.models import ContentItem

# This file is src/core/sources/x/store.py; parents[4] is the repository.
_REPO_DB = Path(__file__).resolve().parents[4] / "data" / "x.db"

SCHEMA_VERSION = 1


def default_db_path() -> Path:
    """X_DB_PATH if set, else data/x.db in the repository."""
    override = os.environ.get("X_DB_PATH", "").strip()
    return Path(override) if override else _REPO_DB


_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    status          TEXT NOT NULL DEFAULT 'running',   -- running | ok | partial | failed
    topics          INTEGER NOT NULL DEFAULT 0,
    tweets_new      INTEGER NOT NULL DEFAULT 0,
    tweets_updated  INTEGER NOT NULL DEFAULT 0,
    replies_saved   INTEGER NOT NULL DEFAULT 0,
    pruned          INTEGER NOT NULL DEFAULT 0,
    requests        INTEGER NOT NULL DEFAULT 0,
    errors          TEXT                                -- newline-separated
);

CREATE TABLE IF NOT EXISTS tweets (
    tweet_id            TEXT PRIMARY KEY,
    author              TEXT NOT NULL DEFAULT '',
    author_name         TEXT NOT NULL DEFAULT '',
    author_followers    INTEGER NOT NULL DEFAULT 0,
    text                TEXT NOT NULL DEFAULT '',
    url                 TEXT NOT NULL DEFAULT '',
    lang                TEXT NOT NULL DEFAULT '',
    created_at          TEXT NOT NULL,
    likes               INTEGER NOT NULL DEFAULT 0,
    retweets            INTEGER NOT NULL DEFAULT 0,
    replies             INTEGER NOT NULL DEFAULT 0,
    quotes              INTEGER NOT NULL DEFAULT 0,
    views               INTEGER NOT NULL DEFAULT 0,
    bookmarks           INTEGER NOT NULL DEFAULT 0,
    conversation_id     TEXT NOT NULL DEFAULT '',
    in_reply_to_id      TEXT,
    quoted_id           TEXT,
    is_reply            INTEGER NOT NULL DEFAULT 0,
    first_seen          TEXT NOT NULL,
    last_seen           TEXT NOT NULL,
    replies_fetched_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_tweets_created ON tweets(created_at);
CREATE INDEX IF NOT EXISTS idx_tweets_conversation ON tweets(conversation_id);

CREATE TABLE IF NOT EXISTS item_topics (
    tweet_id    TEXT NOT NULL,
    topic       TEXT NOT NULL,
    via         TEXT NOT NULL,        -- 'search' | 'account'
    matched     TEXT NOT NULL DEFAULT '',
    first_seen  TEXT NOT NULL,
    PRIMARY KEY (tweet_id, topic)
);
CREATE INDEX IF NOT EXISTS idx_item_topics_topic ON item_topics(topic);

CREATE TABLE IF NOT EXISTS topics (
    name        TEXT PRIMARY KEY,     -- 'carbon-composites', or '$RKLB' for a stock
    label       TEXT NOT NULL DEFAULT '',
    spec        TEXT NOT NULL,        -- the Topic as JSON, as last pulled
    keep        INTEGER NOT NULL DEFAULT 1,   -- 1: never trimmed by age
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS topic_pulls (
    pull_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id          INTEGER,           -- the daily run, NULL for a one-off pull
    topic           TEXT NOT NULL,
    mode            TEXT NOT NULL,     -- 'once' | 'daily'
    sort            TEXT NOT NULL,     -- 'latest' | 'top'
    provider        TEXT NOT NULL DEFAULT '',
    started_at      TEXT NOT NULL,
    window_start    TEXT NOT NULL,
    window_end      TEXT NOT NULL,
    status          TEXT NOT NULL,     -- ok | partial | failed
    tweets_matched  INTEGER NOT NULL DEFAULT 0,
    tweets_new      INTEGER NOT NULL DEFAULT 0,
    replies_saved   INTEGER NOT NULL DEFAULT 0,
    requests        INTEGER NOT NULL DEFAULT 0,
    notes           TEXT               -- newline-separated: what was incomplete, and why
);
CREATE INDEX IF NOT EXISTS idx_topic_pulls_topic ON topic_pulls(topic, started_at);
"""


def connect(path: Path | None = None) -> sqlite3.Connection:
    """Open (creating if needed) the X store."""
    path = path or default_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    if conn.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.commit()
    return conn


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="seconds")


# --- runs ------------------------------------------------------------------------

def start_run(conn: sqlite3.Connection, topics: int, now: datetime) -> int:
    cur = conn.execute("INSERT INTO runs (started_at, topics) VALUES (?, ?)", (iso(now), topics))
    conn.commit()
    return int(cur.lastrowid)


def finish_run(conn: sqlite3.Connection, run_id: int, *, status: str, now: datetime,
               tweets_new: int, tweets_updated: int, replies_saved: int, pruned: int,
               requests: int, errors: list[str]) -> None:
    conn.execute(
        """UPDATE runs SET finished_at=?, status=?, tweets_new=?, tweets_updated=?,
               replies_saved=?, pruned=?, requests=?, errors=? WHERE run_id=?""",
        (iso(now), status, tweets_new, tweets_updated, replies_saved, pruned, requests,
         "\n".join(errors) or None, run_id),
    )
    conn.commit()


# --- topics ------------------------------------------------------------------------

def save_topic(conn: sqlite3.Connection, name: str, label: str, spec: dict, keep: bool,
               now: datetime) -> None:
    """Record a topic as pulled. A topic once kept stays kept."""
    conn.execute(
        """INSERT INTO topics (name, label, spec, keep, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(name) DO UPDATE SET label=excluded.label, spec=excluded.spec,
               keep=MAX(topics.keep, excluded.keep), updated_at=excluded.updated_at""",
        (name, label, json.dumps(spec, sort_keys=True), int(keep), iso(now), iso(now)),
    )


def stored_topics(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Every topic pulled so far, with its tweet count and last pull."""
    return conn.execute(
        """SELECT t.name, t.label, t.keep, t.updated_at,
                  (SELECT COUNT(*) FROM item_topics i WHERE i.topic = t.name) AS tweets,
                  (SELECT MAX(started_at) FROM topic_pulls p WHERE p.topic = t.name) AS last_pull
           FROM topics t ORDER BY t.name"""
    ).fetchall()


def last_good_pull_start(conn: sqlite3.Connection, topic: str) -> datetime | None:
    """When the topic's last pull that got anything done started."""
    row = conn.execute(
        "SELECT started_at FROM topic_pulls WHERE topic=? AND status IN ('ok', 'partial') "
        "ORDER BY pull_id DESC LIMIT 1", (topic,),
    ).fetchone()
    return datetime.fromisoformat(row["started_at"]) if row else None


def record_pull(conn: sqlite3.Connection, *, run_id: int | None, topic: str, mode: str,
                sort: str, provider: str, started_at: datetime, window_start: datetime,
                window_end: datetime, status: str, tweets_matched: int, tweets_new: int,
                replies_saved: int, requests: int, notes: list[str]) -> int:
    cur = conn.execute(
        """INSERT INTO topic_pulls (run_id, topic, mode, sort, provider, started_at,
               window_start, window_end, status, tweets_matched, tweets_new, replies_saved,
               requests, notes)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (run_id, topic, mode, sort, provider, iso(started_at), iso(window_start),
         iso(window_end), status, tweets_matched, tweets_new, replies_saved, requests,
         "\n".join(notes) or None),
    )
    return int(cur.lastrowid)


def last_pull(conn: sqlite3.Connection, topic: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM topic_pulls WHERE topic=? ORDER BY pull_id DESC LIMIT 1", (topic,),
    ).fetchone()


# --- tweets ------------------------------------------------------------------------

def upsert_tweet(conn: sqlite3.Connection, item: ContentItem, now: datetime) -> bool:
    """Insert or refresh a tweet from its ContentItem. Returns True if it is new."""
    x = item.extra
    row = {
        "tweet_id": item.item_id, "author": item.author,
        "author_name": str(x.get("author_name") or ""),
        "author_followers": int(x.get("author_followers") or 0),
        "text": item.text, "url": item.url, "lang": str(x.get("lang") or ""),
        "created_at": iso(item.published_at), "likes": item.score,
        "retweets": int(x.get("retweets") or 0), "replies": item.comment_count,
        "quotes": int(x.get("quotes") or 0), "views": int(x.get("views") or 0),
        "bookmarks": int(x.get("bookmarks") or 0),
        "conversation_id": str(x.get("conversation_id") or item.item_id),
        "in_reply_to_id": item.parent_id, "quoted_id": x.get("quoted_id"),
        "is_reply": int(bool(x.get("is_reply"))), "seen": iso(now),
    }
    is_new = conn.execute("SELECT 1 FROM tweets WHERE tweet_id=?",
                          (item.item_id,)).fetchone() is None
    conn.execute(
        """INSERT INTO tweets (tweet_id, author, author_name, author_followers, text, url, lang,
               created_at, likes, retweets, replies, quotes, views, bookmarks, conversation_id,
               in_reply_to_id, quoted_id, is_reply, first_seen, last_seen)
           VALUES (:tweet_id, :author, :author_name, :author_followers, :text, :url, :lang,
               :created_at, :likes, :retweets, :replies, :quotes, :views, :bookmarks,
               :conversation_id, :in_reply_to_id, :quoted_id, :is_reply, :seen, :seen)
           ON CONFLICT(tweet_id) DO UPDATE SET
               likes=excluded.likes, retweets=excluded.retweets, replies=excluded.replies,
               quotes=excluded.quotes, views=excluded.views, bookmarks=excluded.bookmarks,
               author_followers=excluded.author_followers, last_seen=excluded.last_seen,
               text=CASE WHEN excluded.text<>'' THEN excluded.text ELSE tweets.text END""",
        row,
    )
    return is_new


def link_topic(conn: sqlite3.Connection, tweet_id: str, topic: str, via: str, matched: str,
               now: datetime) -> None:
    """Record that *tweet_id* was collected for *topic*. An account link wins
    over a term search."""
    conn.execute(
        """INSERT INTO item_topics (tweet_id, topic, via, matched, first_seen)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(tweet_id, topic) DO UPDATE SET
               via=CASE WHEN item_topics.via='account' THEN 'account' ELSE excluded.via END,
               matched=CASE WHEN item_topics.via='account' AND excluded.via<>'account'
                            THEN item_topics.matched ELSE excluded.matched END""",
        (tweet_id, topic, via, matched, iso(now)),
    )


def replies_due(conn: sqlite3.Connection, tweet_id: str, *, now: datetime, fresh_days: int,
                refetch_hours: int) -> bool:
    """Should this tweet's replies be (re)fetched? Never fetched, or young and stale."""
    row = conn.execute("SELECT created_at, replies, replies_fetched_at FROM tweets "
                       "WHERE tweet_id=?", (tweet_id,)).fetchone()
    if row is None or row["replies"] == 0:
        return False
    if row["replies_fetched_at"] is None:
        return True
    young = row["created_at"] >= iso(now - timedelta(days=fresh_days))
    stale = row["replies_fetched_at"] < iso(now - timedelta(hours=refetch_hours))
    return young and stale


def save_replies(conn: sqlite3.Connection, tweet_id: str, replies: list[ContentItem],
                 now: datetime) -> int:
    """Store a tweet's fetched replies and stamp when they were fetched."""
    for r in replies:
        upsert_tweet(conn, r, now)
    conn.execute("UPDATE tweets SET replies_fetched_at=? WHERE tweet_id=?", (iso(now), tweet_id))
    return len(replies)


def topic_tweets(conn: sqlite3.Connection, topic: str, *, since: datetime | None = None,
                 until: datetime | None = None) -> list[sqlite3.Row]:
    """A topic's tweets (with how each matched), newest first."""
    sql = ["""SELECT t.*, i.via, i.matched FROM tweets t
              JOIN item_topics i ON i.tweet_id = t.tweet_id WHERE i.topic = ?"""]
    args: list = [topic]
    if since is not None:
        sql.append("AND t.created_at >= ?")
        args.append(iso(since))
    if until is not None:
        sql.append("AND t.created_at < ?")
        args.append(iso(until))
    sql.append("ORDER BY t.created_at DESC")
    return conn.execute(" ".join(sql), args).fetchall()


def tweet_replies(conn: sqlite3.Connection, tweet: sqlite3.Row,
                  limit: int | None = None) -> list[sqlite3.Row]:
    """The stored replies in a tweet's conversation, after it, most liked first."""
    sql = ("SELECT * FROM tweets WHERE conversation_id=? AND tweet_id<>? AND is_reply=1 "
           "AND created_at >= ? ORDER BY likes + 2 * retweets + replies DESC, created_at")
    if limit is not None:
        sql += f" LIMIT {int(limit)}"
    return conn.execute(sql, (tweet["conversation_id"] or tweet["tweet_id"],
                              tweet["tweet_id"], tweet["created_at"])).fetchall()


# --- size control -------------------------------------------------------------------

def prune(conn: sqlite3.Connection, *, now: datetime, keep_days: int, quiet_days: int) -> int:
    """Delete what is no longer worth keeping. Returns tweets deleted.

    - Tweets of topics that aren't kept, older than *keep_days*.
    - Tweets nobody engaged with (no likes, retweets or replies) older than
      *quiet_days*, unless one of a topic's own accounts wrote it.
    Replies go with the tweet they hang under; a reply nobody engaged with
    goes on its own like any tweet.
    """
    old = iso(now - timedelta(days=keep_days))
    quiet = iso(now - timedelta(days=quiet_days))
    linked_kept = """SELECT i.tweet_id FROM item_topics i JOIN topics k ON k.name = i.topic
                     WHERE k.keep = 1"""
    doomed = [r[0] for r in conn.execute(
        f"""SELECT tweet_id FROM tweets t
            WHERE (created_at < ? AND tweet_id IN (SELECT tweet_id FROM item_topics)
                   AND tweet_id NOT IN ({linked_kept}))
               OR (created_at < ? AND likes = 0 AND retweets = 0 AND replies = 0
                   AND tweet_id NOT IN (SELECT tweet_id FROM item_topics WHERE via='account'))""",
        (old, quiet),
    )]
    # The replies under a doomed tweet, unless they are a topic's tweets themselves.
    for chunk in (doomed[i:i + 500] for i in range(0, len(doomed), 500)):
        marks = ",".join("?" * len(chunk))
        doomed += [r[0] for r in conn.execute(
            f"""SELECT tweet_id FROM tweets WHERE is_reply=1 AND conversation_id IN ({marks})
                AND tweet_id NOT IN (SELECT tweet_id FROM item_topics)""", chunk)]
    doomed = sorted(set(doomed))
    for chunk in (doomed[i:i + 500] for i in range(0, len(doomed), 500)):
        marks = ",".join("?" * len(chunk))
        conn.execute(f"DELETE FROM item_topics WHERE tweet_id IN ({marks})", chunk)
        conn.execute(f"DELETE FROM tweets WHERE tweet_id IN ({marks})", chunk)
    conn.commit()
    return len(doomed)
