"""Daily Substack ingestion — newsletter posts for every stock into
data/substack.db. Run by `substack_ingest.yml`; safe to run by hand.

For each stock it searches Substack for the ticker and company name, and it
reads every recent post from the newsletters in
config/substack_publications.yaml. See docs/specs/substack-ingestion-v1.md.

Usage:
    python -m casino_dashboard.jobs.substack_ingest                  # whole universe
    python -m casino_dashboard.jobs.substack_ingest RKLB ASTS        # these stocks only
    python -m casino_dashboard.jobs.substack_ingest --days 7 RKLB    # exactly the last 7 days
    python -m casino_dashboard.jobs.substack_ingest find "doomberg"  # look up a handle
    SUBSTACK_DB_PATH=/tmp/substack.db python -m casino_dashboard.jobs.substack_ingest RKLB

Writes data/substack.db (or SUBSTACK_DB_PATH). That file is production data,
committed by the workflow — don't commit a copy from a local run.

In GitHub Actions the report is also appended to $GITHUB_STEP_SUMMARY.
Exit code 1 only when the run got nothing done at all.
"""
import argparse
import logging
import os
import sys
from pathlib import Path

import yaml

from casino_dashboard.jobs.subreddit_catalog_run import load_company_names
from core.social_media.substack import client
from core.social_media.substack.pipeline import IngestConfig, IngestReport, run_ingest

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

# This file is src/casino_dashboard/jobs/substack_ingest.py; parents[3] is the repo.
FOLLOWED_PATH = Path(__file__).resolve().parents[3] / "config" / "substack_publications.yaml"


def load_followed(path: Path = FOLLOWED_PATH) -> list[str]:
    """The followed newsletters' handles ([] when the file is absent or empty).
    Accepts `- handle: x` entries or bare `- x` strings; a leading @ is dropped."""
    if not path.exists():
        return []
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:  # a hand-edit typo must not break the run
        logger.warning("Could not read %s: %s", path, exc)
        return []
    handles: list[str] = []
    for entry in (raw.get("publications") if isinstance(raw, dict) else None) or []:
        handle = entry.get("handle") if isinstance(entry, dict) else entry
        handle = str(handle or "").strip().lstrip("@")
        if handle and handle not in handles:
            handles.append(handle)
    return handles


def _tickers(argv: list[str]) -> list[str]:
    if argv:
        return [a.strip().upper() for a in argv if a.strip()]
    env = os.environ.get("SUBSTACK_INGEST_TICKERS", "").strip()
    if env:
        return [t.strip().upper() for t in env.split(",") if t.strip()]
    from casino_dashboard.universe import load_universe  # noqa: PLC0415

    return sorted(load_universe().all_tickers())


def render(report: IngestReport) -> list[str]:
    icon = {"ok": "✅", "partial": "⚠️", "failed": "❌"}.get(report.status, "•")
    lines = [
        f"## Substack ingest — {icon} {report.status}",
        "",
        f"Window: last **{report.days_back}d** (from {report.window_start:%Y-%m-%d %H:%M} UTC) · "
        f"**{report.tickers}** stocks · **{len(report.publications_read)}/{report.publications}** "
        "followed newsletters read",
        "",
        f"- Posts: **{report.posts_new}** new, {report.posts_updated} re-seen",
        f"- Texts fetched: **{report.texts_fetched}**",
        f"- Pruned: {report.pruned} old or off-topic posts",
        f"- substack.db: {report.db_bytes / 1_000_000:.1f} MB",
        "",
        "| Stock | Search results in window | Posts linked |",
        "|---|---|---|",
    ]
    for ticker, c in sorted(report.per_ticker.items()):
        lines.append(f"| {ticker} | {c.search_hits} | {c.linked} |")
    if report.errors:
        lines += ["", f"### Problems ({len(report.errors)})", ""]
        lines += [f"- {e}" for e in report.errors[:50]]
        if len(report.errors) > 50:
            lines.append(f"- … and {len(report.errors) - 50} more")
    return lines


def find(query: str) -> int:
    """Print Substack writers matching *query*, with the handle to follow them by."""
    try:
        writers = [w for w in client.find_writers(query) if w.handle]  # no handle: can't follow
    except client.SubstackError as exc:
        print(f"Substack search failed: {exc}")
        return 1
    if not writers:
        print(f'No Substack writers found for "{query}".')
        return 0
    print(f'Substack writers matching "{query}":\n')
    for w in writers[:10]:
        pub = f" — {w.publication.name}" if w.publication and w.publication.name else ""
        print(f"  handle: {w.handle:<28} {w.name}{pub}")
        if w.bio:
            print(f"          {' '.join(w.bio.split())[:100]}")
    print("\nTo follow one, add it to config/substack_publications.yaml:\n"
          "  publications:\n    - handle: <handle>")
    return 0


def main(argv: list[str] | None = None) -> int:
    args_in = sys.argv[1:] if argv is None else argv
    if args_in[:1] == ["find"]:
        if len(args_in) < 2:
            print('Who? Try:  ./run substack find "doomberg"')
            return 1
        return find(" ".join(args_in[1:]))
    ap = argparse.ArgumentParser(prog="substack_ingest", description="Substack ingestion.")
    ap.add_argument("tickers", nargs="*", help="stocks to search for (default: whole universe)")
    ap.add_argument("--days", type=int, default=None,
                    help="read exactly the last N days (default: since the last run)")
    args = ap.parse_args(args_in)
    report = run_ingest(
        _tickers(args.tickers), load_followed(), load_company_names(),
        cfg=IngestConfig(window_days=args.days) if args.days else None,
    )
    text = "\n".join(render(report))
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    return 1 if report.status == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
