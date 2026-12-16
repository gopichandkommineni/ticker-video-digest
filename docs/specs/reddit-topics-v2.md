# Reddit topics — v2: pull any topic, once or daily

**Project:** Casino-Coherent Momentum Dashboard / Reddit
**Date drafted:** 2026-12-16
**Status:** Implemented — the ingestion layer. Analysis of what it collects is
the next step and not part of this spec.
**Supersedes:** [reddit-ingestion-v1](reddit-ingestion-v1.md) for how posts are
collected. The digest ([reddit-digest-v1](reddit-digest-v1.md)) is unchanged.

---

## 1. The job, in the owner's words

> I use Reddit to find out what other people on the internet are thinking —
> about a stock, a product, a topic, anything. Usually I search and read the
> top 5–10 posts and comments. Pull the posts and comments related to a stock
> or a topic, once, or daily if I choose to follow it. For RKLB, pull by
> querying the relevant subreddits; then, if I want to dive into carbon
> composites because Neutron is made from them, pull the posts on that topic
> so I can analyse them afterwards.

So the unit is a **topic**, not a ticker. A stock is one kind of topic.

## 2. What was wrong before (audit, 2026-12-16)

| Finding | Effect |
|---|---|
| Collection was per ticker only; no way to pull "carbon composites" | The research use case was impossible |
| Four overlapping ways to fetch posts (`scrape.py`, `ingest/pipeline.py`, `reddit_refresh` → `snapshots.db`, praw `client.py`) | Fixes landed in one and not the others |
| 62 of the last 79 daily runs `partial`; 363 feed failures in the last 20, none retried | Posts silently missing (88% coverage measured) |
| `snapshots.db.reddit_posts` written every refresh, read by nothing | Wasted refresh time |
| `core.config` raised on import without `YOUTUBE_API_KEY` | Every Reddit command needed placeholder keys |

Live probe of the archive (Arctic Shift), same day:

- ~30% of requests answer `422 Timeout. Maybe slow down a bit`; retried, 16/16
  recovered.
- **Listing a subreddit's posts by date is reliable** — a year of r/Composites
  (397 posts) in 14 s.
- **Text search is not**: Reddit-wide search is refused outright; search inside
  a big subreddit mostly times out, even one month at a time.
- No sort by score; newest posts are ~3 hours old.

Hence the design: **list wherever affordable, search only where listing would
read too much, and always say what could not be read.**

## 3. Shape

```
src/core/sources/                   the ingestion layer — one package per source
├── models.py                       ContentItem: the normalized post/comment every source returns
├── text.py                         term matching shared by sources (whole word, noisy tickers)
├── error_log.py                    why outside calls failed (run-report section)
└── reddit/
    ├── archive.py                  Arctic Shift client: retries, paging, every call counted
    ├── topics.py                   Topic model + config/reddit_topics.yaml
    ├── pull.py                     read subreddits for topics → matches (no storage)
    ├── store.py                    data/reddit.db
    ├── ingest.py                   pull_once (research) + run_daily (followed topics)
    ├── export.py                   top posts + comments → Markdown / JSON for analysis
    ├── discover.py                 which subreddits discuss a topic
    └── __main__.py                 CLI — `./run reddit …`

src/casino_dashboard/jobs/reddit_ingest.py   the dashboard's adapter: universe → stock topics
```

`core.sources` imports nothing from the dashboard. The dashboard adapts to it:
each stock in `config/themes.yaml` becomes a topic named `$TICKER`.

## 4. A topic

```yaml
carbon-composites:
  label: Carbon composites (Neutron's airframe)
  terms: [carbon fiber, carbon composite, composite tank]
  own_subreddits: [Composites, CarbonFiber]     # every post counts
  search_subreddits: [RKLB, RocketLab, aerospace]  # only posts that mention a term
  follow: false        # true → the daily job pulls it
  first_days: 30       # how far back its first daily pull reads
  keep: true           # never pruned (default for named topics)
  ticker: null         # set for a stock: a ticker that is an everyday word
                       # (ON, PATH) only counts as $ON or with the company name
```

| Kind | Where it's defined | Name | Kept |
|---|---|---|---|
| Stock | built daily from `themes.yaml` + `ticker_subreddits.yaml` (own) + the general list (search) | `$RKLB` | rolling 90 days |
| Followed topic | `config/reddit_topics.yaml`, `follow: true` | `carbon-composites` | forever |
| One-off research | the command line, or the config file with `follow: false` | any slug | forever |

Matching is whole-word and case-insensitive, except an all-capitals term
(a ticker) which must appear in capitals. Every match records **why**: `via
subreddit` (an own subreddit) or `via search` with the terms that matched.

