# X topics v1 — pull tweets about any topic, once or daily

Status: **built** (2026-12-17). Source: `src/core/sources/x/`. Replaces the
`fintwit` tweet archive (removed; its specs are in `docs/archive/`).

The X half of the ingestion layer: give it a topic — a stock, a product, a
technology, some accounts — and it pulls the tweets about it, with the best
replies to the top ones, into `data/x.db`, in the same normalized shape
(`ContentItem`) as Reddit, for the analysis layer to read. Same shape of
design as [reddit-topics-v2](reddit-topics-v2.md); where X differs, it says
so below.

## 1. Why the old pipeline went

The `fintwit` package (about 3,800 lines) archived every tweet of 30 hand-picked
accounts, day by day: a per-account-per-day ledger, a worker pool and a
reconciler for when its two providers disagreed. It worked — 53,377 tweets,
2026-01-01 → 2026-08-01, 5,487 of 5,493 account-days fetched cleanly — but:

- it could only follow **accounts**, never a topic;
- nothing ever read its database; the daily job was paused on 2026-08-01 and
  the database emptied on 2026-12-16 (PR #162; the file and the account list
  are in git history, commit `94bcbe6`);
- `src/core/social_media/x/client.py`, a client for X's official API (~$200 a
  month and up), was imported by nothing.

The new source keeps what was worth keeping — the two providers, and the
lesson that their dates must be read from the tweet id — and drops the rest.

## 2. Inputs: a topic

| Field | Meaning |
|---|---|
| `terms` | words, phrases, tickers, searched across **all of X** |
| `accounts` | X accounts whose tweets count — all of them, or with terms only those that mention one |
| `ticker` | makes it a stock topic: a noisy ticker (PATH, ON) only counts as `$PATH` or the company name |
| `lang` | language code, default `en` (`""` = any) |
| `min_likes` | only tweets with at least this many likes — cuts spam and cost |
| `replies` | `true`: replies count too; default only tweets that start a thread |
| `follow` | pulled by the daily job |
| `first_days` | how far back the first daily pull reads (default 7) |
| `keep` | `false`: trimmed after 90 days (default: kept) |

Followed topics live in `config/x_topics.yaml` (`./run x add|follow|…` or by
hand). Unlike Reddit there are **no automatic stock topics**: X is paid per
request, so the daily job pulls only what is followed by name.

**Unlike Reddit, X can be searched as a whole** — there is no "where": a
term search covers every public tweet. So there is no subreddit-style
own/search split; accounts are the only "where".

## 3. What X is asked

`Topic.queries()` turns a topic into X search queries:

- one **search** of all X: `($RKLB OR "Rocket Lab") -filter:retweets -filter:replies lang:en`
  - a phrase is quoted; a ticker becomes `$RKLB OR RKLB`, or only `$PATH` when
    it is written with `$` or is an everyday word;
- one or more **account** searches: `(from:a OR from:b) <terms> <filters>`,
  split so each stays under X's 512-character limit (the client adds
  `since_time:`/`until_time:`, about 45 characters).

Retweets never count (the original does). Every result is then **re-checked
locally** with the same whole-word matcher as Reddit (`core.sources.text`),
because X's search also matches a term in a link, a display name or a quoted
tweet. The pull report shows, per search, tweets read vs. kept.

## 4. Reading: sort, cap, completeness

Every page of ~20 tweets is one **paid** request, so every search has a cap
(`max_items`).

| Sort | Used by | Means | Complete when |
|---|---|---|---|
| `top` | `search`, `pull` (research) | X's own engagement ranking over the window | X has no more pages, or the cap was reached (the cap *is* "the top N") |
| `latest` | `daily` (follow) | every tweet, newest first | paging reached back past the window's start |

