"""Topics and term matching: what counts as being about a topic."""
import pytest

from core.sources.reddit.topics import (
    Topic,
    load_topics,
    save_topics,
    slugify,
    stock_topic,
    validate_name,
)
from core.sources.text import matched_terms, short_company_name, term_pattern, ticker_terms

# --- terms ---------------------------------------------------------------------------

def test_a_ticker_term_is_whole_word_and_case_sensitive_with_or_without_dollar():
    pat = term_pattern("PATH")
    assert pat.search("bought $PATH calls") and pat.search("PATH earnings")
    assert not pat.search("Paired-Path design") and not pat.search("career path")


def test_a_phrase_matches_whole_words_case_insensitively_across_spaces():
    pat = term_pattern("carbon fiber")
    assert pat.search("The Carbon  Fiber tanks") and pat.search("carbon\nfiber")
    assert not pat.search("carbonfiber") and not pat.search("carbon fibers")


def test_matched_terms_keeps_the_given_order():
    assert matched_terms("Neutron uses carbon composite", ["carbon composite", "Neutron"]) == \
        ["carbon composite", "Neutron"]


def test_company_names_and_ticker_terms():
    assert short_company_name("Rocket Lab USA, Inc.") == "Rocket Lab USA"
    assert short_company_name("Applied Optoelectronics, Inc.") == "Applied Optoelectronics"
    assert short_company_name(None) is None
    assert ticker_terms("rklb", "Rocket Lab Corp") == ["RKLB", "Rocket Lab"]
    assert ticker_terms("POET", "POET Technologies Inc.") == ["POET", "POET Technologies"]


# --- topic matching ----------------------------------------------------------------------

def _topic(**kw):
    base = {"name": "t", "terms": ["carbon fiber", "Neutron"], "own_subreddits": ["RKLB"],
            "search_subreddits": ["stocks"]}
    return Topic(**{**base, **kw})


def test_every_post_in_an_own_subreddit_counts():
    assert _topic().match("rklb", "launch day thread") == ("subreddit", "rklb")


def test_a_search_subreddit_needs_a_term_and_says_which():
    t = _topic()
    assert t.match("stocks", "Neutron's carbon fiber tanks") == ("search", "carbon fiber, Neutron")
    assert t.match("stocks", "rates are going up") is None


def test_a_post_in_a_subreddit_the_topic_does_not_read_never_counts():
    assert _topic().match("wallstreetbets", "Neutron") is None


def test_a_noisy_ticker_needs_a_cashtag_or_the_company_name():
    t = stock_topic("PATH", ["PATH", "UiPath"], [], ["stocks"])
    assert t.match("stocks", "the critical PATH to profit") is None
    assert t.match("stocks", "loading $PATH before earnings") == ("search", "PATH")
    assert t.match("stocks", "UiPath beat estimates") == ("search", "UiPath")


def test_an_ordinary_ticker_counts_on_its_own():
    t = stock_topic("RKLB", ["RKLB", "Rocket Lab"], ["RKLB"], [])
    assert t.search_subreddits == ["wallstreetbets", "stocks", "investing", "options", "StockMarket"]
    assert t.match("stocks", "RKLB to the moon") == ("search", "RKLB")
    assert t.name == "$RKLB" and t.ticker == "RKLB" and t.keep is False and t.follow


def test_topic_cleans_names_and_rejects_unusable_specs():
    t = Topic(name="x", terms=[" a  b ", "a b"], search_subreddits=["r/Stocks", "/r/stocks", "RKLB"])
    assert t.terms == ["a b"] and t.search_subreddits == ["Stocks", "RKLB"]
    with pytest.raises(ValueError, match="reads nothing"):
        Topic(name="x", terms=["a"])
    with pytest.raises(ValueError, match="no terms"):
        Topic(name="x", search_subreddits=["stocks"])


def test_subreddits_lists_own_first_without_duplicates():
    t = Topic(name="x", terms=["a"], own_subreddits=["RKLB"], search_subreddits=["rklb", "stocks"])
    assert t.subreddits() == ["RKLB", "stocks"] and t.is_own("rklb")


# --- the config file ---------------------------------------------------------------------

def test_config_round_trip(tmp_path):
    path = tmp_path / "topics.yaml"
    assert load_topics(path) == {}
    topics = {"carbon-composites": Topic(name="carbon-composites", terms=["carbon fiber"],
                                         search_subreddits=["Composites"], follow=True)}
    save_topics(topics, path)
    text = path.read_text()
    assert text.startswith("# Reddit topics") and "follow: true" in text
    back = load_topics(path)
    assert back["carbon-composites"].terms == ["carbon fiber"] and back["carbon-composites"].follow


def test_names_are_slugs():
    assert validate_name("carbon-composites") == "carbon-composites"
    with pytest.raises(ValueError, match="carbon-composites"):
        validate_name("Carbon Composites")
    assert slugify("Carbon Composites!") == "carbon-composites"


def test_users_are_cleaned_and_a_user_only_topic_is_valid():
    t = Topic(name="t", users=["u/Analyst", "/u/analyst", "@other", " "])
    assert t.users == ["Analyst", "other"] and t.subreddits() == []


def test_the_strongest_evidence_wins_own_then_user_then_search():
    t = Topic(name="t", terms=["Neutron"], own_subreddits=["RKLB"],
              search_subreddits=["stocks"], users=["analyst"])
    assert t.match("RKLB", "anything", "analyst") == ("subreddit", "RKLB")
    assert t.match("stocks", "Neutron soon", "analyst") == ("user", "u/analyst: Neutron")
    assert t.match("stocks", "Neutron soon", "someone") == ("search", "Neutron")
    assert t.match("cats", "Neutron soon", "someone") is None
    assert t.match("cats", "nothing", "analyst") is None          # terms still apply to users


def test_a_comment_counts_by_term_in_any_topic_subreddit_or_by_user():
    t = Topic(name="t", terms=["Neutron"], own_subreddits=["RKLB"], users=["analyst"])
    assert t.match_comment("RKLB", "Neutron update") == ("search", "Neutron")
    assert t.match_comment("RKLB", "great launch") is None        # own ≠ every comment
    assert t.match_comment("cats", "Neutron update") is None
    assert t.match_comment("cats", "Neutron update", "analyst") == ("user", "u/analyst: Neutron")
    s = stock_topic("ON", ["ON", "ON Semiconductor"], [], ["stocks"])
    assert not s.match_comments
    assert s.term_hits("turn it ON") == [] and s.term_hits("$ON beat") == ["ON"]
