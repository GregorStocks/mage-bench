---
name: blunder-backfill
description: Backfill missing or outdated blunder annotations on exported games via OpenRouter (paid API). Use when asked to backfill, refresh, or re-annotate blunder annotations. Do not use for `make blunder-eval` or read-only game triage (`fast-analysis`).
---

# Blunder Backfill

Calls a paid OpenRouter model per decision — confirm batch size before running a large backfill. Requires `OPENROUTER_API_KEY`.

```bash
uv run python -m magebench.analysis.toolbox.backfill_annotations [N]          # default 10, newest first
uv run python -m magebench.analysis.toolbox.backfill_annotations --game <id>  # force single game
```
