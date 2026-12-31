---
name: golden-test
description: Write, update, regenerate, or review golden gameplay tests under `tests/test_golden_*.py` and `tests/golden/`. Do not use for CI flake debugging (`investigate-golden-flake`) or picking cards alone (`card-finder`).
---

# Golden Test

Keep each scenario minimal (fast mana, 0-mana bodies, `pass_priority(until=...)`). Full model: [doc/golden-prompts.md](../../../doc/golden-prompts.md).

## Rules

- Shuffling is disabled: cards 1–7 of each 60-card `.dck` are the opening hand; short IDs are assigned alphabetically starting at `p3` (`p1`/`p2` are players).
- Pass a hand-written `check_export` to `play_golden` (post-return assertions run too late to guard regeneration). Assert `all(p.tool_calls_failed == 0 for p in game.players)` unless testing an intentional rejection.
- Strip XMage HTML handle noise at the source boundary, never by redacting goldens.
- Never weaken scripts to dodge nondeterminism — use `investigate-golden-flake`.
- When `tests/golden/` changes in a PR, follow [references/pr-review.md](references/pr-review.md) and put the verdict in the PR description.

## Commands

Use `make` targets only (hooks block direct `pytest -m golden`, `UPDATE_GOLDEN=1`, and `make regen-golden K=...`):

```bash
make test-golden K=<name>
make test-golden
make regen-golden             # regenerates all golden exports + blunder prompts
make test                     # run separately from make test-golden
```

If MCP tools, pilot logic, or priority semantics change comparability, bump `HARNESS_EPOCH` in `src/magebench/game/harness_epoch.py` before running `make regen-golden` and `make leaderboard`.

`make test-golden K=seat_runtime` requires local Docker (no host mounts).
