# `data/` — the saved results

> ## ⚠️ Read this before you touch anything here
>
> `snapshots.db`, `reddit.db`, `substack.db` and `x.db` are **live production data**,
> all **committed into git**. Robots update them on a schedule and push the
> result to `main`.
>
> **Never commit a locally-modified copy.** Doing so overwrites months of real
> accumulated history with partial test output.

---

## The files

| File | Size | Holds | Written by | Committed? |
|---|---|---|---|---|
| `snapshots.db` | ~20 MB | The dashboard's data | `daily_refresh.yml`, 4× every weekday | **Yes** |
| `reddit.db` | small (kept small on purpose) | Reddit posts + top comments per stock and per topic | `reddit_ingest.yml`, daily; `reddit_pull.yml` when *save* is ticked | **Yes** |
| `substack.db` | small (kept small on purpose) | Substack newsletter posts per stock | `substack_ingest.yml`, daily | **Yes** |
| `x.db` | **not present yet** — created by the first X pull that saves | Tweets (and their best replies) per topic | `x_daily.yml`, daily, only for topics followed in `config/x_topics.yaml`; `x_pull.yml` when *save* is ticked | **Yes** |
| `digests.db` | small | Your YouTube digest history | `./run digest RKLB`, when you run it | No — git-ignored |

All are **SQLite** databases: a complete database inside one ordinary file.
Nothing to install, nothing to start.

The warning above is about the committed three. `digests.db` is yours: it only exists
if you've run a digest, it's git-ignored, and deleting it costs you nothing but
the memory of which YouTube claims you'd already seen (which is what makes the
next run's "what's new" meaningful). Point it somewhere else with
`TICKER_DIGEST_DB`.

## Why are databases committed to git?

Unusual, and deliberate. The dashboard is deployed on Streamlit Cloud, which
deploys straight from this repository. Committing the database is how freshly
computed numbers reach the deployed app — and it gives the data a full version
history for free.

The cost is the rule at the top of this page: two people (or a person and the
robot) writing the same file will conflict.

## What's inside `reddit.db`

Written by `reddit_ingest.yml` (every stock plus followed topics, daily) and
`reddit_pull.yml` (one topic, when *save* is ticked). Design and limits:
[docs/specs/reddit-topics-v2.md](../docs/specs/reddit-topics-v2.md).

| Table | Holds |
|---|---|
| `posts` | One row per Reddit post: title, text, score, comment count |
| `post_tickers` | Which stock each post was collected for, and how (own subreddit or search) |
| `topics` | Every topic pulled — a stock (`$RKLB`) or a named one (`carbon-composites`) — with its definition |
| `item_topics` | Which posts belong to which topic, and how (own subreddit, a followed user, or which terms matched) |
| `comment_topics` | Which comments belong to a topic: those a followed user wrote |
| `topic_pulls` | Every pull of a topic: window, once or daily, status, and what couldn't be read |
| `post_scores` | How each post's score changed over time |
| `comments` | Top comments on busy posts, with what each one replied to; and followed users' comments, with the title of the thread they're in |
| `runs` | One row per ingestion run: what it read and whether it worked |
| `digests` | The daily per-stock Reddit brief: summary, mood, status |
| `insights` | Each day's insights per stock, with links to their source posts |

Old and quiet stock posts are deleted automatically so the file stays small
enough to commit every day. Posts of named topics are kept.

## What's inside `substack.db`

Created by the first run of `substack_ingest.yml`. Design and limits:
[docs/specs/substack-ingestion-v1.md](../docs/specs/substack-ingestion-v1.md).

| Table | Holds |
|---|---|
| `posts` | One row per Substack post: title, subtitle, link, date, free or paid, likes, comments, Substack's preview, and the text (full when free, the preview when paid) |
| `post_tickers` | Which stock each post is about, how it was found (a search for the stock, or a newsletter you follow) and what in the post matched |
| `publications` | The newsletters, and which ones you follow |
| `runs` | One row per ingestion run: what it read and whether it worked |

Posts older than 180 days, and search results that turn out to be about no
stock in the universe, are deleted automatically.

## What's inside `snapshots.db`

| Table | Holds |
|---|---|
| `ticker_snapshots` | One row per stock per day: open, high, low, close, volume |
| `signals` | Computed numbers: returns, RSI, distance from high/low |
| `social_mentions` | Reddit mention counts over time |
| `reddit_posts` | Old Reddit post copies — no longer written (posts live in `reddit.db`) |
| `ticker_metadata` | Company name, market cap, next earnings date |
| `news_items` | Headlines per stock |
| `sector_heat` | Theme-level rollups |
| `etf_flows`, `sector_etf_mapping` | The money-flow inputs |
| `deal_log`, `manual_notes` | Loaded from `config/` |
| `congress_trades`, `congress_members`, `congress_member_committees` | Politician trading |
| `user_added_tickers`, `user_added_themes` | Added through the Add Stocks page |

Writes are **idempotent**: re-running the job for the same day overwrites that
day's row rather than adding a duplicate. So a re-run is always safe.

## Looking inside — safely

Reading is completely safe:

```bash
sqlite3 data/snapshots.db ".tables"
sqlite3 data/snapshots.db "SELECT ticker, close FROM ticker_snapshots ORDER BY date DESC LIMIT 10;"
```

`sqlite3` ships with macOS. To click around instead of typing SQL, use the free
[DB Browser for SQLite](https://sqlitebrowser.org/) — just don't press Save.

## What's inside `digests.db`

| Table | Holds |
|---|---|
| `digest_runs` | One row per digest you ran, with the whole run as JSON |
| `claims` | Every distinct claim heard about a ticker, and when it was **first** heard |
| `claim_citations` | Every video that made each claim, and which channel published it |
| `threads` | The generated threads, readable with `./run threads` |

`claims.first_seen_at` is never overwritten. That is how a later run knows a
claim isn't news any more.

`claim_citations` is why the digest can say "four of five videos said this",
and why a claim repeated by a channel that never said it before gets flagged
even though the claim itself is old. Counting *channels* matters: one
commentator posting three times is one source, not three.

## Testing changes to the data pipeline

Never against the real file. Use:

```bash
./run refresh
```

which copies `snapshots.db` to **`data/local-test.db`** and writes there.
Likewise `./run reddit …` writes **`data/local-reddit.db`** and
`./run substack …` writes **`data/local-substack.db`**.
`.gitignore` already ignores every `.db` in this folder *except* the
production ones, so a throwaway copy can't be committed by accident.

## If you modified a production file by mistake

```bash
git status data/            # is it listed as modified?
git checkout data/snapshots.db   # throw away your local change
```

Do this **before** committing. If you already committed but haven't pushed, see
[docs/start-here/07-when-things-break.md](../docs/start-here/07-when-things-break.md#i-accidentally-changed-the-database).
If you already pushed, tell the repository owner rather than attempting a
force-push.

## Merge conflicts on these files

Common, because the robot commits constantly. There is no such thing as merging
two versions of a binary database — take the remote one:

```bash
git checkout data/snapshots.db
git pull
```

## A size warning

The old tweet archive (`fintwit.db`, removed 2026-12-16) once grew past
GitHub's 100 MB per-file limit, which blocked every database-writing workflow
until it was shrunk. Keep an eye on the size before adding anything bulky —
`x.db` trims itself daily for that reason (see `docs/specs/x-topics-v1.md`).
