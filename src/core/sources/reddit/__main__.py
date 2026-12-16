"""Reddit source — command line. `./run reddit …` wraps this.

    search TERMS… --in SUBS     the top posts + comments about TERMS in SUBS (and/or
                                by --user), printed — Reddit search, done reliably
    find TERMS…                 which subreddits discuss these terms (writes nothing)
    pull NAME                   pull a topic from config/reddit_topics.yaml once
    pull --terms … --in …       pull an ad-hoc topic once (also --own, --user)
    export NAME                 top posts + comments as Markdown or JSON
    topics                      topics in the config file and in the database
    add NAME --terms … --in …   add a topic to the config file
    follow / unfollow NAME      have the daily job pull it (or stop)
    remove NAME                 take it out of the config file (its posts stay)
    daily                       pull every followed topic from where it left off

Windows: --days N (default 90), or --since 2026-01-01 [--until 2026-03-31]
(dates are UTC days; --until includes that day).

Examples:
    python -m core.sources.reddit search "carbon fiber" --in RKLB,Composites --days 365
    python -m core.sources.reddit pull --name rklb-q1 --own RKLB --since 2026-01-01 --until 2026-03-31
    python -m core.sources.reddit pull --name a-user --user someone --days 30
    python -m core.sources.reddit find "carbon fiber" "carbon composite" --seed RKLB
    python -m core.sources.reddit pull --name carbon-composites \\
        --terms "carbon fiber,carbon composite" --in Composites,CarbonFiber,RKLB --days 365
    python -m core.sources.reddit export carbon-composites --top 10 --out carbon.md

Writes data/reddit.db, or REDDIT_DB_PATH (`./run reddit` points that at
data/local-reddit.db so a local run never touches production data).
"""
import argparse
import logging
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from core.sources import error_log
from core.sources.reddit import export as export_mod
from core.sources.reddit import store
from core.sources.reddit.discover import FindConfig, find_subreddits
from core.sources.reddit.ingest import IngestConfig, PullReport, pull_once, run_daily
from core.sources.reddit.topics import (
    Topic,
    load_topics,
    save_topics,
    slugify,
    validate_name,
)

logger = logging.getLogger("core.sources.reddit")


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
            default_days: int | None = 90) -> tuple[datetime | None, datetime]:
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


def _topic_or_exit(name: str) -> Topic:
    topics = load_topics()
    if name not in topics:
        known = ", ".join(sorted(topics)) or "none yet"
        sys.exit(f"No topic '{name}' in the config file (known: {known}). "
                 "Add it with `add`, or pull ad hoc with --terms/--in.")
    return topics[name]


# --- find ---------------------------------------------------------------------------

def cmd_find(args: argparse.Namespace) -> int:
    res = find_subreddits(args.terms, _split(args.seed), cfg=FindConfig(days=args.days))
    _print(f"Subreddits for: {', '.join(args.terms)}  (last {args.days} days)\n")
    _print(f"{'verdict':10} {'subreddit':28} {'members':>9} {'read':>5} {'match':>5} {'share':>6}  via")
    for c in res.candidates:
        _print(f"{c.verdict:10} r/{c.subreddit:26} {c.members:>9,} {c.posts_read:>5} "
               f"{c.matching:>5} {c.share:>6.0%}  {'+'.join(c.found_via)}"
               + ("" if c.complete else "  (read cut short)"))
        for ex in c.examples[:2]:
            _print(f"{'':12}· {ex}")
    focused = [c.subreddit for c in res.by_verdict("focused")]
    discusses = [c.subreddit for c in res.by_verdict("discusses")]
    if focused or discusses:
        terms = ",".join(args.terms)
        _print("\nSuggested pull (check the list first):")
        _print(f'  ./run reddit pull --name {slugify(args.terms[0])} --terms "{terms}" '
               f'--in {",".join(focused + discusses)} --days 365')
        _print("  (focused subreddits are about the topic; 'discusses' ones mention it among much else)")
    for n in res.notes:
        _print(f"note: {n}")
    if args.json:
        Path(args.json).write_text(res.model_dump_json(indent=2), encoding="utf-8")
        _print(f"\nWrote {args.json}")
    return 0


