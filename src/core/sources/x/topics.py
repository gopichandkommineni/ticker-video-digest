"""Topics: what to pull from X, and how to tell a tweet is about it.

A topic is the unit you research once or follow daily:

    terms       words, phrases and tickers searched across all of X
                ("carbon fiber", "Rocket Lab", RKLB → $RKLB or RKLB)
    accounts    X accounts whose tweets count — all of them, or (when the
                topic has terms) those that mention one
    ticker      optional: makes it a stock topic, so a noisy ticker (PATH,
                ON) only counts as "$PATH" or the company name
    lang        only tweets in this language ("en"; empty = any)
    min_likes   only tweets with at least this many likes (cuts spam and cost)
    replies     also count replies, not just tweets that start a thread

Retweets never count (the original does). Followed topics live in
config/x_topics.yaml (edited by `./run x add/follow/unfollow`, or by hand).
"""
import os
import re
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from core.sources.text import (
    cashtag_present,
    matched_terms,
    noisy_ticker,
    short_company_name,
    validate_name,
)

# This file is src/core/sources/x/topics.py; parents[4] is the repository.
_REPO = Path(__file__).resolve().parents[4]
_CONFIG = _REPO / "config" / "x_topics.yaml"

# X allows 512 characters a query; the window and filters need some of it.
_MAX_QUERY_CHARS = 512
_WINDOW_CHARS = 45               # " since_time:… until_time:…", added by the client
_MAX_GROUP_CHARS = 380
_ACCOUNT = re.compile(r"^[A-Za-z0-9_]{1,15}$")


def clean_account(name: str) -> str:
    """'@someone', 'x.com/someone', 'https://twitter.com/someone/' → 'someone'."""
    s = name.strip()
    s = re.sub(r"^(https?://)?(www\.)?(x|twitter)\.com/", "", s, flags=re.IGNORECASE)
    return s.strip("/").lstrip("@").split("/")[0].split("?")[0]


def _is_ticker(term: str) -> bool:
    bare = term.lstrip("$")
    return bare.isalpha() and bare.isupper() and len(bare) <= 6


