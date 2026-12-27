# Reddit data — local runbook

How to get Reddit content: pull the posts and comments about **any topic** — a
stock, a product, a technology — once or every day; find the subreddits where
a topic is discussed; keep the stock → subreddit map; and run the daily jobs.
Design: [reddit-topics-v2](../specs/reddit-topics-v2.md).

> **Where the posts come from.** Reddit closed its public API in 2026, so
> everything reads **Arctic Shift** (`arctic-shift.photon-reddit.com`), a free
> public archive of Reddit. No keys, works from a laptop and from GitHub
> Actions. What to expect from it:
>
> - Posts appear a few hours after they're written; scores fill in later.
> - Listing a subreddit's (or a user's) posts by date is reliable. Text search
>   is not: it often times out on big subreddits and is refused across all of
>   Reddit. So the pull lists every post in the window and matches your terms
>   itself, and says what it couldn't read. You always name the subreddits or
>   users to read — `find` (step 1) suggests subreddits.
> - About 1 request in 3 answers "Timeout. Maybe slow down a bit"; every call
>   is retried, and failures are counted in the run report.
>
> **ApeWisdom** (free) separately gives mention counts per stock in the daily
> refresh.

## 1. One-time setup

```bash
./run setup
```

No keys are needed for anything Reddit except the digest's LLM (§5d).

## 2. Pull a topic — the research loop

**Step 1 — where is it discussed?** Changes nothing:

```bash
./run reddit find "carbon fiber" "carbon composite" --seed RKLB
```

```
Subreddits for: carbon fiber, carbon composite  (last 30 days)

verdict    subreddit                      members  read match  share  via
focused    r/Composites                     5,755   35    12    34%  name
            · Carbon fiber layup on a mold …
discusses  r/RKLB                          41,800  500     4     1%  seed
…
Suggested pull (check the list first):
  ./run reddit pull --name carbon-fiber --terms "carbon fiber,carbon composite" --in Composites,RKLB --days 365
```

*focused* subreddits are about the topic: pass them with `--own` and every
post there counts. *discusses* ones mention it among much else: pass them
with `--in` and only posts that mention a term count.

**Step 2 — search it: the top 10, right now.** Reads the subreddits over the
window, keeps the posts that mention a term, and prints the top posts with
their top comments. Everything read is also stored in a throwaway local
database (`data/local-reddit.db`):

```bash
./run reddit search "carbon fiber" --in RKLB,Composites --since 2026-11-01 --until 2026-12-10
```

```
# Reddit — carbon-fiber

_Aggregated public commentary from Reddit, for research. Not investment advice._

- Window: 2026-11-01 → 2026-12-11
- Posts about this topic in the window: **8**; showing the top 8 by top
- Terms: carbon fiber
- Term matches in: r/RKLB, r/Composites

## 1. Carbon Fiber Tank Success (New Glenn)

r/RKLB · u/curiousity_kills_me · 2026-11-06 · ▲ 139 · 💬 19 · matched: carbon fiber
https://reddit.com/r/RKLB/comments/1xpdxkq/carbon_fiber_tank_success_new_glenn/

> New Glenn carbon fiber Composite tank successfully survived max pressure …

**Top comments (10)**

- ▲ 31 u/DeliriumOK: I don't think anyone thought the stage 1 tank was impossible.
…
---
Read: r/RKLB 247 · r/Composites 44
```

(A real run, 2026-12-16, about a minute.) Several terms: `search "carbon
fiber" "carbon composite" …`. Where to read:

| Option | Meaning |
|---|---|
| `--in SUBS` | Search these subreddits: only posts that mention a term count |
| `--own SUBS` | Every post in these subreddits counts (a community about the topic) |
| `--user NAMES` | These Reddit users' posts **and comments**, wherever they wrote them (with terms: only those that mention one). Each comment comes with the thread it is in |

**When:** `--days N` (the last N days, default 90), or exact UTC days with
`--since 2026-01-01 --until 2026-03-31` (the `--until` day is included;
`--since` alone means up to now).

**Step 2b — a bigger pull, with a report.** `pull` takes the same options and
prints what was read from each place instead of the whole document; use it for
long windows and many subreddits:

```bash
./run reddit pull --name carbon-composites \
    --terms "carbon fiber,carbon composite" \
    --own Composites,CarbonFiber --in RKLB,aerospace --days 365 --export carbon.md
```

