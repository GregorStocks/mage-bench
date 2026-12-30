---
name: investigate-golden-flake
description: Debug a failing golden test from GitHub Actions logs and fix the root cause without papering over nondeterminism.
---

# Investigate Golden Flake

Debug a golden test failure from CI logs, identify the root cause, and fix it.

**Input:** The user provides a GitHub Actions URL (run or job link) for a failing golden test.

## Step 1: Get the CI failure details

Extract the run ID and job ID from the URL and fetch the failed logs:

```bash
gh run view <run_id> --job <job_id> --log-failed
```

If the user gave a run URL without a job ID, list jobs first:

```bash
gh run view <run_id> --json jobs --jq '.jobs[] | "\(.databaseId) \(.name) \(.conclusion)"'
```

Identify from the logs:

1. **Which golden test failed** (e.g., `test_golden_dark_depths_combo`)
2. **The diff output** — the `_json_diff` lines showing expected vs. actual values
3. **What phase failed** — prompt comparison (`assert_golden_prompt`) or export comparison (`assert_golden_export`)
4. **The RPC trace** — the `[RPC #N] -> tools/call(...)` lines show the exact sequence of MCP tool calls

## Key invariant: priority serialization

**The XMage server serializes priority — only one player has it at a time.** A bridge/LLM only becomes active when its player has priority. Both bridges can NEVER be active simultaneously. This means:

- **Game replay MUST be deterministic.** Given the same deck and the same sequence of player decisions, the game state progression is fully determined. If a golden test produces different results across runs, that's a **bug in the Java bridge code**, not an inherent property of the system.
- **Never modify test scripts to work around nondeterminism.** Changing `pass_priority()` to `pass_priority(until="precombat_main")` or adding `my_turn` yields to "make it deterministic" is papering over a bug. The plain `pass_priority()` should already be deterministic because only one bridge processes callbacks at a time.
- **The fix is always in the Java bridge.** If the `firstPass` logic, `actionsPassed` counter, or auto-pass loop produces different results across runs, something is violating the priority serialization invariant. Find where and fix it.

## Bridge contract: block for decisions, not callbacks

**Every MCP tool call should block until the bridge reaches a real player decision point (or a terminal condition like game over), not merely until the next callback arrives.** Treat this as the external contract even if the current implementation uses `pendingAction` internally.

- **`pendingAction` is an implementation detail, not the semantic boundary.** Do not describe or "fix" the system as if "next callback" and "next decision" were equivalent.
- **A callback can be transient.** The callback thread may emit a follow-up callback that is immediately auto-resolved, merged into a later prompt, or replaced by a more meaningful decision before the model should act.
- **"I observed a callback" is not success.** `choose_action()` and `pass_priority()` are only behaving correctly if they return at a stable prompt the player should answer next.
- **When debugging hangs or prompt drift, ask this first:** "Did the bridge block/return on a callback boundary, or on a true decision boundary?" If the answer is "callback boundary," that is likely the root cause.
- **A warning like `Action changed before choices were fetched` is not harmless churn.** It is evidence that the bridge detected a callback but lost the stable decision handoff that the MCP contract actually requires.

## Step 2: Classify the failure

Golden flakes fall into a few known categories. Match the diff against these patterns:

- **Deterministic prompt text drift**: If the diff is only wording/punctuation in prompt `content` fields and reproduces locally every time, check recent Python prompt-rendering changes first. Refactors that "only" touch strings (for example swapping an em dash for a hyphen in a chat reminder) can break prompt goldens without any Java race.

### Race conditions (timing-dependent)

