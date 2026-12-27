"""X pulls: matching, storing, replies, the daily window, trimming, exports —
against FakeX and a temporary x.db."""
from datetime import timedelta

from core.sources.x import export as export_mod
from core.sources.x import store
from core.sources.x.ingest import IngestConfig, pull_once, run_daily
from core.sources.x.pull import PullConfig, fetch_replies, pull_topic, rank, to_item
from core.sources.x.topics import Topic
from tests.x_fakes import NOW, FakeX, tweet

CARBON = Topic(name="carbon", terms=["carbon fiber"])


def _thread() -> tuple[dict, list[dict]]:
    root = tweet("Carbon fiber is why Neutron is light", author="pete", likes=500,
                 retweets=40, replies=3, hours_ago=20)
    tid = root["id"]
    replies = [tweet(f"reply {i}", author=f"r{i}", likes=i * 10, hours_ago=19 - i,
                     reply_to=tid, conversation=tid) for i in range(3)]
    return root, replies


def test_to_item_reads_a_provider_tweet() -> None:
    root, replies = _thread()
    item = to_item(root)
    assert item.source == "x" and item.kind == "post" and item.author == "pete"
    assert item.score == 500 and item.comment_count == 3 and item.extra["retweets"] == 40
    assert item.url.endswith(root["id"]) and item.extra["author_name"] == "Pete"
    r = to_item(replies[0])
    assert r.kind == "comment" and r.parent_id == root["id"]
    assert r.extra["conversation_id"] == root["id"]
    assert to_item({"text": "no id"}) is None


def test_rank_weighs_retweets_and_replies() -> None:
    a = to_item(tweet("a", likes=10, retweets=10))
    b = to_item(tweet("b", likes=25))
    assert [i.text for i in rank([b, a])] == ["a", "b"]
    assert [i.text for i in rank([a, b], "likes")] == ["b", "a"]


def test_pull_keeps_only_tweets_that_really_mention_a_term() -> None:
    fake = FakeX([tweet("Carbon fiber layups"), tweet("carbon fibre is spelled differently"),
                  tweet("link only https://x.co/carbon-fiber")])
    res = pull_topic(CARBON, NOW - timedelta(days=1), NOW, fake, PullConfig())
    assert [m.item.text for m in res.matches] == ["Carbon fiber layups"]
    [read] = res.reads
    assert read.read == 3 and read.kept == 1 and read.complete and res.status == "ok"


def test_a_capped_latest_read_is_partial_but_a_capped_top_read_is_not() -> None:
    fake = FakeX([tweet(f"carbon fiber {i}", hours_ago=i) for i in range(1, 30)])
    latest = pull_topic(CARBON, NOW - timedelta(days=2), NOW, fake, PullConfig(max_items=20))
    assert latest.status == "partial" and "cap of 20" in latest.notes[0]
    top = pull_topic(CARBON, NOW - timedelta(days=2), NOW, fake,
                     PullConfig(sort="top", max_items=20))
    assert top.status == "ok" and len(top.matches) == 20


def test_a_failed_search_is_reported_not_hidden() -> None:
    fake = FakeX([tweet("carbon fiber")])
    fake.fail["carbon"] = "Insufficient credits"
    res = pull_topic(CARBON, NOW - timedelta(days=1), NOW, fake, PullConfig())
    assert res.status == "failed" and "Insufficient credits" in res.notes[0]


def test_fetch_replies_reads_the_conversation_best_first() -> None:
    root, replies = _thread()
    fake = FakeX([root, *replies])
    got, error = fetch_replies(fake, to_item(root), keep=2, now=NOW)
    assert error == "" and [r.text for r in got] == ["reply 2", "reply 1"]
    assert fake.log[0]["query"] == f"conversation_id:{root['id']}"
    quiet = to_item(tweet("no replies"))
    assert fetch_replies(fake, quiet, now=NOW) == ([], "")


