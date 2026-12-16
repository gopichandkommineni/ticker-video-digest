"""data/substack.db — the Substack ingestion store.

Tables (one row each):
    runs          one ingestion run: window, counts, status, errors
    publications  one newsletter
    posts         one post: headline, engagement, preview, and (once fetched)
                  its text — the full text when free, the preview when paid
    post_tickers  which stock a post is about, and how it was found
                  ('search' for a stock, or 'publication' for a followed newsletter)

Keyed by Substack's own ids, so every write is an upsert and re-running is
safe. The file is committed to git by the daily workflow, so it is kept small
on purpose — see `prune` and docs/specs/substack-ingestion-v1.md §6.
"""
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.social_media.substack.client import Publication, SubstackPost

# This file is src/core/social_media/substack/db.py; parents[4] is the repo.
_REPO_DB = Path(__file__).resolve().parents[4] / "data" / "substack.db"


def default_db_path() -> Path:
    """SUBSTACK_DB_PATH if set, else data/substack.db in the repository."""
    override = os.environ.get("SUBSTACK_DB_PATH", "").strip()
    return Path(override) if override else _REPO_DB


_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at      TEXT NOT NULL,
    finished_at     TEXT,
    status          TEXT NOT NULL DEFAULT 'running',   -- running | ok | partial | failed
    window_start    TEXT NOT NULL,
    tickers         INTEGER NOT NULL DEFAULT 0,
    publications    INTEGER NOT NULL DEFAULT 0,
    posts_new       INTEGER NOT NULL DEFAULT 0,
    posts_updated   INTEGER NOT NULL DEFAULT 0,
    texts_fetched   INTEGER NOT NULL DEFAULT 0,
    pruned          INTEGER NOT NULL DEFAULT 0,
    errors          TEXT                                -- newline-separated
);

CREATE TABLE IF NOT EXISTS publications (
    publication_id  INTEGER PRIMARY KEY,
    name            TEXT NOT NULL DEFAULT '',
    subdomain       TEXT NOT NULL DEFAULT '',
    custom_domain   TEXT NOT NULL DEFAULT '',
    base_url        TEXT NOT NULL DEFAULT '',
    followed_handle TEXT                                -- set when it is on the followed list
);

