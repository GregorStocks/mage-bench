# Logging

Each game has a directory under `~/.mage-bench/logs/` named `game_YYYYMMDD_HHMMSS`.
A batch adds `_g1`, `_g2` and so on in request order, even when a game fails.
The runner also prints the shared `run_YYYYMMDD_HHMMSS_ffffff/` directory at startup.

- `service.log` contains the service output and a read-only watch command per game.
- `service/server/process.log`, `service/owner_N/process.log` and `service/seat_N_M/process.log` cover the server, table owner and bridge workers across games.
- Keep `service/service.json` and `service/watch.json` private. They contain credentials.

## Per-player log files

| File pattern | Source | Contents |
| --- | --- | --- |
| `{name}_pilot.log` | `pilot.py` stdout | LLM reasoning, tool calls, game actions, errors |
| `{name}_replay.log`, `{name}_sleepwalker.log` | Python competitor output | Script progress and agent diagnostics |
| `{name}_errors.log` | Python `_log_error()` + Java `logError()` | Errors only (written in real-time from both sides) |
| `{name}_cost.json` | `llm_cost.py` | Cumulative LLM API cost in USD |

## Structured game log (JSONL)

Machine-readable JSONL files for post-game analysis. Each line is a JSON object. The event source determines the sequence and timestamp fields.

| File | Source | Contents |
| --- | --- | --- |
| `game_meta.json` | `orchestrator.py` at game start | Decklists, models, system prompts, format, git info |
| `server_game_events.jsonl` | `ServerGameEventLogCollector` | Authoritative decisions and their snapshots, actions, turn and phase changes, final state and result |
| `game_events.jsonl` | `ObserverGameEventLogger` | Displayed actions, player chat, operator snapshots with permitted hands, game over |
| `{name}_llm.jsonl` | `pilot.py` per player | LLM reasoning, tool calls + results, costs, errors, stalls, context trims |
| `{name}_llm_trace.jsonl` | `pilot.py` per player | Full LLM request/response pairs (messages array + complete API response) |
| `seat-N.jsonl` | `BridgeCallbackHandler` | Raw callbacks for the zero-based agent index in `manifest.json` |
| `game.jsonl` | `game_log.py` post-game merge | Both event logs and all `*_llm.jsonl` files in game sequence and timestamp order |

`export_game.py` reads the server log for replay snapshots, actions and the
`game_end` result. The server's `seq` orders that log. The observer numbers its
own events with `seq` and records the observed `game_seq` for the merge.

The Java service closes the logs before reporting completion. It checks the final
`game_end` in the server log and `game_over` in the observer log. The runner
waits for the Python competitors to exit and flush their traces before merging.
It checks the result against the server log and counts turns from observer snapshots.
A cancelled or failed game keeps its raw diagnostics. The runner never adds an
artificial end event or infers a winner from eliminations.

### Event types in game_events.jsonl

- `game_action` — game log message (e.g. "Gemini plays Mountain")
- `player_chat` — player chat message with `from` field
- `state_snapshot` — full game state: turn, phase, step, all players (life, hand cards, battlefield, graveyard, commanders, counters), stack
- `game_over` — game end message

### Event types in {name}_llm.jsonl

- `game_start` — model, system prompt, available tools, deck path
- `llm_response` — reasoning text, tool calls, token usage, cost, cumulative cost
- `tool_call` — tool name, arguments, full result, latency
- `context_trim` — messages before/after count
- `context_reset` — reason (e.g. "repeated_timeouts")
- `llm_error` — error type and message
- `stall` — turns without progress count
- `auto_pilot_mode` — reason for switching to auto-pass
- `game_end` — final cost

### Event types in {name}_llm_trace.jsonl

- `llm_call` — full LLM API request (`model`, `messages`, `tools`, `tool_choice`, `max_tokens`) and response (`choices`, `usage`, `id`, `model`). Each line is a self-contained, replayable LLM call. Not included in `game.jsonl` merge.

### Querying with jq

```bash
# All game actions
jq 'select(.type=="game_action")' game.jsonl

# LLM reasoning interleaved with game events
jq 'select(.type=="llm_response" or .type=="game_action")' game.jsonl

# State snapshots with all hands
jq 'select(.type=="state_snapshot") | .players[] | {name, life, hand}' game.jsonl

# Total LLM cost
jq 'select(.type=="game_end" and has("player")) | {player, total_cost_usd}' game.jsonl
```

## Aggregated files

| File | Created by | Contents |
| --- | --- | --- |
| `errors.log` | `game_finalization.py` `write_error_log()` | All `*_errors.log` files concatenated, prefixed with source |
| `manifest.json` | Python runner | Service game ID, XMage game ID, agent seat order, launch command and git revision |
| `seat-N-final.json` | Java bridge | Final history and state for that seat |
| `config.json` | `orchestrator.py` | Copy of the game config used |

## Error logging

The runner combines errors written by the pilot and its Java bridge.

- **Python** uses `log_error()` in `common/log.py` to write fatal tool errors to `{name}_errors.log` and the pilot log.
- **Java** uses `BridgeCallbackHandler.logError(msg)` for callback exceptions, failed responses and other bridge failures. The service sets a fresh error log path for every seat assignment.

Both Python and Java write to the same per-player error file, so errors appear in chronological order regardless of layer.

## Other diagnostics in the player logs

- `choose_action` returning `success: false` (wrong args, index out of range, etc.)
- LLM API errors (timeouts, 402/404, transient failures)
- LLM degradation (10+ consecutive empty responses)
- Stall detection (8+ LLM turns without a successful game action)
- Context trimming (informational but useful for debugging)
- MCP request exceptions (unhandled errors in Java tool handlers)

## Timestamps

All Python log lines use `[HH:MM:SS]` prefix (via `_log()` helper). Java uses the same format via log4j `[HH:mm:ss]` pattern. Error log entries include timestamps from whichever side wrote them.
