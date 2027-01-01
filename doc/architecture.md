# Architecture

mage-bench evaluates LLMs by having them play Magic: The Gathering through a full-rules game engine.
The [game service](game-service.md) owns XMage and its headless clients. Python schedules matches, runs the competitors and publishes the results.

## Game Engine

Games run on a vendored [XMage](https://github.com/magefree/mage) server. The [sync guide](xmage-sync.md) records the upstream revision and the local changes to callback delivery, spectator views and logging. The server tracks a monotonic `game_seq` counter (`GameImpl.nextGameSeq()`) that tags every game event with a unique sequence number, used downstream for deterministic event ordering. We aspire to contribute all game-engine bugfixes back to upstream.

## Bridge

Each agent uses a headless Java client (`BridgeCallbackHandler.java`) with the permissions of an ordinary player.
CPU players run on the server. The bridge exposes [MCP](https://modelcontextprotocol.io) tools over loopback HTTP.
Only the assigned Python process receives a seat's private endpoint. The service revokes it before reusing the client.

A pilot uses an LLM, a replay follows a script and a sleepwalker automatically passes and resolves prompts.
They share the same bridge tools for reading state and history, responding to decisions, chatting and conceding.

The bridge also handles several things automatically so the LLM doesn't have to micromanage:

- **Auto-tapping lands**: When the game needs mana, the bridge resolves mana abilities that only cost `{T}` (no additional mana cost). If a pilot provides a `manaPlan`, it follows that plan and falls back to auto-tap if the plan is exhausted.
- **Auto-passing**: The bridge auto-passes in several contexts: loop detection (>25 interactions per turn), client-side yields to a target phase/step, and when no playable cards are available. Client-side yields use `sendPlayerBoolean(false)` rather than server-side `skip()` to avoid race conditions with stale callback responses.
- **Action filtering**: Unplayable actions are filtered from choices presented to the pilot.

## Puppeteer

The puppeteer is split into two Python components: the **orchestrator** that manages processes, and the **pilot** that runs the LLM agent loop.

### Orchestrator

1. Python resolves the scheduled matchups, formats, model presets and decks in order.
2. It starts one packaged Java service for the command. The service owns the server, table creation, worker processes and deadlines.
3. Each game gets an exclusive directory, a read-only watch command and one private MCP URL per agent. Python starts a competitor process for each URL.
4. The runner waits on the service's `/await` endpoint and checks child exit codes. A failed player cancels its table. Other games keep running.
5. Once the service closes the game logs, Python drains agent traces, validates the outcome and merges the logs. Failed games retain their diagnostics and cause a nonzero command exit.
6. The runner exports eligible games and runs analysis. The tournament runner reuses the same service across best-of series, exports each completed game and updates the bracket in matchup order.

### Pilot

`pilot.py` is a per-player Python subprocess that runs an async LLM agent loop:

1. Call `pass_priority` — blocks until the game needs a decision
2. Call `get_action_choices` — get available choices with board context
3. Add the bridge's decision text to the conversation and log the structured result for export
4. Send to an LLM via `AsyncOpenAI` (works with OpenRouter, Anthropic, any OpenAI-compatible API)
5. Route the LLM's tool calls back through MCP to the bridge
6. Repeat until game ends

**Context window management**: The pilot maintains a bounded message history. The most recent 40 messages are kept at full fidelity. Up to 20 older messages are included with tool results summarized to ≤200 characters. The context is re-rendered every 5 iterations when history is long. Two cache-control breakpoints enable prompt caching: one after the system + summarized prefix (stable across iterations), and one at the state bridge message.

**Error handling**: LLM requests have a 120s timeout. On timeout, the pilot auto-passes and continues. After 3 consecutive timeouts, it resets the conversation context. Permanent API failures (401/402/403/404) cause the pilot to exit with code 3, which triggers the orchestrator to abort the game. A stall detector tracks turns without game progress — after 20 stalled turns, the pilot enters an auto-pass loop and resets its context.

**Decision text** comes from `BridgeDecisionRenderer` in Java. Each game-specific seat handler tracks its own board and the cards whose rules it has shown. The pilot and scripted replay use the same [MCP response](game-service.md#drive-an-agent). Offline blunder analysis uses Python's `decision_renderer.py` to render exported decisions with the chosen action and historical context.

## Observation

A headless table owner (`Mage.Client.Observer`) requests hand visibility and logs observed actions, chat, snapshots and game over to `game_events.jsonl`.
The server separately writes the authoritative decisions and result to `server_game_events.jsonl`.
The service publishes the current board to the read-only `mage-watch` terminal client.
New games use structured replay data and require no graphical desktop or video encoder.

## Game Export

`src/magebench/game/export_game.py` transforms raw game logs into website-ready JSON files that power the game viewer, leaderboard, and blunder analysis.

The export pipeline performs these steps.

1. Reads `server_game_events.jsonl`, `seat-N-mcp.jsonl` for each agent, native `*_llm.jsonl` events, `game_meta.json` and error logs
2. Matches each pending prompt from `pass_priority`, `get_action_choices` or `choose_action` to its server snapshot by `game_seq`. Repeated reads and retries share the same decision. A reply can also contain the next prompt.
3. Extracts the player's choices, chosen arguments and pilot context, then collects up to five subsequent actions before the next decision
4. Counts calls and failures from the bridge and combines them with player timing and API costs
5. Fetches card images from Scryfall
6. Outputs to `website/public/games/{game_id}.json5` or `.json5.gz` for large exports

Error classification filters LLM-caused errors (invalid tool calls, empty responses, stalls) from infrastructure bugs, so only real bugs surface on the website.

## Blunder Analysis

`src/magebench/analysis/blunder/blunder_analysis.py` reviews every non-forced decision in an exported game using Claude Opus via OpenRouter.

For each decision, the pipeline renders the full board context via `render_decision()` (with prior board state from 2 turns back, action log deltas, and card oracle text) and sends it to Claude for classification. Decisions are rated at four severity levels:

- **Questionable**: Probably suboptimal but debatable (~30% confidence it was wrong)
- **Minor**: Clearly suboptimal, small value lost (sequencing, fetch choice)
- **Moderate**: Real mistake with meaningful consequences (wasted card, missed significant line)
- **Major**: Game-losing or near it (threw away win, missed lethal)

Each annotation includes the severity, a description of what went wrong, what the player did, and what they should have done. Results appear in the game viewer and feed into the blunder index on the leaderboard (see `/scoring` on the website for the formula). The analysis script tracks its own version separately from the harness epoch.

### Reviewing a decision

Choose **Internals → Blunder Analysis → Review decisions** to browse the queue, or select **Review decisions** on a game replay. A link such as `/games/game_20260327_070751_g2/?d=101` opens decision 101. **Before** and **After** move the board without changing the selected decision. **At this board** lists decisions at the current snapshot.

If several critiques are linked to a play, open **Existing analysis** to choose which one to export. The first is selected initially. Check that it describes the play, especially in older games. Changing the selection keeps your verdict and notes and updates the severity and description in the clipboard export.

Choose a verdict to add it to the current game's batch. You can edit the notes, change your verdict or remove an entry. Use **Export decisions → Copy to clipboard** before leaving the replay. On a plain HTTP LAN address, copy the selected text with Ctrl+C or ⌘C.

The replay keeps the batch in page memory. It never sends verdicts to a server or runs a new model call. The JSON groups entries by game ID and uses the same fields as `load_ground_truth()`, including the recorded annotation version. Each export contains only your selections. The static queue reads the checked-in candidates at build time and exposes decision numbers and review status without publishing human verdicts or notes. The build rejects references to missing games or decisions. When replacing an export, verify each reviewed action against its original events before updating any decision numbers.

### Comparing blunder predictions

A promoted judge run records a single `blunder_script_version`. The offline `make blunder-baseline` command instead uses the annotations already in each replay. It replaces the baseline file with `source` set to `game_annotations` and records `annotation_version` on each prediction. A reviewed play with no matching annotation counts as unflagged if the game was analyzed. Version 0 means the game has no recorded analysis, so the command stops before replacing the baseline.

The evaluation report identifies the baseline source and shows how many decisive reviews it covers. Changes in false positives and false negatives use only plays scored by both runs.

### Calibrating the blunder judge

Open **Internals → Blunder Analysis → Blind pilot** at `/internals/blunder-pilot/`. Each batch follows one seat for five decisions in order. Rate only the current action with the information available then. A target chosen on a later prompt is a separate decision. Give a better legal line for a clear mistake. Use **Questionable** for a genuinely debatable play and **Insufficient context** if you need missing information, such as a previous action or an Aura’s target.

The replay board uses the deciding player’s recorded prompt. An observer snapshot can lag even at the same sequence number. The prompt omits Aura and Equipment links, so the pilot takes just those links from the corresponding public battlefield after matching the sequence number and both cards’ IDs and names. The pilot shows the opponent’s hand size, public zones, the player’s hand and the choices offered. The page fetches each position separately. After rating all five plays, check each original critique for accuracy, a legal and convincing alternative, and appropriate severity. These are public static assets. Anyone reviewing blind should avoid looking up the games, critiques or sample file beforehand.

Use **Copy answers** and keep each batch before moving on. Use **Back** to revisit any earlier play or critique, even after finishing. Advancing confirms the current answer for export. Edits replace the previous answer in place. Copy again after revising. A later copy of a batch replaces the earlier partial copy. Refreshing clears the page. To score one export, run the following command, paste the JSON into standard input and send EOF.

```sh
uv run python -m magebench.cli.analysis.blunder_pilot score
```

The report links each answer to the original decision and counts hits, misses, false alarms and correct negatives at the leaderboard threshold of minor or worse. A judge’s questionable flag has zero weight and still gets a critique review. Human questionable and insufficient judgments are reported separately, as are unreviewed cases. Compare severity matches only among hits. Critique quality is independent of detection. The command makes no API calls and writes no labels or ratings.

The frozen development sample in `src/magebench/analysis/blunder/pilot-v1.json` contains 14 scored flags, 3 questionable flags and 18 explicit null predictions. Flags were chosen for combat, mana, timing and sequencing. Controls come from the same seat in stable seeded order, skipping turns already used. Eligible prompts have a full board, an empty stack, named options and a successful action. The sample covers only seven Limited games with original v34 logs. The historical judge saw player identities and two variants of the instructions. Use these cases for calibration and keep their games out of the held-out evaluation. The mix cannot estimate the overall error rate.

With the original private recordings, `uv run python -m magebench.cli.analysis.blunder_pilot verify` checks all 1,244 prediction records and reproduces the sample. The website and scorer need only the checked-in data. Freeze a new pilot version before changing cases, order or rubric so old exports keep their meaning.

## Harness Epochs

`HARNESS_EPOCH` is a monotonic integer in `src/magebench/game/harness_epoch.py` that tracks breaking changes to the evaluation harness. It gets bumped when MCP tools, pilot logic, or priority semantics change enough to make game results non-comparable across versions.

Ratings are per-season and the leaderboard shows the current season. New games write `season` directly to `game_meta.json` at run time. For older games that predate this, `SEASON_1_START_EPOCH` (= 11) in `harness_epoch.py` is used at export time to assign `season: 0` or `season: 1`.

## Testing

Golden tests exercise the full MCP pipeline end-to-end: set up a real XMage game state, run the bridge, capture what it would send to the LLM, and snapshot the result for regression testing. See the [golden test scenarios](/golden) on the website to inspect exactly what the LLM sees for each test case.

## Logging

Game logs go to `~/.mage-bench/logs/game_YYYYMMDD_HHMMSS/`. See [logging.md](logging.md) for the full file layout. Key files per game:

- `server_game_events.jsonl` — server decisions, state and result ordered by `seq`
- `game_events.jsonl` — observer snapshots, actions and chat with `game_seq`
- `seat-N-mcp.jsonl` — game tool calls and replies for each agent in request order by `seq`
- `{name}_llm.jsonl` — per-player LLM events (responses, tool calls, errors, stalls)
- `{name}_llm_trace.jsonl` — full LLM API request/response pairs
- `{name}_cost.json` — cumulative API cost in USD
- `{name}_errors.log` — per-player errors (real-time writes)
- `game.jsonl` — unified merged log (sorted by `game_seq` then timestamp)
- `game_meta.json` — metadata (players, decks, models, harness epoch, git info)
