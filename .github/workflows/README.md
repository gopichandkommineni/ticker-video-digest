# `.github/workflows/` — the robots

Eight automated jobs that GitHub runs for this project. They're why the dashboard
has fresh data without anyone pressing anything.

Watch them in the **Actions** tab on GitHub. Anything with "manual" below is
started there: pick the workflow → **Run workflow**.

---

## Scheduled — these run on their own

| Workflow | When | Does |
|---|---|---|
| `daily_refresh.yml` | 2am, 9am, 1pm, 5pm ET (weekdays; 2am at weekends) | **The important one.** Downloads prices, social mentions, metadata, ETF flows and congress trades; recomputes every signal; commits `data/snapshots.db` back to `main`. |
| `substack_ingest.yml` | 2:40am ET daily | Collects Substack newsletter posts for every stock into `data/substack.db`: a search per stock, plus every recent post from the newsletters in `config/substack_publications.yaml`. Paid posts are kept as headline + free preview. No key needed. Can be started by hand for chosen stocks. |
| `reddit_ingest.yml` | 3am ET daily | Collects Reddit posts and the top comments on notable ones, for every stock **and every topic followed in `config/reddit_topics.yaml`**, into `data/reddit.db` — then writes the daily digest (a brief + linked insights per stock, by Claude on your subscription via the `CLAUDE_CODE_OAUTH_TOKEN` secret, or by Gemini's free tier via `GEMINI_API_KEY`). |
| `x_daily.yml` | 4:20am ET daily | Pulls the tweets (and best replies) for every topic followed in `config/x_topics.yaml` into `data/x.db`. With no followed topics it does nothing. 💸 Paid per request (`GETXAPI_KEY`): cents a day per topic. |

The four daily-refresh times track the US trading day: overnight (market
closed), pre-market (before the 9:30am open), mid-session, and after the 4pm
close.

## Manual — you start these

| Workflow | Does |
|---|---|
| `youtube_digest.yml` | Read what YouTube said about one stock, and print the thread in the run's Summary tab. 💸 Costs money. |
| `reddit_pull.yml` | **Reddit — Pull a Topic**: the posts and top comments about any topic (a config topic, or terms + subreddits and/or users you type), over the last N days or a date range like `2026-01-01..2026-03-31`. The top posts show in the Summary tab; the full export (Markdown + JSON) is the `reddit-pull` artifact. Writes nothing unless you tick *save*, which commits `data/reddit.db`. |
| `x_pull.yml` | **X — Pull a Topic**: the top tweets and their best replies about any topic (a config topic, or terms and/or accounts you type), over the last N days or a date range. The Summary tab shows them and the paid requests made; the full export is the `x-pull` artifact. Writes nothing unless you tick *save*, which commits `data/x.db` — so a run without *save* is the safe way to test the key. 💸 Paid per request. |

Not every job has a workflow. Run these by hand (see `src/casino_dashboard/README.md`
and `scripts/README.md`): the subreddit tools (`./run subreddits`,
`subreddit_resolve`, and the older `subreddit_match_run` / `subreddit_discovery_run` /
`subreddit_catalog_run` / `subreddit_metrics`) and the one-off news cleanup
(`scripts/cleanup_corrupt_news.py`). Their workflows were removed in Sep 2026:
each was superseded, one-off, or (the Reddit smoke test) could no longer work
without Reddit API credentials.

### The digest is manual on purpose

`youtube_digest.yml` has no `schedule:` block and won't get one by accident.
Running it across the whole universe would multiply YouTube quota by 64 and
Claude spend by however many videos each stock attracts — a decision to make
deliberately, with the spend metering that doesn't exist yet
(`docs/specs/youtube-insight-threads-v2.md`, unit 3).

It also **commits nothing**. `data/digests.db` is git-ignored because it's a
reading history, not production data. To keep "what's new" meaningful between
runs, the workflow carries that database in the **Actions cache** rather than
in git — a rolling key restores the newest copy and saves a fresh one each run.
Caches are evicted after 7 idle days; when that happens the next run just
reports everything as new again. Nothing breaks.

---

## Two things that matter about how these are wired

### The `db-writer` lock

`data/snapshots.db`, `data/reddit.db`, `data/substack.db` and `data/x.db` are committed to git, so two
workflows writing at once would produce conflicting commits. Every
database-writing workflow declares:

```yaml
concurrency:
  group: db-writer
  cancel-in-progress: false
```

They queue instead of racing. `cancel-in-progress: false` matters — a queued
run **waits its turn** rather than being thrown away.

### Committing data back to `main`

`daily_refresh.yml` ends by committing the updated database:

```yaml
git add data/snapshots.db        # only this file — never `git add -A`
git commit -m "Refresh: …"
git pull --rebase origin main    # absorb anything that landed while we ran
git push origin HEAD:main
```

This is why the deployed dashboard is fast — and why you must never commit a
locally-modified database from your laptop.

---

## Secrets

Workflows read API keys from GitHub's encrypted secret store, never from the
code. To add or rotate one: repository **Settings** → **Secrets and variables**
→ **Actions**.

Currently used: `ANTHROPIC_API_KEY`, `YOUTUBE_API_KEY`, `FINNHUB_API_KEY`,
`FMP_API_KEY`, `GETXAPI_KEY` / `TWITTERAPI_IO_KEY` (the X source; variable
`TWEET_PROVIDER=twitterapi` switches the daily job to the second), and for the
Reddit digest `CLAUDE_CODE_OAUTH_TOKEN` (a Claude subscription login made with
`claude setup-token`; not an API key) or `GEMINI_API_KEY`.

Non-secret settings (like `REDDIT_DIGEST_LLM`,
`REDDIT_DIGEST_CLAUDE_MODEL` or `REDDIT_DIGEST_MODEL`) are *variables*, on the same page
under a different tab.

No longer read by anything, safe to delete from Settings if they're there:
`REDDIT_CLIENT_ID`, `REDDIT_CLIENT_SECRET`, `REDDIT_USERNAME`,
`REDDIT_PASSWORD`, `APIFY_TOKEN` (secrets) and `REDDIT_BACKEND` (variable).

---

## Reading a run

1. **Actions** tab → pick the workflow → pick a run.
2. The **Summary** tab shows the stage-by-stage report: a ✓ or ✗ per stage.
3. Click a step to see its full log.

**A green run can still contain failed stages.** Every stage of the daily
refresh is individually error-handled so one dead source can't kill the whole
run. Always read the summary, not just the badge colour.

## Common problems

| Symptom | Cause |
|---|---|
| Dashboard data is stale, no runs listed | GitHub disables scheduled workflows after 60 days without repository activity. Push a commit, or run one manually. |
| A run fails on "Install project" | A dependency changed or broke. Check `pyproject.toml`. |
| A stage fails with 401/403 | An API key expired. Rotate the secret. |
| A run fails on the commit step | Someone pushed mid-run. Usually self-healing on the next run thanks to `git pull --rebase`. |
| Reddit stages failing | Start at [docs/runbooks/reddit-local-runbook.md](../../docs/runbooks/reddit-local-runbook.md). |

## Changing the schedule

Cron times are in **UTC**, with the US Eastern equivalent in a comment. Decode
any expression at [crontab.guru](https://crontab.guru) before committing it.
Remember Eastern shifts an hour with daylight saving; UTC doesn't, so the local
time drifts twice a year — that's accepted here.
