"""Reddit source: pull posts and comments about any topic, once or daily.

    from core.sources.reddit import Topic, find_subreddits, pull_once, run_daily

    topic = Topic(name="carbon-composites", terms=["carbon fiber", "carbon composite"],
                  search_subreddits=["Composites", "CarbonFiber", "RKLB"])
    pull_once(topic, after=datetime.now(timezone.utc) - timedelta(days=365))

Modules:
    archive    the Arctic Shift archive client (retries, honest partial reads)
    topics     Topic, and config/reddit_topics.yaml
    pull       read subreddits for topics, match posts → ContentItems (no storage)
    ingest     store pulls in reddit.db: pull_once (research), run_daily (follow)
    store      the reddit.db schema and queries
    export     a topic's top posts + comments as Markdown/JSON, for analysis
    discover   find the subreddits where any topic is discussed
    __main__   the command line (`./run reddit …`)

Stands alone: imports nothing from the dashboard and needs no API key.
See docs/specs/reddit-topics-v2.md.
"""
from core.sources.reddit.archive import ArchiveClient
from core.sources.reddit.discover import FindConfig, FindResult, find_subreddits
from core.sources.reddit.ingest import DailyReport, IngestConfig, PullReport, pull_once, run_daily
from core.sources.reddit.pull import PullConfig, TopicResult, pull_topic, pull_topics
from core.sources.reddit.topics import Topic, load_topics, stock_topic

__all__ = [
    "ArchiveClient", "DailyReport", "FindConfig", "FindResult", "IngestConfig", "PullConfig",
    "PullReport", "Topic", "TopicResult", "find_subreddits", "load_topics", "pull_once",
    "pull_topic", "pull_topics", "run_daily", "stock_topic",
]
