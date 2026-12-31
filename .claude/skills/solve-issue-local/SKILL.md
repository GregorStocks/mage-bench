---
name: solve-issue-local
description: Repo-specific build, test, and PR instructions for mage-bench issue solving.
---

# Mage-Bench: Solve Issue Local Instructions

This file provides repo-specific instructions for the global `/solve-issue` skill.

## Build & Test Commands

```bash
make check          # Full lint + typecheck + tests (the one command to rule them all)
make build          # Java build only
make test           # Python tests only
make lint           # Python lint only
```

- If you need live progress or a concrete failing sub-target, use `make check VERBOSE=1`. This runs every target sequentially, including website checks for a Java-only change. Regular `make check` selects targets from the diff.
- Match CI's Java 21 and use a Node 22 patch supported by Astro. Check `npm version --json` as well as `node --version`. A system npm with a fixed interpreter can run an older Node even after you prepend a newer one to `PATH`.
- For focused Java feedback, use `make test-java PL=Mage.Client.Bridge TEST=BridgeCallbackHandlerTest`. Both arguments accept comma-separated lists for changes spanning the server and bridge. This runs through the repository's Maven lock and refreshes dependencies. Still finish with `make check`.
- For game service changes, `make test-java PL=Mage.GameService` runs real headless games on Surefire's classpath. Also run the packaged example in `doc/game-service.md` after `make build-game-service`. The distribution has its own manifest and plugin loading, so passing tests alone can miss a broken jar.
- In one worktree, finish `make check` before starting a live game or golden suite. Maven replaces classes under `target/classes` during compilation. An already running server can fail with `NoClassDefFoundError` while loading an inner class for the first time, even if the class is present when you inspect it later.

## Code Review

After implementation, run `/simplify` to review the changed code for reuse, quality, and efficiency. Fix any issues found.

Also inspect `website/package-lock.json` before committing. `make check` / website tooling can add incidental `"peer": true` lockfile churn even when you did not intentionally change website dependencies; drop unrelated lockfile noise so the issue PR stays scoped.

If you run targeted Ruff fixes or formatting on "changed files only", remember that `git diff --name-only` omits newly added untracked files. Include untracked paths from `git status` too, or lint can still fail on the brand-new files you just created.

## Test Considerations

- Use `make test-golden` for stress runs too. Shuffle with a temporary pytest plugin loaded through `PYTEST_ADDOPTS="-rP -p <module>"`. Give every xdist worker the same seed. Keep case IDs stable because player names affect `snapshot_id`. For repeated runs, give each run its own temporary base directory. RSS is for the entire service tree, so count it once across workers.
- To inspect a stalled golden, use the printed `uv run mage-watch` command from the suite's `service.log`. The replay log can skip a change of decision maker when the board stays the same. A player tool can advance priority, so inspect the observer snapshot instead. Keep both `service.json` and `watch.json` out of test artifacts.

- If your code changes prompt rendering, bridge responses, MCP tool output, replay behavior, or exported game data, proactively search existing goldens for the affected prompt fragment or behavior and regenerate every impacted golden before moving on.
- For replay changes, use the [golden-test assertions](../golden-test/SKILL.md#assertions-before-regeneration) before regenerating. When `tests/golden/` changes, follow [Reviewing goldens on GitHub](../golden-test/references/pr-review.md) and include the verdict in each PR description.
- If you move a canonical file or schema path, search `conftest.py` and shared test fixtures for hardcoded repo paths before relying on the full test suite.
- If you move Python package roots, also search tests for hardcoded monkeypatch/import targets like `patch("old.module.symbol")`; they do not show up in import grep but will fail at runtime once the old module disappears.
- If you move Python tests across roots (for example out of `puppeteer/` into top-level `tests/`), also update repo plumbing that discovers or consumes them: `Makefile` lint/test targets, `src/magebench/cli/checks/quiet_check.py` triggers, pytest config location, and any website/utilities that read golden assets by path. The file move alone is not enough to keep `make check` green.

## Harness Epoch

If MCP tools, pilot logic, or priority semantics change enough to make game results non-comparable, bump `HARNESS_EPOCH` in `src/magebench/game/harness_epoch.py`.

## Post-Implementation Checklist

```markdown
- [ ] Implement the changes
- [ ] Add/update tests
- [ ] Run `make check` (lint, typecheck, tests)
- [ ] Delete the issue file and include deletion in the commit
- [ ] Run `/simplify` to review changed code
- [ ] Run `submit-pr` with the claimed issue filename. Include any golden review findings in the PR body.
```
