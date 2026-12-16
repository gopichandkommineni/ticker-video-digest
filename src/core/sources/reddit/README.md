# `core/sources/reddit/` — Reddit, for any topic

Pull the posts and top comments about a topic from the subreddits where it is
discussed, and everything chosen users write, over any time window: **once**
(research) or **daily** (follow it). Store them in
`data/reddit.db`, then export the top posts with their comments for analysis.
Reads the Arctic Shift archive: free, no key, and reachable from CI.

| File | Does |
|---|---|
| `archive.py` | `ArchiveClient`: every Arctic Shift call, retried on its frequent timeouts, paged, counted; failures go to `error_log`. It only lists (a subreddit's or user's posts, a user's comments, a post's comments): the archive's text search is too unreliable to use |
| `topics.py` | `Topic` (terms, own subreddits, search subreddits, users, follow, keep), `stock_topic()` for `$TICKER`, and `config/reddit_topics.yaml` |
| `pull.py` | Reads subreddits and users for topics and returns the matches, saying exactly what couldn't be read. Lists every post in the window and matches terms locally; a listing cut short gets one slower second pass; a subreddit shared by several topics is read once. Stores nothing |
| `store.py` | `data/reddit.db` (or `REDDIT_DB_PATH`): posts, comments, topics, which posts (and users' comments) belong to which topic, every pull; schema migrations (now version 2); pruning |
| `ingest.py` | `pull_once()` for research, `run_daily()` for followed topics + stocks: windows, overlap, comments, pruning, the report |
| `export.py` | A topic's top posts + comments (and its users' comments, with their threads) as a `TopicExport` (JSON) or Markdown: the hand-off to analysis |
| `discover.py` | `find_subreddits()`: candidates from names, seeds and the people who post, measured and ranked. Writes nothing |
| `__main__.py` | The command line: `find`, `search`, `pull`, `export`, `topics`, `add`, `follow`, `unfollow`, `remove`, `daily`. Windows: `--days N` or `--since/--until` (UTC days) |

```bash
./run reddit find "carbon fiber" --seed RKLB
./run reddit search "carbon fiber" --in RKLB,Composites --since 2026-11-01   # top 10, printed
./run reddit pull --user some_analyst --days 30                             # one user's posts + comments
./run reddit pull --name carbon-composites --terms "carbon fiber,carbon composite" \
    --own Composites,CarbonFiber --in RKLB,aerospace --days 365 --export carbon.md
./run reddit export carbon-composites --top 10 --out carbon.md
```

`./run reddit` writes `data/local-reddit.db`, never the production file.
The daily job for the whole universe is `casino_dashboard.jobs.reddit_ingest`
(`reddit_ingest.yml`).

Tests: `tests/test_sources_reddit_*.py`, against `tests/reddit_fakes.py`
(an in-memory archive, so no network).

Design: [docs/specs/reddit-topics-v2.md](../../../../docs/specs/reddit-topics-v2.md) ·
How to: [docs/runbooks/reddit-local-runbook.md](../../../../docs/runbooks/reddit-local-runbook.md)