# --- pull ---------------------------------------------------------------------------

def _render_pull(rep: PullReport, top: list) -> list[str]:
    icon = {"ok": "✅", "partial": "⚠️", "failed": "❌"}[rep.status]
    lines = [
        f"## Reddit pull — {rep.topic} {icon} {rep.status}",
        "",
        f"Window: {_window_text(rep.window_start, rep.window_end)}",
        "",
        (f"Posts about the topic: **{rep.posts_matched}** "
         f"({rep.posts_new} new, {rep.posts_updated} already stored) · "
         f"comments about it: **{rep.comments_matched}** · "
         f"top comments fetched: {rep.comments_saved}"),
        "",
        "| Read | Role | How | Items read | Complete |",
        "|---|---|---|---|---|",
    ]
    for r in rep.reads:
        lines.append(f"| {r.label} | {r.role} | {r.method} | {r.posts_read} | "
                     f"{'yes' if r.complete else '**no**'} |")
    if rep.notes:
        lines += ["", "Incomplete (what was read is stored; pulling again fills gaps):"]
        lines += [f"- {n}" for n in rep.notes]
    if top:
        lines += ["", "Top posts:"]
        for i, ep in enumerate(top, 1):
            p = ep.post
            lines.append(f"{i:>2}. ▲{p.score:<5} 💬{p.comment_count:<4} r/{p.community}: "
                         f"{p.title[:90]}")
    lines += ["", f"_{export_mod.DISCLAIMER}_"]
    return lines


def _adhoc_topic(args: argparse.Namespace, terms: list[str]) -> Topic:
    own, within, users = _split(args.own), _split(args.within), _split(args.user)
    if not (own or within or users):
        raise ValueError("say where to read: --in SUBS (search them), --own SUBS (every "
                         "post) and/or --user NAMES. The archive can't search all of "
                         "Reddit; `find` suggests subreddits.")
    if within and not terms:
        raise ValueError("--in needs --terms: only posts that mention a term count there "
                         "(use --own for every post)")
    name = args.name or slugify((terms or own or users)[0])
    return Topic(name=name, label=args.label or "", terms=terms, own_subreddits=own,
                 search_subreddits=within, users=users, ticker=args.ticker,
                 match_comments=not args.no_comment_search)


def _pull(args: argparse.Namespace, topic: Topic) -> tuple[PullReport, export_mod.TopicExport]:
    now = datetime.now(tz=UTC)
    after, before = _window(args, now)
    cfg = IngestConfig()
    if args.max_scan:
        cfg.pull.max_scan = args.max_scan
        cfg.once_max_scan = args.max_scan
    rep = pull_once(topic, after, before, cfg=cfg, now=now, comment_posts=args.comments_on)
    conn = store.connect()
    exp = export_mod.build(conn, topic.name, since=after, until=before, top=args.top,
                           comments=args.comments)
    conn.close()
    return rep, exp


def cmd_pull(args: argparse.Namespace) -> int:
    if args.name and not (args.terms or args.own or args.within or args.user):
        topic = _topic_or_exit(args.name)
    else:
        topic = _adhoc_topic(args, _split(args.terms))
    rep, exp = _pull(args, topic)
    _print("\n".join(_render_pull(rep, exp.posts)))
    _print(f"\nStored in {store.default_db_path()}. Export: "
           f"python -m core.sources.reddit export {topic.name} --since "
           f"{rep.window_start:%Y-%m-%d}")
    if args.export:
        _write_export(exp, args.export)
    for line in error_log.summary_lines("arctic_shift"):
        _print(line)
    return 1 if rep.status == "failed" else 0


