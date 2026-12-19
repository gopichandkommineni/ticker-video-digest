"""Term matching shared by the content sources.

A source pulls candidates (a subreddit's posts, a search's hits) and then
decides here, locally and deterministically, whether each one is about the
topic. Archives' own text search matches substrings ("PATH" in "Paired-Path"),
so every hit is re-checked with these whole-word patterns.
"""
import re

_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")


def slugify(text: str) -> str:
    """'Carbon Composites!' → 'carbon-composites' (a topic name)."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:63] or "topic"


def validate_name(name: str) -> str:
    """A config topic name: lowercase letters, digits and dashes."""
    if not _SLUG.match(name):
        raise ValueError(f"topic name {name!r}: use lowercase letters, digits and dashes "
                         f"(e.g. {slugify(name)!r})")
    return name

# Tickers that are everyday English words: on their own they prove nothing.
# For these, only "$PATH" (or the company's name) counts as a mention.
COMMON_WORD_TICKERS = frozenset({
    "path", "poet", "coin", "hut", "net", "app", "cake", "eat", "open", "run",
    "lite",   # r/Liteaccess is Lite Access Technologies (LTE.V), not Lumentum
    "car", "all", "key", "gold", "cash", "play", "love", "fire", "real", "air",
    "well", "fun", "live", "nice", "best", "free", "step", "form", "site",
    "arm", "on", "it", "up", "so", "by", "we", "me", "go", "big", "new",
})

_LEGAL_SUFFIXES = {
    "inc", "incorporated", "corp", "corporation", "co", "company", "ltd", "limited",
    "plc", "llc", "lp", "holdings", "holding", "nv", "sa", "se", "ag", "the",
}


def short_company_name(name: str | None) -> str | None:
    """'Applied Optoelectronics, Inc.' → 'Applied Optoelectronics'.

    Legal suffixes and punctuation go; the distinctive words stay. None when
    nothing useful is left.
    """
    if not name:
        return None
    words = re.sub(r"[^\w\s&'-]", " ", name).split()
    while words and words[-1].lower() in _LEGAL_SUFFIXES:
        words.pop()
    while words and words[0].lower() == "the":
        words.pop(0)
    short = " ".join(words).strip()
    return short if len(short) >= 3 else None


def noisy_ticker(ticker: str) -> bool:
    """Tickers that are everyday words or too short to search on their own."""
    return len(ticker) <= 2 or ticker.lower() in COMMON_WORD_TICKERS


def ticker_terms(ticker: str, company: str | None) -> list[str]:
    """The terms that find a stock: the ticker, then the company's short name."""
    terms = [ticker.upper()]
    short = short_company_name(company)
    if short and short.upper() != ticker.upper():
        terms.append(short)
    return terms


def term_pattern(term: str) -> re.Pattern[str]:
    """Whole-word pattern for *term*.

    A ticker-shaped term (all capitals, optionally $-prefixed: "PATH", "$RKLB")
    matches case-sensitively, with or without the $ — so "PATH" finds "$PATH"
    and "PATH calls" but not "Paired-Path" or "career path". Anything else
    ("carbon fiber") matches case-insensitively as a whole phrase, with any
    whitespace between its words.
    """
    t = term.strip()
    bare = t.lstrip("$")
    if bare.isalpha() and bare.isupper():
        return re.compile(rf"(?<![A-Za-z0-9])\$?{re.escape(bare)}(?![A-Za-z0-9])")
    phrase = r"\s+".join(re.escape(w) for w in t.split())
    return re.compile(rf"(?<![A-Za-z0-9]){phrase}(?![A-Za-z0-9])", re.IGNORECASE)


def matched_terms(text: str, terms: list[str]) -> list[str]:
    """The terms that appear in *text* as whole words, in the order given."""
    return [t for t in terms if t.strip() and term_pattern(t).search(text or "")]


def cashtag_present(text: str, ticker: str) -> bool:
    """True when *text* has the unambiguous $TICKER form."""
    return bool(re.search(rf"\${re.escape(ticker)}(?![A-Za-z0-9])", text or ""))