It prints a table of what it read from each subreddit or user (how many
posts, and whether it got all of them), then the top posts:

```
## Reddit pull — carbon-composites ✅ ok

Window: 2025-12-16 → 2026-12-16 14:25 UTC

Posts about the topic: **1368** (1368 new, 0 already stored) · top comments fetched: 100

| Read | What counts | Items read | Complete |
|---|---|---|---|
| r/Composites | every post | 400 | yes |
| r/CarbonFiber | every post | 945 | yes |
| r/RKLB | posts that mention a term | 2876 | yes |
| r/aerospace | posts that mention a term | 3111 | yes |

Top posts:
 1. ▲720   💬55   r/RKLB: Rocket Lab on a posting spree on twitter
 2. ▲362   💬14   r/CarbonFiber: Carbon fiber Charizard
 3. ▲282   💬23   r/CarbonFiber: starting VS now
 …
10. ▲170   💬92   r/CarbonFiber: What's the biggest misconception people have about carbon fiber?

_Aggregated public commentary from Reddit, for research. Not investment advice._

Stored in data/local-reddit.db. Export: python -m core.sources.reddit export carbon-composites --since 2025-12-16
Wrote carbon.md (10 posts)
### Why calls failed (1)

| Source | Status | Reason | Times | Example |
|---|---|---|---|---|
| arctic_shift | 422 | Timeout. Maybe slow down a bit | 1 | endpoint=posts/search, subreddit=aerospace, after=2025-12-16 14:25, before=2026-07-12 05:08 |
```

(A real run, 2026-12-16, paths shortened; about 10 minutes for a year across four
subreddits.) Note the last table: the archive timed out once on
r/aerospace, the slower second pass read the rest, and the run still ends
`✅ ok` with every subreddit `Complete: yes`. "Why calls failed" lists every
refused call, recovered or not; only a `⚠️ partial` row means something is
missing.

Choose terms that are specific enough: a bare word like "composite" also
matches posts that mention it in passing.

`⚠️ partial` means part of a subreddit couldn't be read even after a slower
second try (the "Incomplete" lines say back to when, and why). What was read is
stored; pulling again later fills the gap.

| Option | Default | Meaning |
|---|---|---|
| `--top N` | 10 | Posts listed (and in `--export`) |
| `--comments N` | 10 | Comments per post in the export |
| `--comments-on N` | 10 | Fetch comments for the top N posts |
| `--ticker T` | — | A stock: `T` alone only counts as `$T` when it's an everyday word (ON, PATH) |
| `--max-scan N` | 10000 | Posts read per subreddit at most |
| `--export FILE` | — | `.md` or `.json`: the top posts with their comments |

**Step 3 — export for analysis**, any time later, from what's stored:

```bash
./run reddit export carbon-composites --top 10 --out carbon.md
./run reddit export carbon-composites --all --format json --out carbon.json
./run reddit export carbon-composites --days 30 --sort comments
./run reddit export carbon-composites --since 2026-01-01 --until 2026-03-31
```

The Markdown reads top to bottom: each post's text, then its top comments,
with why it matched. That file is what goes to the analysis step.

**Without a laptop:** Actions → **Reddit — Pull a Topic** → Run workflow. Same
inputs (`user` for users; `window` is a number of days like `90`, or dates like
`2026-01-01..2026-03-31`); the export is on the run page as the `reddit-pull`
artifact. Tick *save* to keep the posts in the real `data/reddit.db`.

## 3. Follow a topic daily

Topics live in `config/reddit_topics.yaml` (edit it by hand, or):

```bash
./run reddit add carbon-composites --terms "carbon fiber,carbon composite" \
    --own Composites,CarbonFiber --in RKLB,aerospace --first-days 90
./run reddit add analyst-watch --user some_analyst   # everything one user writes
./run reddit follow carbon-composites      # the daily job pulls it
./run reddit unfollow carbon-composites
./run reddit topics                        # what's configured, what's stored
./run reddit pull carbon-composites --days 365   # pull a config topic once
```

**Commit `config/reddit_topics.yaml`** — the daily job reads it from `main`.
A followed topic's first daily pull reads `first_days` back; after that each
run continues from the last successful pull, re-reading 3 days. Its posts are
never pruned.

## 4. Discover subreddits and save the map

**Start with the resolver.** It is the front door to the map, with two inputs:

