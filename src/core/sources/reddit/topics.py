"""Topics: what to pull from Reddit, and how to tell a post is about it.

A topic is the unit you research once or follow daily:

    terms              words and phrases that mark a post as on-topic
    own_subreddits     communities that ARE the topic: every post counts
    search_subreddits  communities where the topic comes up: only posts that
                       mention a term count
    users              Reddit users whose posts and comments count — all of
                       them, or (when the topic has terms) those that mention one
    match_comments     also keep comments in the topic's subreddits that
                       mention a term (a discussion inside a daily thread)
    ticker             optional: makes it a stock topic, so a noisy ticker
                       (PATH, ON) only counts as "$PATH" or the company name

Followed topics live in config/reddit_topics.yaml (edited by
`./run reddit add/follow/unfollow`, or by hand). Stock topics are not stored
there: the dashboard builds one per stock in its universe at run time.
"""
import os
import re
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from core.sources.text import cashtag_present, matched_terms, noisy_ticker

# This file is src/core/sources/reddit/topics.py; parents[4] is the repository.
_REPO = Path(__file__).resolve().parents[4]
_CONFIG = _REPO / "config" / "reddit_topics.yaml"

# Searched by stock topics when no general list is configured.
DEFAULT_SEARCH_SUBREDDITS = ["wallstreetbets", "stocks", "investing", "options", "StockMarket"]

_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")


def clean_subreddit(name: str) -> str:
    """'r/RKLB', '/r/RKLB', ' RKLB ' → 'RKLB'."""
    return re.sub(r"^/?r/", "", name.strip(), flags=re.IGNORECASE).strip().strip("/")


def clean_user(name: str) -> str:
    """'u/someone', '/u/someone', '@someone' → 'someone'."""
    return re.sub(r"^(/?u/|@)", "", name.strip(), flags=re.IGNORECASE).strip().strip("/")


def slugify(text: str) -> str:
    """'Carbon Composites!' → 'carbon-composites'."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:63] or "topic"


class Topic(BaseModel):
    """What to pull, and where."""

    name: str
    label: str = ""
    terms: list[str] = Field(default_factory=list)
    own_subreddits: list[str] = Field(default_factory=list)
    search_subreddits: list[str] = Field(default_factory=list)
    users: list[str] = Field(default_factory=list)
    match_comments: bool = True
    ticker: str | None = None
    follow: bool = False
    # Days the first daily pull of a newly followed topic reads back.
    first_days: int = Field(default=30, ge=1, le=3650)
    # Kept forever (True) or trimmed with the rolling 90-day/quiet-post rules
    # (False, for the stock topics the daily job rebuilds every day).
    keep: bool = True

    @field_validator("terms")
    @classmethod
    def _terms(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for t in v:
            t = " ".join(str(t).split())
            if t and t not in out:
                out.append(t)
        return out

    @field_validator("own_subreddits", "search_subreddits")
    @classmethod
    def _subs(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for s in v:
            s = clean_subreddit(str(s))
            if s and s.lower() not in {o.lower() for o in out}:
                out.append(s)
        return out

    @field_validator("users")
    @classmethod
    def _users(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for u in v:
            u = clean_user(str(u))
            if u and u.lower() not in {o.lower() for o in out}:
                out.append(u)
        return out

    @field_validator("ticker")
    @classmethod
    def _ticker(cls, v: str | None) -> str | None:
        return v.strip().lstrip("$").upper() or None if v else None

    @model_validator(mode="after")
    def _usable(self) -> "Topic":
        if not self.own_subreddits and not self.search_subreddits and not self.users:
            raise ValueError(f"topic {self.name!r} reads nothing: give subreddits "
                             "(own or search) or users")
        if self.search_subreddits and not self.terms:
            raise ValueError(f"topic {self.name!r} searches subreddits but has no terms to match")
        return self

    @property
    def title(self) -> str:
        return self.label or self.name

    def subreddits(self) -> list[str]:
        """Every subreddit this topic reads, own first."""
        own = {s.lower() for s in self.own_subreddits}
        return self.own_subreddits + [s for s in self.search_subreddits if s.lower() not in own]

    def is_own(self, subreddit: str) -> bool:
        return subreddit.lower() in {s.lower() for s in self.own_subreddits}

    def is_search(self, subreddit: str) -> bool:
        return subreddit.lower() in {s.lower() for s in self.search_subreddits}

    def is_user(self, author: str | None) -> bool:
        return bool(author) and author.lower() in {u.lower() for u in self.users}

    def term_hits(self, text: str) -> list[str]:
        """The terms *text* mentions; [] when none (or only a bare noisy ticker)."""
        hits = matched_terms(text, self.terms)
        if hits and self.ticker and noisy_ticker(self.ticker):
            # A bare everyday-word ticker proves nothing: require $TICKER or
            # another term (the company name).
            others = [h for h in hits if h.lstrip("$").upper() != self.ticker]
            if not others and not cashtag_present(text, self.ticker):
                return []
        return hits

    def _by_user(self, author: str | None, text: str) -> tuple[str, str] | None:
        if not self.is_user(author):
            return None
        if not self.terms:
            return "user", f"u/{author}"
        hits = self.term_hits(text)
        return ("user", f"u/{author}: {', '.join(hits)}") if hits else None

    def match(self, subreddit: str, text: str, author: str | None = None) -> tuple[str, str] | None:
        """Is a post in *subreddit* with *text* by *author* about this topic?

        Returns (via, matched):
            ("subreddit", name)       a post in an own subreddit
            ("user", "u/name…")       a post by one of the topic's users
            ("search", "term, term")  a term hit in a search subreddit
        or None. The strongest evidence wins, in that order.
        """
        if self.is_own(subreddit):
            return "subreddit", subreddit
        by_user = self._by_user(author, text)
        if by_user:
            return by_user
        if not self.is_search(subreddit):
            return None
        hits = self.term_hits(text)
        return ("search", ", ".join(hits)) if hits else None

    def match_comment(self, subreddit: str, text: str,
                      author: str | None = None) -> tuple[str, str] | None:
        """Is a comment about this topic? A comment counts when one of the
        topic's users wrote it, or when it mentions a term in any of the
        topic's subreddits — an own subreddit's comments don't all count."""
        by_user = self._by_user(author, text)
        if by_user:
            return by_user
        if not self.match_comments or subreddit.lower() not in {
                s.lower() for s in self.subreddits()}:
            return None
        hits = self.term_hits(text)
        return ("search", ", ".join(hits)) if hits else None


