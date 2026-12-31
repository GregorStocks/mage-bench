---
name: golden-test
description: Write or update low-noise golden prompt tests in tests/, including minimal decks, replay scripts, and golden regeneration.
---

# Golden Test Workflow

Use this when adding a new gameplay golden or tightening an existing one.

Read only what you need:

- `doc/golden-prompts.md` for the full model
- `tests/golden_helpers.py` for deck constants and `run_golden_scenario`
- One or two nearby examples such as `test_golden_bolt_on_stack.py`, `test_golden_clone_copies_memnite.py`, or `test_golden_dark_depths_combo.py`

## Goal

Capture the smallest realistic game history that still exercises the mechanic under test.

Golden tests get noisy fast. Prefer:

- Fast mana (`Black Lotus`, `Lotus Petal`, cheap rocks) over waiting extra turns for lands
- Zero-mana permanents over filler turns when you just need board presence
- `pass_priority(until=...)` yields to jump over irrelevant phases
- Opening-hand setup over draw-step setup when the draw itself is not the mechanic

Avoid:

- Spending turns just to make mana if fast mana can do it
- Extra land plays or combat skips after the interesting state already exists
- Long scripts that only exist because the deck was not designed tightly enough

If the mechanic fundamentally requires time to pass, keep the script short anyway and make each turn do real work.

## Deck Design

Golden decks are deterministic. The first 7 cards are the opening hand because shuffling is disabled.

Rules:

- Use 60 cards for Constructed or 40 for a Jumpstart Limited duel
- Put every setup piece needed for the scenario in the first 7 cards unless the draw itself matters
- Put reveal targets, later draws, or pile-split cards immediately after the opening hand
- Pad the rest with basics unless a later specific draw is required
- Use real set codes and collector numbers from existing decks or `Mage.Sets`

The shared service loads sets before the tests run. `extract_golden_set_codes`
in `tests/conftest.py` scans `tests/decks/*.dck` and two legacy sample decks.
For a generated matchup, keep an ordered fixture in `tests/decks/` and compare its
card counts with the generated deck before playing. A deck created only in the
test's temporary directory can fail to load a set.

If a completed game hits an offline Scryfall cache miss, reuse the retained
game directory. Run `build_export` on it with `MAGEBENCH_SCRYFALL_OFFLINE=0`
and `MAGEBENCH_SCRYFALL_CACHE="$PWD/tests/golden/scryfall-cache.json"`, review
the added card and token entries, then run the golden normally offline.

If you know the mechanic but not the exact cards, use `card-finder` before
inventing a deck from memory. Start with
`.claude/skills/card-finder/references/golden-test-cards.md`, then use
`uv run python -m magebench.cli.find_test_cards --list-recipes` or a targeted
`--query` search. Prefer reusable utility cards from that reference first, then
use the helper to find narrower one-off cards when the scenario really needs
them.

Predict short IDs in comments and replay scripts. IDs are assigned alphabetically by card name starting at `p3` (`p1`/`p2` are players).

Prompt and export goldens now keep literal MCP short IDs and literal stripped bridge output. Embedded JSON key order is normalized, but raw XMage HTML handle noise (`object_id='UUID'`, `</font> [abc]`) should be removed at the source boundary instead of redacted in goldens.

For pending actions, compare the bridge's `content[0].text` with the pilot prompt and `structuredContent` with the logged result. A successful `choose_action` can already contain the next decision. When changing live rendering, check the shared `tests/fixtures/player_decisions.json` sequence and the real warm-seat mulligan in `test_golden_client_reuse.py`. The pilot prefetches its opening prompt, so the first visible decision requests fresh Oracle text via `_meta.reset_card_references`.

When comparing a standalone client to a pilot, match the actual tool arguments in the pilot log. The pilot sends the last `board_cursor` on subsequent `pass_priority` and `get_action_choices` calls. Omitting it can change both the text and structured board on a repeated decision. See `tests/test_golden_seat_runtime.py` for a complete offline comparison.

For trace changes, run `make test-golden K=seat_runtime` and check the **Agent trace** panel on a prerendered replay too. The static page strips `llm_events` from its inline game data. A passing test with the full export alone can miss broken links on the website. When previewing a pre-annotation fixture locally, supply the published game's `annotations` array (empty for an unannotated test game).

If both seats finish but the service keeps waiting, compare the server's `game_end` in `server_game_events.jsonl` with the observer's `game_over` in `game_events.jsonl`. Check the server log for `owner_0 disconnected due connection problems`. Short goldens can miss an idle observer. For a local check, delay a scripted model reply for over 210 seconds with the game and decision timeouts set higher, then verify both terminal events and reuse the same table slot. Keep the long delay out of CI.

## Script Design

Use the standard mulligan preamble:

```python
{"name": "pass_priority", "arguments": {}},
{"name": "choose_action", "arguments": {"choice": "0"}},
{"name": "choose_action", "arguments": {"choice": "no"}},
```

Keeping the opening hand already returns the first playable decision. Check
that result with an `assert_action` step before playing a land or capturing
the state. A further `pass_priority` can skip the decision you want. The
pilot consumes the initial pass during prefetch and runs assertions against
the preceding result without sending a tool call.

