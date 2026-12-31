---
name: deep-analysis
description: Deep single-game forensic analysis from raw logs (`~/.mage-bench/logs/`), tracing platform bugs to source and recording a KEEP or DROP dataset disposition. Do not use for export-only or batch triage (`fast-analysis`).
---

# Deep Analysis

Scope each run to **one game**.

1. Claim before analyzing (stop if claim fails):
   `uv run python -m magebench.cli.analysis.claim_games --type deep <game_id>` (or `--count 1`).
2. Raw logs live in `~/.mage-bench/logs/<game_id>/`. If missing, tell the user and offer `fast-analysis` instead.
3. Run `uv run python -m magebench.cli.game_gz_bootstrap <game_id>` for a quick roadmap, inspect the raw logs (start with chat messages), and trace suspected platform bugs to exact source lines.
4. Check `issue-query` and `git log --oneline --since="<game_date>" origin/master` before filing. Skip fixed bugs and accepted model limitations ([known-model-patterns.md](../fast-analysis/references/known-model-patterns.md)). File new issues per [doc/issues.md](../../../doc/issues.md).
5. Save reusable analysis code under `src/magebench/analysis/toolbox/` and newly discovered reusable log-forensics tricks to [doc/investigating-game-logs.md](../../../doc/investigating-game-logs.md).
6. Record the game in `doc/claudes/analyses/deep/<game_id>.md` (template: [doc/claudes/analyses/README.md](../../../doc/claudes/analyses/README.md)).
7. End both the file and your response with an explicit dataset disposition and one-sentence reason: **KEEP** (valid for ratings/leaderboard) or **DROP / JUNK** (platform/harness failure invalidated the result).
