"""Storing pulls in reddit.db: research pulls, the daily run, migration, trimming."""
from datetime import timedelta

from core.sources.reddit import store
from core.sources.reddit.export import DISCLAIMER, build, to_markdown
from core.sources.reddit.ingest import IngestConfig, daily_window, pull_once, run_daily
from core.sources.reddit.topics import Topic, stock_topic

from .reddit_fakes import NOW, FakeArchive, comment, post

CARBON = Topic(name="carbon-composites", label="Carbon composites",
               terms=["carbon fiber", "carbon composite"],
               search_subreddits=["Composites", "RKLB"])


def _fake():
    return FakeArchive(
        [post("c1", "Composites", "Carbon fiber layup tips", score=45, comments=8, hours_ago=24 * 200),
         post("c2", "Composites", "Resin question", score=3, hours_ago=48),
         post("r1", "RKLB", "Neutron's carbon composite tanks", score=150, comments=48, hours_ago=24 * 30),
         post("r2", "RKLB", "Launch thread", score=900, comments=400, hours_ago=12)],
        comments={"r1": [comment("k1", "r1", "AFP machines are the bottleneck", score=60),
                         comment("k2", "r1", "[deleted]", score=99),
                         comment("k3", "r1", "agreed", score=2)],
                  "c1": [comment("k4", "c1", "use peel ply", score=5)]},
    )


def test_a_research_pull_stores_matches_links_them_and_fetches_top_comments(tmp_path):
    db = tmp_path / "r.db"
    rep = pull_once(CARBON, NOW - timedelta(days=365), NOW, db_path=db, client=_fake(), now=NOW)
    assert rep.status == "ok" and rep.posts_matched == 2 and rep.posts_new == 2
    assert rep.search_posts == 2 and rep.own_posts == 0
    assert rep.comments_saved == 3                       # [deleted] dropped
    conn = store.connect(db)
    assert [r["post_id"] for r in store.topic_posts(conn, "carbon-composites")] == ["r1", "c1"]
    assert [c["comment_id"] for c in store.post_comments(conn, "r1")] == ["k1", "k3"]
    t = conn.execute("SELECT * FROM topics").fetchone()
    assert t["name"] == "carbon-composites" and t["keep"] == 1
    pull = conn.execute("SELECT * FROM topic_pulls").fetchone()
    assert pull["mode"] == "once" and pull["status"] == "ok" and pull["posts_matched"] == 2
    assert conn.execute("SELECT COUNT(*) FROM post_tickers").fetchone()[0] == 0


def test_pulling_again_updates_instead_of_duplicating(tmp_path):
    db = tmp_path / "r.db"
    pull_once(CARBON, NOW - timedelta(days=365), NOW, db_path=db, client=_fake(), now=NOW)
    rep = pull_once(CARBON, NOW - timedelta(days=365), NOW, db_path=db, client=_fake(),
                    now=NOW + timedelta(hours=1))
    assert rep.posts_new == 0 and rep.posts_updated == 2


def test_export_ranks_posts_with_their_comments_and_carries_the_disclaimer(tmp_path):
    db = tmp_path / "r.db"
    pull_once(CARBON, NOW - timedelta(days=365), NOW, db_path=db, client=_fake(), now=NOW)
    conn = store.connect(db)
    exp = build(conn, "carbon-composites", top=1, comments=5)
    assert exp.posts_total == 2 and [p.post.item_id for p in exp.posts] == ["r1"]
    assert [c.text for c in exp.posts[0].comments] == ["AFP machines are the bottleneck", "agreed"]
    assert exp.spec["terms"] == ["carbon fiber", "carbon composite"]
    md = to_markdown(exp)
    assert DISCLAIMER in md and "## 1. Neutron's carbon composite tanks" in md
    assert "matched: carbon composite" in md and "▲ 60 u/c: AFP machines" in md
    recent = build(conn, "carbon-composites", since=NOW - timedelta(days=60))
    assert [p.post.item_id for p in recent.posts] == ["r1"]


