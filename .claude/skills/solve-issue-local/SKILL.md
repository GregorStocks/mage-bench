---
name: solve-issue-local
description: Mage-bench repo gotchas for `/solve-issue`. Do not use solely for PR validation/submission (`create-pr-local`).
---

# Solve Issue Local

Supplement to global `/solve-issue`.

- Match CI's **Java 21** and a **Node 22** patch supported by Astro (check `npm version --json`, not just `node --version`).
- For stacked PRs, link the PR numbers bottom to top with `gh stack link`. Verify the GitHub stack and each parent SHA. A base branch alone does not create a GitHub stack.
- Before closing a new player harness issue, verify an authorized live game through the standard replay and reconcile its seat logs. Report scripted inference separately and keep personal login traces private.
- For Codex seats, compare public summary fragments, completed parts and the matching private rollout. The rollout alone can miss streamed text. Use the per-response usage records when checking the turn total.
- For Claude Code, request `--thinking-display summarized` and check completed blocks. Thinking token counts alone can accompany empty summaries. Verify `claudecode/toolUseId`, name and arguments against the seat log and disable parallel moves in the model request.
- For Antigravity, compare ACP editor summaries and tool IDs with the seat log and replay. The print-mode stream omits the editor summaries. ACP reports cumulative context occupancy during play and token usage in the final result.
- Use Makefile build targets so the Maven lock protects the game service package while it is copied. Python launches share one private JAR and lib directory per service. A direct `java -jar` from `target/` still depends on the mutable build directory.
- For `Mage.GameService` changes, also verify the packaged example in [doc/game-service.md](../../../doc/game-service.md) after `make build-game-service`.
- Without a TTY, `make website` can exit successfully with Astro running in the background. Check `cd website && npx astro dev status` and use `npx astro dev stop` there to clean up a server you started just for testing.
- In browser tests of decision review, wait for `#review-toggle:enabled` or the visible `#review-message` on a valid `?d=` link. The board can render before the review module loads.
- For stalled goldens, inspect observer snapshots with the `uv run mage-watch` command printed in `service.log` (keep `service.json` and `watch.json` out of artifacts).
- For historical decision reviews, check the seat's source tool result against the board. Even matching `game_seq` can show a different hand or combat step (game_20260309_003722_g1, decisions 47 and 174).
- If prompt/bridge/MCP/replay/export behavior changed, regenerate affected goldens, pass `check_export`, and include the [golden-test/references/pr-review.md](../golden-test/references/pr-review.md) verdict in the PR body.
- Revert incidental `"peer": true` churn in `website/package-lock.json`, delete the claimed issue file in the commit, run `/simplify`, and pass the issue filename to `submit-pr`.
