"""Tests for Substack ingestion (fake client and canned API payloads, no network)."""
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from casino_dashboard.jobs import substack_ingest as job
from casino_dashboard.ui.components.substack_posts import post_markdown
from core.social_media.substack import client, db
from core.social_media.substack.client import Publication, SubstackError, SubstackPost, Writer
from core.social_media.substack.matching import (
    company_names,
    match_post,
    match_universe,
    noisy_ticker,
    search_queries,
)
from core.social_media.substack.pipeline import IngestConfig, run_ingest

NOW = datetime(2026, 12, 16, 7, 0, tzinfo=timezone.utc)
CFG = IngestConfig(request_delay=0)
NAMES = {"RKLB": "Rocket Lab Corporation", "PATH": "UiPath, Inc.", "ANET": "Arista Networks, Inc.",
         "QUBT": "Quantum Computing Inc.", "ASTS": "AST SpaceMobile, Inc."}
PUB = Publication(publication_id=7, name="Space Notes", subdomain="spacenotes",
                  base_url="https://spacenotes.substack.com")


def _post(pid, title="t", age_days=1, audience="everyone", preview="", pub=PUB, **kw):
    return SubstackPost(post_id=pid, title=title, url=f"https://x.substack.com/p/{pid}",
                        published_at=NOW - timedelta(days=age_days), audience=audience,
                        preview=preview, publication=pub, **kw)


# --- client parsing -------------------------------------------------------------------

SEARCH_PAYLOAD = {
    "items": [
        {"type": "profileSearchResults", "results": [
            {"id": 35, "handle": "doomberg", "name": "Doomberg", "bio": "Energy",
             "primaryPublication": {"id": 343, "name": "Doomberg", "subdomain": "doomberg",
                                    "custom_domain": "newsletter.doomberg.com"}},
        ]},
        {"type": "post",
         "publication": {"id": 7, "name": "Space Notes", "subdomain": "spacenotes"},
         "post": {"id": 101, "title": "Rocket Lab (RKLB): Q3 review", "subtitle": "Neutron",
                  "canonical_url": "https://spacenotes.substack.com/p/q3",
                  "post_date": "2026-12-14T10:00:00.000Z", "audience": "only_paid",
                  "wordcount": 2300, "reaction_count": 12, "comment_count": 3,
                  "truncated_body_text": "Yesterday Rocket Lab reported…",
                  "postTags": [{"name": "space"}], "publication_id": 7,
                  "publishedBylines": [{"name": "Ada"}]}},
        {"type": "post", "post": {"id": 102}},                  # no date → dropped
        {"type": "note"},                                       # other kinds ignored
    ],
    "nextCursor": "abc",
}


def test_parse_search_reads_posts_writers_and_cursor():
    posts, writers, cursor = client.parse_search(SEARCH_PAYLOAD)
    assert cursor == "abc"
    assert [w.handle for w in writers] == ["doomberg"]
    assert writers[0].publication.base_url == "https://newsletter.doomberg.com"
    [p] = posts
    assert (p.post_id, p.audience, p.is_paid, p.author, p.tags) == (101, "only_paid", True, "Ada", ["space"])
    assert p.publication.name == "Space Notes"
    assert p.published_at == datetime(2026, 12, 14, 10, tzinfo=timezone.utc)


def test_parse_search_tolerates_junk():
    assert client.parse_search(None) == ([], [], None)
    assert client.parse_search({"items": ["x", {"type": "post", "post": None}]}) == ([], [], None)


def test_parse_profile_posts_attaches_publications():
    payload = {"publications": [{"id": 7, "name": "Space Notes", "subdomain": "spacenotes"}],
               "posts": [{"id": 5, "title": "x", "post_date": "2026-12-15T00:00:00Z",
                          "publication_id": 7, "reactions": {"❤": 4, "🔥": 1}}]}
    [p] = client.parse_profile_posts(payload)
    assert p.publication.name == "Space Notes"
    assert p.reaction_count == 5


def test_html_to_text_keeps_paragraphs_drops_markup():
    html = ("<p>Rocket Lab &amp; <b>Neutron</b></p><figure><img src=x></figure>"
            "<script>x()</script><ul><li>one</li><li>two</li></ul>")
    assert client.html_to_text(html) == "Rocket Lab & Neutron\none\ntwo"


class _Resp:
    def __init__(self, status, payload=None, headers=None):
        self.status_code, self._payload, self.headers = status, payload, headers or {}

    def json(self):
        return self._payload


def test_get_retries_once_on_429(monkeypatch):
    calls = iter([_Resp(429, headers={"Retry-After": "0"}), _Resp(200, {"ok": 1})])
    monkeypatch.setattr(client.requests, "get", lambda *a, **k: next(calls))
    monkeypatch.setattr(client.time, "sleep", lambda s: None)
    assert client._get("x") == {"ok": 1}


