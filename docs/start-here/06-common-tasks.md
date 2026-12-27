# 6. Common tasks

Recipes for the things people actually need to do. Most need no programming.

Each recipe says up front whether it's a **click**, an **edit**, or a **code
change**.

---

## Add a stock to the dashboard

There are two ways, and they behave differently.

### Option A — through the dashboard *(a click; temporary-ish)*

1. Open the dashboard and go to **Add Stocks** in the sidebar.
2. Type the ticker and pick a theme.
3. Submit. The page checks the ticker really exists, then downloads its history
   in the background. Give it a minute and refresh.

This writes into the database (`user_added_tickers`), not into
`config/themes.yaml`. It's the right choice for trying something out.

> Caveat: the dashboard's universe = `themes.yaml` **plus** whatever is in that
> table. Because `snapshots.db` is committed by the automated job, an addition
> made this way does eventually reach production — but it lives in data, not in
> the curated config, and the Add Stocks page won't let you delete
> YAML-defined tickers.

### Option B — edit the config *(an edit; permanent and reviewable)*

Open [`config/themes.yaml`](../../config/themes.yaml) and add the ticker to the
right theme's list:

```yaml
  quantum:
    display_name: "Quantum Computing"
    description: "Pre-revenue post-classical compute"
    stage: "very-early"
    speculative: true
    tickers: [IONQ, RGTI, QBTS, QUBT, ARQQ, NEWONE]   # ← added at the end
```

Rules:
- Keep it inside the square brackets, comma-separated.
- Use the exact ticker as Yahoo Finance spells it.
- A stock may appear in several themes. That's supported and intentional.

Then check it parsed, and commit:

```bash
./run check      # should now report one more stock
git add config/themes.yaml
git commit -m "Add NEWONE to quantum"
```

Its price history appears after the next automated refresh (within a few hours).

> 🔒 `themes.yaml` is a protected file. Hand-editing it deliberately is exactly
> what it's for — just never let a script or an AI assistant regenerate it.

---

## Choose which subreddits are read for a stock *(a click)*

The dashboard reads Reddit posts from each stock's own communities (for
example r/ASTSpaceMobile for ASTS). You decide which ones on the
**Subreddits** page in the sidebar. It has two boxes.

**Find by company name** — when you don't know the subreddit:

1. Type the company name, e.g. `Rocket Lab` (a ticker like `RKLB` works too).
2. Press **Search**. It takes up to a minute while it asks the Reddit archive.
3. You get a table of communities it found: how many members each has, how
   busy it was this week, and a ✅ or ✖ with the reason. The ✅ ones start
   ticked.
4. Untick anything that looks wrong, then press **Save ticked subreddits**.

If it can't work out the ticker from the name, a box appears asking for it.

**Add a subreddit** — when you already know the community:

1. Type its name: `RocketLab`, `r/RocketLab` or a pasted reddit.com link
   all work.