def test_daily_run_links_stock_topics_for_the_digest_and_named_topics_too(tmp_path):
    db = tmp_path / "r.db"
    fake = FakeArchive([post("a", "RKLB", "launch", score=30, comments=20),
                        post("b", "stocks", "RKLB earnings beat"),
                        post("c", "stocks", "Neutron carbon fiber tanks")])
    topics = [stock_topic("RKLB", ["RKLB", "Rocket Lab"], ["RKLB"], ["stocks"]),
              Topic(name="carbon", terms=["carbon fiber"], search_subreddits=["stocks"],
                    follow=True)]
    rep = run_daily(topics, db_path=db, client=fake, now=NOW, cfg=IngestConfig())
    assert rep.status == "ok" and rep.posts_new == 3
    conn = store.connect(db)
    links = {(r["post_id"], r["ticker"], r["via"]) for r in conn.execute("SELECT * FROM post_tickers")}
    assert links == {("a", "RKLB", "subreddit"), ("b", "RKLB", "search")}
    assert {r["post_id"] for r in store.topic_posts(conn, "carbon")} == {"c"}
    assert conn.execute("SELECT COUNT(*) FROM topic_pulls WHERE mode='daily'").fetchone()[0] == 2
    run = conn.execute("SELECT * FROM runs").fetchone()
    assert run["status"] == "ok" and run["tickers"] == 2


def test_daily_windows_resume_from_the_last_pull_with_an_overlap(tmp_path):
    cfg = IngestConfig()
    conn = store.connect(tmp_path / "r.db")
    named = Topic(name="t", terms=["x"], search_subreddits=["s"], first_days=30)
    stock = stock_topic("RKLB", ["RKLB"], [], ["s"])
    assert daily_window(conn, named, NOW, cfg) == NOW - timedelta(days=30)
    assert daily_window(conn, stock, NOW, cfg) == NOW - timedelta(days=7)
    # A stock topic with no pulls yet continues from the last daily run (pre-topic history).
    store.start_run(conn, NOW - timedelta(days=9), 1, NOW - timedelta(days=2))
    conn.execute("UPDATE runs SET status='partial'")
    assert daily_window(conn, stock, NOW, cfg) == NOW - timedelta(days=5)
    store.record_pull(conn, run_id=None, topic="t", mode="once", started_at=NOW - timedelta(days=1),
                      window_start=NOW - timedelta(days=365), window_end=NOW - timedelta(days=1),
                      status="ok", posts_matched=1, posts_new=1, comments_saved=0, notes=[])
    assert daily_window(conn, named, NOW, cfg) == NOW - timedelta(days=4)
    store.record_pull(conn, run_id=None, topic="t", mode="daily", started_at=NOW - timedelta(days=40),
                      window_start=NOW, window_end=NOW, status="ok", posts_matched=0, posts_new=0,
                      comments_saved=0, notes=[])
    assert daily_window(conn, named, NOW, cfg) == NOW - timedelta(days=14)   # capped
    assert daily_window(conn, named, NOW, cfg, window_days=2) == NOW - timedelta(days=2)


def test_a_partial_read_makes_the_run_partial_and_says_why(tmp_path):
    fake = FakeArchive([post("b", "stocks", "RKLB up")])
    fake.refuse_listing.add("rklb")
    rep = run_daily([stock_topic("RKLB", ["RKLB"], ["RKLB"], ["stocks"])],
                    db_path=tmp_path / "r.db", client=fake, now=NOW)
    assert rep.status == "partial" and rep.posts_new == 1
    assert any("r/RKLB: could not be read" in e for e in rep.errors)


def test_prune_spares_kept_topics_but_trims_old_stock_posts(tmp_path):
    db = tmp_path / "r.db"
    old = 24 * 120
    fake = FakeArchive([post("s", "RKLB", "old stock post", hours_ago=old),
                        post("k", "Composites", "old carbon fiber post", hours_ago=old)])
    pull_once(stock_topic("RKLB", ["RKLB"], ["RKLB"], []), NOW - timedelta(days=365), NOW,
              db_path=db, client=fake, now=NOW, comment_posts=0)
    pull_once(Topic(name="carbon", terms=["carbon fiber"], search_subreddits=["Composites"]),
              NOW - timedelta(days=365), NOW, db_path=db, client=fake, now=NOW, comment_posts=0)
    conn = store.connect(db)
    pruned = store.prune(conn, now=NOW, keep_days=90, quiet_days=14, quiet_score=5, quiet_comments=3)
    assert pruned == 1
    assert [r["post_id"] for r in conn.execute("SELECT post_id FROM posts")] == ["k"]
    assert conn.execute("SELECT COUNT(*) FROM item_topics").fetchone()[0] == 1


