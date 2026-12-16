"""Daily Reddit ingestion — every stock in the universe plus every followed
topic, into data/reddit.db. Run by `reddit_ingest.yml`; safe to run by hand.

This is the dashboard's adapter over the standalone Reddit source
(core.sources.reddit): it turns each stock into a topic — its own subreddits
from config/ticker_subreddits.yaml, plus a search of the general subreddits
for its ticker and company name — adds the topics followed in
config/reddit_topics.yaml, and runs them all through one daily pull. See
docs/specs/reddit-topics-v2.md.

Usage:
    python -m casino_dashboard.jobs.reddit_ingest                 # universe + followed topics
    python -m casino_dashboard.jobs.reddit_ingest RKLB ASTS       # these stocks only
    python -m casino_dashboard.jobs.reddit_ingest --days 7 RKLB   # exactly the last 7 days
    REDDIT_DB_PATH=/tmp/reddit.db python -m casino_dashboard.jobs.reddit_ingest RKLB

Writes data/reddit.db (or REDDIT_DB_PATH). That file is production data,
committed by the workflow — don't commit a copy from a local run.

In GitHub Actions the report is also appended to $GITHUB_STEP_SUMMARY.
Exit code 1 only when the run got nothing done at all.
"""
import argparse
import logging
import os
import sys

from casino_dashboard.jobs.subreddit_catalog_run import load_company_names
from core.social_media.reddit.resolver import load_general_subreddits, load_subreddit_map
from core.sources import error_log
from core.sources.reddit import DailyReport, Topic, load_topics, run_daily, stock_topic
from core.sources.text import ticker_terms

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)


def tickers_to_run(argv: list[str]) -> tuple[list[str], bool]:
    """(tickers, whole_universe): the arguments, else REDDIT_INGEST_TICKERS,
    else the whole universe."""
    if argv:
        return [a.strip().upper() for a in argv if a.strip()], False
    env = os.environ.get("REDDIT_INGEST_TICKERS", "").strip()
    if env:
        return [t.strip().upper() for t in env.split(",") if t.strip()], False
    from casino_dashboard.universe import load_universe

    return sorted(load_universe().all_tickers()), True


def _tickers(argv: list[str]) -> list[str]:
    """Just the tickers (the digest job picks its stocks the same way)."""
    return tickers_to_run(argv)[0]


def stock_topics(
    tickers: list[str],
    subreddit_map: dict[str, list[str]],
    general: list[str],
    company_names: dict[str, str],
) -> list[Topic]:
    """One topic per stock: its own subreddits, and the ticker + company name
    searched in the general list."""
    return [
        stock_topic(t, ticker_terms(t, company_names.get(t)), subreddit_map.get(t, []), general)
        for t in tickers
    ]


def render(report: DailyReport) -> list[str]:
    icon = {"ok": "✅", "partial": "⚠️", "failed": "❌"}.get(report.status, "•")
    stocks = [t for t in report.topics if t.topic.startswith("$")]
    named = [t for t in report.topics if not t.topic.startswith("$")]
    lines = [
        f"## Reddit ingest — {icon} {report.status}",
        "",
        (f"**{len(stocks)}** stocks, **{len(named)}** followed topics · "
         f"{report.requests} archive requests"),
        "",
        f"- Posts: **{report.posts_new}** new, {report.posts_updated} re-seen",
        f"- Comments saved: **{report.comments_saved}**",
        f"- Pruned: {report.pruned} old or quiet stock posts",
        f"- reddit.db: {report.db_bytes / 1_000_000:.1f} MB",
        "",
        "| Topic | From | Own subreddits | Search hits | Read |",
        "|---|---|---|---|---|",
    ]
    for t in sorted(named, key=lambda t: t.topic) + sorted(stocks, key=lambda t: t.topic):
        own_subs = [r for r in t.reads if r.role == "own"]
        own = str(t.own_posts) if own_subs else "—"
        read = "complete" if t.status == "ok" else ("❌ failed" if t.status == "failed" else "⚠️ partial")
        lines.append(f"| {t.topic.lstrip('$')} | {t.window_start:%m-%d %H:%M} | {own} | "
                     f"{t.search_posts} | {read} |")
    if report.errors:
        lines += ["", f"### Incomplete or failed ({len(report.errors)})", ""]
        lines += [f"- {e}" for e in report.errors[:50]]
        if len(report.errors) > 50:
            lines.append(f"- … and {len(report.errors) - 50} more")
    reasons = error_log.summary_lines("arctic_shift")
    if reasons:
        lines += ["", *reasons, "",
                  ("_Each request was retried before it was counted here; a listing that "
                   "fell short is re-read by the next run's overlap._")]
    return lines


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="reddit_ingest", description="Daily Reddit ingestion.")
    ap.add_argument("tickers", nargs="*", help="stocks to ingest (default: universe + followed topics)")
    ap.add_argument("--days", type=int, default=None,
                    help="read exactly the last N days (default: since each topic's last pull)")
    args = ap.parse_args(sys.argv[1:] if argv is None else argv)
    tickers, whole = tickers_to_run(args.tickers)
    topics = stock_topics(tickers, load_subreddit_map(), load_general_subreddits(),
                          load_company_names())
    if whole:
        topics += [t for t in load_topics().values() if t.follow]
    report = run_daily(topics, window_days=args.days)
    text = "\n".join(render(report))
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    return 1 if report.status == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
