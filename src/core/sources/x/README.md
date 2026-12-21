# `core/sources/x/` — X (Twitter)

Pull tweets about **any topic** — terms searched across all of X, and/or
some accounts — once (research) or daily (follow), with the best replies to
the top tweets, into `data/x.db`. Every tweet comes out as a `ContentItem`
(`../models.py`), the same shape as Reddit's posts.

Paid: X data is bought from a reseller, GetXAPI (`GETXAPI_KEY`, ~$0.05 per
1,000 tweets) or twitterapi.io (`TWITTERAPI_IO_KEY` + `TWEET_PROVIDER=twitterapi`).

| File | What it does |
|---|---|
| `client.py` | `XClient.search()`: one X search through the provider, paged up to a cap, with retries and the provider's own reasons on failure; `tweet_time()` reads a tweet's time from its id |
| `topics.py` | `Topic` (terms, accounts, ticker, lang, min_likes, replies), the X queries it becomes, the local whole-word check, `config/x_topics.yaml` |
| `pull.py` | Search for a topic and keep what is about it; `fetch_replies`; `rank` by engagement. No database |
| `ingest.py` | `pull_once` (research, X's top tweets) and `run_daily` (follow, newest first) into x.db, with replies and trimming |
| `store.py` | The x.db schema (tweets, item_topics, topics, topic_pulls, runs) and queries |
| `export.py` | A topic's top tweets + replies as JSON or Markdown |
| `__main__.py` | The command line: `./run x search / pull / export / topics / add / follow / unfollow / remove / daily` |

Try it (needs a key in `.env`; writes `data/local-x.db`, never the real file):

```bash
./run x search '$RKLB' "Rocket Lab" --days 7
```

Imports nothing from the dashboard or `core.config`. Tests:
`tests/test_sources_x_*.py`, with `tests/x_fakes.py` standing in for X.
Design and costs: [docs/specs/x-topics-v1.md](../../../../docs/specs/x-topics-v1.md).
