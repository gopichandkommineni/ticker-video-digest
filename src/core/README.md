# `core/` — shared plumbing

The bits every other package needs. `core` deliberately **imports nothing else
from this repository** — that's what makes it safe for everyone to depend on.

---

## Contents

| File / folder | What it is |
|---|---|
| `config.py` | Reads settings and API keys from the environment |
| `cache.py` | Saves slow answers to disk so they aren't fetched twice |
| `models.py` | Data shapes shared across packages (Pydantic models) |
| `market/` | Market-wide indicators and the Reality Score |
| `social_media/` | Reddit, Substack and X clients |

## `market/` — the Market Reality Check

Powers `pages/03_Market_Reality_Check.py` and `python -m ticker_digest market`.

| File | Does |
|---|---|
| `fred_client.py` | Pulls US economic data from the St. Louis Fed (needs `FRED_API_KEY`) |
| `indicators.py` | Fetches the 14 individual indicators |
| `reality_score.py` | Combines them into one composite z-score |
| `thesis.py` | Asks Claude to write the narrative (needs `ANTHROPIC_API_KEY`) |

The composite splits into two buckets:

- **Market & sentiment** — Buffett indicator, CAPE proxy, margin debt,
  put/call ratio, Mag-7 concentration, RSP/SPY breadth, AAII sentiment
- **Real economy** — 10Y-2Y spread, industrial production, unemployment,
  jobless claims, core CPI, real retail sales, M2

**Positive score = the market is priced richer than the economy supports.
Negative = the market is discounting weakness.** VIX is displayed alongside but
deliberately excluded from the composite.

Without `FRED_API_KEY` the real-economy bucket switches off and the page still
works on market data alone.

The Claude thesis is cached by a hash of the indicator snapshot, so reloading
the page costs nothing until the underlying numbers change.

## `social_media/` — Reddit, Substack and X

| File | Does |
|---|---|
| `reddit/apewisdom_client.py` | Mention counts per stock. Free, no key. The main source. |
| `reddit/arctic_shift_client.py` | Community archive of actual posts. Free, no key. **Default backend.** |
| `reddit/apify_client.py` | Paid managed scraper. Alternative backend. |
| `reddit/resolver/` | **Which subreddits belong to which stock.** Two inputs: a company name (searched with `subreddit_match`, you pick the results) or a subreddit name (filed under the stock it belongs to, else the general list). Owns `config/ticker_subreddits.yaml`. |
| `reddit/ingest/` | **Daily collection into `data/reddit.db`.** For each stock: its subreddits' posts plus a ticker/company search, top comments on busy posts, score history, automatic trimming. |
| `reddit/digest/` | **Daily per-stock brief** of what Reddit is saying, with insights linked to their posts. Claude Code CLI on a Claude subscription (`claude_cli.py`) or Gemini free tier (`gemini.py`); writes `digests`/`insights` into `reddit.db`. |
| `reddit/scrape.py` | Read every post in a subreddit, or search by keyword (whole-word matched), ranked, optionally with top comments. A search the archive refuses is retried day by day, then by reading the subreddit's posts |
| `reddit/error_log.py` | **Why outside calls failed**: every refused/failed archive or digest-LLM call with the service's own reason and what was asked; grouped into run reports, optionally appended to `REDDIT_ERROR_LOG` |
| `reddit/client.py` | Direct Reddit API via `praw`. Mostly historical — see below. |
| `substack/client.py` | Reads substack.com: search posts, look up a writer by @handle, list their posts, fetch a post's text. Undocumented endpoints, read defensively. Free, no key. |
| `substack/matching.py` | Which stocks a post is really about (`$TICKER`, `(TICKER)`, the bare ticker unless it is an everyday word, the company name) |
| `substack/db.py`, `substack/pipeline.py` | **Daily collection into `data/substack.db`**: a search per stock plus every post from the followed newsletters, texts, linking, trimming. See `docs/specs/substack-ingestion-v1.md` |
| `reddit/subreddit_discovery.py` | Which subreddits discuss a given stock? |
| `reddit/subreddit_match.py` | Match subreddits to companies by name |
| `reddit/subreddit_catalog.py` | Sweep the archive for finance subreddits |
| `reddit/mention_discovery.py` | **Which subreddits discuss a stock, by evidence**: follows the people who mention it to the subreddits where they do, then ranks those by the share of posts that mention it. No text search, no credentials, read-only |
| `reddit/ticker_resolver.py` | Ticker ↔ company name |
| `x/client.py` | X/Twitter client |

> ⚠️ **Reddit closed its public API in 2026** and put the rest behind
> Cloudflare. Direct fetches are unreliable and new API apps are gated, so the
> code routes through managed sources instead. Set `REDDIT_BACKEND` to choose.
> Read [docs/runbooks/reddit-local-runbook.md](../../docs/runbooks/reddit-local-runbook.md)
> before changing anything here.

## The rule for adding to `core`

Ask: *would a second, unrelated project want this?*

- **Yes** (an HTTP retry helper, a cache, a market indicator) → it belongs here.
- **No** (anything that knows about themes, the dashboard's tables, or how a
  page looks) → it belongs in `casino_dashboard`.

And never import `casino_dashboard` or `fintwit` from here. That creates a
circular dependency and breaks everything downstream.