def test_pull_once_stores_tweets_links_replies_and_cost(tmp_path) -> None:
    db = tmp_path / "x.db"
    root, replies = _thread()
    fake = FakeX([root, *replies, tweet("carbon fiber, quietly", likes=1)])
    rep = pull_once(CARBON, NOW - timedelta(days=2), NOW, client=fake, db_path=db, now=NOW)
    assert rep.status == "ok" and rep.sort == "top" and rep.provider == "getxapi"
    assert rep.tweets_matched == 2 and rep.tweets_new == 2 and rep.replies_saved == 3
    assert rep.requests == fake.calls > 0
    conn = store.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM tweets").fetchone()[0] == 5
    pull = conn.execute("SELECT * FROM topic_pulls").fetchone()
    assert pull["mode"] == "once" and pull["requests"] == rep.requests
    exp = export_mod.build(conn, "carbon", top=1, replies=2)
    assert exp.tweets_total == 2 and exp.tweets[0].tweet.author == "pete"
    assert [r.text for r in exp.tweets[0].replies] == ["reply 2", "reply 1"]
    md = export_mod.to_markdown(exp)
    assert "Not investment advice" in md and "♥ 500" in md and "@r2" in md
    # Pulling again updates, it doesn't duplicate; fresh replies aren't refetched.
    root["likeCount"] = 900
    rep2 = pull_once(CARBON, NOW - timedelta(days=2), NOW, client=fake, db_path=db, now=NOW)
    assert rep2.tweets_new == 0 and rep2.tweets_updated == 2 and rep2.replies_saved == 0
    assert conn.execute("SELECT likes FROM tweets WHERE tweet_id=?",
                        (root["id"],)).fetchone()[0] == 900
    conn.close()


def test_failed_replies_make_the_pull_partial(tmp_path) -> None:
    root, replies = _thread()
    fake = FakeX([root, *replies])
    fake.fail["conversation_id"] = "Too many requests"
    rep = pull_once(CARBON, NOW - timedelta(days=2), NOW, client=fake,
                    db_path=tmp_path / "x.db", now=NOW)
    assert rep.status == "partial" and rep.tweets_matched == 1
    assert any("Too many requests" in n for n in rep.notes)


def test_an_account_link_wins_over_a_search_link(tmp_path) -> None:
    topic = Topic(name="n", terms=["neutron"], accounts=["pete"])
    fake = FakeX([tweet("Neutron static fire", author="pete")])
    pull_once(topic, NOW - timedelta(days=1), NOW, client=fake, db_path=tmp_path / "x.db",
              now=NOW, reply_posts=0)
    conn = store.connect(tmp_path / "x.db")
    row = conn.execute("SELECT via, matched FROM item_topics").fetchone()
    assert (row["via"], row["matched"]) == ("account", "@pete: neutron")
    conn.close()


def test_daily_reads_from_the_last_pull_newest_first(tmp_path) -> None:
    db = tmp_path / "x.db"
    topic = Topic(name="carbon", terms=["carbon fiber"], follow=True, first_days=3)
    fake = FakeX([tweet("carbon fiber news", hours_ago=30, likes=2)])
    rep = run_daily([topic], client=fake, db_path=db, now=NOW)
    assert rep.status == "ok" and rep.tweets_new == 1
    first = fake.log[0]
    assert first["sort"] == "latest" and first["after"] == NOW - timedelta(days=3)
    later = NOW + timedelta(days=1)
    fake.log.clear()
    run_daily([topic], client=fake, db_path=db, now=later)
    assert fake.log[0]["after"] == NOW - timedelta(days=1)     # last pull minus a day's overlap
    conn = store.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM runs WHERE status='ok'").fetchone()[0] == 2
    conn.close()


def test_daily_trims_quiet_tweets_and_unkept_topics(tmp_path) -> None:
    db = tmp_path / "x.db"
    cfg = IngestConfig(keep_days=10, quiet_days=3, daily_reply_posts=0)
    kept = Topic(name="kept", terms=["alpha"], first_days=30)
    passing = Topic(name="passing", terms=["beta"], keep=False, first_days=30)
    fake = FakeX([tweet("alpha old but liked", hours_ago=24 * 20, likes=5),
                  tweet("alpha quiet", hours_ago=24 * 5),
                  tweet("beta old", hours_ago=24 * 20, likes=5),
                  tweet("beta recent", hours_ago=24, likes=5)])
    rep = run_daily([kept, passing], client=fake, db_path=db, now=NOW, cfg=cfg)
    assert rep.pruned == 2
    conn = store.connect(db)
    left = {r[0] for r in conn.execute("SELECT text FROM tweets")}
    assert left == {"alpha old but liked", "beta recent"}
    assert conn.execute("SELECT COUNT(*) FROM item_topics").fetchone()[0] == 2
    conn.close()


def test_one_failing_topic_leaves_the_run_partial(tmp_path) -> None:
    fake = FakeX([tweet("alpha"), tweet("beta")])
    fake.fail["beta"] = "Service Unavailable"
    rep = run_daily([Topic(name="a", terms=["alpha"]), Topic(name="b", terms=["beta"])],
                    client=fake, db_path=tmp_path / "x.db", now=NOW)
    assert rep.status == "partial" and rep.tweets_new == 1
    assert any("Service Unavailable" in e for e in rep.errors)
