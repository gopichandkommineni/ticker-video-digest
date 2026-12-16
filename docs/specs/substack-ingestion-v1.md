# Substack Ingestion — v1

**Project:** Casino-Coherent Momentum Dashboard / Substack
**Date drafted:** 2026-12-16
**Status:** Implemented (client, store, pipeline, daily workflow, Ticker Detail
panel). An LLM digest of the posts is v2 — see §8.

---

## 1. Why

Finance Substack is where a lot of long-form retail research now lives:
investment theses, earnings reviews, sector deep-dives. It is slower and
deeper than Reddit or X. For a stock in the universe we want to know **who
wrote about it recently, and what they said**, with a link to read it.

## 2. Decisions (taken with the owner, 2026-12-16)

| Question | Decision | Why |
|---|---|---|
| What to collect | **Both**: a per-stock search, and every post from a list of newsletters you follow | Search finds writers you don't know yet; the list makes sure the writers you trust are never missed. |
| Where to store | **New `data/substack.db`, committed to git** | Same as `reddit.db`: the deployed dashboard can only show what is in git. Kept small (§6). |
| How often | **Own daily workflow**, `substack_ingest.yml` | Newsletters publish at most daily; a Substack failure stays out of the main refresh. |
| Paid posts | **Stored as headline + Substack's free preview, flagged 🔒** | We have no subscription, and must not try to get around the paywall. |
| Analysis | **None in v1** — the panel lists posts | Get the collection right first; the digest reuses the Reddit digest's approach later (§8). |

## 3. Source

Substack has no documented public API. Everything here uses the same JSON
endpoints the substack.com website itself calls, all on the single host
`substack.com` (no per-newsletter hosts needed):

| Use | Endpoint |
|---|---|
| Search posts by keyword | `GET /api/v1/top/search?query=…&page=N&cursor=…` (items of `type: post`) |
| Find a writer by name | the same search, items of `type: profileSearchResults` |
| A writer's profile (handle → id) | `GET /api/v1/user/{handle}/public_profile` |
| A writer's recent posts | `GET /api/v1/profile/posts?profile_user_id={id}&limit=N` |
| One post's text | `GET /api/v1/posts/by-id/{post_id}` → `post.body_html` (full text when free, the preview when paid) |

Because these are undocumented they can change without notice. The client
treats every field as optional, and a failure for one stock or one newsletter
never stops the run (it is logged under *Problems* in the run summary).

Requests are polite: one at a time, a short pause between them, a project
User-Agent, and a retry after a 429.

## 4. One run

```
tickers (themes.yaml) ─────────┐  A. for each stock: search [TICKER, short company name]
company names cache ───────────┤     keep posts in the window that really mention the stock
config/substack_publications ──┘  B. for each followed newsletter: its recent posts
                                     keep all of them; link to every stock they mention
                                  C. for new posts (capped per run): fetch the text, then
                                     re-check which stocks it mentions
                                  D. prune old posts
```

**Window.** From the last good run minus 3 days of overlap, capped at 14
days; the first run reads 30 days (Substack posts are worth reading for longer
than Reddit posts). Search results are ranked by relevance, not date, so the
window is applied to each result's publish date, and 5 pages (~50 results) are
read per query: measured 2026-12-16, 2 pages found 2 of RKLB's last-30-day
posts, 5 pages found 9. A recent post Substack ranks low can still be missed;
followed newsletters never are.

**Search is fuzzy.** Searching `QUBT` returned 15 recent posts about quantum
computing in general, none naming the stock. That is why every result is
checked before it is linked (below), and dropped once its text shows it is not
about any stock in the universe.

**"Really mentions the stock".** A search hit for `RKLB` can be about
something else. A post is linked to a stock when its title, subtitle, preview,
tags or text contain:

- `$TICKER`, `(TICKER)` or `NASDAQ: TICKER`-style references, or
- the company's name: the short name (`Rocket Lab`) or a distinctive core
  (`Arista Networks` → `Arista`). Generic names never count on their own
  (`Quantum Computing`; `Powell`, which would be every post about Jerome
  Powell), or
- with **market context** only — a market word in English, Spanish,
  Portuguese or Chinese, any cashtag, a dollar amount or a percentage:
  - the bare ticker as a whole upper-case word, except for tickers that are
    everyday words or two letters (PATH, AG, BB, MU, …), which never count bare;
  - a name that is also an ordinary word or a person (Eaton, Quanta, Ondas,
    BlackBerry, Kratos, POET …).

Measured on the first full live run (2026-12-16, 247 links): without the
market-context rule, about 13 links were wrong — "The PWR" (a rugby league),
"VRT" (a Belgian broadcaster), "Lee Eaton", "Ondas Gravitacionais", the film
*Blackberry*, and three posts about Jerome Powell linked to POWL. With it,
those go, and about 6 borderline posts that only list a bare ticker are lost.

## 5. Store — `data/substack.db`

| Table | One row per | Columns |
|---|---|---|
| `runs` | ingestion run | window, stocks, newsletters, posts new / re-seen, texts fetched, pruned, status, errors |
| `publications` | newsletter | id, name, subdomain, custom domain, base url |
| `posts` | post | id, newsletter, author, title, subtitle, url, published_at, audience (`everyone` / `only_paid` / …), word count, reactions, comments, preview, text, whether the text is only a preview, tags, first/last seen |
| `post_tickers` | post × stock | how it was found (`search` or `publication`) and what matched |

Every write is an upsert keyed on Substack's ids: re-running is safe.

## 6. Size

The first full run (64 stocks, 30 days) stored 667 posts, 198 of them linked to
51 of the 64 stocks, in a 1.0 MB file; 38% of posts were paid.

- Text is capped at 15,000 characters a post; previews at 1,000.
- Posts older than 180 days are pruned, with their links.
- At most 300 post texts are fetched per run; the rest are fetched next run.
- Search hits that turn out to be about no stock in the universe are deleted.

## 7. Where it shows

**Ticker Detail → "What Substack is saying"**: the stock's posts from the last
30 days, newest first — title (linked), newsletter, date, 🔒 for paid, likes
and comments, and the first lines of the preview. Followed newsletters are
marked ⭐. Older posts sit in an expander. The section says plainly that this
is public commentary, not investment advice.

## 8. Not in v1

- **Digest.** A per-stock LLM brief of what Substack writers are saying,
  like the Reddit digest (`docs/specs/reddit-digest-v1.md`).
- **Engagement history.** Likes and comments are stored as their latest value,
  not over time.
- **Discovering newsletters automatically** from who writes most about the
  universe. For now, `./run substack find "<name>"` looks up a handle to add.