def test_get_raises_on_error_status(monkeypatch):
    monkeypatch.setattr(client.requests, "get", lambda *a, **k: _Resp(403))
    with pytest.raises(SubstackError, match="HTTP 403"):
        client._get("x")


def test_search_follows_cursor_until_exhausted(monkeypatch):
    pages = [SEARCH_PAYLOAD, {"items": [], "nextCursor": None}]
    seen = []

    def fake_get(path, params=None):
        seen.append(params)
        return pages[len(seen) - 1]

    monkeypatch.setattr(client, "_get", fake_get)
    posts, writers = client.search("RKLB", pages=5, delay=0)
    assert len(posts) == 1 and len(writers) == 1
    assert seen[1]["cursor"] == "abc" and len(seen) == 2


# --- matching ---------------------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("Why I own $RKLB", "$RKLB"),
    ("Rocket Lab Corp (RKLB) earnings", "(RKLB)"),
    ("Listed as NASDAQ: RKLB", "NASDAQ: RKLB"),
    ("RKLB is up 5%", "RKLB"),
    ("RKLB launches tonight", None),                    # bare ticker, nothing market-like
    ("Rocket Lab beat on revenue", "Rocket Lab"),
    ("RKLBX and xRKLB are other things", None),
    ("rocket launches were up", None),
])
def test_match_post_rklb(text, expected):
    assert match_post(text, "RKLB", NAMES["RKLB"]) == expected


def test_noisy_ticker_needs_cashtag_or_name():
    assert noisy_ticker("PATH") and noisy_ticker("MU") and not noisy_ticker("RKLB")
    assert match_post("The PATH forward for the economy", "PATH", NAMES["PATH"]) is None
    assert match_post("Adding $PATH today", "PATH", NAMES["PATH"]) == "$PATH"
    assert match_post("UiPath reported Q3", "PATH", NAMES["PATH"]) == "UiPath"


def test_company_name_core_and_generic_names():
    assert company_names("Arista Networks, Inc.") == ["Arista Networks", "Arista"]
    assert company_names("Quantum Computing Inc.") == []
    assert match_post("Quantum Computing will change everything", "QUBT", NAMES["QUBT"]) is None
    assert match_post("Quantum Computing Inc (QUBT) is a long shot", "QUBT", NAMES["QUBT"]) == "(QUBT)"


NAMES_LIVE = {"PWR": "Quanta Services, Inc.", "POWL": "Powell Industries, Inc.", "ETN": "Eaton Corporation plc",
              "ONDS": "Ondas Holdings Inc.", "POET": "POET Technologies Inc.", "ASTS": "AST SpaceMobile, Inc."}


@pytest.mark.parametrize("text,ticker,expected", [
    # False matches found in the first live run (2026-12-16) — must not link.
    ("The PWR is facing tough questions after the final", "PWR", None),        # rugby league
    ("Quanta Magazine: 192 places to read for free", "PWR", None),
    ("Jerome Powell signalled rates stay high; stocks fell 2%", "POWL", None),  # the Fed chair
    ("The interview: Lee Eaton on building teams", "ETN", None),
    ("Ondas Gravitacionais e o universo", "ONDS", None),
    ("I am THE POET", "POET", None),
    # Real ones — must still link.
    ("PWR beat on backlog; shares up 4%", "PWR", "PWR"),
    ("Eaton raised guidance for data-center power", "ETN", "Eaton"),
    ("Powell Industries: the electrical boxes behind AI", "POWL", "Powell Industries"),
    ("AST SpaceMobile: can anyone challenge Starlink?", "ASTS", "AST SpaceMobile"),
    ("ASTS 財報後估值", "ASTS", "ASTS"),                                          # Chinese context
    ("Mi tesis de ASTS sigue viva", "ASTS", "ASTS"),                              # Spanish context
])
def test_match_post_live_cases(text, ticker, expected):
    assert match_post(text, ticker, NAMES_LIVE.get(ticker)) == expected


def test_search_queries_skip_generic_names():
    assert search_queries("RKLB", NAMES["RKLB"]) == ["RKLB", "Rocket Lab"]
    assert search_queries("QUBT", NAMES["QUBT"]) == ["QUBT"]
    assert search_queries("IONQ", "IonQ, Inc.") == ["IONQ"]


def test_match_universe_finds_every_stock():
    text = "My space basket: $RKLB and AST SpaceMobile, plus a word on Arista."
    assert match_universe(text, ["RKLB", "ASTS", "ANET", "PATH"], NAMES) == {
        "RKLB": "$RKLB", "ASTS": "AST SpaceMobile", "ANET": "Arista"}


# --- pipeline -------------------------------------------------------------------------------

