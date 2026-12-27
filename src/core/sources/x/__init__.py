"""X (Twitter) source: pull tweets about any topic, once or daily.

    from core.sources.x import Topic, pull_once, run_daily

    topic = Topic(name="carbon-composites", terms=["carbon fiber", "carbon composite"],
                  min_likes=5)
    pull_once(topic, after=datetime.now(timezone.utc) - timedelta(days=30))

Modules:
    client     search X through a paid reseller (GetXAPI or twitterapi.io)
    topics     Topic, its X search queries, and config/x_topics.yaml
    pull       search for a topic, match tweets → ContentItems, fetch replies (no storage)
    ingest     store pulls in x.db: pull_once (research), run_daily (follow)
    store      the x.db schema and queries
    export     a topic's top tweets + replies as Markdown/JSON, for analysis
    __main__   the command line (`./run x …`)

Stands alone: imports nothing from the dashboard. Needs GETXAPI_KEY (or
TWITTERAPI_IO_KEY). See docs/specs/x-topics-v1.md.
"""
from core.sources.x.client import SearchResult, XClient
from core.sources.x.ingest import DailyReport, IngestConfig, PullReport, pull_once, run_daily
from core.sources.x.pull import PullConfig, TopicResult, fetch_replies, pull_topic
from core.sources.x.topics import Topic, load_topics, stock_topic

__all__ = [
    "DailyReport", "IngestConfig", "PullConfig", "PullReport", "SearchResult", "Topic",
    "TopicResult", "XClient", "fetch_replies", "load_topics", "pull_once", "pull_topic",
    "run_daily", "stock_topic",
]
