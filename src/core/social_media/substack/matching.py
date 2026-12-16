"""Which stocks does a Substack post really talk about?

A search for `RKLB` returns whatever Substack ranks as relevant, and a
newsletter you follow writes about many things. Both are checked here before a
post is linked to a stock (docs/specs/substack-ingestion-v1.md §4):

- `$TICKER`, `(TICKER)` or `NASDAQ: TICKER` always count;
- the bare ticker as a whole upper-case word counts, except for tickers that
  are everyday words or two letters (PATH, AG, BB, MU …);
- the company's name counts — the short name ("Rocket Lab") and, where it is
  distinctive, its core ("Arista Networks" → "Arista"). Names that are generic
  phrases ("Quantum Computing") never count on their own.

A bare ticker, and a name that is also an ordinary word or a person, are
weaker evidence: they only count when the post also reads like it is about
markets: market words in
English, Spanish, Portuguese or Chinese, any cashtag, a dollar amount or a
percentage. Found live on 2026-12-16 without this: "The PWR" was a
women's rugby league, "Quanta" a science magazine, "Eaton" a person.
"""
import re
from collections.abc import Iterable

from core.social_media.reddit.ingest.pipeline import short_company_name
from core.social_media.reddit.subreddit_match import _COMMON_WORD_TICKERS

# Trailing words dropped to get a name's core ("Coinbase Global" → "Coinbase").
_GENERIC_TAIL = {
    "technology", "technologies", "group", "global", "networks", "communications",
    "computing", "services", "industries", "infrastructure", "internet", "n", "v",
    "oyj", "pbc", "developments", "solutions", "security", "defense", "&",
}
# Names (or cores) too generic to prove anything: a headline about "Quantum
# Computing" is not about QUBT, nor "Uranium Energy" about UEC.
_GENERIC_NAMES = {
    "quantum computing", "uranium energy", "quantum", "circle", "planet", "energy",
    "digital", "power", "micro", "super", "red", "united", "western",
    "powell",   # Powell Industries → "Powell" would be every post about Jerome Powell
}
# Names that are also ordinary words, people or other things: they count only
# with market context, like a bare ticker ("Ondas Gravitacionais", the film
# "Blackberry", "Lee Eaton", Quanta Magazine, the god Kratos).
_AMBIGUOUS_NAMES = {
    "ondas", "blackberry", "eaton", "quanta", "kratos", "iridium", "keel", "coherent",
    "nokia", "oklo", "poet",
}


def noisy_ticker(ticker: str) -> bool:
    """Tickers that are everyday words or too short to count on their own."""
    return len(ticker) <= 2 or ticker.lower() in _COMMON_WORD_TICKERS


def company_names(company: str | None) -> list[str]:
    """The names a post might use for a company, most specific first."""
    short = short_company_name(company)
    if not short:
        return []
    names = [short]
    words = short.split()
    while len(words) > 1 and words[-1].lower() in _GENERIC_TAIL:
        words.pop()
    core = " ".join(words)
    if core != short and len(core) >= 4:
        names.append(core)
    return [n for n in names if n.lower() not in _GENERIC_NAMES]


def search_queries(ticker: str, company: str | None) -> list[str]:
    """What to search Substack for: the ticker, then the company's short name."""
    queries = [ticker]
    short = short_company_name(company)
    if short and short.upper() != ticker and short.lower() not in _GENERIC_NAMES:
        queries.append(short)
    return queries


_MARKET_WORDS = re.compile(
    r"\b(stocks?|shares?|shareholders?|earnings|revenue|valuation|investors?|investing|"
    r"investment|portfolio|guidance|market cap|analysts?|EPS|P/E|tickers?|dividends?|"
    r"bull(?:ish)?|bear(?:ish)?|price target|NASDAQ|NYSE|equit(?:y|ies)|"
    r"Q[1-4]|FY\d{2,4}|backlog|margins?|acciones|inversi[oó]n|tesis|bolsa|a[cç][oõ]es)\b"
    r"|\$[A-Z]{1,5}\b"                 # any cashtag: $NVDA
    r"|\$\s?\d"                          # a dollar amount: $7.2B, $ 145
    r"|\d%"                               # a percentage: 4%
    r"|[股財财營营盤盘]|美股|估值",         # Chinese market words: stock, earnings, revenue …
    re.I,
)


def _strong_patterns(ticker: str) -> list[re.Pattern]:
    t = re.escape(ticker)
    return [
        re.compile(rf"\${t}(?![A-Za-z0-9])"),                       # $RKLB
        re.compile(rf"\(\s*{t}\s*\)"),                               # (RKLB)
        re.compile(rf"\b(?:NASDAQ|NYSE|NYSEARCA|AMEX|TSX)\s*:\s*{t}\b"),  # NASDAQ: RKLB
    ]


def _name_pattern(name: str) -> re.Pattern:
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])")


def match_post(text: str, ticker: str, company: str | None) -> str | None:
    """What in *text* shows it is about *ticker* (e.g. "$RKLB", "Rocket Lab"),
    or None when nothing does."""
    if not text:
        return None
    for pat in _strong_patterns(ticker):
        m = pat.search(text)
        if m:
            return m.group(0).strip()
    names = company_names(company)
    for name in names:
        if name.lower() not in _AMBIGUOUS_NAMES and _name_pattern(name).search(text):
            return name
    if not _MARKET_WORDS.search(text):
        return None
    if not noisy_ticker(ticker):
        m = re.search(rf"(?<![A-Za-z0-9$]){re.escape(ticker)}(?![A-Za-z0-9])", text)
        if m:
            return m.group(0)
    for name in names:
        if name.lower() in _AMBIGUOUS_NAMES and _name_pattern(name).search(text):
            return name
    return None


def match_universe(
    text: str, tickers: Iterable[str], names: dict[str, str],
) -> dict[str, str]:
    """Every stock in *tickers* that *text* mentions → what matched."""
    hits: dict[str, str] = {}
    for ticker in tickers:
        m = match_post(text, ticker, names.get(ticker))
        if m:
            hits[ticker] = m
    return hits