def cmd_search(args: argparse.Namespace) -> int:
    topic = _adhoc_topic(args, args.terms)
    rep, exp = _pull(args, topic)
    icon = {"ok": "", "partial": " ⚠️ partial", "failed": " ❌ failed"}[rep.status]
    _print(export_mod.to_markdown(exp).rstrip())
    _print("")
    _print(f"---\nRead{icon}: " + " · ".join(
        f"{r.label} {r.posts_read}{'' if r.complete else ' (incomplete)'}" for r in rep.reads))
    for n in rep.notes:
        _print(f"  ! {n}")
    _print(f"Stored as topic '{topic.name}' in {store.default_db_path()}"
           f" — export it again any time: python -m core.sources.reddit export {topic.name}")
    if args.out:
        _write_export(exp, args.out)
    return 1 if rep.status == "failed" else 0


# --- export ---------------------------------------------------------------------------

def _write_export(exp: export_mod.TopicExport, out: str, fmt: str | None = None) -> None:
    fmt = fmt or ("json" if out.endswith(".json") else "md")
    text = exp.model_dump_json(indent=2) if fmt == "json" else export_mod.to_markdown(exp)
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(text, encoding="utf-8")
    _print(f"Wrote {out} ({len(exp.posts)} posts)")


def cmd_export(args: argparse.Namespace) -> int:
    conn = store.connect()
    since, until = _window(args, datetime.now(tz=UTC), default_days=None)
    exp = export_mod.build(conn, args.name, since=since, until=until,
                           top=None if args.all else args.top,
                           comments=args.comments, sort=args.sort)
    conn.close()
    if not exp.posts_total and not exp.comments_total:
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
    _print("Config topics (config/reddit_topics.yaml):")
    if not topics:
        _print("  none yet — add one with `add`")
    for t in topics.values():
        where = ", ".join(["r/" + s + " (all)" for s in t.own_subreddits]
                          + ["r/" + s for s in t.search_subreddits]
                          + ["u/" + u for u in t.users])
        _print(f"  {'●' if t.follow else '○'} {t.name:24} terms: {', '.join(t.terms) or '—'}")
        _print(f"    {'':24} in: {where}")
    conn = store.connect()
    rows = [r for r in store.stored_topics(conn) if not r["name"].startswith("$")]
    stocks = sum(1 for r in store.stored_topics(conn) if r["name"].startswith("$"))
    conn.close()
    _print(f"\nIn {store.default_db_path().name}: {len(rows)} named topic(s), {stocks} stock topic(s)")
    for r in rows:
        _print(f"  {r['name']:26} {r['posts']:>6} posts · last pull {(r['last_pull'] or '—')[:16]}")
    _print("\n● followed daily   ○ not followed")
    return 0


def cmd_add(args: argparse.Namespace) -> int:
    validate_name(args.name)
    topics = load_topics()
    if args.name in topics and not args.replace:
        sys.exit(f"'{args.name}' already exists — use --replace to overwrite it.")
    topic = Topic(name=args.name, label=args.label or "", terms=_split(args.terms),
                  own_subreddits=_split(args.own), search_subreddits=_split(args.within),
                  users=_split(args.user), ticker=args.ticker, follow=args.follow,
                  first_days=args.first_days, match_comments=not args.no_comment_search)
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
           "Commit config/reddit_topics.yaml for the daily job to see it.")
    return 0


def cmd_remove(args: argparse.Namespace) -> int:
    topics = load_topics()
    _topic_or_exit(args.name)
    del topics[args.name]
    save_topics(topics)
    _print(f"Removed '{args.name}' from the config file. Its stored posts stay in the database.")
    return 0


def cmd_daily(args: argparse.Namespace) -> int:
    topics = [t for t in load_topics().values() if t.follow]
    if not topics:
        _print("No followed topics in the config file.")
        return 0
    rep = run_daily(topics, window_days=args.days)
    _print(f"Reddit daily — {rep.status}: {rep.posts_new} new posts, "
           f"{rep.comments_saved} comments, {rep.requests} archive requests")
    for t in rep.topics:
        _print(f"  {t.topic:26} {t.status:8} {t.posts_matched:>5} posts ({t.posts_new} new)")
    for e in rep.errors[:20]:
        _print(f"  ! {e}")
    return 1 if rep.status == "failed" else 0


