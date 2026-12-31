---
name: new-export-version
description: Bump the persisted game export schema version. Do not use for in-place changes or backfills that keep the current version number.
---

# New Export Version

Read [doc/export-schema.md](../../../doc/export-schema.md) and confirm a version bump is actually needed — strict typed loaders accept only `CURRENT_GAME_EXPORT_VERSION`, and old games are **never** re-exported from raw logs just for schema changes.

- Fail fast: do not add retired `up()`/`down()` version stacks or partial-payload tolerance.
- Default to a **code-only PR** (bulk export diffs overwhelm GitHub). If committed exports aren't migrated in the same PR, document the remaining scope and file a follow-up issue in `issues/`.
