# `docs/archive/` — historical snapshots

> ## ⚠️ Assume everything in this folder is out of date.
>
> These are point-in-time snapshots, kept because they explain how the project
> got to where it is. They are **not** a description of how it works today.
> For that, read [`docs/start-here/`](../start-here/01-what-is-this.md).

| Doc | What it is | As of |
|---|---|---|
| [ingestion-ledger-gaps-v1.md](ingestion-ledger-gaps-v1.md) | The FinTwit tweet archive's per-account-per-day ledger (the package was removed 2026-12-17; see `docs/specs/x-topics-v1.md`) | 2026-06 |
| [ingestion-worker-pool-v1.md](ingestion-worker-pool-v1.md) | The FinTwit worker pool: parallel fetching with backoff | 2026-06 |
| [pr-b-cutover-plan.md](pr-b-cutover-plan.md) | Moving FinTwit production onto that worker pool | 2026-06 |
| [reorg-plan-v1.md](reorg-plan-v1.md) | The restructure that produced today's `src/` layout — and why the repo, package and product names still don't match | 2026-08-01 |
| [project-context-v2.md](project-context-v2.md) | Full status snapshot: what was built, decided, and open | 2026-05-16 |
| [project-context-v1.md](project-context-v1.md) | The earlier version of the same | 2026-05-06 |

Both project-context documents predate the `src/` reorganisation, so their file
paths are wrong. Their *decisions and reasoning* are still worth reading; their
directory listings are not.

Nothing here should be updated. If a fact in one of these is still true and
still matters, write it down somewhere current instead.