Prefer `choice="pN"` for stable card/permanent selection when you know the ID.

Use `pass_priority` for phase advancement and `choose_action` for the decision itself.

Important patterns:

- After a land drop, the next `pass_priority` auto-passes once before stopping again
- `choose_action` can chain through pending follow-up actions without running the auto-pass loop
- Use chained `choose_action` calls when you need the stack to stay intact
- Use `pass_priority(until="declare_attackers")`, `until="postcombat_main"`, `until="my_turn"`, etc. to skip irrelevant prompts cleanly

Low-noise heuristics:

- If a test takes multiple turns only to hit a mana threshold, redesign the deck
- If the script ends with an unrelated land play, remove it and yield to the phase you actually need
- If you need `Fact or Fiction`, put the split cards at positions 8-12 instead of drawing for several turns
- If combat is not the mechanic, avoid creating creatures that force extra attacker prompts

## File Changes

Touch the minimum set of files:

- Deck: `tests/decks/<name>.dck`
- Test: `tests/test_golden_<name>.py`
- Golden helper constant if adding a new deck path
- Generated files under `tests/golden/`

Mark gameplay goldens with `@golden_test("<name>")` from
`tests.golden_test_identities`. The decorator supplies the pytest marker,
player names and per-case directory name. The case ID must be unique and stable.
Request the `play_golden` fixture and call it with `deck_a`, `deck_b`, `script_a`
and optionally `script_b`. Use `check_export` to assert the intended game
state before regeneration writes any fixtures. Its argument is the real
`BuiltGameExport` with the original player names and sequence numbers.
The result of `play_golden` includes the prompt, game and log directory.
For a test of the benchmark runner itself, use the shared `game_service`
fixture and pass it to `run_orchestrator`. The fixture reserves one table per
xdist worker. Keep the game directory under `tmp_path` and set
`skipPostGamePrompts` so the test never publishes to the real website.
See `tests/test_golden_benchmark.py` for a replay against a sleepwalker.

Use `@golden_test` for Docker protocol tests even when both peers are scripted.
Ordinary `make test` collects these tests and skips them before fixture setup.
Keep image builds in fixtures so collection works with Docker unavailable.

Give helper unit tests a name outside the `test_golden_*.py` pattern.

## Regeneration And Validation

Use the make targets only. Direct `pytest -m golden` is blocked.

To retain raw games for a before/after comparison, use a fresh directory
under the system temporary directory for each run. Pytest clears its base
directory and blunder evaluation checks that exports live under the system
temporary directory. The controller reports timings and sampled RSS across
all workers. Add `-rP` for the RPC trace of each passing case.

```bash
scratch=$(mktemp -d)
PYTEST_ADDOPTS="-rP --basetemp=$scratch/games" make test-golden
```

Before regenerating existing exports, check `tests/weird/test_convention_harness_epoch.py`.
A change to logged actions can shift `game_seq` and `snapshot_id` even when the decisions stay the same.
Compare `server_game_events.jsonl` with the export to explain the shift.
For a terminal `pass_priority`, compare its `game_seq` with the `game_over` entry in
`game_events.jsonl`. The last decision can precede lethal damage by several events.
The service revokes player URLs at game end. Compare the last actual
`tool_call` in `seat-0-mcp.jsonl` with `seat-0-final.json` in `result.game_dir`.
Use the bridge log for prefetches, scripts and repeated calls. A `choose_action`
can also supply the next prompt. Follow `llm_event_indices` to the annotated
call when checking `golden_blunder` and remove obsolete decision files after
an index change. Counting passes misses chained decisions and the other seat.
For an epoch change, update the history and value in `src/magebench/game/harness_epoch.py` first.
Then run `make regen-golden` without a filter so every export embeds the new epoch, and run `make leaderboard`.

For focused iteration:

```bash
make regen-golden K=<name>
```

Then inspect the generated prompt/export and confirm:

- The intended board or stack state is present
- There are no `invalid_choice` or similar tool errors
- The script did not take irrelevant actions after the scenario was already established

After the targeted goldens are right, run:

```bash
make test
```

Run `make test-golden` separately from `make check`. CI has a dedicated golden job.

`make test-golden K=seat_runtime` needs a local Docker Engine. External CLI fixtures run inside the pinned image with no host mounts. Use `python3` from the image and pass fixture source as an argument as in `tests/test_golden_seat_runtime.py`. Host paths and `sys.executable` from the checkout are unavailable there.

For complete external-agent duels with timestamp-named log directories, give the export a stable
scenario ID before `assert_golden_export`. Check the standard replay under **Internals → Golden tests**
at `/golden/<name>`. Keep raw session logs, workspace contents and opaque reasoning out of the fixture.

## Failure Triage

If regeneration fails:

- Wrong IDs or choice indexes: re-check alphabetical ordering and the exact prompt you stopped on
- Unexpected extra prompts: use `until=` yields or remove cards causing irrelevant actions
- Needing too many turns: redesign the deck around faster mana instead of scripting around the slowness

Do not paper over nondeterminism. If a golden is flaky, use the `investigate-golden-flake` skill and fix the root cause.
