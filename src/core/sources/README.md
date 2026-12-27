# `core/sources/` — the ingestion layer

Pull content about **any topic** (a stock, a product, a technology, a person)
from a social source, store it, and hand it on in one normalized shape for
analysis. One package per source. Each stands alone: it knows nothing about
the dashboard, and the dashboard adapts to it.

| File / folder | What it is |
|---|---|
| `models.py` | `ContentItem`: one post or comment from any source (source, id, kind, url, author, title, text, time, community, score, comment count, parent) |
| `text.py` | Term matching shared by sources: whole-word, case-insensitive, except all-capitals terms (tickers), which must stay capitals; tickers that are everyday words (ON, PATH) only count as `$ON` or with the company name |
| `error_log.py` | Why outside calls failed: each refused or failed call with the service's own reason, grouped into run reports, optionally appended to `REDDIT_ERROR_LOG` |
| [`reddit/`](reddit/README.md) | Reddit, via the Arctic Shift archive: pull a topic once or daily, find its subreddits, export top posts + comments |
| [`x/`](x/README.md) | X (Twitter), via a paid reseller (GetXAPI / twitterapi.io): search all of X for a topic or follow accounts, once or daily, export top tweets + replies |

Next to move here, one at a time: YouTube, Substack.

Design: [docs/specs/reddit-topics-v2.md](../../../docs/specs/reddit-topics-v2.md),
[docs/specs/x-topics-v1.md](../../../docs/specs/x-topics-v1.md).