```bash
# A company name (or ticker): shows ranked candidates; saves nothing on its own
python -m casino_dashboard.jobs.subreddit_resolve company "Rocket Lab"
python -m casino_dashboard.jobs.subreddit_resolve company "Rocket Lab" --save          # the confident ones
python -m casino_dashboard.jobs.subreddit_resolve company "Rocket Lab" --pick RocketLab # exactly these

# A subreddit you already know: filed under the stock it's about, else general
python -m casino_dashboard.jobs.subreddit_resolve add RocketLab                # → RKLB
python -m casino_dashboard.jobs.subreddit_resolve add wallstreetbets           # → general list
python -m casino_dashboard.jobs.subreddit_resolve add r/SomeSub --ticker RKLB  # you decide, no lookup
python -m casino_dashboard.jobs.subreddit_resolve add r/SomeSub --general      # you decide, no lookup

python -m casino_dashboard.jobs.subreddit_resolve list
python -m casino_dashboard.jobs.subreddit_resolve remove r/RKLB --ticker RKLB
```

The **Subreddits** page in the dashboard does the same with two input fields.
The company search uses the same prefix matcher as `subreddit_match_run`;
adding by name uses the catalog sweep's attribution rule (name form, or a
description naming the ticker/company in a finance context; a tie between two
stocks counts as no match). The
sections that follow are the older bulk tools, still useful for sweeping the
whole universe; their `--save` keeps any subreddit you added by hand.

### 4a. Discovery runner

```bash
# Prints a ranked report AND writes config/ticker_subreddits.yaml
python -m casino_dashboard.jobs.subreddit_discovery_run RKLB ASTS "Rocket Lab" IONQ OKLO --save
```

- Each query is a **ticker or a company name** (names resolve to a ticker first).
- Ranks candidate subreddits by subscribers, currently-online, measured
  posts/7d, and name/description relevance; drops noise; flags tickers where
  nothing solid was found.
- `--save` writes the **selected** subreddits per ticker to
  `config/ticker_subreddits.yaml`.

