"""Pulling topics: how subreddits are read, shared, matched and reported."""
from datetime import timedelta

from core.sources.reddit.pull import PullConfig, pull_topic, pull_topics, rank, to_item
from core.sources.reddit.topics import Topic, stock_topic

from .reddit_fakes import NOW, FakeArchive, comment, post


def _window(days=7):
    return NOW - timedelta(days=days), NOW


def test_to_item_maps_an_archive_post():
    raw = post("a1", "RKLB", "Neutron update", "[removed]", score=40, comments=12)
    raw.update(link_flair_text="News", is_self=False, url="https://example.com/x")
    item = to_item(raw)
    assert item.source == "reddit" and item.item_id == "a1" and item.community == "RKLB"
    assert item.text == "" and item.score == 40 and item.comment_count == 12
    assert item.url == "https://reddit.com/r/RKLB/comments/a1/x/"
    assert item.extra == {"link_flair_text": "News", "link_url": "https://example.com/x"}
    assert to_item({"subreddit": "x"}) is None


def test_own_subreddit_keeps_every_post_search_subreddit_only_matches():
    fake = FakeArchive([
        post("o1", "RKLB", "launch thread"),
        post("s1", "stocks", "Neutron uses carbon fiber"),
        post("s2", "stocks", "rates and the Fed"),
        post("s3", "stocks", "carbonfiber is not a whole-word hit"),
    ])
    topic = Topic(name="t", terms=["carbon fiber", "Neutron"], own_subreddits=["RKLB"],
                  search_subreddits=["stocks"])
    res = pull_topic(topic, *_window(), fake)
    got = {m.item.item_id: (m.via, m.matched) for m in res.matches}
    assert got == {"o1": ("subreddit", "RKLB"), "s1": ("search", "carbon fiber, Neutron")}
    assert res.status == "ok"
    assert [(r.label, r.role, r.method) for r in res.reads] == [
        ("r/RKLB", "own", "listing"), ("r/stocks", "search", "listing")]


def test_a_subreddit_shared_by_many_topics_is_listed_once():
    fake = FakeArchive([post("a", "stocks", "RKLB and ASTS both up"),
                        post("b", "stocks", "ASTS only")])
    topics = [stock_topic(t, [t], [], ["stocks"]) for t in ("RKLB", "ASTS", "IONQ")]
    results = pull_topics([(t, *_window()) for t in topics], fake)
    assert [c["subreddit"] for c in fake.log] == ["stocks"]       # one read, three topics
    assert [len(r.matches) for r in results] == [1, 2, 0]


def test_a_search_subreddit_is_listed_in_full_and_matched_here():
    # The archive's text search times out too often to use: every subreddit is
    # listed, however long the window, and the terms matched locally.
    busy = [post(f"b{i}", "stocks", "noise", hours_ago=1 + i) for i in range(100)]
    busy.append(post("old", "stocks", "Neutron is carbon fiber", hours_ago=24 * 200))
    fake = FakeArchive(busy)
    topic = Topic(name="t", terms=["Neutron"], search_subreddits=["stocks"])
    res = pull_topic(topic, NOW - timedelta(days=365), NOW, fake)
    assert [m.item.item_id for m in res.matches] == ["old"]
    assert res.reads[0].posts_read == 101 and res.reads[0].complete
    fake.refuse_listing.add("stocks")
    res = pull_topic(topic, NOW - timedelta(days=365), NOW, fake)
    assert res.status == "failed" and "could not be read" in res.notes[0]


def test_an_unreadable_subreddit_is_reported_and_the_rest_still_pulled():
    fake = FakeArchive([post("a", "RKLB", "hello"), post("b", "stocks", "RKLB up")])
    fake.refuse_listing.add("rklb")
    topic = stock_topic("RKLB", ["RKLB"], ["RKLB"], ["stocks"])
    res = pull_topic(topic, *_window(), fake)
    assert [m.item.item_id for m in res.matches] == ["b"]
    assert res.status == "partial"
    assert res.reads[0].failed and "could not be read" in res.notes[0]


def test_a_capped_listing_is_partial_with_the_reason():
    fake = FakeArchive([post(f"p{i}", "RKLB", "x", hours_ago=i + 1) for i in range(150)])
    topic = Topic(name="t", own_subreddits=["RKLB"])
    res = pull_topic(topic, *_window(), fake, PullConfig(max_scan=100))
    assert len(res.matches) == 100 and res.status == "partial"
    assert "100-post cap" in res.notes[0]


def test_rank_orders_by_score_comments_or_date():
    items = [to_item(post("a", "x", score=5, comments=50, hours_ago=1)),
             to_item(post("b", "x", score=90, comments=1, hours_ago=9)),
             to_item(post("c", "x", score=5, comments=2, hours_ago=5))]
    assert [i.item_id for i in rank(items, "top")] == ["b", "a", "c"]
    assert [i.item_id for i in rank(items, "comments")] == ["a", "c", "b"]
    assert [i.item_id for i in rank(items, "new")] == ["a", "c", "b"]


# --- users, comments, recovery ------------------------------------------------------

def test_a_users_posts_and_comments_count_wherever_they_are():
    fake = FakeArchive(
        [post("u1", "stocks", "my thoughts on rates", author="analyst"),
         post("u2", "RKLB", "Neutron carbon fiber tanks", author="analyst"),
         post("x1", "RKLB", "someone else", author="other")],
        loose_comments=[comment("c1", "zz", "buying more", author="analyst", sub="wallstreetbets",
                                link_title="Daily thread")])
    everything = Topic(name="t", users=["u/analyst"])
    res = pull_topic(everything, *_window(), fake)
    assert {m.item.item_id: m.via for m in res.matches} == {"u1": "user", "u2": "user"}
    assert [(m.item.item_id, m.matched) for m in res.comment_matches] == [("c1", "u/analyst")]
    assert res.comment_matches[0].item.extra == {"post_id": "zz", "post_title": "Daily thread"}
    assert [r.label for r in res.reads] == ["u/analyst"] and res.status == "ok"
    # With terms, only what mentions one.
    on_topic = Topic(name="t", users=["analyst"], terms=["carbon fiber"])
    res = pull_topic(on_topic, *_window(), fake)
    assert [m.item.item_id for m in res.matches] == ["u2"]
    assert res.matches[0].matched == "u/analyst: carbon fiber" and not res.comment_matches


def test_a_listing_cut_short_gets_a_slower_second_pass():
    fake = FakeArchive([post(f"p{i}", "RKLB", "launch", hours_ago=1 + i) for i in range(10)])
    fake.cut_short.add("rklb")
    topic = Topic(name="t", own_subreddits=["RKLB"])
    res = pull_topic(topic, *_window(), fake)
    assert len(res.matches) == 10 and res.status == "ok"
    no_recovery = PullConfig(recovery_delays=())
    cut = FakeArchive(fake.data)
    cut.cut_short.add("rklb")
    res = pull_topic(topic, *_window(), cut, no_recovery)
    assert len(res.matches) == 5 and res.status == "partial"
    assert "read back to" in res.notes[0]
