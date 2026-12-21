"""X topics: the queries X is asked, and what counts as about the topic."""
import pytest

from core.sources.x.topics import Topic, clean_account, load_topics, save_topics, stock_topic


def test_terms_become_one_search_of_all_x() -> None:
    t = Topic(name="c", terms=["carbon fiber", "RKLB", "$PATH", "composites"])
    [(query, role)] = t.queries()
    assert role == "search"
    assert query == ('("carbon fiber" OR $RKLB OR RKLB OR $PATH OR composites) '
                     "-filter:retweets -filter:replies lang:en")


def test_filters_follow_the_topic() -> None:
    t = Topic(name="c", terms=["solar"], lang="", min_likes=10, replies=True)
    assert t.queries() == [("solar -filter:retweets min_faves:10", "search")]


def test_a_noisy_ticker_is_only_searched_as_a_cashtag() -> None:
    assert Topic(name="p", terms=["PATH"]).term_group() == "$PATH"
    assert Topic(name="r", terms=["RKLB"]).term_group() == "($RKLB OR RKLB)"


def test_accounts_are_searched_with_the_terms_and_split_to_fit() -> None:
    t = Topic(name="c", terms=["neutron"], accounts=["@a", "https://x.com/b/", "twitter.com/c"])
    assert t.accounts == ["a", "b", "c"]
    assert t.queries()[1] == (("(from:a OR from:b OR from:c) neutron -filter:retweets "
                              "-filter:replies lang:en"), "account")
    many = Topic(name="m", accounts=[f"account_{i:04d}" for i in range(60)])
    queries = many.queries()
    assert len(queries) > 1 and all(role == "account" for _, role in queries)
    assert all(len(q) <= 512 - 45 for q, _ in queries)
    assert sum(q.count("from:") for q, _ in queries) == 60


def test_a_topic_must_read_something_and_fit_in_a_query() -> None:
    with pytest.raises(ValueError, match="reads nothing"):
        Topic(name="x")
    with pytest.raises(ValueError, match="longer than X allows"):
        Topic(name="x", terms=[f"long phrase number {i}" for i in range(30)])
    with pytest.raises(ValueError, match="not an X account"):
        Topic(name="x", accounts=["not a handle"])
    assert clean_account("@Someone") == "Someone"


def test_match_rechecks_terms_whole_word() -> None:
    t = Topic(name="c", terms=["carbon fiber", "RKLB"])
    assert t.match("New carbon  fiber layup for $RKLB", "x") == ("search", "carbon fiber, RKLB")
    assert t.match("carbon fibers are not the phrase; rklb lower", "x") is None


def test_an_accounts_tweets_count_and_beat_a_search_hit() -> None:
    all_of_them = Topic(name="a", accounts=["pete"])
    assert all_of_them.match("anything at all", "Pete") == ("account", "@Pete")
    assert all_of_them.match("anything at all", "other") is None
    with_terms = Topic(name="b", terms=["neutron"], accounts=["pete"])
    assert with_terms.match("Neutron rolls out", "pete") == ("account", "@pete: neutron")
    assert with_terms.match("off topic", "pete") is None
    assert with_terms.match("Neutron rolls out", "else") == ("search", "neutron")


def test_a_noisy_ticker_needs_the_cashtag_or_the_company() -> None:
    t = stock_topic("PATH", "UiPath Inc.")
    assert t.terms == ["$PATH", "UiPath"]
    assert t.match("on the PATH to riches", "x") is None
    assert t.match("$PATH earnings", "x") is not None
    assert t.match("UiPath earnings", "x") is not None


def test_config_round_trip(tmp_path) -> None:
    path = tmp_path / "x_topics.yaml"
    save_topics({"carbon": Topic(name="carbon", terms=["carbon fiber"], follow=True,
                                 min_likes=3)}, path)
    text = path.read_text()
    assert text.startswith("# X (Twitter) topics") and "min_likes: 3" in text
    loaded = load_topics(path)["carbon"]
    assert loaded.follow and loaded.terms == ["carbon fiber"] and loaded.lang == "en"
    assert load_topics(tmp_path / "missing.yaml") == {}