def test_an_old_database_is_migrated_and_stock_history_carried_over(tmp_path):
    import sqlite3
    db = tmp_path / "old.db"
    raw = sqlite3.connect(db)
    raw.executescript("""
        CREATE TABLE posts (post_id TEXT PRIMARY KEY, subreddit TEXT NOT NULL, author TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL DEFAULT '', body TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, score INTEGER NOT NULL DEFAULT 0, num_comments INTEGER NOT NULL DEFAULT 0,
            first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, comments_fetched_at TEXT);
        CREATE TABLE post_tickers (post_id TEXT NOT NULL, ticker TEXT NOT NULL, via TEXT NOT NULL,
            matched TEXT NOT NULL DEFAULT '', PRIMARY KEY (post_id, ticker));
        INSERT INTO posts VALUES ('p1','RKLB','u','t','b','url','2026-12-01T00:00:00+00:00',1,0,
            '2026-12-01T01:00:00+00:00','2026-12-01T01:00:00+00:00',NULL);
        INSERT INTO post_tickers VALUES ('p1','RKLB','subreddit','RKLB');
    """)
    raw.commit()
    raw.close()
    conn = store.connect(db)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
    row = conn.execute("SELECT * FROM item_topics").fetchone()
    assert (row["post_id"], row["topic"], row["via"]) == ("p1", "$RKLB", "subreddit")
    conn.close()
    conn = store.connect(db)                          # idempotent
    assert conn.execute("SELECT COUNT(*) FROM item_topics").fetchone()[0] == 1


def test_a_subreddit_link_is_not_downgraded_by_a_later_search_hit(tmp_path):
    conn = store.connect(tmp_path / "r.db")
    store.link_topic(conn, "p", "t", "subreddit", "RKLB", NOW)
    store.link_topic(conn, "p", "t", "search", "Neutron", NOW)
    row = conn.execute("SELECT via, matched FROM item_topics").fetchone()
    assert (row["via"], row["matched"]) == ("subreddit", "RKLB")


def _talk():
    """A followed user who posts and comments in other people's threads, plus
    term talk in r/RKLB comments that is not pulled on its own any more."""
    return FakeArchive(
        [post("t1", "RKLB", "Daily discussion", score=20, hours_ago=24 * 3),
         post("u1", "investing", "Carbon fiber names I hold", author="analyst", score=12,
              hours_ago=24 * 5)],
        loose_comments=[
            comment("m1", "t1", "The carbon fiber tanks are the story", author="analyst",
                    score=40, sub="RKLB", hours_ago=24 * 3, link_title="Daily discussion"),
            comment("m2", "gone", "carbon fiber again", author="analyst", score=5, sub="stocks",
                    hours_ago=24 * 2, link_title="A thread the archive lost"),
            comment("m3", "zz", "Neutron's carbon fiber is on track", author="analyst",
                    sub="stocks", hours_ago=24, link_title="What are you buying"),
            comment("m4", "t1", "off topic", author="analyst", score=99, sub="RKLB", hours_ago=24),
            comment("m5", "t1", "carbon fiber, says someone else", score=70, sub="RKLB",
                    hours_ago=24 * 3)],
    )


def _carbon() -> Topic:
    return Topic(name="carbon", terms=["carbon fiber"], search_subreddits=["RKLB"],
                 users=["analyst"])


