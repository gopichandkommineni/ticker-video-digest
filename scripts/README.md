# `scripts/` — one-off commands a human runs

Almost nothing here runs on its own schedule. These are **maintenance
commands** you run by hand, and one opt-in job for your own computer
(`reddit_brief_local.sh`).

Day-to-day work needs `./run` at the repository root, not this folder.

---

## Operational — still used

| Script | Run by | Does |
|---|---|---|
| `reddit_brief_local.sh` | `./run reddit-brief install` sets up your computer's scheduler (launchd / systemd / cron) to run it hourly while on | Writes the daily Reddit digest with Claude Code on **your Claude subscription**; `./run reddit-brief RKLB` does one stock on demand (fetch last 7 days → Claude → publish), when GitHub has collected new posts; merges only the new digest rows into the latest `data/reddit.db` on `main` and pushes. Checks and walks you through its prerequisites first. See the Reddit runbook §5e |

The tweet-archive scripts (`run_daily.py`, `run_backfill.py`, `run_variance.py`,
`import_probe_data.py`, `shrink_fintwit_db.py` and two migrations) were removed
on 2026-12-17 with the `fintwit` package; they are in git history. Tweets are
now pulled by `./run x` (see `docs/specs/x-topics-v1.md`).

## Maintenance — occasional

| Script | Run by | Does |
|---|---|---|
| `cleanup_corrupt_news.py` | By hand (ran once in May 2026; its workflow was removed) | Delete news rows corrupted by an old parser bug |

---

## Before running anything here

1. **Read the docstring at the top of the file.** Every script explains what it
   does and how to invoke it. They're accurate.
2. **Check whether it writes a git-tracked database.** `data/snapshots.db`,
   `data/reddit.db`, `data/substack.db` and `data/x.db` are production data — see
   [`data/README.md`](../data/README.md).
3. **Prefer the GitHub workflow.** If a manual workflow exists for the script,
   use it (Actions tab → the workflow → *Run workflow*). It has the right
   secrets, the right environment, and it queues behind the `db-writer` lock so
   it can't collide with another job.

## Adding a script

- Start with a docstring: what it does, exactly how to run it, and whether it's
  safe to re-run.
- Say plainly if it's destructive or costs money.
- Make it idempotent if you can — running twice should be harmless.
- Add a row to the right table above.
