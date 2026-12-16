# `core/sources/reddit/` — Reddit, for any topic

Pull the posts and top comments about a topic from the subreddits where it is
discussed: **once** (research) or **daily** (follow it). Store them in
`data/reddit.db`, then export the top posts with their comments for analysis.
Reads the Arctic Shift archive: free, no key, and reachable from CI.

| File | Does |
|---|---|
| `archive.py` | `ArchiveClient`: every Arctic Shift call, retried on its frequent timeouts, paged, counted; failures go to `error_log` |
| `topics.py` | `Topic` (terms, own subreddits, search subreddits, follow, keep), `stock_topic()` for `$TICKER`, and `config/reddit_topics.yaml` |
| `pull.py` | Reads subreddits for topics and returns the matches, saying exactly what couldn't be read. Lists where affordable, searches in monthly slices where not; a subreddit shared by several topics is read once. Stores nothing |
| `store.py` | `data/reddit.db` (or `REDDIT_DB_PATH`): posts, comments, topics, which posts belong to which topic, every pull; schema migrations; pruning |
| `ingest.py` | `pull_once()` for research, `run_daily()` for followed topics + stocks: windows, overlap, comments, pruning, the report |
| `export.py` | A topic's top posts + comments as a `TopicExport` (JSON) or Markdown: the hand-off to analysis |
| `discover.py` | `find_subreddits()`: candidates from names, seeds and the people who post, measured and ranked. Writes nothing |
| `__main__.py` | The command line: `find`, `pull`, `export`, `topics`, `add`, `follow`, `unfollow`, `remove`, `daily` |

```bash
./run reddit find "carbon fiber" --seed RKLB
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
