"""X source — command line. `./run x …` wraps this.

    search TERMS…               the top tweets about TERMS (and/or by --from
                                accounts), with their best replies, printed
    pull NAME                   pull a topic from config/x_topics.yaml once
    pull --terms … / --from …   pull an ad-hoc topic once
    export NAME                 top tweets + replies as Markdown or JSON
    topics                      topics in the config file and in the database
    add NAME --terms … --from … add a topic to the config file
    follow / unfollow NAME      have the daily job pull it (or stop)
    remove NAME                 take it out of the config file (its tweets stay)
    daily                       pull every followed topic from where it left off

Windows: --days N (default 7), or --since 2026-01-01 [--until 2026-03-31]
(dates are UTC days; --until includes that day). --sort top (default for
search/pull: X's most engaged tweets) or latest (every tweet, newest first,
up to --max).

Every page of ~20 tweets is a paid request (GetXAPI $0.001; see
docs/specs/x-topics-v1.md). Needs GETXAPI_KEY (or TWITTERAPI_IO_KEY with
TWEET_PROVIDER=twitterapi).

Examples:
    python -m core.sources.x search '$RKLB' "Rocket Lab" --days 7
    python -m core.sources.x search "carbon fiber" "carbon composite" --days 30 --min-likes 5
    python -m core.sources.x pull --name rklb-voices --from someone,another --days 14 --sort latest
    python -m core.sources.x export rklb-voices --top 10 --out rklb.md

Writes data/x.db, or X_DB_PATH (`./run x` points that at data/local-x.db so a
local run never touches production data).
"""
import argparse
import logging
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv

from core.sources import error_log
from core.sources.text import slugify, validate_name
from core.sources.x import export as export_mod
from core.sources.x import store
from core.sources.x.client import XClient
from core.sources.x.ingest import PullReport, pull_once, run_daily
from core.sources.x.topics import Topic, load_topics, save_topics

logger = logging.getLogger("core.sources.x")