- **`game_seq` drift**: Same payload, different `game_seq` values. Caused by `lastGameView` being updated from asynchronous `gameUpdate` callbacks instead of the authoritative callback. Look at `updateLastGameView()` call sites in `BridgeCallbackHandler.java`.
- **Empty `get_game_history`** — Compare the pilot trace, `seat-0-final.json` and the observer’s final `game_seq`. Check that `GAME_OVER` published the final view and filled history gaps before release. `END_GAME_INFO` may arrive first.
- **Game startup timeout** — Read the failed operation in the service response. Match the table ID in `tmp/golden-<run>/service/owner_*/process.log` with both `seat_*/process.log` files. Check `START_GAME` in the case’s `seat-0.jsonl` and `seat-1.jsonl`. The service assigns slots independently of pytest workers.
- **Missing or extra callbacks**: `pass_priority` or `choose_action` returns different results. The bridge auto-pass loop (`actionsPassed` counter, `firstPass` logic) saw a different number of server callbacks. This violates the priority serialization invariant — find where the bridge is seeing callbacks out of order or dropping/duplicating them.

### Nondeterministic ordering

- **`llmEvents` / `llmTrace` order**: Events at the same `seq` for different players interleave differently. Check if `_strip_volatile` sorts by `(seq, player)`.
- **Embedded JSON key order**: Same data, different serialization order. Check if `_normalize_embedded_json` is being applied.
- **Short-ID churn**: Same cards get different `pN` IDs across runs. Check `ShortIdRegistry` and whether IDs are assigned in a deterministic order.

### Logic bugs exposed by timing

- **Auto-pass behavior change**: A `pass_priority` call passes more or fewer times than expected. Check the `firstPass` optimization, `yieldUntil*` flags, and `playable` filtering in `passPriority()`.
- **Stale response**: A callback gets answered by a response meant for a different callback. Look for `skip()`, `waitResponseOpen()`, and `sendPlayerBoolean()` ordering issues.

## Step 3: Read the relevant code

Based on the classification, read the key files. Almost all golden flakes trace back to:

- **`Mage.Client.Bridge/src/main/java/mage/client/bridge/`** — `BridgeCallbackHandler` publishes state and signals readiness. Inspect `processor/BridgePassPriorityFlow` for priority decisions and `processor/BridgeCallbackProcessorService` for callback routing and game end.
- **`Mage.GameService/src/main/java/mage/gameservice/LiveGame.java`** — table creation, joins, player readiness, watch, cancellation and release.
- **`tests/conftest.py`** — suite startup and the `play_golden` fixture.
- **`tests/golden_helpers.py`** — `run_golden_scenario` runs both player threads, captures the pilot request and compares prompts, exports and blunder prompts. Short IDs and `game_seq` are significant.
- **`src/magebench/pilot/replay.py`** — `execute_replay_script` drives a scripted opponent without the postscript.

Read the failing test and use its `@golden_test` case ID to find `tests/golden/prompts/<case_id>.json5` and `tests/golden/exports/<case_id>.json5`. The ID can differ from the test filename.

## Step 4: Trace the bug

Follow the execution path to understand what happened:

1. **Read the diff carefully.** The `[N].content.field: expected -> actual` format tells you exactly which message in the prompt/export array changed and which field diverged.
2. **Cross-reference with the RPC trace.** The `[RPC #N]` lines in the test stdout map to the message array indices. Find the RPC that produced the divergent result.
3. **Identify the threads.** Each pytest worker runs two player threads. The table owner and each bridge have their own callback processing in separate JVMs.
4. **Check ordering across the service and clients.**
   - Both seats need the same game ID and their initial views before the observer watches.
   - `GAME_OVER` must publish the final view and history before the bridge wakes a blocked player.
   - `ManagedBridge.release` drains admitted calls before saving the final view. `GamePool` must release the slot before publishing the terminal result.

## Step 5: Fix the root cause

**Critical rules from AGENTS.md:**

- **Never add graceful fallbacks or silent defaults.** If the data should be there, fix the ordering so it IS there. Don't add `if empty: wait` or `if null: return default`.
- **Never strip a field from `_strip_volatile`** to mask the flake. `_strip_volatile` is for fields that are inherently volatile (timestamps, wall-clock durations). If a field like `game_seq` is nondeterministic, fix the source of nondeterminism.
- **Never re-run CI to work around a failure.** The flake has a root cause — find it.

