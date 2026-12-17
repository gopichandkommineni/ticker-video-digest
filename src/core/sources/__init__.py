"""Content sources: the ingestion layer, one standalone package per source.

Each source pulls content about any *topic* (keywords, a ticker, a community,
a person) and stores it in its own database, in a shape the analysis layer can
read without knowing where it came from. Nothing here knows about the stock
universe, the dashboard, or any LLM: those are consumers.

    core.sources.models      ContentItem, the normalized item every source returns
    core.sources.text        term matching shared by the sources
    core.sources.error_log   why outside calls failed, for run reports
    core.sources.reddit      Reddit, via the Arctic Shift archive
    core.sources.x           X (Twitter), via a paid reseller

See src/core/sources/README.md, docs/specs/reddit-topics-v2.md and x-topics-v1.md.
"""
