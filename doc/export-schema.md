# Export Schema

Game exports live in `website/public/games/` as either `.json5` or `.json5.gz`
files. The on-disk payload is the same either way; large files are gzipped to
keep the repo manageable.

`src/magebench/game/game-export-v9.schema.json` is the current canonical export contract.
TypeScript types are generated from that schema today. If a future change needs
another persisted format version, add the new schema and any migration/backfill
plan in that PR instead of keeping retired v2-v7 history around indefinitely.

TypeScript types are generated from the latest schema: `website/src/types/game-export.d.ts`. Regenerate with `make regen-schema-types`.

## Validation

- **Exporter**: `src/magebench/game/export_game.py` runs lightweight assert checks after `build_export()`.
- **All exports**: `tests/test_export_schema.py` validates every game in `website/public/games/` against the full JSON Schema. Runs as part of `make check`.

## Competitor identity

A model preset chooses the model, reasoning effort, base instructions and game tools.
A harness preset identifies the program that plays a seat. One game can run the
same model and effort with two different harnesses.

- `players[].harness` names the implementation and exact release. The built-in
  pilot starts at release `1`. Pi records the pinned SDK version. A CPU records
  `xmage-mad` or `xmage-monte-carlo` and the XMage release. The exporter checks
  that identity against the class in the server's `game_start` event. CPUs have
  zero agent calls and thinking time, with no model, inference, cost or trace.
- `competitor_key` combines the harness name and version with a SHA-256 digest of
  the canonical JSON in [competitors.py](../src/magebench/game/competitors.py).
  The digest covers model, effort, harness settings and game tools. Tool lists
  are sorted for identity. Settings include the base prompt fingerprint before
  chat personality, native tools, output limit, decision timeout and explicit
  interaction limit where applicable. Deck, display name and seat order are
  outside the key.
