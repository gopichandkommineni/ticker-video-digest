"""Social-media tools that sit on top of the content sources.

The pulling of content itself lives in `core.sources` (one standalone package
per source). What remains here is stock-specific: ApeWisdom mention counts,
the ticker → subreddit resolver and discovery tools, the daily Reddit digest,
Substack ingestion and the X client. Import the submodule you need; this
package imports nothing on its own, so importing any of them stays cheap.
"""
