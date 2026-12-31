---
name: create-pr-local
description: Mage-bench repo gotchas for `/create-pr` (validation, golden review, lockfile cleanup). Do not use for full issue implementation (`solve-issue-local`).
---

# Create PR Local

Supplement to global `/create-pr`.

- If prompt rendering, bridge responses, MCP tool output, replay behavior, or export data changed, regenerate affected goldens before validating and follow [golden-test/references/pr-review.md](../golden-test/references/pr-review.md) — put the verdict in the PR description on every push.
- Match CI's **Java 21** (`JAVA_HOME` + `PATH`) — newer defaults break PMD.
- `make lint-md` scans `**/*.md` including `tmp/**/*.md`, and the hook blocks `/tmp/`. Keep scratch extracts non-`.md` or delete them before `make check`.
- Use `make check VERBOSE=1` for live output; default `quiet_check` stays silent during long subchecks.
- `npm ERR! EEXIST` or bogus stale `game-export.d.ts` on a clean tree usually means concurrent `npm install` raced.
- For Maven build-cache upgrades, keep standalone-goal caching disabled in shared `.mvn/jvm.config` (not generated `.mvn/maven.config`) and verify `dependency:build-classpath` preserves `target/classes`.
- Revert incidental `"peer": true` churn in `website/package-lock.json` before pushing.