- Bump the pilot release when a change to its decision logic warrants a separate
  rating. Changing the runner version or any keyed setting creates a distinct
  competitor. Shared evaluation rules still use the game-level `harness_epoch`.
  [Ratings and matchmaking](seasons.md#competitors) use the recorded key without reconstructing it from a seat name.
- `inference` records the API provider and billing mode separately. A pinned
  OpenRouter route includes the upstream and service tier. Preference and
  exclusion lists only describe routing constraints. They do not identify
  which upstream OpenRouter picked. The current runners use API keys. Readers
  can also represent a native `subscription` session without implying API spend.
  The payment method alone never changes a competitor's key.

### Historical games

The additional metadata fits the existing v9 player record. Pre-comparison
games already identify the built-in pilot with `type: "pilot"`. Preserve their
model, effort and epoch. They have no recorded release, route, billing or
configuration key. Never assign today's settings to those games.

The only mixed game predating these fields was
[the Pi exhibition](https://mage-bench.com/games/game_20261231_080407/).
Its one-time migration added `harness`, `inference` and `competitor_key` to
each existing player using the verified duel settings. Every other field
and its unrated status are unchanged. External seats must carry their
identity because `type: "external"` alone cannot identify a runner.

## Seq Number Semantics

Server, player and bridge counters have different scopes.

### Server seq (`seq` in snapshots, actions, game_over)

- Source: `game.nextGameSeq()` — a monotonic `AtomicInteger` on `GameImpl`.
- Bumped by three call sites:
  1. `GameImpl.informPlayers()` — each game log message gets a unique seq.
  2. `GameController` player query listener — each decision point gets a unique seq.
  3. `ServerGameEventLogCollector.onGameLog()` — each `turn_change` and `phase_change` event gets a unique seq.
- **Every event has a unique seq value.** No two events share a seq.
- `game_end` gets its own seq via `nextGameSeq()`.

### Player and bridge sequences

- Each player's exported `llm_events[].seq` starts at 1 and orders that player's
  combined timeline. Native logs and traces keep their own writer counters.
- From epoch 64 the bridge supplies every seat's game calls, including the opening
  prefetch, scripted moves and rejected choices. `mcp_seq` is the request ordinal in
  that seat's [local log](logging.md#game-calls-in-seat-n-mcpjsonl).
- A model-issued call's `response_seq` points to the same player's exported
  `llm_response.seq`. Several calls can reference the same response. The bridge
  records the original native sequence before export renumbers the timeline.
- `game_seq` identifies the observed server position. A `choose_action` result can
  carry the next prompt, so its position can be later than the action it resolved.

### What a snapshot "means"

A snapshot is a complete game state captured at a decision point — specifically, when `onPlayerQuery()` fires (before the player responds). The snapshot's `seq` is the server seq of that decision. The snapshot represents "the world as it was when this decision was presented."

When the state repeats, the server writes `state_hash` in place of `state`.
The exporter expands the preceding state in file order before sorting by server
sequence. A pending prompt at concession still has a snapshot and no response.

### Ordering guarantees

A decision is written when answered, superseded or flushed at game end. The server
sequence orders snapshots and actions even when the lines arrive out of order.
The export interleaves player events by game position, then player and local
sequence. The local merged log (`game.jsonl`) sorts by server sequence, then
timestamp and read order.

## Decisions

The `decisions` array contains canonical decision records built at export time. Each decision references a snapshot (by index) and overlays pilot-specific context (choices, playable cards, combat info, etc.) that isn't in the server snapshot.

Decisions are the shared data format consumed by both the pilot (at game time, via the shared renderer) and the blunder annotator (at analysis time). See `doc/unified-decisions-plan.md` for the full design.

Key fields:

- `snapshot_index` — points into `snapshots[]` for the board state
- `choices` — available choices from the MCP tool result
- `pilot_context` — overlay data (untapped lands, land drops, playable cards, combat info)
- `llm_event_indices` — the source tool call first, followed by related responses, repeated reads and attempts
- `action_seq` — from epoch 64, the server sequence of the prompt being answered
- `chosen`, `chosen_args`, `action_result` — what the player did
- `subsequent_actions` — game log messages after the action resolved

Repeated reads of one player's prompt at the same server sequence share a decision.
A successful retry supplies the chosen arguments. A chained `choose_action` can
both answer one decision and supply the next. Consequences start after the prompt
snapshot and stop at the next recorded prompt across all players.

The export omits the bridge's rendered text block. During play, the Java bridge builds card references from the seat's visible `rules` fields. For offline analysis, the annotator supplies Oracle text from the Scryfall cache to `decision_renderer.py`.

## Consumers

Code that reads the export format and would need updating if the schema changes:

| Consumer | Language | What it reads |
| ---------- | ---------- | --------------- |
| `src/magebench/game/export_game.py` | Python | Raw logs -> export (producer) |
| `website/src/pages/games/[...slug].astro` | Astro/JS | Full export for game replay |
| `website/public/game-renderer.js` | JS | Snapshots, actions, llm_events for rendering |
| `website/src/pages/leaderboard.astro` | Astro | Player summaries, placements, costs |
| `website/src/pages/games/index.astro` | Astro | Game list metadata |
| `website/src/pages/model-stats.astro` | Astro | Player stats aggregation |
| `website/src/pages/golden.astro` | Astro | Golden test exports |
| `src/magebench/leaderboard/leaderboard.py` | Python | Player data, placements for Elo |
| `src/magebench/analysis/blunder/extract_decisions.py` | Python | Snapshots + llm_events for blunder analysis |
| `src/magebench/analysis/blunder/blunder_analysis.py` | Python | Full export for annotation |
| `src/magebench/game/decision_renderer.py` | Python | Decisions and snapshots for offline analysis |

## Evolving the Schema

**Never re-export games from raw logs** just to pick up export changes. Raw logs
are the pre-export format and may not be available for older games.

When the export contract changes:

1. **Current-schema updates**: If the on-disk format stays v9, update
   `src/magebench/game/game-export-v9.schema.json`, regenerate the derived TypeScript types, and
   backfill committed exports in place as needed.

2. **New persisted format versions**: If the change genuinely needs a new
   version, add the new schema and migration/backfill machinery in that same
   PR. Do not keep obsolete version stacks around after all committed exports
   have moved forward.

3. **Non-schema repairs**: Use a backfill script only when the exported
   contract is unchanged and you are repairing derived data in place.

4. **Manual backfill**: As a last resort when data cannot be derived from the
   export and raw logs must be consulted.