class FakeClient:
    """Stands in for the `client` module; records calls."""

    def __init__(self, search=None, writers=None, writer_posts=None, texts=None, fail=()):
        self.search = search or {}
        self.writers = writers or {}
        self.wposts = writer_posts or {}
        self.texts = texts or {}
        self.fail = set(fail)
        self.calls = []

    def search_posts(self, query, pages=2, delay=0.5):
        self.calls.append(("search", query))
        if query in self.fail:
            raise SubstackError(f"{query}: HTTP 500")
        return self.search.get(query, [])

    def writer_by_handle(self, handle):
        if handle not in self.writers:
            raise SubstackError(f"@{handle}: HTTP 404")
        return self.writers[handle]

    def writer_posts(self, user_id, limit=20):
        return self.wposts.get(user_id, [])

    def fetch_post_text(self, post_id):
        self.calls.append(("text", post_id))
        return self.texts.get(post_id, ""), None


def _rows(path, sql):
    conn = sqlite3.connect(path)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def test_run_links_search_hits_and_drops_off_topic(tmp_path):
    path = tmp_path / "s.db"
    fake = FakeClient(
        search={
            "RKLB": [_post(1, "Rocket Lab (RKLB) Q3"), _post(2, "Space is hard", preview="no ticker"),
                     _post(3, "Old RKLB post", age_days=60)],
            "Rocket Lab": [_post(1, "Rocket Lab (RKLB) Q3")],
        },
        texts={1: "Full text about $RKLB and $ASTS", 2: "Nothing about any stock"},
    )
    report = run_ingest(["RKLB", "ASTS"], [], NAMES, db_path=path, cfg=CFG, now=NOW, client=fake)
    assert report.status == "ok"
    assert report.posts_new == 2                       # the 60-day-old post is outside the window
    assert report.per_ticker["RKLB"].search_hits == 3  # post 1 twice + post 2
    # Post 1 links to both stocks it names; post 2 was off-topic and is gone.
    assert sorted(_rows(path, "SELECT post_id, ticker, via FROM post_tickers")) == [
        (1, "ASTS", "search"), (1, "RKLB", "search")]
    assert _rows(path, "SELECT post_id FROM posts") == [(1,)]
    assert report.pruned == 1


def test_followed_newsletter_posts_are_kept_and_starred(tmp_path):
    path = tmp_path / "s.db"
    writer = Writer(user_id=9, handle="spacenotes", name="Ada", publication=PUB)
    fake = FakeClient(writers={"spacenotes": writer},
                      writer_posts={9: [_post(10, "Neutron update for $RKLB"), _post(11, "Macro musings")]},
                      texts={10: "", 11: "rates"})
    report = run_ingest(["RKLB"], ["spacenotes", "ghost"], NAMES, db_path=path, cfg=CFG,
                        now=NOW, client=fake)
    assert report.status == "partial"                   # @ghost failed, the rest worked
    assert report.publications_read == ["spacenotes"]
    assert any("@ghost" in e for e in report.errors)
    assert _rows(path, "SELECT post_id, via FROM post_tickers") == [(10, "publication")]
    assert sorted(_rows(path, "SELECT post_id FROM posts")) == [(10,), (11,)]  # unlinked kept
    [post] = db.load_recent("RKLB", path=path, now=NOW)
    assert post["followed_handle"] == "spacenotes" and post["publication"] == "Space Notes"


def test_publication_link_wins_over_search_and_rerun_is_idempotent(tmp_path):
    path = tmp_path / "s.db"
    writer = Writer(user_id=9, handle="spacenotes", publication=PUB)
    p = _post(1, "$RKLB thesis")
    fake = FakeClient(search={"RKLB": [p]}, writers={"spacenotes": writer}, writer_posts={9: [p]})
    run_ingest(["RKLB"], ["spacenotes"], NAMES, db_path=path, cfg=CFG, now=NOW, client=fake)
    second = run_ingest(["RKLB"], ["spacenotes"], NAMES, db_path=path, cfg=CFG,
                        now=NOW + timedelta(hours=1), client=fake)
    assert _rows(path, "SELECT post_id, via FROM post_tickers") == [(1, "publication")]
    assert second.posts_new == 0 and second.posts_updated == 2
    assert fake.calls.count(("text", 1)) == 1          # text fetched once, not every run


def test_paid_post_text_is_marked_preview(tmp_path):
    path = tmp_path / "s.db"
    fake = FakeClient(search={"RKLB": [_post(1, "$RKLB deep dive", audience="only_paid")]},
                      texts={1: "free part only"})
    run_ingest(["RKLB"], [], NAMES, db_path=path, cfg=CFG, now=NOW, client=fake)
    assert _rows(path, "SELECT body, body_is_preview FROM posts") == [("free part only", 1)]