Review and commit the map (it's a small config file — safe to commit, unlike the DB):

```bash
cat config/ticker_subreddits.yaml     # eyeball matches; hand-edit freely
git add config/ticker_subreddits.yaml
git commit -m "Update discovered subreddit map"
```

Re-running discovery for a ticker overwrites only that ticker; other entries
(including manual edits) are preserved.

### 4b. Catalog sweep — the top-down alternative

Discovery above is **bottom-up**: it guesses names for one ticker at a time
(r/RKLB, r/RKLBstock, r/RocketLab, …) and probes each guess, so it can only find
communities somebody thought to name. The catalog sweep goes the other way —
enumerate the subreddits that exist, sorted by subscriber count, then filter.

Run it in **two phases** — fetch, then filter. Fetching is the slow half
(rate-limited, minutes long, easy to lose); filtering is the half worth redoing
whenever a threshold looks wrong.

```bash
# PHASE 1 — dump every subreddit + subscriber count. No filtering, no yfinance.
python -m casino_dashboard.jobs.subreddit_catalog_run --fetch-only \
    --min-subscribers 100 --out research/probes/subreddit_catalog

# PHASE 2 — filter that file into stock subs -> per-stock subs. No network.
CSV=research/probes/subreddit_catalog/$(date +%F)/catalog.csv
python -m casino_dashboard.jobs.subreddit_catalog_run --from-catalog $CSV
python -m casino_dashboard.jobs.subreddit_catalog_run --from-catalog $CSV --save
```

Phase 1 streams rows to the CSV as they arrive, so a walk that times out or gets
cancelled still leaves everything it had already seen. Phase 2 costs nothing and
can be re-run as often as the thresholds need.

One command still does both (`subreddit_catalog_run` with no `--fetch-only`);
the split just stops a threshold tweak from re-paying for the fetch.

- **Stage 1** asks Arctic Shift for subreddits **ranked by subscriber count**
  (`sort_type=subscribers`, 1000 per page) and walks down to
  `--min-subscribers`. If that query shape is rejected the sweep degrades —
  creation-time paging, then a name-prefix walk — and the report names the shape
  that ran, so a partial sweep is never passed off as a census. Either way it
  flags itself when `--max-requests` runs out.
- **Stage 2** keeps the stock / stock-market subs, judged on whole-token matches
  in the name (r/StockMarket, r/pennystocks) or unmistakably financial
  title/description text. Token matching is what keeps r/Stockholm, r/marketing
  and r/livestock out.
- **Stage 3** attributes a sub to one ticker using the same relevance scorer as
  bottom-up discovery, gated on `--ticker-min-subscribers`. A sub that matches
  two stocks equally is left unattributed rather than guessed.

**Set the floor low for per-stock subs.** Real single-stock investor communities
are small — r/MPMaterials (392), r/Lunr (674), r/Ciena (316), r/MU_Stock (404),
r/CAPR_Stock (123) — so the default 1,000 floor drops nearly all of them. Use
`--min-subscribers 100` when the goal is the per-stock map, and the default only
when you want the big market subs. Cost scales with how far the floor drops:
about one request per 1,000 subreddits above it on the ranked walk, ten times
that on the creation-time fallback. Also runnable from Actions — **Subreddit
Catalog (live, read-only)** — which uploads `catalog.csv` + `per_stock.json` as
artifacts.

**Below the floor, use the per-ticker pass.** A ranked sweep cannot see under
`--min-subscribers`, and real ticker communities live down there (r/SNDK_Stock
had 22 members, r/CCJ 183). `--with-per-ticker` runs bottom-up `discover()` for
exactly the stocks the sweep found nothing for, so the two passes cover each
other's blind spots:

```bash
python -m casino_dashboard.jobs.subreddit_catalog_run --with-per-ticker --save
```

**`--newest-first` only matters on the creation-time fallback.** That shape walks
by date, so a truncated oldest-first run covers 2005 onward and stops — the wrong
end of history, since ticker subs are recent. The ranked walk is ordered by size,
so the flag does nothing there; if a ranked run reports "Incomplete sweep", the
remedy is a bigger `--max-requests` (or a higher floor), not a direction change.
`--max-requests` counts pages in every strategy, but a ranked page is 1,000
subreddits against the creation-time walk's 100.

### 4c. Find subreddits from where the stock is discussed

The tools above start from **names**: what a stock's subreddit might be
called. This one starts from **posts**: where people actually talk about it.
Read-only, no credentials, runs locally or in Actions.

```bash
./run subreddits RKLB PATH AG ON
# same as: python -m casino_dashboard.jobs.subreddit_find RKLB PATH AG ON [--days 90] [--json out.json]
```

How it works (`core/social_media/reddit/mention_discovery.py`):

1. **Seeds.** Reads the last 90 days of the stock's mapped subreddits and the
   general list (the five big finance subreddits while that list is empty),
   and keeps the posts that mention the ticker or company name.
2. **Authors.** Follows the 40 people who wrote most of those posts: reads
   their own posts (a plain author filter; the archive refuses keyword
   searches across all of Reddit) and notes every subreddit where they mention
   the stock.
3. **Measure.** Reads each candidate's posts once and counts how many mention
   the stock. No archive text search is used anywhere, so its timeouts don't
   apply.

One table per stock. Columns:

| Column | Meaning |
|---|---|
| Verdict | **stock**: at least 25% of posts mention it (5% when the name carries the ticker or company). **general**: discussed, but a small share: a sector or general finance subreddit. **weak**: under 3 mentions or 2 authors. **excluded**: profile pages, NSFW, quarantined |
| Mentions / posts read | Posts mentioning the stock / posts read. "(newest Nd)" means the subreddit is busy enough that only its newest 1,000 posts, covering N days, were read |
| Authors | Distinct people behind those mentions |
| Found via | `map` (already mapped), `seed` (the general list), `authors` (where the followed authors mention it) |
| In map | ✓ already in `config/ticker_subreddits.yaml`, or `new` |

Under each table: **Not in the map yet** (stock-verdict subreddits missing
from the map) and **In the map, but the posts don't back it**. Nothing is
written. Add or remove with `subreddit_resolve add` / `remove` (above) or the
Subreddits page, then commit `config/ticker_subreddits.yaml`.

Tuning lives in `DiscoveryConfig`. A ticker that is an everyday word (PATH,
ON, AG) only counts a post that says `$PATH` or the company name, as in
ingestion.

## 5. Daily ingestion into `reddit.db`

**`reddit_ingest.yml`** runs daily. It pulls **every stock in the universe**
(its mapped subreddits, plus the general list searched for its ticker and
company name) and **every followed topic**, saves top comments on the notable
posts, trims old stock posts, and commits `data/reddit.db`.

Run it by hand. It writes to a scratch file, never the real one:

```bash
REDDIT_DB_PATH=data/local-reddit.db python -m casino_dashboard.jobs.reddit_ingest RKLB ASTS
REDDIT_DB_PATH=data/local-reddit.db python -m casino_dashboard.jobs.reddit_ingest --days 2 RKLB
```

It prints a report: posts new vs re-seen, comments saved, rows pruned, file
size, a per-topic table, and an "Incomplete or failed" list with each
subreddit that couldn't be fully read and why. A run that got nothing done
exits with code 1. (`./run reddit daily` pulls only the followed topics.)

## 5d. The daily digest (LLM brief per stock)

Right after ingestion, the same workflow writes each stock's digest — a short
brief and linked insights shown on Ticker Detail. Design:
[reddit-digest-v1](../specs/reddit-digest-v1.md).

Which model writes it is set by `REDDIT_DIGEST_LLM`:

| Value | Model | Needs |
|---|---|---|
| `auto` (default) | Claude if the Claude Code CLI is installed, else Gemini | — |
| `claude` | Claude Code CLI (`claude -p`) on a Claude subscription. Counts against the plan's usage limits, never API billing. Model: `REDDIT_DIGEST_CLAUDE_MODEL` (default `haiku`) | Locally: `claude` installed and signed in. In Actions: secret `CLAUDE_CODE_OAUTH_TOKEN` (from `claude setup-token`); the workflow installs the CLI only when it's set |
| `gemini` | Gemini free tier. Model: `REDDIT_DIGEST_MODEL` (default `gemini-flash-lite-latest`) | `GEMINI_API_KEY` |

The Claude client removes `ANTHROPIC_API_KEY` from the CLI's environment, so a
key in `.env` or the workflow can never switch it to API billing. It also runs
the CLI with no tools (`--tools ""`): Reddit text is untrusted, and the model
can only answer.

```bash
# On your own computer, with Claude Code signed in:
REDDIT_DB_PATH=/tmp/reddit.db REDDIT_DIGEST_LLM=claude \
  python -m casino_dashboard.jobs.reddit_digest RKLB ASTS

# Or on Gemini:
GEMINI_API_KEY=... REDDIT_DB_PATH=/tmp/reddit.db REDDIT_DIGEST_LLM=gemini \
  python -m casino_dashboard.jobs.reddit_digest RKLB ASTS
```

On Claude, each stock with new posts takes about 30–60 seconds.

Run it after an ingest into the same scratch file. Expect
`## Reddit digest — ✅ ok`, an insight count per stock, and "Quiet" for stocks
with no new posts. Look at the result:

```bash
sqlite3 /tmp/reddit.db "SELECT ticker, status, mood, summary FROM digests;"
sqlite3 /tmp/reddit.db "SELECT ticker, kind, stance, headline FROM insights;"
```

"⚠️ Stopped early: …" gives the reason and lists the stocks not digested
(the next run covers them). The usual reasons:

| Reason in the report | Meaning | Fix |
|---|---|---|
| `daily free-tier quota used up` | Google's daily allowance is spent | Wait a day. If `REDDIT_DIGEST_MODEL` is set to a full Flash model, clear it: Flash's free tier is ~20 requests/day |
| `HTTP 400 … API key not valid` | The secret is wrong | Re-copy the key from AI Studio |
| `HTTP 402 … prepayment credits are depleted` | The key belongs to a *billed* project with no credit | Use a key from a project without billing (free tier), or top it up |
| `HTTP 404 … no longer available` | The pinned model was retired | Clear `REDDIT_DIGEST_MODEL`, or set a current model |
| `Claude plan usage limit reached` | The Claude plan's 5-hour or weekly allowance is spent (shared with your own Claude use) | Wait for it to reset; the next run covers the skipped stocks |
| `Claude CLI isn't signed in to a subscription` | `CLAUDE_CODE_OAUTH_TOKEN` is wrong or expired (locally: not signed in) | Run `claude setup-token` again and replace the secret (locally: run `claude` and sign in) |
| `Claude CLI exited …` | The CLI crashed or didn't install | Check the "Install Claude Code CLI" step's log |

## 5e. The digest on your own computer (Claude subscription, scheduled)

`scripts/reddit_brief_local.sh` (via `./run reddit-brief …`) writes the digest
locally, on the owner's computer, with the Claude Code login already there, so there's no
token in GitHub and no API key. GitHub Actions keeps doing the daily ingest;
the on-demand command also fetches from Reddit itself (Arctic Shift, reachable
from a home connection) for the stocks you name. It publishes only the digest
rows — the posts it fetched stay in a scratch file (`on-demand.db`), and each
insight carries copies of its source posts, so the links on the page work.

| Command | Does |
|---|---|
| `./run reddit-brief RKLB [ASTS…] [--days N]` | **On demand.** Fetches exactly the last N days (default 7) of Reddit posts for those stocks on this computer (`reddit_ingest --days`), has Claude analyse **all** of them (`reddit_digest --days --show`, not only unread posts), prints the insights, and publishes the digest rows like the scheduled run. First use runs `check` |
| `./run reddit-brief check` | Checks the prerequisites, prompting until each is fixed: macOS/Linux, git, uv (offers to install it) or Python 3.11+, `claude`, a working subscription login (one tiny `claude -p` call with API-key variables removed), `main` having the Claude digest code, and push access (`git push --dry-run`) |
| `./run reddit-brief install` | `check`, then sets up a private clone, its Python packages, and the schedule: **launchd** agent on macOS (at log-in + hourly), **systemd user timer** on Linux (3 min after log-in + hourly), else **cron** (`@reboot` + hourly). Offers a first run |
| `./run reddit-brief run [--force]` | What the scheduler runs (see below). `--force` digests even if the latest collection was already done |
| `./run reddit-brief status` | Scheduled? Last collection digested, and the tail of the latest log |
| `./run reddit-brief uninstall` | Removes the schedule (keeps any other cron lines); offers to delete its folder |

Everything lives in `~/.local/share/ticker-reddit-brief/` (`TICKER_BRIEF_HOME`
to move it): `repo/` (a private clone, never your working copy — so hourly
resets and pushes can't touch your own branch or uncommitted work), `logs/`
(one file per UTC day, kept 30 days), `config` (clone URL, branch, and the PATH
captured at install, since schedulers start jobs with a bare PATH), and
`bin/reddit-brief.sh` (a copy of the script, so updating the clone can't change
it mid-run; re-run `install` to pick up a newer script).

The clone is deliberately tiny (~3 MB): the repository commits two ~30 MB
databases several times a day, so a full clone is several GB. It is shallow
(`--depth 1`), blobless (`--filter=blob:none`, contents fetched on demand) and
sparse (no `research/`, and of `data/` only `reddit.db`), and is compacted after
each run.

**Each hourly run:**

1. Fetches the latest `main` (a few KB) and compares the object id of
   `data/reddit.db` with the one it saw last time. Unchanged → nothing to do,
   nothing downloaded. No `data/reddit.db` on `main` → nothing to do. Otherwise
   resets the private clone to `origin/main`.
2. Reads the newest finished ingest in `runs`. Same as the last one digested →
   nothing to do, **no Claude call**. So it digests once per GitHub collection
   (daily), and catches up the next time the computer is on.
3. Runs the digest (`REDDIT_DIGEST_LLM=claude`) on a scratch copy.
4. Publishes: fetches `main` again, merges **only the digest rows** into the
   newest `data/reddit.db` (`reddit_digest_merge`: newer replaces older, never a
   good digest with a quiet/failed one), commits as `reddit-brief-local`,
   pushes. A rejected push (main moved) → merge again, up to 4 tries.
5. Records the ingest it digested — unless the run stopped early (e.g. the
   plan's usage limit), in which case the next hourly check retries.

This is the one sanctioned writer of `data/reddit.db` outside GitHub Actions: it
never pushes back a whole local copy, only new digest rows on top of `main`.

Troubleshooting: `./run reddit-brief status` shows the last failed calls and
**why** — the Reddit archive's or Claude's own reason, and what was being asked
(subreddit, query, window, stock). Every failure is kept, one JSON line each, in
`~/.local/share/ticker-reddit-brief/logs/errors.jsonl` (newest 1,000 lines), and
the day's full output is in the log `status` names. An on-demand run lists its
own failures at the end. Common reasons:

| Reason | Meaning |
|---|---|
| `arctic_shift [422] Timeout. Maybe slow down a bit` | The archive was briefly overloaded (about 1 request in 3). Every call is retried, and a listing cut short gets a slower second pass — only a problem if the report's **Problems** list still has entries. Check the archive yourself: `curl -s "https://arctic-shift.photon-reddit.com/api/posts/search?subreddit=RKLB&limit=5"` |
| `arctic_shift [422]` with another reason | The archive refused that read; the report says which subreddit or user, and pulling again later fills the gap |
| `arctic_shift [no response] …` | Network error reaching the archive |
| `digest_llm … usage limit` | The Claude plan's allowance is spent; the next run retries |

A push that keeps failing usually means git's GitHub login expired: run
`gh auth login` (or fix your SSH key) and `./run reddit-brief check`.

## 6. Verify what landed

```bash
./run reddit topics
./run reddit export '$RKLB' --days 3 --top 5
```

## ⚠️ Committing the database

`data/reddit.db` (and `data/snapshots.db`) are **production data**, committed
only by the GitHub workflows. `./run reddit` writes `data/local-reddit.db`,
which git ignores. Commit config files (`config/reddit_topics.yaml`,
`config/ticker_subreddits.yaml`), never a database from your laptop. To keep a
pull in the real database, run the **Reddit — Pull a Topic** workflow with
*save* ticked.

## Optional settings

| Variable | Purpose |
|----------|---------|
| `REDDIT_DB_PATH` | Where the Reddit database is (default `data/reddit.db`; `./run reddit` uses `data/local-reddit.db`) |
| `REDDIT_TOPICS_PATH` | Another topics file instead of `config/reddit_topics.yaml` |
| `REDDIT_INGEST_TICKERS` | Daily ingestion: only these stocks (comma-separated) |
| `REDDIT_ERROR_LOG` | Also append every failed outside call to this file |
| `APEWISDOM_SUBREDDITS` | Subreddit filters for ApeWisdom's per-subreddit breakdown |
| `APIFY_TOKEN` | Kept for the (unwired) Apify client; nothing uses it today |

## Command reference

| Command | What it does | Writes |
|---------|--------------|--------|
| `python -m casino_dashboard.jobs.subreddit_discovery_run [QUERIES…] [--save]` | Discover + rank subreddits; `--save` writes the map | `config/ticker_subreddits.yaml` (with `--save`) |
| `python -m casino_dashboard.jobs.subreddit_catalog_run --fetch-only --out DIR` | Phase 1: dump every subreddit + subscriber count | `DIR/` |
| `python -m casino_dashboard.jobs.subreddit_catalog_run --from-catalog CSV [--save]` | Phase 2: filter that dump → stock subs → per-stock subs (no network) | `config/ticker_subreddits.yaml` (with `--save`), `DIR/` (with `--out`) |
| `python -m casino_dashboard.jobs.subreddit_resolve company "NAME" [--save \| --pick A,B]` | Find a company's subreddits; save the confident ones or your picks | `config/ticker_subreddits.yaml` (with `--save`/`--pick`) |
| `python -m casino_dashboard.jobs.subreddit_resolve add NAME [--ticker T \| --general]` | Add a subreddit: filed under the stock its name/description match, else the general list; `--ticker`/`--general` decide it yourself | `config/ticker_subreddits.yaml` |
| `python -m casino_dashboard.jobs.reddit_digest [TICKERS…]` | Daily LLM brief + linked insights per stock (Claude Code CLI on a subscription, or `GEMINI_API_KEY`) | `digests`, `insights` in `data/reddit.db` |
| `python -m casino_dashboard.jobs.reddit_ingest [TICKERS…] [--days N]` | Daily ingestion: every stock + every followed topic | `data/reddit.db` (or `REDDIT_DB_PATH`) |
| `./run reddit find TERMS… [--seed A,B] [--days N]` | Which subreddits discuss a topic | nothing |
| `./run reddit pull NAME` / `pull --name N --terms … --in … --own …` | Pull a topic once; print the top posts | `data/local-reddit.db` |
| `./run reddit export NAME [--top N \| --all] [--out FILE]` | Top posts + comments as Markdown/JSON | the file |
| `./run reddit topics \| add \| follow \| unfollow \| remove` | Manage `config/reddit_topics.yaml` | that file |
| `./run reddit daily [--days N]` | Pull only the followed topics | `data/local-reddit.db` |
