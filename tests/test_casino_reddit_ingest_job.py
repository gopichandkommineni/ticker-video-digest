"""The dashboard's daily Reddit adapter: stocks become topics, the report reads well."""
from datetime import timedelta

from casino_dashboard.jobs.reddit_ingest import render, stock_topics
from core.sources.reddit.ingest import DailyReport, PullReport
from core.sources.reddit.pull import SubredditRead

from .reddit_fakes import NOW


def test_each_stock_becomes_a_topic_with_its_subreddits_and_names():
    topics = stock_topics(["RKLB", "ON"], {"RKLB": ["RKLB", "RocketLab"]}, ["stocks", "investing"],
                          {"RKLB": "Rocket Lab Corporation", "ON": "ON Semiconductor Corp"})
    rklb, on = topics
    assert rklb.name == "$RKLB" and rklb.ticker == "RKLB" and not rklb.keep
    assert rklb.own_subreddits == ["RKLB", "RocketLab"]
    assert rklb.search_subreddits == ["stocks", "investing"]
    assert "Rocket Lab" in rklb.terms
    assert on.own_subreddits == [] and on.search_subreddits == ["stocks", "investing"]
    # a common-word ticker needs a cashtag or the company name to match
    assert on.match("stocks", "I turned it on today") is None
    assert on.match("stocks", "ON Semiconductor guidance") is not None


def test_render_lists_topics_and_what_was_incomplete():
    start = NOW - timedelta(days=1)
    rep = DailyReport(run_id=3, status="partial", posts_new=4, comments_saved=9, requests=40,
                      db_bytes=2_500_000, errors=["$RKLB r/RKLB: could not be read"])
    rep.topics = [
        PullReport(topic="$RKLB", mode="daily", window_start=start, window_end=NOW, status="partial",
                   own_posts=0, search_posts=2,
                   reads=[SubredditRead(subreddit="RKLB", role="own", method="none",
                                        complete=False, failed=True)]),
        PullReport(topic="carbon", mode="daily", window_start=start, window_end=NOW, status="ok",
                   search_posts=2),
    ]
    text = "\n".join(render(rep))
    assert "⚠️ partial" in text and "**1** stocks, **1** followed topics" in text
    assert text.index("| carbon |") < text.index("| RKLB |")
    assert "| RKLB | 12-15 12:00 | 0 | 2 | ⚠️ partial |" in text
    assert "| carbon | 12-15 12:00 | — | 2 | complete |" in text
    assert "could not be read" in text and "2.5 MB" in text