def test_one_failing_stock_does_not_sink_the_run(tmp_path):
    path = tmp_path / "s.db"
    fake = FakeClient(search={"ASTS": [_post(1, "$ASTS launch")]}, fail={"RKLB"})
    report = run_ingest(["RKLB", "ASTS"], [], NAMES, db_path=path, cfg=CFG, now=NOW, client=fake)
    assert report.status == "partial"
    assert _rows(path, "SELECT ticker FROM post_tickers") == [("ASTS",)]


def test_everything_failing_is_a_failed_run(tmp_path):
    fake = FakeClient(fail={"RKLB", "Rocket Lab"})
    report = run_ingest(["RKLB"], [], NAMES, db_path=tmp_path / "s.db", cfg=CFG, now=NOW, client=fake)
    assert report.status == "failed"


def test_window_first_run_then_since_last_run(tmp_path):
    path = tmp_path / "s.db"
    first = run_ingest([], [], NAMES, db_path=path, cfg=CFG, now=NOW, client=FakeClient())
    assert first.days_back == 30
    later = run_ingest([], [], NAMES, db_path=path, cfg=CFG, now=NOW + timedelta(days=1),
                       client=FakeClient())
    assert later.days_back == 4                        # 1 day since + 3 days overlap


def test_prune_drops_posts_past_retention(tmp_path):
    path = tmp_path / "s.db"
    fake = FakeClient(search={"RKLB": [_post(1, "$RKLB")]}, texts={1: "$RKLB"})
    run_ingest(["RKLB"], [], NAMES, db_path=path, cfg=CFG, now=NOW, client=fake)
    run_ingest([], [], NAMES, db_path=path, cfg=CFG, now=NOW + timedelta(days=200),
               client=FakeClient())
    assert _rows(path, "SELECT count(*) FROM posts") == [(0,)]
    assert _rows(path, "SELECT count(*) FROM post_tickers") == [(0,)]


def test_load_recent_is_read_only_and_tolerates_no_db(tmp_path):
    missing = tmp_path / "none.db"
    assert db.load_recent("RKLB", path=missing) == []
    assert not missing.exists()


# --- job --------------------------------------------------------------------------------------

def test_load_followed_accepts_both_shapes(tmp_path):
    f = tmp_path / "pubs.yaml"
    f.write_text("publications:\n  - handle: '@doomberg'\n    note: x\n  - spacenotes\n  - doomberg\n")
    assert job.load_followed(f) == ["doomberg", "spacenotes"]
    f.write_text("publications: []\n")
    assert job.load_followed(f) == []
    f.write_text("publications: [unclosed\n")
    assert job.load_followed(f) == []
    assert job.load_followed(tmp_path / "missing.yaml") == []


def test_shipped_followed_list_parses():
    assert isinstance(job.load_followed(), list)


def test_main_writes_report_and_exit_code(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SUBSTACK_DB_PATH", str(tmp_path / "s.db"))
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    fake = FakeClient(search={"RKLB": [_post(1, "$RKLB")]})
    monkeypatch.setattr(job, "load_followed", lambda: [])
    monkeypatch.setattr(job, "load_company_names", lambda: NAMES)
    monkeypatch.setattr(job, "run_ingest",
                        lambda *a, **k: run_ingest(*a, **{**k, "client": fake, "now": NOW,
                                                          "cfg": CFG}))
    assert job.main(["RKLB"]) == 0
    out = capsys.readouterr().out
    assert "Substack ingest — ✅ ok" in out and "| RKLB | 1 | 1 |" in out
    assert "Substack ingest" in summary.read_text()


def test_find_prints_handles(monkeypatch, capsys):
    monkeypatch.setattr(job.client, "find_writers", lambda q: [
        Writer(user_id=1, handle="doomberg", name="Doomberg", bio="Energy", publication=PUB)])
    assert job.main(["find", "doom"]) == 0
    assert "handle: doomberg" in capsys.readouterr().out


# --- dashboard component -------------------------------------------------------------------------

def test_post_markdown_escapes_and_flags():
    md = post_markdown({
        "title": "Why [RKLB] *rips*", "url": "https://x.substack.com/p/a b",
        "audience": "only_paid", "publication": "Space Notes", "followed_handle": "spacenotes",
        "author": "Ada", "published_at": "2026-12-14T10:00:00+00:00", "reaction_count": 12,
        "comment_count": 0, "wordcount": 2300, "subtitle": "", "preview": "Neutron_flies",
    })
    assert md.startswith("🔒 **[Why \\[RKLB\\] \\*rips\\* ↗](https://x.substack.com/p/a%20b)**")
    assert "⭐ Space Notes · Ada · Dec 14 · ♥ 12 · 10 min read" in md
    assert "Neutron\\_flies" in md


def test_post_markdown_without_safe_url_is_plain():
    md = post_markdown({"title": "t", "url": "javascript:alert(1)", "published_at": "bad"})
    assert md == "**t**"