def stock_topic(ticker: str, terms: list[str], own: list[str], search: list[str]) -> Topic:
    """The daily topic for one stock in the dashboard's universe."""
    ticker = ticker.upper()
    return Topic(
        name=f"${ticker}", label=ticker, terms=terms, own_subreddits=own,
        search_subreddits=search or list(DEFAULT_SEARCH_SUBREDDITS), ticker=ticker,
        follow=True, first_days=7, keep=False,
        # 64 stocks × the general list would cost hundreds of comment searches a
        # day; the digest reads posts and their top comments instead.
        match_comments=False,
    )


# --- config/reddit_topics.yaml ----------------------------------------------------

_HEADER = """\
# Reddit topics — what the Reddit source pulls, beyond the stocks in the
# universe (those are built automatically from config/themes.yaml and
# config/ticker_subreddits.yaml).
#
#   terms              words/phrases that mark a post as on-topic
#   own_subreddits     every post there counts
#   search_subreddits  only posts that mention a term count
#   users              Reddit users whose posts + comments count (all of them,
#                      or with terms: those that mention one)
#   match_comments     also keep comments that mention a term (default true)
#   follow: true       pulled by the daily job (reddit_ingest.yml)
#
# Edit by hand or with `./run reddit add|follow|unfollow|remove`.
# See docs/specs/reddit-topics-v2.md.
"""


def config_path() -> Path:
    """REDDIT_TOPICS_PATH if set, else config/reddit_topics.yaml."""
    override = os.environ.get("REDDIT_TOPICS_PATH", "").strip()
    return Path(override) if override else _CONFIG


def load_topics(path: Path | None = None) -> dict[str, Topic]:
    """Every topic in the config file, by name. {} when there is no file."""
    path = path or config_path()
    if not path.exists():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    out: dict[str, Topic] = {}
    for name, spec in (raw.get("topics") or {}).items():
        out[str(name)] = Topic(name=str(name), **(spec or {}))
    return out


def save_topics(topics: dict[str, Topic], path: Path | None = None) -> Path:
    """Write the config file (sorted by name), keeping its explanatory header."""
    path = path or config_path()
    body = {"topics": {
        name: t.model_dump(exclude={"name"}, exclude_defaults=True)
        for name, t in sorted(topics.items())
    }}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_HEADER + "\n" + yaml.safe_dump(body, sort_keys=False, allow_unicode=True),
                    encoding="utf-8")
    return path


def validate_name(name: str) -> str:
    """A config topic name: lowercase letters, digits and dashes."""
    if not _SLUG.match(name):
        raise ValueError(f"topic name {name!r}: use lowercase letters, digits and dashes "
                         f"(e.g. {slugify(name)!r})")
    return name
