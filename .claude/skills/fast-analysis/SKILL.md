---
name: fast-analysis
description: Export-only triage of games in `website/public/games/` for gameplay quality, tool failures, and platform bugs without reading raw logs. Do not use when raw logs or source-code tracing are needed (`deep-analysis`).
---

# Fast Analysis

Export-only triage — no raw log reads, no source-line tracing, no edits to `doc/investigating-game-logs.md`.

1. Claim before analyzing (stop if claim fails):
   `uv run python -m magebench.cli.analysis.claim_games --type fast <game_id>...` (or `--count 10`).
2. Run scripts under `src/magebench/analysis/toolbox/` in parallel across batches (`game_overview`, `game_narrative`, `llm_events`, `llm_reasoning`; drill in with `game_timeline`, `mcp_errors`, `mana_tapping`, `magebench.cli.analysis.extract_decisions`). Add reusable scripts there instead of throwaway one-liners.
3. Check `errors[]`, `annotations[]` (verify retry/timeout claims against `llm_events`), and reasoning for persona bleed. Before filing a tool failure, check [references/known-model-patterns.md](references/known-model-patterns.md).
4. Dedupe with `issue-query` and `git log --oneline --since="<game_date>" origin/master`. File only unfixed bugs per [doc/issues.md](../../../doc/issues.md).
5. Record each game in `doc/claudes/analyses/fast/<game_id>.md` (template: [doc/claudes/analyses/README.md](../../../doc/claudes/analyses/README.md)).