Common fix patterns:

- **Publish state before signalling readiness.** Check what a waiting player can read as soon as it wakes up.
- **Use the authoritative callback**: The XMage server sends specific callbacks (game-over, game-update) with authoritative state. Use that state instead of racing with asynchronous pushes.
- **Wait for the first game view before replay.** The observer's `/watch` runs after both bridges report the same game ID. Readiness must follow initial hand-permission requests in `ObserverGame.recordView()`. A successful table watch alone can still leave those dialogs pending during combat.
- **Match callbacks to their game.** Check the table and game IDs in the observer, both seats and the server log. A late callback must never appear in a later game’s files.
- **Trace a `/watch` timeout through the server.** If `service/server/process.log` lacks `Watcher attach start`, check `TableController.watchTable`, `GameManagerImpl.watchGame`, `GameController.watch` and `GameSessionWatcher.getGameView()`. A past race exposed a table as `DUELING` before the game controller was registered. A rejected `gameWatchStart` must fail the current watch immediately.
- **Check both terminal passes.** In Dark Depths, compare the pilot log and `GoldenResult.autopass_terminal` with both `seat-*-final.json` files and the observer. A loss announcement can arrive on either side of `GAME_OVER`. Exercise a tick between them with `BridgePassPriorityFlowManager.tickPendingFlow` on the processor thread. Also test elimination with two surviving opponents.
- **Force the callback order in a local probe.** To let `END_GAME_INFO` arrive first, delay only the enqueue of `GAME_OVER` in `BridgeMageClient.onCallback` with `CompletableFuture.delayedExecutor`. Capture the original handler before scheduling. Blocking the callback thread can delay both messages. Log both IDs and timestamps, verify the ordering, then remove the probe and rebuild before submitting.
- **Fix the bridge's callback handling**: If the auto-pass loop sees different numbers of callbacks across runs, the bridge is violating the priority serialization invariant. Look for places where callbacks are dropped, duplicated, or processed out of order (e.g., `pendingAction` being overwritten, `actionLock` contention, `GAME_UPDATE` callbacks interfering with priority callbacks).
- **Preserve the decision boundary across follow-up callbacks**: If a tool waits for a callback and then re-reads live bridge state later, it can lose the actual prompt the player should answer. Carry the exact observed decision forward, or explicitly skip transient auto-resolved callbacks, instead of assuming the next callback is the next decision.
- **Do not reintroduce fixed post-action waits in `choose_action` as a hang workaround**: A bounded wait can make a replay hang disappear locally, but it also causes real prompt regressions when the next legitimate decision arrives just after the timeout. If the CI failure is a `concede` / `game_end_signal` timeout, investigate concede wakeup and end-game ordering first instead of changing `choose_action` blocking behavior.

**Never work around nondeterminism by modifying test scripts.** If `pass_priority()` is nondeterministic, the fix is in the Java bridge, not in switching to `pass_priority(until="precombat_main")`. See "Key invariant: priority serialization" above.

## Step 6: Verify the fix

1. `make build` — ensure Java compiles
2. `make check` — lint, typecheck, unit tests
3. Run the specific golden test multiple times:

   ```bash
   for i in 1 2 3 4 5; do echo "=== Run $i ==="; make test-golden K=<test_name> 2>&1 | grep -E 'PASSED|FAILED|Error'; done
   ```

   All runs should pass. A flake fix that doesn't survive 5 consecutive local runs isn't a fix.

## Step 7: Commit and PR

Use `/create-pr` to create the pull request. The PR description should include:

- The root cause (which threads raced, what the ordering issue was)
- The fix (what was reordered/changed and why)
- That local golden tests passed N/N consecutive runs