# --- parser -----------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="reddit", description="Pull Reddit content about any topic.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("find", help="which subreddits discuss these terms")
    f.add_argument("terms", nargs="+", help='e.g. "carbon fiber" "carbon composite"')
    f.add_argument("--seed", help="subreddits you already know are relevant, comma-separated")
    f.add_argument("--days", type=int, default=30)
    f.add_argument("--json", help="also write the full result here")
    f.set_defaults(func=cmd_find)

    def where(p: argparse.ArgumentParser) -> None:
        p.add_argument("--in", dest="within",
                       help="subreddits to search: posts (and comments) that mention a term")
        p.add_argument("--own", help="subreddits where every post counts")
        p.add_argument("--user", help="Reddit users whose posts and comments count "
                                      "(with terms: those that mention one)")
        p.add_argument("--no-comment-search", action="store_true",
                       help="don't look for comments that mention a term")

    def window(p: argparse.ArgumentParser, days: int | None) -> None:
        p.add_argument("--days", type=int, default=days,
                       help=f"the last N days{f' (default {days})' if days else ''}")
        p.add_argument("--since", help="from this UTC day (YYYY-MM-DD), instead of --days")
        p.add_argument("--until", help="up to and including this UTC day (default: now)")

    def reading(p: argparse.ArgumentParser) -> None:
        p.add_argument("--ticker", help="makes it a stock topic ($TICKER handling)")
        p.add_argument("--label")
        p.add_argument("--top", type=int, default=10, help="posts (and comments) shown, default 10")
        p.add_argument("--comments", type=int, default=10, help="comments per post shown")
        p.add_argument("--comments-on", type=int, default=None,
                       help="fetch the comments of the top N posts (default 10)")
        p.add_argument("--max-scan", type=int, default=None,
                       help="posts read per subreddit (default 10,000)")

    s_ = sub.add_parser("search", help="top posts + comments about terms, in subreddits/users")
    s_.add_argument("terms", nargs="+", help='e.g. "carbon fiber" "carbon composite"')
    s_.add_argument("--name", help="topic name to store it under (default: from the first term)")
    where(s_)
    window(s_, 90)
    reading(s_)
    s_.add_argument("--out", help="also write the result here (.md or .json)")
    s_.set_defaults(func=cmd_search)

    p = sub.add_parser("pull", help="pull a topic once (research)")
    p.add_argument("name", nargs="?", help="a topic in the config file (or the name for --terms)")
    p.add_argument("--name", dest="name_opt", help="name for an ad-hoc topic")
    p.add_argument("--terms", help="comma-separated terms")
    where(p)
    window(p, 90)
    reading(p)
    p.add_argument("--export", help="also write the export here (.md or .json)")
    p.set_defaults(func=cmd_pull)

    e = sub.add_parser("export", help="top posts + comments, for analysis")
    e.add_argument("name")
    window(e, None)
    e.add_argument("--top", type=int, default=10)
    e.add_argument("--all", action="store_true", help="every post, not just the top")
    e.add_argument("--comments", type=int, default=10)
    e.add_argument("--sort", choices=["top", "comments", "new"], default="top")
    e.add_argument("--format", choices=["md", "json"], default=None)
    e.add_argument("--out", help="file to write (default: print)")
    e.set_defaults(func=cmd_export)

    sub.add_parser("topics", help="list topics").set_defaults(func=cmd_topics)

    a = sub.add_parser("add", help="add a topic to the config file")
    a.add_argument("name")
    a.add_argument("--terms")
    a.add_argument("--in", dest="within", help="subreddits to search for the terms")
    a.add_argument("--own", help="subreddits where every post counts")
    a.add_argument("--user", help="users whose posts and comments count")
    a.add_argument("--no-comment-search", action="store_true")
    a.add_argument("--ticker")
    a.add_argument("--label")
    a.add_argument("--follow", action="store_true", help="pull it daily")
    a.add_argument("--first-days", type=int, default=30,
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
    d.set_defaults(func=cmd_daily)
    return ap


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    if args.cmd == "pull":
        args.name = args.name_opt or args.name
    try:
        return int(args.func(args) or 0)
    except ValueError as exc:            # a bad topic spec: say what, not a traceback
        _print(f"error: {exc}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
