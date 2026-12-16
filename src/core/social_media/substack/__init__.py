"""Substack — finance newsletters, for every stock in the universe.

`client` reads substack.com's (undocumented) JSON endpoints; `matching` decides
which stocks a post is really about; `db` is data/substack.db; `pipeline`
runs one daily ingestion. See docs/specs/substack-ingestion-v1.md.
"""
from core.social_media.substack.client import (
    Publication,
    SubstackError,
    SubstackPost,
    Writer,
)

__all__ = ["Publication", "SubstackError", "SubstackPost", "Writer"]