def _split(value: str | None) -> list[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def _when(value: str, end_of_day: bool = False) -> datetime:
    """'2026-01-31' (a UTC day) or an ISO time → an aware datetime. A bare day
    as an end means the end of that day."""
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError:
        raise ValueError(f"not a date: {value!r} (use YYYY-MM-DD)") from None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    if end_of_day and len(value.strip()) == 10:
        dt += timedelta(days=1)
    return dt


def _window(args: argparse.Namespace, now: datetime,
            default_days: int | None = 7) -> tuple[datetime | None, datetime]:
    """[after, before) from --since/--until, else --days back from now."""
    before = _when(args.until, end_of_day=True) if getattr(args, "until", None) else now
    before = min(before, now)
    if getattr(args, "since", None):
        after: datetime | None = _when(args.since)
    elif getattr(args, "days", None) or default_days:
        after = before - timedelta(days=args.days or default_days)
    else:
        after = None
    if after is not None and after >= before:
        raise ValueError(f"empty window: {after:%Y-%m-%d} → {before:%Y-%m-%d}")
    return after, before


def _window_text(after: datetime | None, before: datetime) -> str:
    return (f"{after:%Y-%m-%d}" if after else "the beginning") + f" → {before:%Y-%m-%d %H:%M} UTC"


def _print(text: str = "") -> None:
    print(text, flush=True)


def _client(args: argparse.Namespace) -> XClient:
    return XClient(provider=getattr(args, "provider", None))


def _topic_or_exit(name: str) -> Topic:
    topics = load_topics()
    if name not in topics:
        known = ", ".join(sorted(topics)) or "none yet"
        sys.exit(f"No topic '{name}' in the config file (known: {known}). "
                 "Add it with `add`, or pull ad hoc with --terms/--from.")
    return topics[name]


def _adhoc_topic(args: argparse.Namespace, terms: list[str]) -> Topic:
    accounts = _split(args.accounts)
    if args.ticker and not terms:
        terms = [f"${args.ticker.strip().lstrip('$').upper()}"]
    if not terms and not accounts:
        raise ValueError("say what to read: terms (searched across all of X) and/or "
                         "--from ACCOUNTS")
    name = args.name or slugify((terms or accounts)[0].lstrip("$"))
    return Topic(name=name, label=args.label or "", terms=terms, accounts=accounts,
                 ticker=args.ticker, lang=args.lang, min_likes=args.min_likes,
                 replies=args.include_replies)


# --- pull ---------------------------------------------------------------------------

def _render_pull(rep: PullReport, top: list[export_mod.ExportTweet]) -> list[str]:
    icon = {"ok": "✅", "partial": "⚠️", "failed": "❌"}[rep.status]
    lines = [
        f"## X pull — {rep.topic} {icon} {rep.status}",
        "",
        (f"Window: {_window_text(rep.window_start, rep.window_end)} · sorted {rep.sort} · "
         f"{rep.requests} paid requests via {rep.provider}"),
        "",
        (f"Tweets about the topic: **{rep.tweets_matched}** "
         f"({rep.tweets_new} new, {rep.tweets_updated} already stored) · "
         f"replies fetched: {rep.replies_saved}"),
        "",
        "| Searched | Tweets read | About the topic | Complete |",
        "|---|---|---|---|",
    ]
    for r in rep.reads:
        lines.append(f"| {r.label} | {r.read} | {r.kept} | {'yes' if r.complete else '**no**'} |")
    if rep.notes:
        lines += ["", "Incomplete (what was read is stored; pulling again fills gaps):"]
        lines += [f"- {n}" for n in rep.notes]
    if top:
        lines += ["", "Top tweets:"]
        for i, et in enumerate(top, 1):
            t = et.tweet
            lines.append(f"{i:>2}. ♥{t.score:<6} 💬{t.comment_count:<4} @{t.author}: "
                         f"{' '.join(t.text.split())[:90]}")
    lines += ["", f"_{export_mod.DISCLAIMER}_"]
    return lines


def _pull(args: argparse.Namespace, topic: Topic) -> tuple[PullReport, export_mod.TopicExport]:
    now = datetime.now(tz=UTC)
    after, before = _window(args, now)
    assert after is not None
    rep = pull_once(topic, after, before, client=_client(args), now=now, sort=args.sort,
                    max_items=args.max, reply_posts=args.replies_on)
    conn = store.connect()
    exp = export_mod.build(conn, topic.name, since=after, until=before, top=args.top,
                           replies=args.replies)
    conn.close()
    return rep, exp


def cmd_pull(args: argparse.Namespace) -> int:
    if args.name and not (args.terms or args.accounts or args.ticker):
        topic = _topic_or_exit(args.name)
    else:
        topic = _adhoc_topic(args, _split(args.terms))
    rep, exp = _pull(args, topic)
    _print("\n".join(_render_pull(rep, exp.tweets)))
    _print(f"\nStored in {store.default_db_path()}. Export: "
           f"python -m core.sources.x export '{topic.name}' --since {rep.window_start:%Y-%m-%d}")
    if args.export:
        _write_export(exp, args.export)
    for line in error_log.summary_lines(rep.provider):
        _print(line)
    return 1 if rep.status == "failed" else 0


def cmd_search(args: argparse.Namespace) -> int:
    topic = _adhoc_topic(args, args.terms)
    rep, exp = _pull(args, topic)
    icon = {"ok": "", "partial": " ⚠️ partial", "failed": " ❌ failed"}[rep.status]
    _print(export_mod.to_markdown(exp).rstrip())
    _print("")
    _print(f"---\nRead{icon}: " + " · ".join(
        f"{r.label} {r.read} ({r.kept} about it){'' if r.complete else ', incomplete'}"
        for r in rep.reads) + f" · {rep.requests} paid requests via {rep.provider}")
    for n in rep.notes:
        _print(f"  ! {n}")
    _print(f"Stored as topic '{topic.name}' in {store.default_db_path()}"
           f" — export it again any time: python -m core.sources.x export '{topic.name}'")
    if args.out:
        _write_export(exp, args.out)
    for line in error_log.summary_lines(rep.provider):
        _print(line)
    return 1 if rep.status == "failed" else 0


# --- export ---------------------------------------------------------------------------

def _write_export(exp: export_mod.TopicExport, out: str, fmt: str | None = None) -> None:
    fmt = fmt or ("json" if out.endswith(".json") else "md")
    text = exp.model_dump_json(indent=2) if fmt == "json" else export_mod.to_markdown(exp)
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(text, encoding="utf-8")
    _print(f"Wrote {out} ({len(exp.tweets)} tweets)")


def cmd_export(args: argparse.Namespace) -> int:
    conn = store.connect()
    since, until = _window(args, datetime.now(tz=UTC), default_days=None)
    exp = export_mod.build(conn, args.name, since=since, until=until,
                           top=None if args.all else args.top, replies=args.replies,
                           sort=args.sort)
    conn.close()
    if not exp.tweets_total:
        _print(f"Nothing stored for '{args.name}' in {_window_text(since, until)}. "
               "Pull it first.")
        return 1
    if args.out:
        _write_export(exp, args.out, args.format)
    else:
        _print(exp.model_dump_json(indent=2) if args.format == "json"
               else export_mod.to_markdown(exp))
    return 0


# --- topics in the config file ---------------------------------------------------------

def cmd_topics(_: argparse.Namespace) -> int:
    topics = load_topics()
    _print("Config topics (config/x_topics.yaml):")
    if not topics:
        _print("  none yet — add one with `add`")
    for t in topics.values():
        _print(f"  {'●' if t.follow else '○'} {t.name:24} terms: {', '.join(t.terms) or '—'}")
        if t.accounts:
            _print(f"    {'':24} from: {', '.join('@' + a for a in t.accounts)}")
    conn = store.connect()
    rows = store.stored_topics(conn)
    conn.close()
    _print(f"\nIn {store.default_db_path().name}: {len(rows)} topic(s)")
    for r in rows:
        _print(f"  {r['name']:26} {r['tweets']:>6} tweets · last pull {(r['last_pull'] or '—')[:16]}")
    _print("\n● followed daily   ○ not followed")
    return 0


def cmd_add(args: argparse.Namespace) -> int:
    validate_name(args.name)
    topics = load_topics()
    if args.name in topics and not args.replace:
        sys.exit(f"'{args.name}' already exists — use --replace to overwrite it.")
    topic = Topic(name=args.name, label=args.label or "", terms=_split(args.terms),
                  accounts=_split(args.accounts), ticker=args.ticker, lang=args.lang,
                  min_likes=args.min_likes, replies=args.include_replies, follow=args.follow,
                  first_days=args.first_days)
    topics[args.name] = topic
    path = save_topics(topics)
    _print(f"Saved '{args.name}' to {path}" + (" — followed daily." if args.follow else "."))
    _print("Commit that file for the daily job to see it.")
    return 0


def _set_follow(name: str, follow: bool) -> int:
    topics = load_topics()
    topic = _topic_or_exit(name)
    topics[name] = topic.model_copy(update={"follow": follow})
    save_topics(topics)
    _print(f"'{name}' is {'now followed daily' if follow else 'no longer followed'}. "
           "Commit config/x_topics.yaml for the daily job to see it.")
    return 0


def cmd_remove(args: argparse.Namespace) -> int:
    topics = load_topics()
    _topic_or_exit(args.name)
    del topics[args.name]
    save_topics(topics)
    _print(f"Removed '{args.name}' from the config file. Its stored tweets stay in the database.")
    return 0


def cmd_daily(args: argparse.Namespace) -> int:
    topics = [t for t in load_topics().values() if t.follow]
    if not topics:
        _print("No followed topics in config/x_topics.yaml — nothing to pull.")
        return 0
    rep = run_daily(topics, client=_client(args), window_days=args.days)
    _print(f"X daily — {rep.status}: {rep.tweets_new} new tweets, {rep.replies_saved} replies, "
           f"{rep.requests} paid requests, {rep.pruned} trimmed")
    for t in rep.topics:
        _print(f"  {t.topic:26} {t.status:8} {t.tweets_matched:>5} tweets ({t.tweets_new} new) "
               f"· {t.requests} requests")
    for e in rep.errors[:20]:
        _print(f"  ! {e}")
    return 1 if rep.status == "failed" else 0


# --- parser -----------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="x", description="Pull X (Twitter) content about any topic.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def shape(p: argparse.ArgumentParser) -> None:
        p.add_argument("--from", dest="accounts",
                       help="X accounts whose tweets count, comma-separated "
                            "(with terms: those that mention one)")
        p.add_argument("--ticker", help="makes it a stock topic ($TICKER handling)")
        p.add_argument("--label")
        p.add_argument("--lang", default="en", help='language code (default en; "" = any)')
        p.add_argument("--min-likes", type=int, default=0, help="only tweets with this many likes")
        p.add_argument("--include-replies", action="store_true",
                       help="replies count too (default: only tweets that start a thread)")

    def window(p: argparse.ArgumentParser, days: int | None) -> None:
        p.add_argument("--days", type=int, default=days,
                       help=f"the last N days{f' (default {days})' if days else ''}")
        p.add_argument("--since", help="from this UTC day (YYYY-MM-DD), instead of --days")
        p.add_argument("--until", help="up to and including this UTC day (default: now)")

    def reading(p: argparse.ArgumentParser) -> None:
        p.add_argument("--provider", choices=["getxapi", "twitterapi"], default=None,
                       help="default: TWEET_PROVIDER, else getxapi")
        p.add_argument("--sort", choices=["top", "latest"], default="top",
                       help="top: X's most engaged tweets (default); latest: every tweet, "
                            "newest first, up to --max")
        p.add_argument("--max", type=int, default=None,
                       help="tweets read per search (default 500 = about 25 paid requests)")
        p.add_argument("--top", type=int, default=10, help="tweets shown, default 10")
        p.add_argument("--replies", type=int, default=10, help="replies per tweet shown")
        p.add_argument("--replies-on", type=int, default=None,
                       help="fetch replies to the top N tweets (default 10; 0 = none)")

    s_ = sub.add_parser("search", help="top tweets + replies about terms and/or accounts")
    s_.add_argument("terms", nargs="*", help="e.g. '$RKLB' \"Rocket Lab\"")
    s_.add_argument("--name", help="topic name to store it under (default: from the first term)")
    shape(s_)
    window(s_, 7)
    reading(s_)
    s_.add_argument("--out", help="also write the result here (.md or .json)")
    s_.set_defaults(func=cmd_search)

    p = sub.add_parser("pull", help="pull a topic once (research)")
    p.add_argument("name", nargs="?", help="a topic in the config file (or the name for --terms)")
    p.add_argument("--name", dest="name_opt", help="name for an ad-hoc topic")
    p.add_argument("--terms", help="comma-separated terms")
    shape(p)
    window(p, 7)
    reading(p)
    p.add_argument("--export", help="also write the export here (.md or .json)")
    p.set_defaults(func=cmd_pull)

    e = sub.add_parser("export", help="top tweets + replies, for analysis")
    e.add_argument("name")
    window(e, None)
    e.add_argument("--top", type=int, default=10)
    e.add_argument("--all", action="store_true", help="every tweet, not just the top")
    e.add_argument("--replies", type=int, default=10)
    e.add_argument("--sort", choices=["top", "likes", "replies", "new"], default="top")
    e.add_argument("--format", choices=["md", "json"], default=None)
    e.add_argument("--out", help="file to write (default: print)")
    e.set_defaults(func=cmd_export)

    sub.add_parser("topics", help="list topics").set_defaults(func=cmd_topics)

    a = sub.add_parser("add", help="add a topic to the config file")
    a.add_argument("name")
    a.add_argument("--terms")
    shape(a)
    a.add_argument("--follow", action="store_true", help="pull it daily (costs money daily)")
    a.add_argument("--first-days", type=int, default=7,
                   help="how far back the first daily pull reads")
    a.add_argument("--replace", action="store_true")
    a.set_defaults(func=cmd_add)

    for name, follow in (("follow", True), ("unfollow", False)):
        s = sub.add_parser(name, help=f"{name} a config topic")
        s.add_argument("name")
        s.set_defaults(func=lambda a, follow=follow: _set_follow(a.name, follow))

    r = sub.add_parser("remove", help="remove a config topic")
    r.add_argument("name")
    r.set_defaults(func=cmd_remove)

    d = sub.add_parser("daily", help="pull every followed config topic")
    d.add_argument("--days", type=int, default=None, help="read exactly the last N days")
    d.add_argument("--provider", choices=["getxapi", "twitterapi"], default=None)
    d.set_defaults(func=cmd_daily)
    return ap


# This file is src/core/sources/x/__main__.py; parents[4] is the repository.
_ENV_FILE = Path(__file__).resolve().parents[4] / ".env"


def main(argv: list[str] | None = None) -> int:
    load_dotenv(_ENV_FILE)               # GETXAPI_KEY etc.; set variables win
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    if args.cmd == "pull":
        args.name = args.name_opt or args.name
    try:
        return int(args.func(args) or 0)
    except ValueError as exc:            # a bad spec or a missing key: say what, not a traceback
        _print(f"error: {exc}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
