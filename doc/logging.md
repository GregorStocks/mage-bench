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
| `{name}_pilot.log` | `pilot.py` stdout | Assistant messages, tool calls, game actions, errors |
| `{name}_external.log` | Containerized CLI stdout and stderr | Private diagnostics. Excluded from exports. Exceeding 32 MiB fails the seat. |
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
| `{name}_llm.jsonl` | Pilot or trusted adapter | Responses, agent activity, usage, costs, errors and context changes |
| `{name}_llm_trace.jsonl` | Pilot or trusted adapter | Private request and response pairs or native events, with credentials excluded |
| `seat-N-mcp.jsonl` | Java bridge | One record per MCP game tool call, including scripts, prefetches, failures and retries |
| `seat-N.jsonl` | `BridgeCallbackHandler` | Raw callbacks for the zero-based agent index in `manifest.json` |
| `game.jsonl` | `game_log.py` post-game merge | Server, observer, bridge calls and native player events in game sequence and timestamp order |

`export_game.py` reads the server log for replay snapshots, actions and the
`game_end` result. The server's `seq` orders that log. The observer numbers its
own events with `seq` and records the observed `game_seq` for the merge.

The Java service closes the logs before reporting completion. It checks the final
`game_end` in the server log and `game_over` in the observer log. The runner
waits for all competitors to exit and flush their traces before merging.
The runner checks the result and turn count against the server log and counts calls from each seat's MCP log.
A cancelled or failed game keeps its raw diagnostics. The runner never adds an
artificial end event or infers a winner from eliminations.

### Game calls in seat-N-mcp.jsonl

Each agent has a zero-based seat in `manifest.json`. Built-in CPUs have no bridge.
Each line records one `tools/call` request and its reply. Initialization,
tool discovery and supervisor status polls do not count as game calls.

- `game_id`, `seat`, `player` and `seq` identify the service game, agent and request order.
  `call_id` joins the game ID, seat and ordinal. Clients can reuse `rpc_id`.
- `started_at` and `ts` are UTC request and completion times. `latency_ms` uses a monotonic clock.
  Overlapping calls can finish out of order. Use `seq` to recover request order.
- `tool` and `arguments` are the received call. `text` is the exact MCP text block and
  `result` is the full structured object. A protocol rejection has `rpc_error` instead.
  `game_seq` comes from the result. For tools without that field the bridge records
  the position it observed when the call completed.
- The pilot attaches `response_seq` and `model_call_id` in request metadata for
  model-issued calls. They link to the player's native response and tool call.
  The opening prefetch and scripted calls need no native trace.

The merge and export use the bridge as the sole source of game calls. The pilot's
own `tool_call` rows remain useful for diagnostics. Only the local logs contain
the raw text block and protocol IDs. To see the model's complete conversation,
inspect the request in `{name}_llm_trace.jsonl`.

### Event types in game_events.jsonl

- `game_action` — game log message (e.g. "Gemini plays Mountain")
- `player_chat` — player chat message with `from` field
- `state_snapshot` — full game state: turn, phase, step, all players (life, hand cards, battlefield, graveyard, commanders, counters), stack
- `game_over` — game end message

### Event types in {name}_llm.jsonl

- `game_start` — model, system prompt, available tools, deck path
- `llm_response` — assistant text, available reasoning or summaries, tool calls, timing, token usage and costs
- `agent_activity` — shell, other tools, subagents, compaction and restarts. A billed context summary carries its usage and `cost_usd` on the compaction event. Include it once when summing replay costs.
- `tool_call` — tool name, arguments, full result, latency
- `context_trim` — messages before/after count
- `context_reset` — reason (e.g. "repeated_timeouts")
- `llm_error` — error type and message
- `stall` — turns without progress count
- `auto_pilot_mode` — reason for switching to auto-pass
- `game_end` — final cost

### Event types in {name}_llm_trace.jsonl

