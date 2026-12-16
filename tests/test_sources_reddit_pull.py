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
    assert [(r.label, r.method) for r in res.reads] == [
        ("r/RKLB", "listing"), ("r/stocks", "listing"),
        ("r/RKLB comments", "search"), ("r/stocks comments", "search")]


def test_a_subreddit_shared_by_many_topics_is_listed_once():
    fake = FakeArchive([post("a", "stocks", "RKLB and ASTS both up"),
                        post("b", "stocks", "ASTS only")])
    topics = [stock_topic(t, [t], [], ["stocks"]) for t in ("RKLB", "ASTS", "IONQ")]
    results = pull_topics([(t, *_window()) for t in topics], fake)
    listings = [c for c in fake.log if c["subreddit"] == "stocks" and not c["query"]
                and c["max_items"] > 100]
    assert len(listings) == 1
    assert [len(r.matches) for r in results] == [1, 2, 0]


def test_a_busy_search_subreddit_is_searched_not_listed():
    # 100 posts in the last ~4 days means a 365-day window would need ~9,000.
    busy = [post(f"b{i}", "stocks", "noise", hours_ago=1 + i) for i in range(100)]
    busy.append(post("old", "stocks", "Neutron is carbon fiber", hours_ago=24 * 200))
    fake = FakeArchive(busy)
    topic = Topic(name="t", terms=["Neutron"], search_subreddits=["stocks"])
    res = pull_topic(topic, NOW - timedelta(days=365), NOW, fake, PullConfig(max_scan=3000))
    assert [m.item.item_id for m in res.matches] == ["old"]
    assert res.reads[0].method == "search" and res.reads[0].complete
    assert any(c["query"] == "Neutron" for c in fake.log)


def test_refused_search_slices_fall_back_to_listing_and_say_so_when_it_runs_out():
    busy = [post(f"b{i}", "stocks", "Neutron chatter", hours_ago=1 + i) for i in range(100)]
    fake = FakeArchive(busy)
    fake.refuse_search.add("stocks")
    topic = Topic(name="t", terms=["Neutron"], search_subreddits=["stocks"])
    res = pull_topic(topic, NOW - timedelta(days=90), NOW, fake,
                     PullConfig(max_scan=150, search_chunk_days=30))
    read = res.reads[0]
    assert read.method == "mixed"
    assert len(res.matches) == 100                # the listing found what search could not
    assert res.status == "ok"
    fake2 = FakeArchive(busy)
    fake2.refuse_search.add("stocks")
    fake2.refuse_listing.add("stocks")
    posts_only = topic.model_copy(update={"match_comments": False})
    res2 = pull_topic(posts_only, NOW - timedelta(days=90), NOW, fake2,
                      PullConfig(max_scan=150, search_chunk_days=30))
    assert res2.status == "failed" and "could not be read" in res2.notes[0]


def test_search_gives_up_on_a_subreddit_the_archive_cannot_search():
    busy = [post(f"b{i}", "stocks", "noise", hours_ago=1 + i) for i in range(100)]
    fake = FakeArchive(busy)
    fake.refuse_search.add("stocks")
    topic = Topic(name="t", terms=["Neutron", "Electron"], search_subreddits=["stocks"])
    pull_topic(topic, NOW - timedelta(days=365), NOW, fake,
               PullConfig(max_scan=3000, search_chunk_days=30, search_give_up=3))
    searches = [c for c in fake.log if c.get("query")]
    assert len(searches) == 3                      # one term per slice, three slices, then stop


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


def test_comments_that_mention_a_term_are_found_in_the_topics_subreddits():
    fake = FakeArchive(
        [post("p", "RKLB", "Daily discussion")],
        loose_comments=[
            comment("k1", "p", "Neutron's carbon fiber tanks look great", score=40, sub="RKLB"),
            comment("k2", "p", "nothing to see", sub="RKLB"),
            comment("k3", "q", "carbonfiber is not a whole word", sub="RKLB"),
            comment("k4", "r", "carbon fiber on a bike", sub="cycling"),       # not a topic sub
            comment("k5", "s", "old carbon fiber talk", sub="RKLB", hours_ago=24 * 100),
        ])
    topic = Topic(name="t", terms=["carbon fiber"], own_subreddits=["RKLB"])
    res = pull_topic(topic, *_window(), fake)
    assert [m.item.item_id for m in res.matches] == ["p"]                   # own: every post
    assert [(m.item.item_id, m.via, m.matched) for m in res.comment_matches] == [
        ("k1", "search", "carbon fiber")]                                    # but not every comment
    assert any(c.get("comments") and c["body"] == "carbon fiber" for c in fake.log)
    off = topic.model_copy(update={"match_comments": False})
    res = pull_topic(off, *_window(), fake)
    assert not res.comment_matches and all(r.role != "comments" for r in res.reads)


def test_a_failed_comment_search_is_reported_and_the_posts_still_count():
    fake = FakeArchive([post("s1", "stocks", "Neutron news")])
    fake.refuse_comment_search.add("stocks")
    topic = Topic(name="t", terms=["Neutron"], search_subreddits=["stocks"])
    res = pull_topic(topic, *_window(), fake)
    assert [m.item.item_id for m in res.matches] == ["s1"]
    assert res.status == "partial"
    assert res.notes == [("r/stocks comments: comment search failed for 1 of 1 slices "
                          f"('Neutron' {NOW - timedelta(days=7):%Y-%m-%d}–{NOW:%Y-%m-%d})")]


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


def test_a_comment_search_that_times_out_is_halved_until_it_reads():
    # A busy subreddit: the archive only finishes comment searches of ≤ 4 days.
    found = [comment(f"m{i}", f"t{i}", "Neutron update", sub="RKLB", hours_ago=24 * i + 3)
             for i in range(14)]
    fake = FakeArchive(loose_comments=found)
    fake.comment_span_days = 4
    topic = Topic(name="t", terms=["Neutron"], search_subreddits=["RKLB"])
    res = pull_topic(topic, NOW - timedelta(days=14), NOW, fake)
    assert len(res.comment_matches) == 14 and res.status == "ok"
    searches = [e for e in fake.log if e.get("comments")]
    assert max(e["before"] - e["after"] for e in searches) == timedelta(days=14)
    assert all(e["before"] - e["after"] <= timedelta(days=14) for e in searches)


def test_halving_stops_at_its_budget_and_names_what_it_could_not_read():
    fake = FakeArchive(loose_comments=[comment("m", "t", "Neutron", sub="RKLB", hours_ago=24 * 25)])
    fake.refuse_comment_search.add("rklb")
    topic = Topic(name="t", terms=["Neutron"], search_subreddits=["RKLB"])
    cfg = PullConfig(recovery_delays=())
    res = pull_topic(topic, NOW - timedelta(days=30), NOW, fake, cfg)
    searches = [e for e in fake.log if e.get("comments")]
    assert len(searches) == 1 + cfg.comment_split_reads       # the whole slice, then its budget of halves
    assert res.status == "partial" and res.comment_matches == []
    assert f"{NOW - timedelta(days=30):%Y-%m-%d}–{NOW:%Y-%m-%d}" in res.notes[-1]
