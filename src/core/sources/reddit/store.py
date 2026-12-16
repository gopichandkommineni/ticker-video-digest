"""data/reddit.db — where pulled Reddit content is kept.

Tables (one row each):
    runs          one daily run: window, counts, status, errors
    topics        a topic that has been pulled: its spec, and whether it is kept
                  forever or trimmed with the rolling rules
    topic_pulls   one topic pulled once: its window, what was read, how it went
    posts         one Reddit post, latest known score/comment count
    item_topics   which topic(s) a post was collected for, and how
                  (every post of an own 'subreddit', a term 'search' hit, or
                  a post by one of the topic's 'user's)
    comment_topics  the same for comments that are about a topic (they
                  mention a term, or one of the topic's users wrote them)
    post_tickers  the same for stock topics, by ticker — what the digest reads
    post_scores   a post's score over time — a new row only when it changed
    comments      top comments on chosen posts, and comments that matched a topic,
                  with their parent for threading

Posts are keyed by Reddit's id, so a post seen by several runs or topics is
one row. Every write is an upsert: re-running is safe.

The file is committed to git by the daily workflow, so it is kept small on
purpose — see `prune`. Posts and comments of kept topics (anything you
research or follow by name), and the threads those comments are in, are never
pruned; only stock-topic posts age out.

Schema versions (PRAGMA user_version):
    0  posts/post_tickers/comments/runs (reddit-ingestion-v1)
    1  + topics, item_topics, topic_pulls; item_topics backfilled from
       post_tickers so stock topics keep their history (reddit-topics-v2)
    2  + comment_topics; comments.subreddit and comments.post_title, so a
       matched comment reads on its own even when its thread is not stored;
       topic_pulls.comments_matched
"""
import json
import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

# This file is src/core/sources/reddit/store.py; parents[4] is the repository.
_REPO_DB = Path(__file__).resolve().parents[4] / "data" / "reddit.db"

SCHEMA_VERSION = 2


def default_db_path() -> Path:
    """REDDIT_DB_PATH if set, else data/reddit.db in the repository."""
    override = os.environ.get("REDDIT_DB_PATH", "").strip()
    return Path(override) if override else _REPO_DB


_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    status          TEXT NOT NULL DEFAULT 'running',   -- running | ok | partial | failed
    window_start    TEXT NOT NULL,
    tickers         INTEGER NOT NULL DEFAULT 0,         -- topics pulled (stocks + named)
    posts_new       INTEGER NOT NULL DEFAULT 0,
    posts_updated   INTEGER NOT NULL DEFAULT 0,
    comments_saved  INTEGER NOT NULL DEFAULT 0,
    pruned          INTEGER NOT NULL DEFAULT 0,
    errors          TEXT                                -- newline-separated
);

