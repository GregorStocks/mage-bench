---
name: card-finder
description: Find compact, low-noise Magic cards for golden-test decks using curated staples and `magebench.cli.find_test_cards`. Use when picking cards before writing a golden deck. Hand off to `golden-test` once cards are selected.
---

# Card Finder

1. Check [references/golden-test-cards.md](references/golden-test-cards.md) for proven low-noise staples.
2. Otherwise run `uv run python -m magebench.cli.find_test_cards --list-recipes` (or `--recipe` / `--query`).
3. Prefer cards that minimize turns, extra prompts, and unrelated board text. Report why each pick fits and what noise it adds. Do not dump one-off scenario cards into the reference list.
