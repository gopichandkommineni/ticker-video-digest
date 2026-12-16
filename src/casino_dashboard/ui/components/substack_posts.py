"""'What Substack is saying' — newsletter posts on the Ticker Detail page.

The stock's posts from the last 30 days, newest first: linked title,
newsletter (⭐ when it is on your followed list), date, 🔒 when paid, likes and
comments, and the first lines of Substack's preview. The newest few are shown;
the rest sit in an expander. Text comes from the newsletters, so it is escaped
before it reaches Markdown. See docs/specs/substack-ingestion-v1.md §7.
"""
from datetime import datetime

import streamlit as st

from casino_dashboard.ui.components.reddit_digest import _safe_url, _short, md_escape

SHOWN = 5

DISCLAIMER = (
    "Posts by independent Substack writers, found by searching Substack and "
    "reading the newsletters you follow. Their views, not checked by anyone — "
    "🔒 posts are paid, so only the preview is shown. Not investment advice."
)


def post_markdown(post: dict) -> str:
    """One post: linked title, a line of who/when/engagement, then the preview."""
    title = md_escape(_short(post.get("title") or "Untitled", 140))
    url = post.get("url") or ""
    head = f"**[{title} ↗]({_safe_url(url)})**" if url.startswith("https://") else f"**{title}**"
    if post.get("audience", "everyone") != "everyone":
        head = f"🔒 {head}"

    meta = []
    pub = post.get("publication") or ""
    if pub:
        meta.append(("⭐ " if post.get("followed_handle") else "") + md_escape(pub))
    if post.get("author") and post["author"] != pub:
        meta.append(md_escape(post["author"]))
    published = post.get("published_at") or ""
    try:
        dt = datetime.fromisoformat(published)
        meta.append(f"{dt:%b} {dt.day}")
    except ValueError:
        pass
    if post.get("reaction_count"):
        meta.append(f"♥ {post['reaction_count']}")
    if post.get("comment_count"):
        meta.append(f"💬 {post['comment_count']}")
    if post.get("wordcount"):
        meta.append(f"{max(1, round(post['wordcount'] / 230))} min read")
    lines = [head, ":gray[" + " · ".join(meta) + "]"] if meta else [head]

    preview = post.get("subtitle") or post.get("preview") or ""
    if preview:
        lines.append(md_escape(_short(preview, 220)))
    return "  \n".join(lines)


def render_substack_posts(posts: list[dict]) -> None:
    """Render the section body. *posts* is newest first (see db.load_recent)."""
    if not posts:
        st.caption("No Substack posts about this stock in the last 30 days — they appear "
                   "after the daily Substack job finds some.")
        return
    followed = sum(1 for p in posts if p.get("followed_handle"))
    paid = sum(1 for p in posts if p.get("audience", "everyone") != "everyone")
    summary = f"{len(posts)} posts in the last 30 days"
    if followed:
        summary += f" · {followed} from newsletters you follow ⭐"
    if paid:
        summary += f" · {paid} paid 🔒"
    st.caption(summary)
    for post in posts[:SHOWN]:
        st.markdown(post_markdown(post))
    if len(posts) > SHOWN:
        with st.expander(f"{len(posts) - SHOWN} more"):
            for post in posts[SHOWN:]:
                st.markdown(post_markdown(post))
    st.caption(DISCLAIMER)
