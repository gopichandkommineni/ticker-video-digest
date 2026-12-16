"""The Reddit source's command line: config topics and an ad-hoc pull (no network)."""
import time
from datetime import UTC, datetime, timedelta
from functools import partial

import pytest

import core.sources.reddit.__main__ as cli
from core.sources.reddit.topics import load_topics

from .reddit_fakes import FakeArchive, comment, post


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("REDDIT_TOPICS_PATH", str(tmp_path / "topics.yaml"))
    monkeypatch.setenv("REDDIT_DB_PATH", str(tmp_path / "r.db"))
    return tmp_path


def _recent(p: dict) -> dict:
    p["created_utc"] = time.time() - 3 * 3600
    return p


def test_add_follow_unfollow_remove_round_trip(env, capsys):
    assert cli.main(["add", "carbon-composites", "--terms", "carbon fiber, carbon composite",
                     "--in", "r/Composites,RKLB", "--label", "Carbon composites"]) == 0
    t = load_topics()["carbon-composites"]
    assert t.terms == ["carbon fiber", "carbon composite"] and t.search_subreddits == ["Composites", "RKLB"]
    assert not t.follow
    text = (env / "topics.yaml").read_text()
    assert text.startswith("#") and "carbon-composites" in text
    assert cli.main(["follow", "carbon-composites"]) == 0
    assert load_topics()["carbon-composites"].follow
    assert cli.main(["unfollow", "carbon-composites"]) == 0
    assert not load_topics()["carbon-composites"].follow
    assert cli.main(["topics"]) == 0
    assert "○ carbon-composites" in capsys.readouterr().out
    assert cli.main(["remove", "carbon-composites"]) == 0
    assert load_topics() == {}


def test_bad_specs_are_refused_without_a_traceback(env, capsys):
    assert cli.main(["add", "Bad Name", "--terms", "x", "--in", "s"]) == 2
    assert cli.main(["add", "nothing-to-read", "--terms", "x"]) == 2
    assert "error:" in capsys.readouterr().out
    cli.main(["add", "t", "--terms", "x", "--in", "s"])
    with pytest.raises(SystemExit):
        cli.main(["add", "t", "--terms", "y", "--in", "s"])        # exists; needs --replace
    with pytest.raises(SystemExit):
        cli.main(["follow", "missing"])


def test_an_ad_hoc_pull_stores_reports_and_exports(env, monkeypatch, capsys):
    fake = FakeArchive(
        [_recent(post("r1", "RKLB", "Neutron carbon composite tanks", score=150, comments=48)),
         _recent(post("r2", "RKLB", "Launch thread", score=900)),
         _recent(post("c1", "Composites", "Carbon fiber layup tips", score=45))],
        comments={"r1": [comment("k1", "r1", "AFP is the bottleneck", score=60)]})
    monkeypatch.setattr(cli, "pull_once", partial(cli.pull_once, client=fake))
    out = env / "carbon.md"
    code = cli.main(["pull", "--name", "carbon", "--terms", "carbon fiber,carbon composite",
                     "--in", "RKLB,Composites", "--days", "30", "--export", str(out)])
    printed = capsys.readouterr().out
    assert code == 0
    assert "Posts about the topic: **2**" in printed and "not investment advice" in printed.lower()
    md = out.read_text()
    assert md.index("Neutron carbon composite tanks") < md.index("Carbon fiber layup tips")
    assert "AFP is the bottleneck" in md and "Launch thread" not in md
    # stored: export works later without pulling again
    assert cli.main(["export", "carbon", "--format", "json"]) == 0
    assert '"posts_total": 2' in capsys.readouterr().out
    assert cli.main(["export", "never-pulled"]) == 1


def _ago(days: float) -> str:
    return (datetime.now(tz=UTC) - timedelta(days=days)).strftime("%Y-%m-%d")


def _at(p: dict, days_ago: float) -> dict:
    p["created_utc"] = time.time() - days_ago * 86400
    return p


def test_search_prints_the_top_posts_and_the_comments_that_mention_the_terms(env, monkeypatch, capsys):
    fake = FakeArchive(
        [_recent(post("r1", "RKLB", "Neutron carbon composite tanks", score=150)),
         _recent(post("r2", "RKLB", "Launch thread", score=900))],
        comments={"r1": [comment("k1", "r1", "AFP is the bottleneck", score=60)]},
        loose_comments=[_recent(comment("m1", "r2", "the carbon composite tanks again", score=30,
                                        sub="RKLB", link_title="Launch thread"))])
    monkeypatch.setattr(cli, "pull_once", partial(cli.pull_once, client=fake))
    out = env / "s.json"
    assert cli.main(["search", "carbon composite", "--in", "RKLB", "--days", "7",
                     "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "## 1. Neutron carbon composite tanks" in printed and "Launch thread\n" not in printed
    assert "## Comments about carbon-composite" in printed
    assert "the carbon composite tanks again" in printed and "on “Launch thread”" in printed
    assert "Read: r/RKLB" in printed and "not investment advice" in printed.lower()
    assert '"comments_total": 1' in out.read_text()


def test_a_window_reads_only_between_since_and_until(env, monkeypatch, capsys):
    fake = FakeArchive([_at(post("a", "RKLB", "too new"), 2),
                        _at(post("b", "RKLB", "in the window"), 20),
                        _at(post("c", "RKLB", "too old"), 60)])
    monkeypatch.setattr(cli, "pull_once", partial(cli.pull_once, client=fake))
    assert cli.main(["pull", "--name", "w", "--own", "RKLB",
                     "--since", _ago(30), "--until", _ago(10)]) == 0
    assert "Posts about the topic: **1**" in capsys.readouterr().out
    assert cli.main(["export", "w", "--since", _ago(30), "--until", _ago(10)]) == 0
    printed = capsys.readouterr().out
    assert "in the window" in printed and "too new" not in printed
    assert cli.main(["export", "w", "--since", _ago(5)]) == 1      # nothing stored that recent


def test_bad_windows_and_searches_with_nowhere_to_read_are_refused(env, capsys):
    assert cli.main(["search", "carbon", "--since", "last tuesday", "--in", "RKLB"]) == 2
    assert "not a date" in capsys.readouterr().out
    assert cli.main(["search", "carbon", "--since", _ago(1), "--until", _ago(5),
                     "--in", "RKLB"]) == 2
    assert "empty window" in capsys.readouterr().out
    assert cli.main(["search", "carbon"]) == 2
    assert "say where to read" in capsys.readouterr().out


def test_a_users_posts_and_comments_can_be_pulled_and_followed(env, monkeypatch, capsys):
    fake = FakeArchive([_recent(post("u1", "investing", "My space picks", author="analyst"))],
                       loose_comments=[_recent(comment("m1", "zz", "RKLB is my top pick",
                                                       author="analyst", sub="stocks"))])
    monkeypatch.setattr(cli, "pull_once", partial(cli.pull_once, client=fake))
    assert cli.main(["pull", "--user", "u/analyst", "--days", "7"]) == 0
    printed = capsys.readouterr().out
    assert "u/analyst" in printed and "comments about it: **1**" in printed
    assert cli.main(["add", "analyst-watch", "--user", "analyst", "--no-comment-search"]) == 0
    t = load_topics()["analyst-watch"]
    assert t.users == ["analyst"] and not t.match_comments
    capsys.readouterr()
    assert cli.main(["topics"]) == 0
    assert "u/analyst" in capsys.readouterr().out
