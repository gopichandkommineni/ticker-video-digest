"""Finding the subreddits where a topic is discussed — for any topic.

`find_subreddits(["carbon fiber", "carbon composite"])` returns candidates with
the evidence for each, and writes nothing: you pick which to pull. Three ways
in, all built on archive reads that work (no text search):

1. **Names** — subreddits whose name starts with a term or one of its words
   ("composite" → r/Composites, "carbonfiber" → r/CarbonFiber).
2. **Seeds** — subreddits you already know are relevant (r/RKLB for a topic
   that grew out of Rocket Lab).
3. **Authors** — the people who wrote matching posts in the candidates above:
   each one's own recent posts are read, and every subreddit where they
   mention the topic becomes a candidate. This finds communities whose names
   say nothing about the topic.

Each candidate is then measured: its posts over the last `days` are read
(capped) and the share that mention a term decides the verdict:

    focused    a real share of its posts are about the topic — pull every post
    discusses  the topic comes up there, among much else — search it
    weak       too little evidence
    excluded   NSFW, quarantined, or a user's profile page
"""
import logging
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field

from core.sources.reddit.archive import ArchiveClient
from core.sources.reddit.topics import clean_subreddit
from core.sources.text import matched_terms

logger = logging.getLogger(__name__)

Verdict = Literal["focused", "discusses", "weak", "excluded"]
_ORDER = {"focused": 0, "discusses": 1, "weak": 2, "excluded": 3}
_NOT_PEOPLE = {"", "[deleted]", "[unknown]", "automoderator"}
_STOPWORDS = {
    "the", "and", "for", "with", "from", "into", "about", "this", "that", "what",
    "how", "why", "are", "was", "will", "news", "stock", "stocks",
}


class FindConfig(BaseModel):
    days: int = Field(default=30, ge=1, le=365)
    measure_posts: int = 500          # posts read per candidate
    max_candidates: int = 25          # candidates measured, in total
    prefix_results: int = 10          # name lookups: subreddits kept per prefix
    min_members: int = 50             # name matches smaller than this are skipped
    authors: int = 8                  # people followed to their other subreddits
    author_posts: int = 100
    focused_share: float = 0.2
    min_matches: int = 3


class Candidate(BaseModel):
    subreddit: str
    members: int = 0
    description: str = ""
    found_via: list[str] = Field(default_factory=list)    # name | seed | authors
    posts_read: int = 0
    matching: int = 0
    share: float = 0.0
    complete: bool = True
    verdict: Verdict = "weak"
    examples: list[str] = Field(default_factory=list)     # titles of matching posts


class FindResult(BaseModel):
    terms: list[str]
    days: int
    candidates: list[Candidate] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    def by_verdict(self, *verdicts: Verdict) -> list[Candidate]:
        return [c for c in self.candidates if c.verdict in verdicts]


def name_prefixes(terms: list[str]) -> list[str]:
    """What to look subreddit names up by: each term squashed ('carbon fiber' →
    'carbonfiber') and each distinctive word in it ('carbon', 'fiber')."""
    out: list[str] = []
    for term in terms:
        bare = term.lstrip("$")
        squashed = re.sub(r"[^A-Za-z0-9]", "", bare).lower()
        words = [w.lower() for w in re.findall(r"[A-Za-z0-9]+", bare)]
        for p in [squashed, *words]:
            if len(p) >= 3 and p not in _STOPWORDS and p not in out:
                out.append(p)
    return out


def _excluded(name: str, meta: dict | None) -> bool:
    if name.lower().startswith("u_"):
        return True
    return bool(meta and (meta.get("over18") or meta.get("quarantine")))


def find_subreddits(
    terms: list[str],
    seeds: list[str] | None = None,
    *,
    client: ArchiveClient | None = None,
    cfg: FindConfig | None = None,
    now: datetime | None = None,
) -> FindResult:
    """Candidate subreddits for *terms*, measured and ranked. Writes nothing."""
    cfg = cfg or FindConfig()
    client = client or ArchiveClient()
    now = now or datetime.now(tz=UTC)
    after = now - timedelta(days=cfg.days)
    result = FindResult(terms=terms, days=cfg.days)
    found: dict[str, Candidate] = {}
    metas: dict[str, dict] = {}

    def add(name: str, via: str, meta: dict | None = None) -> None:
        name = clean_subreddit(name)
        if not name or (via == "authors" and name.lower().startswith("u_")):
            return
        key = name.lower()
        if key not in found:
            if len(found) >= cfg.max_candidates:
                return
            found[key] = Candidate(subreddit=name)
        if via not in found[key].found_via:
            found[key].found_via.append(via)
        if meta:
            metas[key] = meta

    for seed in seeds or []:
        add(seed, "seed")
    for prefix in name_prefixes(terms):
        resp = client.subreddits_by_prefix(prefix, cfg.prefix_results)
        if not resp.ok:
            result.notes.append(f"name lookup '{prefix}' failed: {resp.error or resp.status}")
            continue
        for meta in resp.items:
            name = str(meta.get("display_name") or "")
            if int(meta.get("subscribers") or 0) >= cfg.min_members:
                add(name, "name", meta)

    authors: Counter[str] = Counter()
    measured: set[str] = set()

    def measure(key: str) -> None:
        cand = found[key]
        measured.add(key)
        meta = metas.get(key) or client.subreddit(cand.subreddit) or {}
        cand.subreddit = str(meta.get("display_name") or cand.subreddit)
        cand.members = int(meta.get("subscribers") or 0)
        cand.description = " ".join(str(meta.get("public_description") or "").split())[:200]
        if _excluded(cand.subreddit, meta):
            cand.verdict = "excluded"
            return
        read = client.posts(subreddit=cand.subreddit, after=after, before=now,
                            max_items=cfg.measure_posts)
        cand.posts_read = len(read.items)
        cand.complete = read.complete
        for post in read.items:
            text = f"{post.get('title') or ''}\n{post.get('selftext') or ''}"
            if matched_terms(text, terms):
                cand.matching += 1
                if len(cand.examples) < 3:
                    cand.examples.append(str(post.get("title") or "")[:120])
                author = str(post.get("author") or "")
                if author.lower() not in _NOT_PEOPLE:
                    authors[author] += 1
        cand.share = cand.matching / cand.posts_read if cand.posts_read else 0.0
        if cand.matching >= cfg.min_matches and cand.share >= cfg.focused_share:
            cand.verdict = "focused"
        elif cand.matching >= cfg.min_matches:
            cand.verdict = "discusses"
        else:
            cand.verdict = "weak"

    for key in list(found):
        measure(key)

    for author, _ in authors.most_common(cfg.authors):
        read = client.posts(author=author, after=after, before=now, max_items=cfg.author_posts)
        for post in read.items:
            text = f"{post.get('title') or ''}\n{post.get('selftext') or ''}"
            if post.get("subreddit") and matched_terms(text, terms):
                add(str(post["subreddit"]), "authors")
    for key in list(found):
        if key not in measured:
            measure(key)

    result.candidates = sorted(found.values(),
                               key=lambda c: (_ORDER[c.verdict], -c.matching, -c.members))
    return result
