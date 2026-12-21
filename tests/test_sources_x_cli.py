"""The X command line: search, pull, export, topics, daily — with FakeX in
place of the paid client and temporary files for the database and config."""
from datetime import UTC, datetime

import pytest

from core.sources.x import __main__ as cli
from tests.x_fakes import FakeX, tweet


@pytest.fixture
def env(tmp_path, monkeypatch: pytest.MonkeyPatch) -> FakeX:
    monkeypatch.setenv("X_DB_PATH", str(tmp_path / "x.db"))
    monkeypatch.setenv("X_TOPICS_PATH", str(tmp_path / "x_topics.yaml"))
    # FakeX's tweets are dated around 2026-12-16 12:00 UTC; run "now" just after.
    now = datetime(2026, 12, 16, 13, 0, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[override]
            return now

    monkeypatch.setattr(cli, "datetime", Clock)
    root = tweet("Carbon fiber is why Neutron is light", author="pete", likes=500, replies=1)
    fake = FakeX([root, tweet("great reply", author="r", likes=9, reply_to=root["id"],
                              conversation=root["id"], hours_ago=4),
                  tweet("nothing to do with it", author="z")])
    monkeypatch.setattr(cli, "_client", lambda args: fake)
    return fake


def test_search_prints_the_top_tweets_with_replies_and_cost(env: FakeX, capsys) -> None:
    assert cli.main(["search", "carbon fiber", "--days", "2"]) == 0
    out = capsys.readouterr().out
    assert "# X — carbon-fiber" in out and "@pete" in out and "great reply" in out
    assert "Not investment advice" in out and "paid requests via getxapi" in out
    assert env.log[0]["sort"] == "top"


def test_search_needs_terms_or_accounts(env: FakeX, capsys) -> None:
    assert cli.main(["search"]) == 2
    assert "say what to read" in capsys.readouterr().out


def test_pull_then_export_from_the_database(env: FakeX, tmp_path, capsys) -> None:
    assert cli.main(["pull", "--name", "neutron", "--terms", "neutron", "--from", "pete",
                     "--sort", "latest", "--max", "50", "--days", "2"]) == 0
    out = capsys.readouterr().out
    assert "X pull — neutron ✅ ok" in out and "| all of X |" in out and "| from:pete |" in out
    assert env.log[0]["max_items"] == 50
    target = tmp_path / "neutron.json"
    assert cli.main(["export", "neutron", "--out", str(target)]) == 0
    assert '"tweets_total": 1' in target.read_text()
    assert cli.main(["export", "nothing-here"]) == 1


def test_add_follow_daily_and_topics(env: FakeX, capsys) -> None:
    assert cli.main(["add", "carbon", "--terms", "carbon fiber", "--min-likes", "3"]) == 0
    assert cli.main(["daily"]) == 0
    assert "No followed topics" in capsys.readouterr().out
    assert cli.main(["follow", "carbon"]) == 0
    assert cli.main(["daily"]) == 0
    out = capsys.readouterr().out
    assert "X daily — ok: 1 new tweets" in out
    assert cli.main(["topics"]) == 0
    out = capsys.readouterr().out
    assert "● carbon" in out and "1 tweets" in out
    assert cli.main(["remove", "carbon"]) == 0
    with pytest.raises(SystemExit):
        cli.main(["follow", "carbon"])


def test_a_bad_topic_name_is_explained(env: FakeX, capsys) -> None:
    assert cli.main(["add", "Bad Name", "--terms", "x"]) == 2
    assert "lowercase letters" in capsys.readouterr().out
