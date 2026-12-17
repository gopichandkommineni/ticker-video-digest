"""The normalized item every content source returns.

One shape for a Reddit post, a Reddit comment, a tweet, a YouTube video or a
Substack post, so the analysis layer can read any of them the same way.
Source-specific fields go in `extra` rather than growing the shared shape.
"""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

ItemKind = Literal["post", "comment"]
ExtraValue = str | int | float | bool | None


class ContentItem(BaseModel):
    """One piece of content: a post, or a comment on one."""

    source: str                       # "reddit", "x"; later "youtube", "substack"
    item_id: str                      # the source's own id, unique within the source
    kind: ItemKind = "post"
    url: str = ""
    author: str = ""
    title: str = ""                   # empty for comments and tweets
    text: str = ""                    # the body: selftext, comment, transcript…
    published_at: datetime
    community: str = ""               # the subreddit / channel / publication
    score: int = 0                    # upvotes, likes
    comment_count: int = 0
    parent_id: str | None = None      # for a comment: what it replies to
    extra: dict[str, ExtraValue] = Field(default_factory=dict)

    @property
    def full_text(self) -> str:
        """Title and body together — what term matching reads."""
        return f"{self.title}\n{self.text}" if self.title else self.text
