"""The X search client: paging, the window, the cap, retries, refusals —
against a fake HTTP layer, never the network."""
from datetime import timedelta

import pytest
import requests

from core.sources import error_log
from core.sources.x.client import XClient, resolve_provider, tweet_time
from tests.x_fakes import NOW, tweet


class Resp:
    def __init__(self, status: int, body: object = None, text: str = "") -> None:
        self.status_code = status
        self._body = body
        self.text = text

    def json(self) -> object:
        if self._body is None:
            raise ValueError("no json")
        return self._body


class FakeHTTP:
    """Plays back responses in order and records each request."""

    def __init__(self, responses: list) -> None:
        self.responses = list(responses)
        self.requests: list[dict] = []

    def __call__(self, url: str, *, params: dict, headers: dict, timeout: float) -> Resp:
        self.requests.append({"url": url, "params": dict(params), "headers": headers})
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def _client(http: FakeHTTP, provider: str = "getxapi") -> XClient:
    return XClient(provider=provider, api_key="k", http_get=http, sleep=lambda s: None,
                   retry_delays=(1.0, 1.0))


def page(tweets: list[dict], cursor: str = "", more: bool | None = None) -> Resp:
    body: dict = {"tweets": tweets, "next_cursor": cursor}
    if more is not None:
        body["has_next_page"] = more
    return Resp(200, body)


def test_tweet_time_comes_from_the_id() -> None:
    t = tweet("x", hours_ago=3)
    assert abs((tweet_time(t) - (NOW - timedelta(hours=3))).total_seconds()) < 1
    assert tweet_time({"id": "not-a-number"}) is None


def test_getxapi_and_twitterapi_are_asked_in_their_own_words() -> None:
    http = FakeHTTP([page([]), page([])])
    _client(http, "getxapi").search("$RKLB", after=NOW - timedelta(days=1), before=NOW, sort="top")
    _client(http, "twitterapi").search("$RKLB", after=NOW - timedelta(days=1), before=NOW)
    g, t = http.requests
    assert "getxapi.com" in g["url"] and g["params"]["product"] == "Top"
    assert g["headers"] == {"Authorization": "Bearer k"}
    assert g["params"]["q"].startswith("$RKLB since_time:")
    assert "twitterapi.io" in t["url"] and t["params"]["queryType"] == "Latest"
    assert t["headers"] == {"x-api-key": "k"}
    assert f"until_time:{int(NOW.timestamp())}" in t["params"]["query"]


def test_latest_pages_until_it_passes_the_window_start() -> None:
    after = NOW - timedelta(days=1)
    p1 = [tweet("a", hours_ago=1), tweet("b", hours_ago=10)]
    p2 = [tweet("c", hours_ago=20), tweet("old", hours_ago=30)]
    http = FakeHTTP([page(p1, "c1", True), page(p2, "c2", True), page([tweet("never")])])
    res = _client(http).search("q", after=after, before=NOW)
    assert [t["text"] for t in res.items] == ["a", "b", "c"]
    assert res.complete and not res.capped and res.pages == 2
    assert http.requests[1]["params"]["cursor"] == "c1"


def test_the_cap_stops_paging_and_says_so() -> None:
    tweets = [tweet(str(i), hours_ago=i / 10) for i in range(1, 30)]
    http = FakeHTTP([page(tweets[:20], "c1", True), page(tweets[20:], "c2", True)])
    res = _client(http).search("q", after=NOW - timedelta(days=1), before=NOW, max_items=25)
    assert len(res.items) == 25 and res.capped and not res.complete


def test_no_cursor_or_has_more_false_ends_the_read() -> None:
    http = FakeHTTP([page([tweet("a")], "c1", False)])
    res = _client(http).search("q", after=NOW - timedelta(days=1), before=NOW)
    assert res.complete and len(http.requests) == 1
    http = FakeHTTP([Resp(200, {"tweets": [tweet("a")], "has_more": False, "next_cursor": "c"})])
    assert _client(http).search("q", after=NOW - timedelta(days=1), before=NOW).complete


def test_tweets_outside_the_window_and_repeats_are_dropped() -> None:
    inside = tweet("in", hours_ago=2)
    http = FakeHTTP([page([tweet("future", hours_ago=-1), inside, inside], "", False)])
    res = _client(http).search("q", after=NOW - timedelta(days=1), before=NOW)
    assert [t["text"] for t in res.items] == ["in"]


def test_rate_limits_and_dropped_connections_are_retried() -> None:
    http = FakeHTTP([Resp(429, {"message": "slow down"}),
                     requests.ConnectionError("reset"), page([tweet("a")], "", False)])
    res = _client(http).search("q", after=NOW - timedelta(days=1), before=NOW)
    assert res.ok and len(res.items) == 1 and len(http.requests) == 3


def test_a_refusal_is_reported_in_the_providers_words_and_keeps_what_was_read() -> None:
    error_log.clear()
    http = FakeHTTP([page([tweet("a")], "c1", True),
                     Resp(402, {"error": "Insufficient credits", "hint": "top up"})])
    res = _client(http).search("q", after=NOW - timedelta(days=1), before=NOW)
    assert res.status == 402 and not res.complete
    assert res.error == "Insufficient credits (top up)"
    assert [t["text"] for t in res.items] == ["a"]
    assert len(http.requests) == 2                      # 402 is not retried
    assert error_log.recent("getxapi")[0].reason == "Insufficient credits (top up)"


def test_a_query_longer_than_x_allows_is_refused_before_paying() -> None:
    http = FakeHTTP([])
    res = _client(http).search("x" * 500, after=NOW - timedelta(days=1), before=NOW)
    assert not res.ok and "512" in res.error and http.requests == []


def test_a_missing_key_is_a_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GETXAPI_KEY", raising=False)
    monkeypatch.delenv("TWEET_PROVIDER", raising=False)
    with pytest.raises(ValueError, match="GETXAPI_KEY is not set"):
        XClient()
    monkeypatch.setenv("TWEET_PROVIDER", "twitterapi")
    assert resolve_provider() == "twitterapi"
    with pytest.raises(ValueError, match="unknown tweet provider"):
        resolve_provider("bird")
