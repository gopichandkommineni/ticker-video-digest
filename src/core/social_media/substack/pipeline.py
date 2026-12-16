"""One ingestion run: Substack → data/substack.db.

  A. For every stock, search Substack for the ticker and the company's short
     name; keep posts published in the window.
  B. For every newsletter on the followed list, its recent posts in the window.
  C. Fetch the text of posts not read yet (capped per run): the full text when
     free, Substack's preview when paid.
  D. Link each post to every stock it really mentions (see `matching`); a
     search hit that turns out to be about none of them is dropped.
  E. Prune old posts.

See docs/specs/substack-ingestion-v1.md.
"""
import logging
import math
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType

from pydantic import BaseModel, Field

from core.social_media.substack import client as substack_client
from core.social_media.substack import db
from core.social_media.substack.matching import match_universe, search_queries

logger = logging.getLogger(__name__)


class IngestConfig(BaseModel):
    """Every tunable of a run. Defaults keep substack.db small enough to commit
    daily (spec §6)."""

    first_run_days: int = 30
    window_days: int | None = None   # fixed window: exactly the last N days (on-demand runs)
    overlap_days: int = 3
    max_window_days: int = 14
    search_pages: int = 5            # ~10 results a page; ranked by relevance, not date
    publication_posts: int = 20      # latest posts read per followed newsletter
    texts_per_run: int = 300
    body_chars: int = 15_000
    preview_chars: int = 1_000
    keep_days: int = 180
    request_delay: float = 0.5


class TickerCount(BaseModel):
    search_hits: int = 0   # results in the window, before checking they mention the stock
    linked: int = 0        # posts linked to the stock in this run


class IngestReport(BaseModel):
    run_id: int
    status: str
    window_start: datetime
    days_back: int
    tickers: int
    publications: int
    publications_read: list[str] = Field(default_factory=list)
    posts_new: int = 0
    posts_updated: int = 0
    texts_fetched: int = 0
    pruned: int = 0
    per_ticker: dict[str, TickerCount] = Field(default_factory=dict)
    errors: list[str] = Field(default_factory=list)
    db_bytes: int = 0


def _window(conn, now: datetime, cfg: IngestConfig) -> datetime:
    if cfg.window_days:
        return now - timedelta(days=cfg.window_days)
    last = db.last_good_run_start(conn)
    if last is None:
        return now - timedelta(days=cfg.first_run_days)
    return max(last - timedelta(days=cfg.overlap_days), now - timedelta(days=cfg.max_window_days))


def run_ingest(
    tickers: list[str],
    followed: list[str],
    company_names: dict[str, str],
    db_path: Path | None = None,
    cfg: IngestConfig | None = None,
    now: datetime | None = None,
    client: ModuleType = substack_client,
) -> IngestReport:
    """Ingest Substack for *tickers* and the *followed* newsletter handles.

    *client* supplies search_posts, writer_by_handle, writer_posts and
    fetch_post_text (the real `client` module by default).
    """
    cfg = cfg or IngestConfig()
    now = now or datetime.now(tz=timezone.utc)
    tickers = [t.upper() for t in tickers]
    path = db_path or db.default_db_path()
    conn = db.connect(path)
    since = _window(conn, now, cfg)
    days_back = max(1, math.ceil((now - since).total_seconds() / 86400))
    run_id = db.start_run(conn, since, len(tickers), len(followed), now)
    report = IngestReport(run_id=run_id, status="running", window_start=since,
                          days_back=days_back, tickers=len(tickers), publications=len(followed))
    logger.info("Substack ingest: %d stocks, %d newsletters, %d days back",
                len(tickers), len(followed), days_back)
    touched: set[int] = set()

    def store(post: substack_client.SubstackPost, via: str) -> None:
        new = db.upsert_post(conn, post, now, found_via=via, preview_chars=cfg.preview_chars)
        report.posts_new += new
        report.posts_updated += not new
        touched.add(post.post_id)

    def pause() -> None:
        if cfg.request_delay:
            time.sleep(cfg.request_delay)

    # A. per-stock search
    for ticker in tickers:
        counts = report.per_ticker.setdefault(ticker, TickerCount())
        try:
            for query in search_queries(ticker, company_names.get(ticker)):
                for post in client.search_posts(query, pages=cfg.search_pages,
                                                delay=cfg.request_delay):
                    if post.published_at >= since:
                        store(post, "search")
                        counts.search_hits += 1
                pause()
            conn.commit()
        except Exception as exc:  # one stock failing must not sink the run
            conn.rollback()
            logger.warning("Substack search failed for %s (continuing): %s", ticker, exc)
            report.errors.append(f"{ticker} search: {exc}")

    # B. followed newsletters
    db.clear_followed(conn)
    for handle in followed:
        try:
            writer = client.writer_by_handle(handle)
            if writer.publication:
                db.upsert_publication(conn, writer.publication, followed_handle=handle)
            pause()
            for post in client.writer_posts(writer.user_id, limit=cfg.publication_posts):
                if post.published_at >= since:
                    store(post, "publication")
            report.publications_read.append(handle)
            conn.commit()
        except Exception as exc:
            conn.rollback()
            logger.warning("Substack newsletter @%s failed (continuing): %s", handle, exc)
            report.errors.append(f"@{handle}: {exc}")
        pause()

    # C. texts
    to_match = set(touched)
    for row in db.posts_needing_text(conn, cfg.texts_per_run):
        try:
            text, pub = client.fetch_post_text(row["post_id"])
            if pub:
                db.upsert_publication(conn, pub)
            db.save_text(conn, row["post_id"], text[: cfg.body_chars],
                         is_preview=row["audience"] != "everyone", now=now)
            report.texts_fetched += 1
            to_match.add(row["post_id"])
            conn.commit()
        except Exception as exc:
            conn.rollback()
            report.errors.append(f"text {row['post_id']}: {exc}")
        pause()

    # D. link posts to the stocks they mention
    for post_id in sorted(to_match):
        via_row = conn.execute("SELECT found_via FROM posts WHERE post_id=?", (post_id,)).fetchone()
        if via_row is None:
            continue
        hits = match_universe(db.post_text(conn, post_id), tickers, company_names)
        for ticker, matched in hits.items():
            db.link_ticker(conn, post_id, ticker, via_row["found_via"], matched)
            report.per_ticker.setdefault(ticker, TickerCount()).linked += 1
    conn.commit()

    # E. size
    report.pruned = db.prune(conn, now=now, keep_days=cfg.keep_days)
    stored = report.posts_new + report.posts_updated
    if not report.errors:
        report.status = "ok"
    elif stored or report.texts_fetched:
        report.status = "partial"
    else:
        report.status = "failed"
    db.finish_run(conn, run_id, report.status, datetime.now(tz=timezone.utc),
                  posts_new=report.posts_new, posts_updated=report.posts_updated,
                  texts_fetched=report.texts_fetched, pruned=report.pruned,
                  errors=report.errors)
    conn.execute("VACUUM")
    conn.close()
    report.db_bytes = path.stat().st_size
    return report