def test_a_users_comments_are_stored_linked_and_their_threads_fetched(tmp_path):
    db = tmp_path / "r.db"
    fake = _talk()
    rep = pull_once(_carbon(), NOW - timedelta(days=30), NOW, db_path=db, client=fake, now=NOW,
                    comment_posts=0)
    assert rep.comments_matched == 3 and rep.comments_new == 3 and rep.user_posts == 1
    conn = store.connect(db)
    got = {r["comment_id"]: (r["via"], r["thread_title"]) for r in store.topic_comments(conn, "carbon")}
    assert got == {"m1": ("user", "Daily discussion"),
                   "m2": ("user", "A thread the archive lost"),     # thread title kept from the comment
                   "m3": ("user", "What are you buying")}           # m4 has no term; m5 isn't theirs
    # m1's thread was fetched (it isn't a topic post — only the user's comment is).
    assert conn.execute("SELECT title FROM posts WHERE post_id='t1'").fetchone()[0] == "Daily discussion"
    assert [r["post_id"] for r in store.topic_posts(conn, "carbon")] == ["u1"]
    assert conn.execute("SELECT comments_matched FROM topic_pulls").fetchone()[0] == 3
    assert any(e.get("max_items") == IngestConfig().once_max_scan for e in fake.log
               if e.get("subreddit"))


def test_the_export_lists_the_users_comments_with_their_threads(tmp_path):
    db = tmp_path / "r.db"
    pull_once(_carbon(), NOW - timedelta(days=30), NOW, db_path=db, client=_talk(), now=NOW,
              comment_posts=0)
    conn = store.connect(db)
    exp = build(conn, "carbon", top=2)
    assert exp.comments_total == 3 and [c.comment.item_id for c in exp.comments] == ["m1", "m2"]
    md = to_markdown(exp)
    assert "## Comments by the topic's users" in md and "Posts and comments by: u/analyst" in md
    assert "on “Daily discussion”" in md and "> The carbon fiber tanks are the story" in md
    assert "by u/analyst: carbon fiber" in md
    newest = build(conn, "carbon", sort="new", top=1)
    assert [c.comment.item_id for c in newest.comments] == ["m3"]
    assert build(conn, "carbon", since=NOW - timedelta(days=2, hours=12)).comments_total == 2


def test_prune_keeps_a_kept_topics_comments_and_the_threads_they_are_in(tmp_path):
    db = tmp_path / "r.db"
    old = 24 * 120
    fake = FakeArchive([post("t", "RKLB", "old daily thread", hours_ago=old)],
                       loose_comments=[comment("m", "t", "carbon fiber!", author="analyst",
                                               sub="RKLB", hours_ago=old)])
    pull_once(Topic(name="carbon", users=["analyst"]),
              NOW - timedelta(days=365), NOW, db_path=db, client=fake, now=NOW, comment_posts=0)
    conn = store.connect(db)
    assert store.prune(conn, now=NOW, keep_days=90, quiet_days=14, quiet_score=5,
                       quiet_comments=3) == 0
    assert conn.execute("SELECT COUNT(*) FROM comment_topics").fetchone()[0] == 1
    conn.execute("UPDATE topics SET keep=0")
    assert store.prune(conn, now=NOW, keep_days=90, quiet_days=14, quiet_score=5,
                       quiet_comments=3) == 1
    assert conn.execute("SELECT COUNT(*) FROM comment_topics").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM comments").fetchone()[0] == 0


def test_a_version_1_database_gains_the_comment_columns_and_table(tmp_path):
    db = tmp_path / "v1.db"
    conn = store.connect(db)
    conn.executescript("""
        DROP TABLE comment_topics;
        ALTER TABLE comments DROP COLUMN subreddit;
        ALTER TABLE comments DROP COLUMN post_title;
        ALTER TABLE topic_pulls DROP COLUMN comments_matched;
        PRAGMA user_version = 1;
    """)
    conn.close()
    conn = store.connect(db)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
    cols = {r[1] for r in conn.execute("PRAGMA table_info(comments)")}
    assert {"subreddit", "post_title"} <= cols
    assert "comments_matched" in {r[1] for r in conn.execute("PRAGMA table_info(topic_pulls)")}
    store.link_comment(conn, "c", "t", "search", "x", NOW)          # the table is back