2. Leave **For stock** on **Work it out**. Press **Add subreddit**.
3. The page looks the community up and files it under the stock it's about.
   You'll see, for example:

   > Added r/RocketLab to RKLB.
   > Why: Name and description match RKLB (Rocket Lab Corporation).

   A community that isn't about one stock, like r/wallstreetbets or r/space,
   goes on the **general list** instead ("Added r/wallstreetbets to the
   general list").

If it guessed wrong, remove it (below) and add it again with the stock picked
in **For stock**; picking a stock, or **General list**, skips the lookup. If
you see a yellow note saying the archive couldn't be reached, only the name
was checked, so glance at where it went.

Everything is saved to `config/ticker_subreddits.yaml`. The table at the
bottom of the page shows what's saved, and **Remove a subreddit** takes one off.

To make the change permanent, commit that file (changes made on the hosted
dashboard are lost when it redeploys):

```bash
git add config/ticker_subreddits.yaml
git commit -m "Add r/RKLB for RKLB"
```

The same actions work from a terminal (after `./run setup`):

```bash
.venv/bin/python -m casino_dashboard.jobs.subreddit_resolve company "Rocket Lab"
.venv/bin/python -m casino_dashboard.jobs.subreddit_resolve add wallstreetbets
```

**Not sure the list is right?** Ask where people actually talk about the stock:

```bash
./run subreddits RKLB
```

It looks at who posts about RKLB, follows them to the other communities where
they mention it, and counts how much of each community's last 90 days of
posts is about the stock. It takes a few minutes and changes nothing. You get a
table with a verdict for each community: ✅ **stock** (a real share of its
posts are about RKLB), **general** (discussed, among much else), **weak** (too
little to go on) or ✗ **excluded**. Below the table it lists communities that
are **not in your list yet**, and ones **in your list that the posts don't
back**. Add or remove them with the Subreddits page as above.

---

## Research any topic on Reddit *(a command)*

Want to know what people are saying about something that isn't a stock? Say
Neutron is built from carbon composites, and you want to read up on those.

**1. Find where it's discussed.** This changes nothing:

```bash
./run reddit find "carbon fiber" "carbon composite" --seed RKLB
```

You get a table of communities with a verdict for each: **focused** (it's
about the topic), **discusses** (it comes up there among much else), **weak**,
or **excluded**. Below it is a suggested `pull` command.

**2. See the top 10 posts.** Name the words to look for and the communities
to look in (Reddit can't be searched as a whole, so you always say where):

```bash
./run reddit search "carbon fiber" --in RKLB,Composites
```

After a minute or so it prints the 10 most upvoted posts from the last 90 days
that mention "carbon fiber", each followed by its top comments, and ends with
a line saying how many posts it read in each community. Nothing in the real
data changes: what it read goes into a **throwaway** local file
(`data/local-reddit.db`).

Change what it reads:

- **When:** `--days 30` for the last 30 days, or exact dates:
  `--since 2026-01-01 --until 2026-03-31` (both days included).
- **Where:** `--in` searches a community for your words. `--own` takes every
  post in a community that is entirely about the topic. `--user` reads
  everything particular people wrote (`--user some_analyst`).
- **How many:** `--top 25`.

**2b. A bigger pull, saved to a file.** For example, a year of it:

```bash
./run reddit pull --name carbon-composites --terms "carbon fiber,carbon composite" \
    --own Composites,CarbonFiber --in RKLB --days 365 --export carbon.md
```

It takes several minutes. It prints how much it read from each community and
the top posts, then writes `carbon.md`: the top 10 posts, each followed by its
top comments, ready to read or to hand to an AI for analysis.

`⚠️ partial` in either result means the archive wouldn't give up part of a
community, even on a second, slower try (it says back to when). Everything it
could read is there; running it again later fills the gap.

**3. Keep following it (optional).** To have the daily robot collect it every
day:

```bash
./run reddit add carbon-composites --terms "carbon fiber,carbon composite" \
    --in Composites,CarbonFiber,RKLB --follow
```

That edits `config/reddit_topics.yaml`. Commit that file, and from the next
daily run on, the topic's posts collect in the real `data/reddit.db`.

**No terminal?** On GitHub: **Actions** → **Reddit — Pull a Topic** → **Run
workflow**. Type the topic name, terms and communities (and, if you like, a
time window such as `2026-01-01..2026-03-31`); the result is a download on the
run's page.

More in the [Reddit runbook](../runbooks/reddit-local-runbook.md#2-pull-a-topic--the-research-loop).

---

## Research any topic on X *(a command — costs a few cents)*

The same idea on X (Twitter), with two differences: X **can** be searched as a
whole, so you don't say where to look; and X data is bought, by the request
(about $0.001 for each 20 tweets read), so it needs a key.

**0. The key, once.** Put your GetXAPI key in the `.env` file in the project
folder, on a line like this (the key is the long text GetXAPI shows you):

```
GETXAPI_KEY=your-key-here
```

**1. See the top 10 tweets.** Name the words, tickers or phrases:

```bash
./run x search '$RKLB' "Rocket Lab" --days 7
```

(Keep the single quotes around `$RKLB`, or the terminal swallows the `$`.)

It prints the 10 tweets from the last 7 days that people engaged with most
(likes, retweets, replies), each with its best replies, and ends with a line
saying how many tweets it read, how many were really about your words, and how
many paid requests that took. Nothing in the real data changes: it goes into a
**throwaway** local file (`data/local-x.db`).

Change what it reads:

- **When:** `--days 30`, or `--since 2026-01-01 --until 2026-03-31`.
- **Who:** `--from account1,account2` — only (or also) what particular
  accounts wrote. With no words, it takes everything they wrote.
- **Less noise:** `--min-likes 10` skips tweets almost nobody liked.
- **Every tweet, not just the top ones:** `--sort latest --max 1000`
  (newest first, up to 1,000 — that's about 50 requests, $0.05).

`⚠️ partial` means it stopped before reading everything you asked for — it
says why: it reached the `--max` cap, or the provider refused (for example,
"Insufficient credits": top up your GetXAPI account).

**2. Save it to a file for analysis:**

```bash
./run x export rklb --top 10 --out rklb.md
```

(`rklb` is the name the search stored it under — the line of step 1 that
starts "Stored as topic" says what to type.)

**3. Keep following it (optional).** This costs a few cents a day per topic:

```bash
./run x add rklb --terms '$RKLB,Rocket Lab' --min-likes 5 --follow
```

That edits `config/x_topics.yaml`. Commit that file, and from the next morning
the daily robot collects the topic into the real `data/x.db`.

**No terminal?** On GitHub: **Actions** → **X — Pull a Topic** → **Run
workflow**. Leave *save* unticked to just look; the result is a download on the
run's page.

More in [docs/specs/x-topics-v1.md](../specs/x-topics-v1.md).

---

## Follow a Substack newsletter *(an edit)*

Every day the robots search Substack for each stock and show what they find on
its **Ticker Detail** page, under **What Substack is saying**. That already
covers newsletters you've never heard of. To make sure a writer you trust is
**never missed**, add them to your followed list. Their posts get a ⭐.

**1. Find the newsletter's handle.** In a terminal, inside the project folder:

```bash
./run substack find "doomberg"
```

You'll see something like:

```
Substack writers matching "doomberg":

  handle: doomberg                     Doomberg — Doomberg
          Energy, finance, and the economy-at-large.
```

The handle is also the part after `@` in the writer's profile address,
`substack.com/@doomberg`.

**2. Add it** to `config/substack_publications.yaml`. Replace
`publications: []` with a list, one handle per line:

```yaml
publications:
  - handle: doomberg
    note: "Energy & macro"     # optional, just for you
```

**3. Commit and push** the file. The next daily run (2:40am US Eastern) reads
the newsletter's recent posts and links each one to every stock it mentions.

Paid posts show 🔒 and only Substack's free preview: the project has no
subscriptions and doesn't get around paywalls.

To see what Substack says about one stock right now, without waiting:
`./run substack RKLB`. It writes to a throwaway file
(`data/local-substack.db`), never the real data.

---

## Add a note, catalyst, or red flag for a stock *(an edit)*

Open [`config/manual_notes.yaml`](../../config/manual_notes.yaml):

```yaml
RKLB:
  catalyst: "Neutron first launch expected Q3"
  red_flag: null
```

Both fields are optional — use `null` for the one you have nothing to say
about. Notes appear on the Ticker Detail page. Loaded on the next refresh.

---

## Record a deal or contract *(an edit)*

[`config/deal_log.yaml`](../../config/deal_log.yaml) feeds the "Capital Flows"
column on the Sector Heat page. Required: `date`, `sector`, `summary`.

```yaml
  - date: 2026-08-19
    sector: nuclear
    summary: "Utility signs 500MW SMR supply agreement"
    amount_usd: 1200000000     # or null if not disclosed
    deal_type: contract_award
    primary_ticker: SMR
    source_url: "https://…"
```

`sector` must exactly match a theme key from `themes.yaml` (`nuclear`,
`quantum`, `drones_defense`, …). Valid `deal_type` values are listed in the
comments at the top of the file.

---

## Add a whole new theme *(an edit)*

Add a block to `config/themes.yaml`, matching the shape of the existing ones:

```yaml
  my_new_theme:
    display_name: "Human-Readable Name"
    description: "One line on why this theme exists"
    stage: "early"           # early | early-mid | mid | mid-late
    speculative: true        # true = could go to zero
    tickers: [AAA, BBB]
```

Then also add the theme to [`config/etf_mapping.yaml`](../../config/etf_mapping.yaml)
if there's an ETF that represents it — otherwise its money-flow column shows
"n/a", which is fine and already happens for Photonics.

---

## Change when the automated refresh runs *(an edit)*

In [`.github/workflows/daily_refresh.yml`](../../.github/workflows/daily_refresh.yml):

```yaml
  schedule:
    - cron: "0 13 * * 1-5"   # 9am ET
```

Times are **UTC**. Use [crontab.guru](https://crontab.guru) to check any
expression before committing it. Remember US Eastern shifts by an hour with
daylight saving; UTC does not.

---

## Run the data refresh yourself *(a command)*

Normally you never need to — GitHub does it four times a day. If you want to
test a change to the job:

```bash
./run refresh
```

This copies the production database to `data/local-test.db` and writes
**there**, leaving the real file alone. It calls live websites and takes several
minutes. `data/local-test.db` is git-ignored.

To force a refresh in production instead: GitHub → **Actions** → *Daily Refresh*
→ **Run workflow**.

---

## Read what YouTube is saying about a stock *(a command)*

```bash
./run digest RKLB
```

This finds recent YouTube videos about the stock, reads their subtitles, and
prints a short thread of what commentators said — with each point marked **NEW**,
**DEVELOPING** or **KNOWN**, and a link that jumps to the exact second of video
it came from.

"New" is compared against digests you ran before, so the first run for a stock
marks everything new and the second one starts being useful.

If you already trust a particular YouTube channel, name it instead of searching:

```bash
./run digest RKLB --channel "@spaceinvesting"
```

Every digest is saved. To re-read them without paying for the AI again:

```bash
./run threads --ticker RKLB      # list them
./run threads --show 4f2a91c0d3b7   # print one
```

This needs two API keys in `.env` (`YOUTUBE_API_KEY` and `ANTHROPIC_API_KEY` —
see *Add an API key* below), makes AI calls that cost a small amount of money,
and takes a minute or two. Nothing it prints is investment advice.

---

## Change how something looks on a page *(a code change)*

Find the page in `pages/` — the filename matches the sidebar entry. Streamlit
pages read top to bottom like a recipe, so the order of the code is the order of
the screen.

While editing, run `./run dashboard` and leave it open: saving the file reloads
the page automatically.

> The project's own non-negotiable rule: **always open the page locally before
> merging a UI change.** Passing tests are not evidence that a screen looks
> right.

---

## Change how a number is calculated *(a code change)*

1. `src/casino_dashboard/signals/computers.py` — the maths for one stock.
2. `src/casino_dashboard/signals/orchestrator.py` — runs it across all stocks.
3. `src/casino_dashboard/signals/sector_aggregator.py` — rolls stocks up to
   themes.
4. Add or update a test in `tests/`, then `./run test`.

Old values already in the database aren't retroactively recalculated — the next
refresh writes new ones.

---

## Run the checks before you commit *(a command)*

```bash
./run test
```

**17 failures are expected** — they predate you. See
[`tests/README.md`](../../tests/README.md) for the list. What matters is that
the number doesn't go *up*.

---

## Look inside the database *(a command)*

```bash
sqlite3 data/snapshots.db ".tables"
sqlite3 data/snapshots.db "SELECT * FROM signals LIMIT 5;"
```

`sqlite3` ships with macOS. For clicking around instead of typing SQL, use the
free [DB Browser for SQLite](https://sqlitebrowser.org/).

Reading is completely safe. Don't write.

---

## Turn on the daily Reddit brief *(a one-time setup)*

Each stock's **Ticker Detail** page has a **What Reddit is saying** section:
a short summary of the day's Reddit chatter and a list of specific points
people raised (a contract, a product launch, a thesis, a risk), each with a
link to the post it came from. It's written every day by an AI. Pick
**one** of the options below.

**Option A: Claude on your own computer (recommended if you pay for Claude
Pro or Max and use Claude Code on a Mac or Linux computer).** It uses your plan's
normal usage allowance, the same one you use in the Claude app. There's no
separate bill and nothing to paste into GitHub. In a terminal, inside the
project folder, run:

```bash
./run reddit-brief install
```

It checks everything it needs, one item at a time, and tells you how to fix
anything missing: git, Python, Claude Code, that Claude Code is signed in, and
that your computer can push to GitHub. Fix an item, press Enter, and it checks
again. When everything is ticked it prints **All set.** and offers to write the
first brief straight away.

From then on, whenever the computer is on, it checks every hour. Once a day,
after GitHub has collected new Reddit posts, it writes the brief and publishes
it. If the computer was off, it catches up the next time it's on.

- `./run reddit-brief status` — is it scheduled, and what happened last time?
- `./run reddit-brief uninstall` — stop it.

**Want a brief for one stock right now?** Name it:

```bash
./run reddit-brief RKLB
```

Your computer fetches that stock's Reddit posts from the last 7 days, Claude
reads them, and the brief is printed in the terminal and published to the
dashboard. It takes about a minute. You'll see something like:

```
━━ RKLB — mixed ━━
Rocket Lab won a $515M SDA contract… tempered by a Neutron delay…

  ▲ [contract] $515M SDA Tranche 3 contract awarded to Rocket Lab
    ↳ r/RocketLab: https://reddit.com/r/RocketLab/comments/…
  ▼ [guidance] Neutron first launch delayed to Q1 2027
    ↳ r/RKLB: https://reddit.com/r/RKLB/comments/…
…
✓ Done. They show on each stock's Ticker Detail page…
```

Name several stocks at once (`./run reddit-brief RKLB ASTS`), or look further
back with `--days 14`. The first time, it runs the same checks as `install`.

If something didn't work, `./run reddit-brief status` lists the last failed
calls and, for each, the reason the Reddit archive or Claude gave.

**Option B: Claude, run by GitHub instead of your computer.** Same Claude
subscription, but the brief is written even when your computer is off.

1. On your own computer, open a terminal and run:

   ```bash
   claude setup-token
   ```

   (This needs Claude Code installed and signed in: if typing `claude` opens
   a chat, you're set.) A browser window asks you to sign in to Claude. The
   terminal then prints a long token. Copy it, and treat it like a password:
   it lets the daily job use your Claude account.
2. On GitHub, open the repository → **Settings** → **Secrets and variables**
   → **Actions** → **New repository secret**.
3. Name it `CLAUDE_CODE_OAUTH_TOKEN`, paste the token, and save.

**Option C: Google's Gemini, free.**

1. Go to [Google AI Studio](https://aistudio.google.com/apikey), sign in with
   a Google account, and press **Create API key**. Use a project with no
   billing set up, so it stays on the free tier. Copy the key.
2. On GitHub, open the repository → **Settings** → **Secrets and variables**
   → **Actions** → **New repository secret**.
3. Name it `GEMINI_API_KEY`, paste the key, and save.

If both B and C are set up, Claude is used. Use only one of A or B, not both.

That's all. The next morning's **Reddit — Daily Ingest** run writes the
brief. To see it sooner, go to **Actions → Reddit — Daily Ingest → Run
workflow** and type a couple of tickers such as `RKLB,ASTS`. When it
finishes, its **Summary** tab shows "Reddit digest — ✅ ok" and how many
insights each stock got, and which AI wrote them (for example
`claude-haiku`); the Ticker Detail page shows them within an hour.

Until a token or key is added, the page says "No Reddit digest yet".

> The brief is an AI summary of public posts. It can be wrong or miss
> things — always open the linked post before acting on anything. It is not
> investment advice.

---

## Add an API key *(an edit)*

```bash
cp .env.example .env      # first time only
```

Then open `.env`, paste the key after the `=`, save, and restart the dashboard.
Never commit that file. The full list of supported keys and what each unlocks
is in [`.env.example`](../../.env.example).

For production, the same key goes to GitHub → **Settings** → **Secrets and
variables** → **Actions**.

---

**Next:** [7. When things break →](07-when-things-break.md)
