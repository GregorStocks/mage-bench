---
name: golden-test
description: Write, update, regenerate, or review golden gameplay tests under `tests/test_golden_*.py` and `tests/golden/`. Do not use for CI flake debugging (`investigate-golden-flake`) or picking cards alone (`card-finder`).
---

# Golden Test

Keep each scenario minimal (fast mana, 0-mana bodies, `pass_priority(until=...)`). Full model: [doc/golden-prompts.md](../../../doc/golden-prompts.md).

## Rules

- Shuffling is disabled. Cards 1–7 form the opening hand in a 60-card Constructed or 40-card Jumpstart deck. Short IDs start at `p3` in alphabetical order (`p1`/`p2` are players).
- For generated matchups, keep an ordered `.dck` in `tests/decks/` and compare its card counts with the generated deck. The service loads sets before fixtures run.
- Pass a hand-written `check_export` to `play_golden` (post-return assertions run too late to guard regeneration). Assert `all(p.tool_calls_failed == 0 for p in game.players)` unless testing an intentional rejection.
- Strip XMage HTML handle noise at the source boundary, never by redacting goldens.
- Never weaken scripts to dodge nondeterminism — use `investigate-golden-flake`.
- Give timestamped duel exports a stable scenario ID before `assert_golden_export`. Keep private logs, workspace contents and opaque reasoning out of fixtures.
- Compare `seat-*-mcp.jsonl` `text` with the next model request and `result` with the exported tool call. The pilot can append a chat reminder to the text. The shared `tests/fixtures/player_decisions.json` tests suppress reminders for byte-for-byte checks.
- Create verification worktrees with the normal checkout umask (022). A private 077 checkout makes the Pi image’s root-owned player.mjs unreadable to its non-root user. Keep private game logs in separate restricted directories.
- For Codex, check the Responses request itself. The CLI prefers structured content over MCP text. A rendered decision arrives as two input text blocks, with the CLI timing header first and the exact decision second.
- Check external-agent traces in the built `/golden/<name>` replay. Its inline data omits `llm_events` after prerendering.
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

`make test-golden K=seat_runtime` and `make test-golden K=test_golden_pi` require local Docker (no host mounts). Mark scripted protocol tests with `@golden_test` and build images in fixtures so `make test` works without Docker.

For an offline Scryfall cache miss, reuse the retained game directory with `build_export`, `MAGEBENCH_SCRYFALL_OFFLINE=0` and `MAGEBENCH_SCRYFALL_CACHE="$PWD/tests/golden/scryfall-cache.json"`. Review additions and verify offline.

To retain raw seat logs, put pytest’s `--basetemp` under the system temp directory. The blunder reader rejects worktree `tmp/` exports.

If both seats finish but the service waits, compare the server's `game_end` with the observer's `game_over`. To test idle expiry locally, hold a scripted response for over 210 seconds with longer game and decision timeouts, then reuse the table.