- `llm_call` — full LLM API request (`model`, `messages`, `tools`, `tool_choice`, `max_tokens`) and response (`choices`, `usage`, `id`, `model`). Each line is a self-contained, replayable LLM call. Not included in `game.jsonl` merge.
- `native_event` — one adapter record from the [seat trace stream](game-service.md#send-native-events).
  Each external seat may send up to 128 MiB of framed trace data per game.
  Raw session, turn and call IDs, commands and results stay local.

### What replay can show

| Source | Stored locally | Eligible for the public replay |
| --- | --- | --- |
| Pilot | Request messages and tools, provider response including any opaque blocks | Assistant text, explicitly returned reasoning text and summaries, usage, costs, timing and game calls |
| [Pi](game-service.md#play-pi-against-the-pilot) | Native assistant, local tool and compaction events, including opaque replay metadata | Assistant text, visible reasoning and summaries, usage, costs, timing, activity categories and game calls |
| [Antigravity](game-service.md#run-antigravity-locally) | ACP message chunks, tool calls and prompt usage | Assistant messages, reasoning summaries, total usage and game calls |
| [Claude Code](game-service.md#run-claude-code-locally) | Summary and text blocks, tool calls, results and usage by model | Assistant text, available summaries, aggregate usage and game calls |
| [Codex](game-service.md#run-codex-locally) | App-server summaries, tool events, messages, turn usage and a separate session rollout | Assistant messages, returned reasoning summaries, aggregate usage and game calls |
| Trusted external adapter | Credential-free native events selected by the adapter | Explicitly approved game text and metrics, activity categories and game calls |
| CLI without trace support, replay or sleepwalker | Process diagnostics and the bridge log | Game calls. Reasoning is unavailable. |

Open **Agent trace** above the game log to inspect the selected decision. Each
decision references its own seat's entries by index in `llm_events`. A single
response can issue several calls or answer more than one prompt. Activity
between calls remains visible even after context compaction. A context reset
does not erase previous responses. Missing text is never inferred from tool
calls or token counts.

While a game call is blocked, agent activity uses the latest board position
returned to that seat. A concurrent read can complete first. Its result and
the work that preceded the pending prompt stay outside that prompt's trace,
even when both results refer to the same board.

The v9 field `reasoning` holds the assistant message (`message.content`).
`thinking` holds emitted reasoning text. `reasoning_summary` holds a summary
from the provider or agent. `reasoning_status` is `emitted` when text is
available, `summary` for summary alone, and `unavailable` otherwise. The pilot
keeps the [OpenRouter detail types](https://openrouter.ai/docs/guides/best-practices/reasoning-tokens)
separate even if the provider also returns a flattened string. It also reads
plain `reasoning` and `reasoning_content` from providers without structured
details. Signatures, encrypted blocks and private request transcripts remain
outside the export.

### Querying with jq

For an Antigravity seat named `Gemini`, the runner uses the official
[ACP server](https://antigravity.google/docs/ide/extensions/acp/). It joins
[editor-facing chunks](https://agentclientprotocol.com/protocol/v1/prompt-turn)
before each tool call. `agent_thought_chunk` supplies the reasoning summary and
`agent_message_chunk` supplies assistant text. Either can be absent. The private
trace keeps those inputs separate and pairs the tool's start and completion by
`toolCallId`. The seat checks conversation, tool and arguments before dispatch.

The standard replay shows the recorded parameters for each issued tool, including
retries. ACP's usage updates describe context occupancy. The final prompt result
supplies the game token totals once, including thinking tokens. The runner adds
uncached input to cache reads for the replay's total input count.

```bash
# Compare summary lengths and tool names without printing messages.
jq -c '.record | select(.type == "llm_response") |
  {tool: .native.boundary.rawInput.ToolName, chars: (.public.reasoning_summary | length),
   usage: .public.usage}' Gemini_llm_trace.jsonl

# Follow a tool call back to the seat's response sequence in Gemini_llm.jsonl.
jq -c '{seq, tool, response_seq, game_seq}' seat-0-mcp.jsonl
```

For a Claude Code seat named `Claude`, the runner requests
`--thinking-display summarized` and reads completed blocks from the
`stream-json` output. A thinking block can have no summary even when the
CLI reports thinking tokens. Only nonempty summary text goes to the replay.
Assistant text stays separate. The runner discards signatures and redacted
blocks. It matches each `tool_use` to MCP by ID, name and arguments before
forwarding the move. Use the response sequence to locate it in the seat log.

```bash
jq -c '.record | select(.type == "llm_response" or .native.modelUsage) |
  {call: .native.tool_use, chars: (.public.reasoning_summary | length),
   route: .native.route, models: .native.modelUsage}' Claude_llm_trace.jsonl
jq -c '{response_seq, model_call_id, tool, arguments}' seat-0-mcp.jsonl
```

The final tool result records the CLI's per-model counts, including any
secondary models in `modelUsage`. Replay totals count input, cache creation
and cache reads once each. Thinking tokens are part of output. The CLI's
list-price estimate is not a receipt, so the export omits dollar amounts.

For a Codex seat named `Codex`, the private `Codex_sessions/` directory holds
the app server's rollout. The private `Codex_llm_trace.jsonl` records both
`streamed_summary` and `completed_summary` on reasoning items. Compare these
with `reasoning_summary` in `Codex_llm.jsonl` and in the replay. The rollout
can omit stream-only text. A CLI `agent_message` is assistant output.
Standalone analysis still uses `codex exec --ephemeral`.

```bash
# Compare stream and completion coverage without printing text.
jq -s '[.[].record.native.items[]? | select(.type == "reasoning")
  | {streamed: (.streamed_summary | length), completed: (.completed_summary | length)}]
  | group_by(.) | map({parts: .[0], count: length})' Codex_llm_trace.jsonl

# Check the settings Codex applied before inference.
find Codex_sessions -name 'rollout-*.jsonl' -exec jq -c '
  select(.type == "event_msg" and .payload.type == "thread_settings_applied")
  | .payload.thread_settings | {model, reasoning_effort, reasoning_summary}' {} +

# Per-response usage reported by Codex. The seat records the turn total once.
find Codex_sessions -name 'rollout-*.jsonl' -exec jq -c '
  select(.type == "token_usage_record") | .payload.usage.reasoning_output_tokens' {} +
```

Use `thread_settings_applied` to verify summary mode. Codex 0.180.0
[hardcodes `turn_context.summary` to `none`](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/src/session/turn_context.rs#L1061)
even when the thread requests detailed summaries.

The [pinned Codex client](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/codex-api/src/sse/responses.rs#L139-L152)
records zero when the provider omits output token details. A zero cannot distinguish
missing data from a reported zero. A positive count does not guarantee a summary.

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