CREATE TABLE IF NOT EXISTS posts (
    post_id              TEXT PRIMARY KEY,
    subreddit            TEXT NOT NULL,
    author               TEXT NOT NULL DEFAULT '',
    title                TEXT NOT NULL DEFAULT '',
    body                 TEXT NOT NULL DEFAULT '',
    url                  TEXT NOT NULL DEFAULT '',
    created_at           TEXT NOT NULL,
    score                INTEGER NOT NULL DEFAULT 0,
    num_comments         INTEGER NOT NULL DEFAULT 0,
    first_seen           TEXT NOT NULL,
    last_seen            TEXT NOT NULL,
    comments_fetched_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_posts_created ON posts(created_at);
CREATE INDEX IF NOT EXISTS idx_posts_subreddit ON posts(subreddit, created_at);

CREATE TABLE IF NOT EXISTS post_tickers (
    post_id   TEXT NOT NULL,
    ticker    TEXT NOT NULL,
    via       TEXT NOT NULL,          -- 'subreddit' | 'search'
    matched   TEXT NOT NULL DEFAULT '',  -- the subreddit, or the keywords that hit
    PRIMARY KEY (post_id, ticker)
);
CREATE INDEX IF NOT EXISTS idx_post_tickers_ticker ON post_tickers(ticker);

CREATE TABLE IF NOT EXISTS post_scores (
    post_id       TEXT NOT NULL,
    seen_at       TEXT NOT NULL,
    score         INTEGER NOT NULL,
    num_comments  INTEGER NOT NULL,
    PRIMARY KEY (post_id, seen_at)
);

CREATE TABLE IF NOT EXISTS comments (
    comment_id   TEXT PRIMARY KEY,
    post_id      TEXT NOT NULL,
    parent_id    TEXT,               -- t3_<post> top-level, t1_<comment> reply
    author       TEXT NOT NULL DEFAULT '',
    body         TEXT NOT NULL DEFAULT '',
    score        INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL,
    fetched_at   TEXT NOT NULL,
    subreddit    TEXT NOT NULL DEFAULT '',
    post_title   TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_comments_post ON comments(post_id);

CREATE TABLE IF NOT EXISTS comment_topics (
    comment_id  TEXT NOT NULL,
    topic       TEXT NOT NULL,
    via         TEXT NOT NULL,        -- 'search' | 'user'
    matched     TEXT NOT NULL DEFAULT '',
    first_seen  TEXT NOT NULL,
    PRIMARY KEY (comment_id, topic)
);
CREATE INDEX IF NOT EXISTS idx_comment_topics_topic ON comment_topics(topic);

CREATE TABLE IF NOT EXISTS topics (
    name        TEXT PRIMARY KEY,     -- 'carbon-composites', or '$RKLB' for a stock
    label       TEXT NOT NULL DEFAULT '',
    spec        TEXT NOT NULL,        -- the Topic as JSON, as last pulled
    keep        INTEGER NOT NULL DEFAULT 1,   -- 1: never pruned; 0: rolling rules
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS item_topics (
    post_id     TEXT NOT NULL,
    topic       TEXT NOT NULL,
    via         TEXT NOT NULL,        -- 'subreddit' | 'user' | 'search'
    matched     TEXT NOT NULL DEFAULT '',
    first_seen  TEXT NOT NULL,
    PRIMARY KEY (post_id, topic)
);
CREATE INDEX IF NOT EXISTS idx_item_topics_topic ON item_topics(topic);

CREATE TABLE IF NOT EXISTS topic_pulls (
    pull_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id          INTEGER,           -- the daily run, NULL for a one-off pull
    topic           TEXT NOT NULL,
    mode            TEXT NOT NULL,     -- 'once' | 'daily'
    started_at      TEXT NOT NULL,
    window_start    TEXT NOT NULL,
    window_end      TEXT NOT NULL,
    status          TEXT NOT NULL,     -- ok | partial | failed
    posts_matched   INTEGER NOT NULL DEFAULT 0,
    comments_matched INTEGER NOT NULL DEFAULT 0,
    posts_new       INTEGER NOT NULL DEFAULT 0,
    comments_saved  INTEGER NOT NULL DEFAULT 0,
    notes           TEXT               -- newline-separated: what was incomplete, and why
);
CREATE INDEX IF NOT EXISTS idx_topic_pulls_topic ON topic_pulls(topic, started_at);
"""


def connect(path: Path | None = None) -> sqlite3.Connection:
    """Open (creating if needed) the Reddit store, migrated to the current schema."""
    path = path or default_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    _add_columns(conn)          # before the schema script: its indexes may need them
    conn.executescript(_SCHEMA)
    _migrate(conn)
    return conn


_NEW_COLUMNS = {            # table → columns added after the table first shipped
    "comments": {"subreddit": "TEXT NOT NULL DEFAULT ''",
                 "post_title": "TEXT NOT NULL DEFAULT ''"},
    "topic_pulls": {"comments_matched": "INTEGER NOT NULL DEFAULT 0"},
}


def _add_columns(conn: sqlite3.Connection) -> None:
    """Columns a table gained since an older file was created."""
    for table, columns in _NEW_COLUMNS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if not have:
            continue            # a new file: the schema script creates it whole
        for name, decl in columns.items():
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def _migrate(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version < 1:
        # Stock topics keep their history: every post_tickers link becomes an
        # item_topics link to the '$TICKER' topic.
        conn.execute(
            """INSERT OR IGNORE INTO item_topics (post_id, topic, via, matched, first_seen)
               SELECT t.post_id, '$' || t.ticker, t.via, t.matched, p.first_seen
               FROM post_tickers t JOIN posts p ON p.post_id = t.post_id"""
        )
    if version < SCHEMA_VERSION:
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.commit()


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="seconds")


# --- runs ---------------------------------------------------------------------

def start_run(conn: sqlite3.Connection, window_start: datetime, tickers: int, now: datetime) -> int:
    cur = conn.execute(
        "INSERT INTO runs (started_at, window_start, tickers) VALUES (?, ?, ?)",
        (iso(now), iso(window_start), tickers),
    )
    conn.commit()
    return int(cur.lastrowid)


def finish_run(
    conn: sqlite3.Connection, run_id: int, status: str, now: datetime,
    posts_new: int, posts_updated: int, comments_saved: int, pruned: int,
    errors: list[str],
) -> None:
    conn.execute(
        """UPDATE runs SET finished_at=?, status=?, posts_new=?, posts_updated=?,
               comments_saved=?, pruned=?, errors=? WHERE run_id=?""",
        (iso(now), status, posts_new, posts_updated, comments_saved, pruned,
         "\n".join(errors) or None, run_id),
    )
    conn.commit()


def last_good_run_start(conn: sqlite3.Connection) -> datetime | None:
    """When the last daily run that got anything done (ok or partial) started."""
    row = conn.execute(
        "SELECT started_at FROM runs WHERE status IN ('ok', 'partial') "
        "ORDER BY run_id DESC LIMIT 1"
    ).fetchone()
    return datetime.fromisoformat(row["started_at"]) if row else None


# --- topics -------------------------------------------------------------------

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
    """Every topic pulled so far, with its post count and last pull."""
    return conn.execute(
        """SELECT t.name, t.label, t.keep, t.updated_at,
                  (SELECT COUNT(*) FROM item_topics i WHERE i.topic = t.name) AS posts,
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


def record_pull(
    conn: sqlite3.Connection, *, run_id: int | None, topic: str, mode: str,
    started_at: datetime, window_start: datetime, window_end: datetime, status: str,
    posts_matched: int, posts_new: int, comments_saved: int, notes: list[str],
    comments_matched: int = 0,
) -> int:
    cur = conn.execute(
        """INSERT INTO topic_pulls (run_id, topic, mode, started_at, window_start, window_end,
               status, posts_matched, comments_matched, posts_new, comments_saved, notes)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (run_id, topic, mode, iso(started_at), iso(window_start), iso(window_end), status,
         posts_matched, comments_matched, posts_new, comments_saved,
         "\n".join(notes) or None),
    )
    return int(cur.lastrowid)


# --- posts --------------------------------------------------------------------

def upsert_post(
    conn: sqlite3.Connection, *, post_id: str, subreddit: str, author: str, title: str,
    body: str, url: str, created_at: datetime, score: int, num_comments: int,
    now: datetime,
) -> bool:
    """Insert or refresh a post. Returns True if it is new.

    A score snapshot is recorded whenever score or comment count changed, so
    `post_scores` holds the post's trajectory, not one row per run.
    """
    seen = iso(now)
    existing = conn.execute(
        "SELECT score, num_comments FROM posts WHERE post_id=?", (post_id,)
    ).fetchone()
    if existing is None:
        conn.execute(
            """INSERT INTO posts (post_id, subreddit, author, title, body, url, created_at,
                   score, num_comments, first_seen, last_seen)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (post_id, subreddit, author, title, body, url, iso(created_at),
             score, num_comments, seen, seen),
        )
        changed = True
    else:
        conn.execute(
            """UPDATE posts SET score=?, num_comments=?, last_seen=?,
                   title=CASE WHEN ?<>'' THEN ? ELSE title END,
                   body=CASE WHEN ?<>'' THEN ? ELSE body END
               WHERE post_id=?""",
            (score, num_comments, seen, title, title, body, body, post_id),
        )
        changed = (existing["score"], existing["num_comments"]) != (score, num_comments)
    if changed:
        conn.execute(
            "INSERT OR REPLACE INTO post_scores (post_id, seen_at, score, num_comments) "
            "VALUES (?, ?, ?, ?)",
            (post_id, seen, score, num_comments),
        )
    return existing is None


def link_topic(conn: sqlite3.Connection, post_id: str, topic: str, via: str, matched: str,
               now: datetime) -> None:
    """Record that *post_id* was collected for *topic*. Stronger evidence wins:
    an own subreddit, then a user, then a term search."""
    keep_old = _STRONGER.format(t="item_topics")
    conn.execute(
        f"""INSERT INTO item_topics (post_id, topic, via, matched, first_seen)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(post_id, topic) DO UPDATE SET
                via=CASE WHEN {keep_old} THEN item_topics.via ELSE excluded.via END,
                matched=CASE WHEN {keep_old} THEN item_topics.matched
                             ELSE excluded.matched END""",
        (post_id, topic, via, matched, iso(now)),
    )


# True when the stored link is at least as strong as the new one.
_STRONGER = ("(CASE {t}.via WHEN 'subreddit' THEN 3 WHEN 'user' THEN 2 ELSE 1 END) >= "
             "(CASE excluded.via WHEN 'subreddit' THEN 3 WHEN 'user' THEN 2 ELSE 1 END)")


def link_comment(conn: sqlite3.Connection, comment_id: str, topic: str, via: str,
                 matched: str, now: datetime) -> None:
    """Record that *comment_id* is about *topic*. A user link wins over a search."""
    keep_old = _STRONGER.format(t="comment_topics")
    conn.execute(
        f"""INSERT INTO comment_topics (comment_id, topic, via, matched, first_seen)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(comment_id, topic) DO UPDATE SET
                via=CASE WHEN {keep_old} THEN comment_topics.via ELSE excluded.via END,
                matched=CASE WHEN {keep_old} THEN comment_topics.matched
                             ELSE excluded.matched END""",
        (comment_id, topic, via, matched, iso(now)),
    )


def upsert_comment(conn: sqlite3.Connection, c: dict, now: datetime) -> bool:
    """Insert or refresh one comment (keys as in `save_comments`, plus post_id,
    subreddit and post_title). Returns True if it is new. Unlike
    `save_comments` this does not mark the thread's comments as fetched."""
    is_new = conn.execute("SELECT 1 FROM comments WHERE comment_id=?",
                          (c["comment_id"],)).fetchone() is None
    conn.execute(
        """INSERT INTO comments (comment_id, post_id, parent_id, author, body, score,
               created_at, fetched_at, subreddit, post_title)
           VALUES (:comment_id, :post_id, :parent_id, :author, :body, :score,
                   :created_at, :fetched_at, :subreddit, :post_title)
           ON CONFLICT(comment_id) DO UPDATE SET
               score=excluded.score, body=excluded.body, fetched_at=excluded.fetched_at,
               subreddit=CASE WHEN excluded.subreddit<>'' THEN excluded.subreddit
                              ELSE comments.subreddit END,
               post_title=CASE WHEN excluded.post_title<>'' THEN excluded.post_title
                               ELSE comments.post_title END""",
        {"subreddit": "", "post_title": "", **c, "fetched_at": iso(now)},
    )
    return is_new


def missing_posts(conn: sqlite3.Connection, post_ids: list[str]) -> list[str]:
    """Which of *post_ids* are not stored yet."""
    have: set[str] = set()
    ids = sorted(set(post_ids))
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        have |= {r[0] for r in conn.execute(
            f"SELECT post_id FROM posts WHERE post_id IN ({','.join('?' * len(chunk))})", chunk)}
    return [p for p in ids if p not in have]


def topic_comments(
    conn: sqlite3.Connection, topic: str, *, since: datetime | None = None,
    until: datetime | None = None,
) -> list[sqlite3.Row]:
    """A topic's matched comments (with how each matched, and its thread's
    title and subreddit), newest first."""
    sql = ["""SELECT c.*, ct.via, ct.matched,
                     COALESCE(NULLIF(c.post_title, ''), p.title, '') AS thread_title,
                     COALESCE(NULLIF(c.subreddit, ''), p.subreddit, '') AS thread_subreddit,
                     p.url AS thread_url
              FROM comments c JOIN comment_topics ct ON ct.comment_id = c.comment_id
              LEFT JOIN posts p ON p.post_id = c.post_id
              WHERE ct.topic = ?"""]
    args: list = [topic]
    if since is not None:
        sql.append("AND c.created_at >= ?")
        args.append(iso(since))
    if until is not None:
        sql.append("AND c.created_at < ?")
        args.append(iso(until))
    sql.append("ORDER BY c.created_at DESC")
    return conn.execute(" ".join(sql), args).fetchall()


def link_ticker(conn: sqlite3.Connection, post_id: str, ticker: str, via: str, matched: str) -> None:
    """Record that *post_id* was collected for the stock *ticker* (what the
    digest reads). A subreddit-feed link wins over a search link."""
    conn.execute(
        """INSERT INTO post_tickers (post_id, ticker, via, matched) VALUES (?, ?, ?, ?)
           ON CONFLICT(post_id, ticker) DO UPDATE SET
               via=CASE WHEN post_tickers.via='subreddit' THEN 'subreddit' ELSE excluded.via END,
               matched=CASE WHEN post_tickers.via='subreddit' THEN post_tickers.matched
                            ELSE excluded.matched END""",
        (post_id, ticker, via, matched),
    )


def topic_posts(
    conn: sqlite3.Connection, topic: str, *, since: datetime | None = None,
    until: datetime | None = None,
) -> list[sqlite3.Row]:
    """A topic's posts (with how each matched), newest first."""
    sql = ["""SELECT p.*, i.via, i.matched FROM posts p
              JOIN item_topics i ON i.post_id = p.post_id WHERE i.topic = ?"""]
    args: list = [topic]
    if since is not None:
        sql.append("AND p.created_at >= ?")
        args.append(iso(since))
    if until is not None:
        sql.append("AND p.created_at < ?")
        args.append(iso(until))
    sql.append("ORDER BY p.created_at DESC")
    return conn.execute(" ".join(sql), args).fetchall()


def post_comments(conn: sqlite3.Connection, post_id: str, limit: int | None = None) -> list[sqlite3.Row]:
    """A post's stored comments, highest score first."""
    sql = "SELECT * FROM comments WHERE post_id=? ORDER BY score DESC, created_at"
    if limit is not None:
        sql += f" LIMIT {int(limit)}"
    return conn.execute(sql, (post_id,)).fetchall()


# --- comments -------------------------------------------------------------------

def posts_needing_comments(
    conn: sqlite3.Connection, *, now: datetime, min_score: int, min_comments: int,
    fresh_days: int, refetch_hours: int, limit: int,
) -> list[str]:
    """Notable posts whose comments are missing or may still be growing.

    Notable = score >= min_score OR num_comments >= min_comments. A post gets its
    comments fetched once, then again while it is younger than *fresh_days* and
    the last fetch is older than *refetch_hours*. Busiest first.
    """
    fresh_after = iso(now - timedelta(days=fresh_days))
    stale_before = iso(now - timedelta(hours=refetch_hours))
    rows = conn.execute(
        """SELECT post_id FROM posts
           WHERE (score >= ? OR num_comments >= ?)
             AND (comments_fetched_at IS NULL
                  OR (created_at >= ? AND comments_fetched_at < ?))
           ORDER BY num_comments DESC, score DESC
           LIMIT ?""",
        (min_score, min_comments, fresh_after, stale_before, limit),
    ).fetchall()
    return [r["post_id"] for r in rows]


def comments_due(conn: sqlite3.Connection, post_id: str, *, now: datetime, fresh_days: int,
                 refetch_hours: int) -> bool:
    """Should this post's comments be (re)fetched? Never fetched, or young and stale."""
    row = conn.execute("SELECT created_at, comments_fetched_at FROM posts WHERE post_id=?",
                       (post_id,)).fetchone()
    if row is None:
        return False
    if row["comments_fetched_at"] is None:
        return True
    young = row["created_at"] >= iso(now - timedelta(days=fresh_days))
    stale = row["comments_fetched_at"] < iso(now - timedelta(hours=refetch_hours))
    return young and stale


def save_comments(
    conn: sqlite3.Connection, post_id: str, comments: list[dict], now: datetime,
) -> int:
    """Upsert comments for a post and stamp when they were fetched."""
    seen = iso(now)
    for c in comments:
        conn.execute(
            """INSERT INTO comments (comment_id, post_id, parent_id, author, body, score,
                   created_at, fetched_at, subreddit)
               VALUES (:comment_id, :post_id, :parent_id, :author, :body, :score,
                       :created_at, :fetched_at, :subreddit)
               ON CONFLICT(comment_id) DO UPDATE SET
                   score=excluded.score, body=excluded.body, fetched_at=excluded.fetched_at""",
            {"subreddit": "", **c, "post_id": post_id, "fetched_at": seen},
        )
    conn.execute("UPDATE posts SET comments_fetched_at=? WHERE post_id=?", (seen, post_id))
    return len(comments)


# --- size control ---------------------------------------------------------------

def prune(
    conn: sqlite3.Connection, *, now: datetime, keep_days: int,
    quiet_days: int, quiet_score: int, quiet_comments: int,
) -> int:
    """Delete what is no longer worth keeping. Returns posts deleted.

    - Everything older than *keep_days*.
    - Quiet posts (score < quiet_score AND comments < quiet_comments) older than
      *quiet_days* — by then the archive has filled in their real score, so
      "quiet" is a verdict, not a symptom of the archive's lag.
    Never a post of a kept topic (anything researched or followed by name),
    nor the thread of a kept topic's comment. Their links, score history and
    comments go with them.
    """
    old = iso(now - timedelta(days=keep_days))
    quiet = iso(now - timedelta(days=quiet_days))
    doomed = [r["post_id"] for r in conn.execute(
        """SELECT post_id FROM posts
           WHERE (created_at < ?
                  OR (created_at < ? AND score < ? AND num_comments < ?))
             AND post_id NOT IN (
                 SELECT i.post_id FROM item_topics i JOIN topics t ON t.name = i.topic
                 WHERE t.keep = 1)
             AND post_id NOT IN (
                 SELECT c.post_id FROM comments c
                 JOIN comment_topics ct ON ct.comment_id = c.comment_id
                 JOIN topics t ON t.name = ct.topic WHERE t.keep = 1)""",
        (old, quiet, quiet_score, quiet_comments),
    )]
    for chunk in (doomed[i:i + 500] for i in range(0, len(doomed), 500)):
        marks = ",".join("?" * len(chunk))
        conn.execute(f"""DELETE FROM comment_topics WHERE comment_id IN (
                             SELECT comment_id FROM comments WHERE post_id IN ({marks}))""",
                     chunk)
        for table in ("comments", "post_scores", "post_tickers", "item_topics", "posts"):
            conn.execute(f"DELETE FROM {table} WHERE post_id IN ({marks})", chunk)
    conn.commit()
    return len(doomed)
