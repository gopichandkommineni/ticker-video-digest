"""Finding subreddits for any topic, from names, seeds and the people who post."""
from core.sources.reddit.discover import FindConfig, find_subreddits, name_prefixes

from .reddit_fakes import NOW, FakeArchive, post


def test_name_prefixes_come_from_whole_terms_and_their_words():
    assert name_prefixes(["carbon fiber", "$RKLB", "the news"]) == \
        ["carbonfiber", "carbon", "fiber", "rklb", "thenews"]


def _archive():
    subs = [
        {"display_name": "Composites", "subscribers": 5755, "public_description": "All things composites"},
        {"display_name": "CarbonFiber", "subscribers": 17666},
        {"display_name": "carbonfiberguitars", "subscribers": 2},          # too small
        {"display_name": "CarbonNSFW", "subscribers": 900, "over18": True},
        {"display_name": "aerospace", "subscribers": 134166},
    ]
    posts = (
        [post(f"c{i}", "Composites", "carbon fiber layup", author="maker") for i in range(6)]
        + [post("c9", "Composites", "resin cure times")]
        + [post(f"f{i}", "CarbonFiber", "my carbon fiber bike") for i in range(3)]
        + [post(f"f9{i}", "CarbonFiber", "unrelated") for i in range(30)]
        + [post(f"a{i}", "aerospace", "jobs thread") for i in range(10)]
        # the author also posts about it somewhere whose name says nothing
        + [post("m1", "SpaceXLounge", "Starship and carbon fiber vs steel", author="maker"),
           post("m2", "u_maker", "my carbon fiber portfolio", author="maker")]
        + [post(f"s{i}", "SpaceXLounge", "carbon fiber again") for i in range(3)]
    )
    return FakeArchive(posts, subreddits=subs)


def test_candidates_are_measured_and_ranked_by_evidence():
    res = find_subreddits(["carbon fiber", "composite"], seeds=["aerospace"], client=_archive(), now=NOW,
                          cfg=FindConfig(min_members=50, authors=3))
    by = {c.subreddit: c for c in res.candidates}
    assert by["Composites"].verdict == "focused" and by["Composites"].matching == 6
    assert by["Composites"].members == 5755 and "name" in by["Composites"].found_via
    assert by["CarbonFiber"].verdict == "discusses"        # 3 of 33 posts
    assert by["aerospace"].verdict == "weak" and by["aerospace"].found_via == ["seed"]
    assert by["CarbonNSFW"].verdict == "excluded"
    assert "carbonfiberguitars" not in by
    assert by["SpaceXLounge"].found_via == ["authors"] and by["SpaceXLounge"].verdict == "focused"
    assert "u_maker" not in by                               # profile pages are not communities
    assert res.candidates[0].verdict == "focused"
    assert by["Composites"].examples[0] == "carbon fiber layup"


def test_failed_name_lookups_are_noted_not_fatal():
    class Down(FakeArchive):
        def subreddits_by_prefix(self, prefix, limit=15):
            from core.sources.reddit.archive import ArchiveResponse
            return ArchiveResponse(status=422, error="Timeout")

    res = find_subreddits(["carbon fiber"], seeds=["Composites"], client=Down(_archive().data),
                          now=NOW)
    # the seed is still measured, and its posters still lead elsewhere
    assert [c.subreddit for c in res.candidates] == ["Composites", "SpaceXLounge"]
    assert res.notes and "failed" in res.notes[0]
