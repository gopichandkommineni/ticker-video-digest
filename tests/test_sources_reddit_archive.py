"""The Arctic Shift client: retries, paging and honest partial reads (HTTP faked)."""
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

from core.sources import error_log
from core.sources.reddit.archive import ArchiveClient

NOW = datetime(2026, 12, 16, 12, tzinfo=UTC)


def _resp(status=200, payload=None, error=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = {"error": error} if error else (payload if payload is not None else {"data": []})
    r.text = error or ""
    return r


def _posts(n, start_hours=1, prefix="p"):
    return [{"id": f"{prefix}{i}", "subreddit": "x", "title": "t",
             "created_utc": (NOW - timedelta(hours=start_hours + i)).timestamp()} for i in range(n)]


def _client(responses):
    seq = iter(responses)
    calls = []

    def get(url, params=None, headers=None, timeout=None):
        calls.append(dict(params or {}))
        r = next(seq)
        if isinstance(r, Exception):
            raise r
        return r

    sleeps = []
    client = ArchiveClient(base_url="http://fake", http_get=get, sleep=sleeps.append,
                           retry_delays=(1.0, 2.0, 3.0), page_pause=0)
    return client, calls, sleeps


def test_a_timeout_is_retried_until_it_works():
    client, _, sleeps = _client([_resp(422, error="Timeout. Maybe slow down a bit"),
                                     _resp(422, error="Timeout. Maybe slow down a bit"),
                                     _resp(200, {"data": [{"id": "a"}]})])
    resp = client.call("posts/search", {"subreddit": "RKLB"})
    assert resp.ok and resp.items == [{"id": "a"}] and resp.attempts == 3
    assert sleeps == [1.0, 2.0] and client.calls == 3


def test_a_refusal_is_not_retried_and_keeps_the_reason():
    client, _, sleeps = _client([_resp(400, error="'query' requires one of: author, subreddit")])
    resp = client.call("posts/search", {"query": "neutron"})
    assert resp.status == 400 and "requires one of" in resp.error and resp.attempts == 1
    assert sleeps == []
    assert any(r.status == 400 and "requires" in r.reason for r in error_log.recent("arctic_shift"))


def test_network_errors_and_5xx_are_retried_then_reported():
    client, _, _ = _client([ConnectionError("reset"), _resp(503), _resp(502), _resp(500)])
    resp = client.call("posts/search", {"subreddit": "RKLB"})
    assert resp.status == 500 and resp.attempts == 4 and not resp.ok


def test_a_bare_list_payload_is_accepted():
    client, _, _ = _client([_resp(200, [{"id": "a"}])])
    assert client.call("posts/search", {}).items == [{"id": "a"}]


def test_paging_walks_back_with_a_before_cursor_until_the_window_is_done():
    client, calls, _ = _client([_resp(200, {"data": _posts(100)}),
                                _resp(200, {"data": _posts(30, start_hours=101, prefix="q")})])
    read = client.posts(subreddit="x", after=NOW - timedelta(days=30), before=NOW)
    assert read.ok and read.complete and len(read.items) == 130 and read.pages == 2
    oldest_first_page = min(p["created_utc"] for p in _posts(100))
    assert calls[1]["before"] == int(oldest_first_page)


def test_a_failed_later_page_is_reported_as_incomplete_not_ok_and_done():
    client, _, _ = _client([_resp(200, {"data": _posts(100)})]
                           + [_resp(422, error="Timeout. Maybe slow down a bit")] * 4)
    read = client.posts(subreddit="x", after=NOW - timedelta(days=30), before=NOW)
    assert read.status == 200 and not read.complete and len(read.items) == 100
    assert "Timeout" in read.error


def test_hitting_the_cap_with_more_left_is_marked_capped():
    client, _, _ = _client([_resp(200, {"data": _posts(100)})])
    read = client.posts(subreddit="x", max_items=50)
    assert read.capped and not read.complete and len(read.items) == 50


def test_comments_retry_with_the_t3_prefix_when_the_bare_id_finds_nothing():
    client, calls, _ = _client([_resp(200, {"data": []}), _resp(200, {"data": [{"id": "c1"}]})])
    resp = client.comments("abc")
    assert resp.items == [{"id": "c1"}]
    assert [c["link_id"] for c in calls] == ["abc", "t3_abc"]


def test_subreddit_lookup_picks_the_exact_name():
    client, _, _ = _client([_resp(200, {"data": [{"display_name": "Composites2"},
                                                 {"display_name": "Composites", "subscribers": 5}]})])
    assert client.subreddit("composites")["subscribers"] == 5