## 5. How a pull reads

For each subreddit of each topic, over the window:

1. **Own subreddit** → list every post (paged, newest first, up to
   `max_scan` = 3,000).
2. **Search subreddit** → peek at one page to estimate its rate. If listing the
   whole window fits in `max_scan`, list it and match locally (complete and
   reliable). If not (r/wallstreetbets over a year), use the archive's text
   search in 30-day slices, one quick retry each. Slices the archive refuses
   are listed instead while the budget lasts. After 3 refused slices in a row
   with nothing found, the rest of that subreddit is listed directly.
3. A subreddit shared by several topics in one run (r/stocks for 60 stocks) is
   **listed once** over the widest window any of them needs.
4. Anything not fully read is reported per subreddit, and the topic's status
   becomes `partial`, or `failed` if nothing could be read.

Comments: the archive's comment tree for a post, top 10 by score, `[deleted]`
and `[removed]` dropped. A research pull fetches them for its top 10 posts. A
daily pull fetches them for each topic's top 3 new posts plus every notable
post (score ≥ 20 or ≥ 15 comments), refetched while it is under 3 days old.

## 6. Once vs daily

**Once** — `pull_once(topic, after, before)`, behind `./run reddit pull` and
the **Reddit — Pull a Topic** workflow. Reads the window, stores it, records
the pull in `topic_pulls` (mode `once`).

**Daily** — `run_daily(topics)`, behind `reddit_ingest.yml`: all stocks plus
all followed topics in one run. Each topic reads from its last successful pull,
less a 3-day overlap (the archive fills posts and scores in late), capped at
14 days. A topic's first daily pull reads `first_days` (stocks: 7). A stock
with no pulls yet continues from the last daily run before this change, so the
switch doesn't re-read a week for 64 stocks.

## 7. Storage — `data/reddit.db`, schema version 1

Existing tables are unchanged (`runs`, `posts`, `comments`, `post_tickers`,
`digests`, `insights`). New:

| Table | Holds |
|---|---|
| `topics` | Each topic pulled: name, label, its spec as JSON, `keep` |
| `item_topics` | Which posts belong to which topic, `via` subreddit/search, the matched terms |
| `topic_pulls` | Every pull: window, mode, status, counts, and notes on what was incomplete |

`PRAGMA user_version` records the schema. On first open, an older file is
migrated and `item_topics` is backfilled from `post_tickers` (as `$TICKER`).
Stock topics still write `post_tickers`, because the digest reads it.

**Pruning** applies only to posts with no kept topic: older than 90 days, or
quiet (score < 5 and < 3 comments) after 14 days.

**Local runs** use `data/local-reddit.db` (`./run reddit` sets
`REDDIT_DB_PATH`). Never commit a local `reddit.db`. Only the workflows write
the production file.

## 8. Output for analysis

`export.build(conn, topic, since, until, top, comments, sort)` returns a
`TopicExport`: the topic's spec, its posts ranked by score (or comments, or
newest), each with its top comments and why it matched. `to_markdown()` turns
it into a document a person or an LLM can read top to bottom, carrying the
"not investment advice" disclaimer. The workflow uploads both forms as the
`reddit-pull` artifact. **This is the hand-off to the analysis layer.**

## 9. Finding subreddits for a topic

`./run reddit find "carbon fiber" --seed RKLB` writes nothing. Candidates come
from three places:

- **Names:** subreddits whose name starts with a term or one of its words.
- **Seeds:** subreddits you already know about.
- **Authors:** the people posting on-topic in those candidates are followed to
  their other subreddits, which finds communities whose names say nothing.

Each candidate's recent posts are read, and the share that match decides its
verdict: **focused** (make it an own subreddit), **discusses** (search it),
**weak**, or **excluded** (NSFW, quarantined, profile pages).

## 10. Removed

`scrape.py`, `ingest/pipeline.py`, praw `client.py`, `ArcticShiftScraper`; the
jobs `reddit_pull`, `reddit_refresh`, `reddit_scrape` and `reddit_smoke_test`,
and the Reddit stage of the daily refresh (`snapshots.db.reddit_posts` is now
legacy and no longer written); `reddit_scrape.yml` (replaced by
`reddit_pull.yml`); `REDDIT_CLIENT_*` and `REDDIT_BACKEND`; the praw
dependency. `apify_client.py` stays, unwired, in case fresher posts are ever
worth paying for.

## 11. Not in this spec

- Analysis of pulled topics (next).
- A dashboard page for topics.
- Other sources (X, YouTube, Substack) on the same `ContentItem` model — the
  package layout leaves room for them, one at a time.