CREATE TABLE IF NOT EXISTS posts (
    post_id          INTEGER PRIMARY KEY,
    publication_id   INTEGER,
    author           TEXT NOT NULL DEFAULT '',
    title            TEXT NOT NULL DEFAULT '',
    subtitle         TEXT NOT NULL DEFAULT '',
    url              TEXT NOT NULL DEFAULT '',
    published_at     TEXT NOT NULL,
    audience         TEXT NOT NULL DEFAULT 'everyone',  -- everyone | only_paid | founding
    wordcount        INTEGER NOT NULL DEFAULT 0,
    reaction_count   INTEGER NOT NULL DEFAULT 0,
    comment_count    INTEGER NOT NULL DEFAULT 0,
    preview          TEXT NOT NULL DEFAULT '',
    body             TEXT NOT NULL DEFAULT '',
    body_is_preview  INTEGER NOT NULL DEFAULT 0,        -- 1 when paid: only the free part
    body_fetched_at  TEXT,
    tags             TEXT NOT NULL DEFAULT '[]',        -- JSON list
    found_via        TEXT NOT NULL DEFAULT 'search',    -- 'publication' | 'search'
    first_seen       TEXT NOT NULL,
    last_seen        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_posts_published ON posts(published_at);

CREATE TABLE IF NOT EXISTS post_tickers (
    post_id  INTEGER NOT NULL,
    ticker   TEXT NOT NULL,
    via      TEXT NOT NULL,              -- 'publication' | 'search'
    matched  TEXT NOT NULL DEFAULT '',   -- what in the post showed it is about the stock
    PRIMARY KEY (post_id, ticker)
);
CREATE INDEX IF NOT EXISTS idx_post_tickers_ticker ON post_tickers(ticker);
"""


def connect(path: Path | None = None) -> sqlite3.Connection:
    """Open (creating if needed) the Substack store with its schema in place."""
    path = path or default_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    return conn


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


# --- runs ---------------------------------------------------------------------

def start_run(conn: sqlite3.Connection, window_start: datetime, tickers: int,
              publications: int, now: datetime) -> int:
    cur = conn.execute(
        "INSERT INTO runs (started_at, window_start, tickers, publications) VALUES (?, ?, ?, ?)",
        (iso(now), iso(window_start), tickers, publications),
    )
    conn.commit()
    return int(cur.lastrowid)


def finish_run(
    conn: sqlite3.Connection, run_id: int, status: str, now: datetime, *,
    posts_new: int, posts_updated: int, texts_fetched: int, pruned: int, errors: list[str],
) -> None:
    conn.execute(
        """UPDATE runs SET finished_at=?, status=?, posts_new=?, posts_updated=?,
               texts_fetched=?, pruned=?, errors=? WHERE run_id=?""",
        (iso(now), status, posts_new, posts_updated, texts_fetched, pruned,
         "\n".join(errors) or None, run_id),
    )
    conn.commit()


def last_good_run_start(conn: sqlite3.Connection) -> datetime | None:
    """When the last run that got anything done (ok or partial) started."""
    row = conn.execute(
        "SELECT started_at FROM runs WHERE status IN ('ok', 'partial') "
        "ORDER BY run_id DESC LIMIT 1"
    ).fetchone()
    return datetime.fromisoformat(row["started_at"]) if row else None


# --- publications & posts -------------------------------------------------------

def upsert_publication(conn: sqlite3.Connection, pub: Publication,
                       followed_handle: str | None = None) -> None:
    """Insert or refresh a newsletter; blank fields never overwrite known ones."""
    conn.execute(
        """INSERT INTO publications (publication_id, name, subdomain, custom_domain, base_url,
               followed_handle)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(publication_id) DO UPDATE SET
               name=CASE WHEN excluded.name<>'' THEN excluded.name ELSE name END,
               subdomain=CASE WHEN excluded.subdomain<>'' THEN excluded.subdomain ELSE subdomain END,
               custom_domain=CASE WHEN excluded.custom_domain<>'' THEN excluded.custom_domain
                                  ELSE custom_domain END,
               base_url=CASE WHEN excluded.base_url<>'' THEN excluded.base_url ELSE base_url END,
               followed_handle=COALESCE(excluded.followed_handle, followed_handle)""",
        (pub.publication_id, pub.name, pub.subdomain, pub.custom_domain, pub.base_url,
         followed_handle),
    )


def clear_followed(conn: sqlite3.Connection) -> None:
    """Forget which newsletters are followed; a run re-marks the current list
    (it may have changed since the last run)."""
    conn.execute("UPDATE publications SET followed_handle=NULL")


def upsert_post(conn: sqlite3.Connection, post: SubstackPost, now: datetime, *,
                found_via: str = "search", preview_chars: int = 1_000) -> bool:
    """Insert or refresh a post's headline and engagement. Returns True if new.

    *found_via* is 'publication' for a followed newsletter's post, else 'search';
    once a post has been seen as 'publication' it stays so. The text (`body`)
    is left alone here — it is fetched separately, once.
    """
    if post.publication:
        upsert_publication(conn, post.publication)
    seen = iso(now)
    existing = conn.execute("SELECT 1 FROM posts WHERE post_id=?", (post.post_id,)).fetchone()
    conn.execute(
        """INSERT INTO posts (post_id, publication_id, author, title, subtitle, url, published_at,
               audience, wordcount, reaction_count, comment_count, preview, tags,
               found_via, first_seen, last_seen)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(post_id) DO UPDATE SET
               publication_id=COALESCE(excluded.publication_id, publication_id),
               author=CASE WHEN excluded.author<>'' THEN excluded.author ELSE author END,
               title=CASE WHEN excluded.title<>'' THEN excluded.title ELSE title END,
               subtitle=CASE WHEN excluded.subtitle<>'' THEN excluded.subtitle ELSE subtitle END,
               url=CASE WHEN excluded.url<>'' THEN excluded.url ELSE url END,
               audience=excluded.audience,
               wordcount=MAX(wordcount, excluded.wordcount),
               reaction_count=MAX(reaction_count, excluded.reaction_count),
               comment_count=MAX(comment_count, excluded.comment_count),
               preview=CASE WHEN excluded.preview<>'' THEN excluded.preview ELSE preview END,
               tags=CASE WHEN excluded.tags<>'[]' THEN excluded.tags ELSE tags END,
               found_via=CASE WHEN found_via='publication' THEN 'publication'
                              ELSE excluded.found_via END,
               last_seen=excluded.last_seen""",
        (post.post_id, post.publication.publication_id if post.publication else None,
         post.author, post.title, post.subtitle, post.url, iso(post.published_at),
         post.audience, post.wordcount, post.reaction_count, post.comment_count,
         post.preview[:preview_chars], json.dumps(post.tags), found_via, seen, seen),
    )
    return existing is None


def link_ticker(conn: sqlite3.Connection, post_id: int, ticker: str, via: str, matched: str) -> None:
    """Record that *post_id* is about *ticker*. A followed-newsletter link wins
    over a search link (it is the source you chose)."""
    conn.execute(
        """INSERT INTO post_tickers (post_id, ticker, via, matched) VALUES (?, ?, ?, ?)
           ON CONFLICT(post_id, ticker) DO UPDATE SET
               via=CASE WHEN post_tickers.via='publication' THEN 'publication' ELSE excluded.via END,
               matched=CASE WHEN post_tickers.via='publication' THEN post_tickers.matched
                            ELSE excluded.matched END""",
        (post_id, ticker, via, matched),
    )


def posts_needing_text(conn: sqlite3.Connection, limit: int) -> list[sqlite3.Row]:
    """Posts whose text was never fetched, newest first."""
    return conn.execute(
        "SELECT post_id, audience, found_via FROM posts WHERE body_fetched_at IS NULL "
        "ORDER BY published_at DESC LIMIT ?",
        (limit,),
    ).fetchall()


def save_text(conn: sqlite3.Connection, post_id: int, text: str, is_preview: bool,
              now: datetime) -> None:
    conn.execute(
        "UPDATE posts SET body=?, body_is_preview=?, body_fetched_at=? WHERE post_id=?",
        (text, int(is_preview), iso(now), post_id),
    )


def post_text(conn: sqlite3.Connection, post_id: int) -> str:
    """Everything known to be in a post, for matching it to stocks."""
    row = conn.execute(
        "SELECT title, subtitle, preview, body, tags FROM posts WHERE post_id=?", (post_id,)
    ).fetchone()
    if row is None:
        return ""
    tags = " ".join(json.loads(row["tags"] or "[]"))
    return "\n".join([row["title"], row["subtitle"], row["preview"], row["body"], tags])


# --- size control ---------------------------------------------------------------

def prune(conn: sqlite3.Connection, *, now: datetime, keep_days: int) -> int:
    """Delete what is not worth keeping. Returns posts deleted.

    - Posts published more than *keep_days* ago, with their links.
    - Search hits that turned out, once their text was read, not to be about
      any stock in the universe. (A followed newsletter's posts are kept.)
    Newsletters nothing points at any more go too.
    """
    cutoff = iso(now - timedelta(days=keep_days))
    doomed = [r["post_id"] for r in conn.execute(
        """SELECT post_id FROM posts
           WHERE published_at < ?
              OR (found_via = 'search' AND body_fetched_at IS NOT NULL
                  AND post_id NOT IN (SELECT post_id FROM post_tickers))""",
        (cutoff,))]
    for chunk in (doomed[i:i + 500] for i in range(0, len(doomed), 500)):
        marks = ",".join("?" * len(chunk))
        conn.execute(f"DELETE FROM post_tickers WHERE post_id IN ({marks})", chunk)
        conn.execute(f"DELETE FROM posts WHERE post_id IN ({marks})", chunk)
    conn.execute(
        "DELETE FROM publications WHERE followed_handle IS NULL "
        "AND publication_id NOT IN (SELECT DISTINCT publication_id FROM posts "
        "WHERE publication_id IS NOT NULL)"
    )
    conn.commit()
    return len(doomed)


# --- reads (dashboard) -----------------------------------------------------------

def recent_for_ticker(conn: sqlite3.Connection, ticker: str, since: datetime,
                      limit: int = 50) -> list[dict]:
    """A stock's posts published since *since*, newest first, with their newsletter."""
    rows = conn.execute(
        """SELECT p.post_id, p.title, p.subtitle, p.url, p.published_at, p.audience,
                  p.wordcount, p.reaction_count, p.comment_count, p.preview, p.author,
                  pt.via, pt.matched,
                  COALESCE(pub.name, '') AS publication, pub.followed_handle
           FROM post_tickers pt
           JOIN posts p ON p.post_id = pt.post_id
           LEFT JOIN publications pub ON pub.publication_id = p.publication_id
           WHERE pt.ticker = ? AND p.published_at >= ?
           ORDER BY p.published_at DESC
           LIMIT ?""",
        (ticker.upper(), iso(since), limit),
    ).fetchall()
    return [dict(r) for r in rows]


def load_recent(ticker: str, days: int = 30, path: Path | None = None,
                now: datetime | None = None) -> list[dict]:
    """A stock's posts from the last *days* days, newest first, for the dashboard.

    Read-only: never creates substack.db (the dashboard must not leave a stray
    file in data/). Returns [] when there is no database or no post yet.
    """
    path = path or default_db_path()
    if not path.exists():
        return []
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"posts", "post_tickers", "publications"} <= tables:
            return []
        since = (now or datetime.now(tz=timezone.utc)) - timedelta(days=days)
        return recent_for_ticker(conn, ticker, since)
    finally:
        conn.close()