A `latest` read that hits the cap first is reported as **partial** ("stopped at
the cap of 300 tweets before the window's start") — raise `--max`, or add
`min_likes`. A provider refusal (no credit, bad key, 5xx after retries) is
reported in the provider's own words, and what was read before it is kept.

Tweet times are decoded from the tweet id (X ids encode milliseconds), not the
providers' `createdAt` strings, which the old pipeline found unreliable.

## 5. Replies

Replies are X's comments. For a pull's top tweets, `fetch_replies` searches
`conversation_id:<id>` (newest first, up to 100 = 5 requests) and keeps the
10 with the most engagement. Replies are stored as tweets with the thread's
`conversation_id`; the parent gets `replies_fetched_at` and is refetched only
while young (under 2 days old, last fetch over 20 hours ago). A tweet with no
replies costs nothing. A failed reply fetch makes the pull **partial**.

Ranking (`pull.rank`, also used by exports): engagement = likes + 2 × retweets
+ replies; or by likes, replies, or newest.

## 6. Output and storage

Each tweet becomes a `ContentItem`: `source="x"`, `kind="post"` (or
`"comment"` for a reply, with `parent_id`), `score` = likes, `comment_count` =
replies; retweets, quotes, views, bookmarks, language, conversation, the
author's display name and follower count go in `extra`.

`data/x.db` (`store.py`):

| Table | Row |
|---|---|
| `tweets` | one tweet or reply, latest engagement counts |
| `item_topics` | tweet ↔ topic, `via` `search` or `account` (account wins), and what matched |
| `topics` | a pulled topic's spec, and whether it is kept |
| `topic_pulls` | one pull: window, sort, provider, status, counts, **requests made**, notes |
| `runs` | one daily run |

Size: the X workflows commit `x.db`, so `prune` (daily) removes tweets of
unkept topics after 90 days, and tweets nobody liked, retweeted or replied to
after 14 days (unless a topic's own account wrote them).

`export.py` builds a topic's top tweets with their replies, as JSON or
Markdown (with the not-investment-advice line).

## 7. Running it

| Where | How |
|---|---|
| Your computer | `./run x search '$RKLB' "Rocket Lab" --days 7` — prints the top 10 with replies; stores in `data/local-x.db` |
| | `./run x pull --name carbon --terms "carbon fiber,carbon composite" --days 30 --min-likes 5` |
| | `./run x export carbon --top 10 --out carbon.md` |
| | `./run x add carbon --terms "carbon fiber" --follow` then commit `config/x_topics.yaml` |
| GitHub | **X — Pull a Topic** (`x_pull.yml`): one-off; `save=false` writes nothing (use it to test the key) |
| | **X — Daily Pull** (`x_daily.yml`): 4:20am ET, followed topics only; does nothing when none are followed |

Keys: `GETXAPI_KEY` (default provider) or `TWITTERAPI_IO_KEY` with
`TWEET_PROVIDER=twitterapi` — in `.env` locally, as repository secrets on
GitHub (both secrets already exist from the old pipeline).

## 8. Cost

Prices as published by the providers on 2026-12-17:

| Provider | Price | 1,000 tweets |
|---|---|---|
| GetXAPI (default) | $0.001 a page of ~20 tweets | ~$0.05 |
| twitterapi.io | 100,000 credits = $1; ~$0.15 per 1,000 tweets | ~$0.15 |

| Action | Requests | GetXAPI |
|---|---|---|
| `search`/`pull` defaults (≤500 tweets + replies to the top 10) | ≤25 + ≤50 | ≤ $0.08 |
| One followed topic, one day (≤300 tweets + 3 tweets' replies) | ≤15 + ≤15 | ≤ $0.03 |
| 10 followed topics, a month | | ≤ ~$9; typically far less (quiet topics read 1–2 pages) |

Every pull records its request count (`topic_pulls.requests`), and the CLI and
workflow summaries print it.

## 9. Known risks and what was not tested

- **No live test from the build session**: no provider key was available
  there. The first real call is the `x_pull.yml` run with `save=false`. The
  code follows the providers' published parameters (twitterapi.io:
  `query`/`queryType`/`cursor`, `has_next_page`/`next_cursor`; GetXAPI:
  `q`/`product`/`cursor`, `has_more`/`next_cursor`) and the tweet objects the
  old pipeline parsed for seven months.
- **GetXAPI's `product=Top`** is inferred from its `product=Latest` example; if
  it is ignored, `top` reads come back newest-first and are ranked locally.
- **GetXAPI dropped tweets in 2026-06 probes**: in `research/probes/variance/`,
  the same account-window asked three times gave different counts in 3 of 9
  accounts on GetXAPI (once only 26% of the tweets) vs. 0 of 9 on
  twitterapi.io (one account varied ~6% on both). A pull cannot detect a
  silently short page. If completeness matters more than a 3× price, set
  `TWEET_PROVIDER=twitterapi`.
- Both providers are unofficial resellers of X data: they can change, raise
  prices or disappear. Only `client.py` knows them.

## 10. What was removed

`src/fintwit/`, `src/core/social_media/x/`, the `fintwit-daily`,
`fintwit-backfill` and `fintwit-schedule` workflows and their state files,
seven `scripts/` (daily/backfill runners, variance probe, migrations, shrink,
probe import), 21 test files, the `X_BEARER_TOKEN` setting and the `tweepy`
dependency. The old specs moved to `docs/archive/`
(`ingestion-ledger-gaps-v1`, `ingestion-worker-pool-v1`, `pr-b-cutover-plan`).
The probe outputs in `research/probes/variance/` stay as a record.