class Topic(BaseModel):
    """What to pull from X."""

    name: str
    label: str = ""
    terms: list[str] = Field(default_factory=list)
    accounts: list[str] = Field(default_factory=list)
    ticker: str | None = None
    lang: str = "en"
    min_likes: int = Field(default=0, ge=0)
    replies: bool = False
    follow: bool = False
    # Days the first daily pull of a newly followed topic reads back.
    first_days: int = Field(default=7, ge=1, le=365)
    # Kept forever (True), or trimmed after a while (False).
    keep: bool = True

    @field_validator("terms")
    @classmethod
    def _terms(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for t in v:
            t = " ".join(str(t).replace('"', " ").split())
            if t and t not in out:
                out.append(t)
        return out

    @field_validator("accounts")
    @classmethod
    def _accounts(cls, v: list[str]) -> list[str]:
        out: list[str] = []
        for a in v:
            a = clean_account(str(a))
            if not a:
                continue
            if not _ACCOUNT.match(a):
                raise ValueError(f"{a!r} is not an X account name (letters, digits, _; max 15)")
            if a.lower() not in {o.lower() for o in out}:
                out.append(a)
        return out

    @field_validator("ticker")
    @classmethod
    def _ticker(cls, v: str | None) -> str | None:
        return v.strip().lstrip("$").upper() or None if v else None

    @field_validator("lang")
    @classmethod
    def _lang(cls, v: str) -> str:
        v = (v or "").strip().lower()
        if v and not re.fullmatch(r"[a-z]{2,3}", v):
            raise ValueError(f"lang {v!r}: use a language code like en, or leave it empty")
        return v

    @model_validator(mode="after")
    def _usable(self) -> "Topic":
        if not self.terms and not self.accounts:
            raise ValueError(f"topic {self.name!r} reads nothing: give terms and/or accounts")
        if len(self.term_group()) > _MAX_GROUP_CHARS:
            raise ValueError(f"topic {self.name!r}: the terms make a query longer than X "
                             "allows — use fewer or shorter terms")
        return self

    @property
    def title(self) -> str:
        return self.label or self.name

    # --- what X is asked -------------------------------------------------------

    def _term_query(self, term: str) -> str:
        if _is_ticker(term):
            bare = term.lstrip("$")
            # "$RKLB" as written, or a ticker that is an everyday word: only the
            # cashtag. A bare "RKLB": the cashtag or the word.
            if term.startswith("$") or noisy_ticker(bare):
                return f"${bare}"
            return f"${bare} OR {bare}"
        return f'"{term}"' if " " in term or not term.isalnum() else term

    def term_group(self) -> str:
        """The terms as one X search group: ($RKLB OR RKLB OR "Rocket Lab")."""
        if not self.terms:
            return ""
        parts = [self._term_query(t) for t in self.terms]
        return parts[0] if len(parts) == 1 and " OR " not in parts[0] else f"({' OR '.join(parts)})"

    def filters(self) -> str:
        out = ["-filter:retweets"]
        if not self.replies:
            out.append("-filter:replies")
        if self.lang:
            out.append(f"lang:{self.lang}")
        if self.min_likes:
            out.append(f"min_faves:{self.min_likes}")
        return " ".join(out)

    def queries(self) -> list[tuple[str, str]]:
        """What to search, as (query, role): one 'search' of all X for the terms,
        and 'account' searches of the accounts (with the terms, if any), split
        so no query passes X's length limit."""
        out: list[tuple[str, str]] = []
        group, filters = self.term_group(), self.filters()
        if group:
            out.append((f"{group} {filters}", "search"))
        # What is left for "(from:a OR from:b …)" once the terms, the filters
        # and the client's since_time/until_time (~45 characters) are added.
        room = _MAX_QUERY_CHARS - _WINDOW_CHARS - len(group) - len(filters) - 4
        chunk: list[str] = []
        for account in self.accounts:
            if chunk and len(" OR ".join(f"from:{a}" for a in [*chunk, account])) > room:
                out.append(self._account_query(chunk, group, filters))
                chunk = []
            chunk.append(account)
        if chunk:
            out.append(self._account_query(chunk, group, filters))
        return out

    @staticmethod
    def _account_query(accounts: list[str], group: str, filters: str) -> tuple[str, str]:
        froms = " OR ".join(f"from:{a}" for a in accounts)
        who = f"({froms})" if len(accounts) > 1 else froms
        return " ".join(p for p in (who, group, filters) if p), "account"

    # --- what counts -------------------------------------------------------------

    def is_account(self, author: str | None) -> bool:
        return bool(author) and author.lower() in {a.lower() for a in self.accounts}

    def term_hits(self, text: str) -> list[str]:
        """The terms *text* mentions; [] when none (or only a bare noisy ticker)."""
        hits = matched_terms(text, self.terms)
        if hits and self.ticker and noisy_ticker(self.ticker):
            others = [h for h in hits if h.lstrip("$").upper() != self.ticker]
            if not others and not cashtag_present(text, self.ticker):
                return []
        return hits

    def match(self, text: str, author: str | None) -> tuple[str, str] | None:
        """Is a tweet with *text* by *author* about this topic?

        X's search matches loosely (a term in a link, a name, a quoted tweet),
        so every result is checked here with whole-word patterns. Returns
            ("account", "@name[: terms]")   a tweet by one of the topic's accounts
            ("search", "term, term")         a term in the tweet's own text
        or None.
        """
        hits = self.term_hits(text) if self.terms else []
        if self.is_account(author) and (hits or not self.terms):
            return "account", f"@{author}" + (f": {', '.join(hits)}" if hits else "")
        return ("search", ", ".join(hits)) if hits else None


def stock_topic(ticker: str, company: str | None = None, **kw: object) -> Topic:
    """A topic for one stock: its cashtag, and the company's short name."""
    ticker = ticker.strip().lstrip("$").upper()
    terms = [f"${ticker}"]
    short = short_company_name(company)
    if short and short.upper() != ticker:
        terms.append(short)
    return Topic(name=f"${ticker}", label=ticker, terms=terms, ticker=ticker, **kw)


# --- config/x_topics.yaml ----------------------------------------------------------

_HEADER = """\
# X (Twitter) topics — what the X source pulls.
#
#   terms       words/phrases/tickers searched across all of X
#   accounts    X accounts whose tweets count (all of them, or with terms:
#               those that mention one)
#   lang        language code (default en; "" = any)
#   min_likes   only tweets with at least this many likes
#   replies     true: replies count too (default: only thread starters)
#   follow: true   pulled by the daily job (x_daily.yml) — costs money daily
#
# Edit by hand or with `./run x add|follow|unfollow|remove`.
# See docs/specs/x-topics-v1.md.
"""


def config_path() -> Path:
    """X_TOPICS_PATH if set, else config/x_topics.yaml."""
    override = os.environ.get("X_TOPICS_PATH", "").strip()
    return Path(override) if override else _CONFIG


def load_topics(path: Path | None = None) -> dict[str, Topic]:
    """Every topic in the config file, by name. {} when there is no file."""
    path = path or config_path()
    if not path.exists():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {str(name): Topic(name=str(name), **(spec or {}))
            for name, spec in (raw.get("topics") or {}).items()}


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


__all__ = ["Topic", "clean_account", "config_path", "load_topics", "save_topics",
           "stock_topic", "validate_name"]
