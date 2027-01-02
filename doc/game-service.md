# Local XMage game service

Run independent single-game matches with one persistent server, one headless observer per table and a warm bridge process for each agent seat.
Java owns the clients, joins, deadlines and logs. The caller supplies decks and drives the agents through MCP.
The service needs Java 21. It runs without Python, a display or Xvfb.

## Run a benchmark

From the checkout root, use `make run` for a free Jumpstart duel between XMage MAD and Monte Carlo.
The Python runner builds the packaged service, starts it once and shuts it down after the last game.
To use a jar you have already built with `make build-game-service`, pass `ARGS=--skip-compile`.
Both paths copy the JAR and its dependency directory once per service under the Maven lock.
All tables and workers use that private copy until shutdown. Another build can start as soon as
the copy finishes. Use the Makefile targets for concurrent builds so they share the lock.

```sh
make run
make run CONFIG=jumpstart-dumb GAMES=2
printf '%s\n' '["configs/jumpstart-dumb.json","configs/jumpstart-dumb.json"]' > tmp/batch.json
uv run python -m magebench.cli --batch-config-manifest tmp/batch.json
```

A manifest is a nonempty JSON array of config paths, one per game. Relative paths start at the checkout root.
Matchmaking and deck choices run in request order. Up to ten tables play at once.
Each table has enough bridge workers for the largest requested agent lineup. CPU-only batches use none.
In the [tournament phase](seasons.md), `make tournament-game GAMES=3` plays up to three matches.
Ready matches run in parallel and the same service handles subsequent games of each series and later rounds.

Copy the printed `uv run mage-watch` command into another terminal while the game is running.
The service starts `Mage.Client.Observer` as a headless worker. The standalone Swing spectator has been retired.
Use `make run-client` to launch the regular XMage desktop client.

Each competitor launched by Python receives its own game-specific URL through `MAGEBENCH_SEAT_ENDPOINT`.
A pilot uses the configured model. A replay consumes its `script` of MCP calls. A sleepwalker passes and answers required prompts.
The Java service revokes these URLs when the game ends.
The runner sets a six-hour wall-clock deadline per game, independent of the player clocks below.

The service waits for the server, observer and per-seat MCP logs to close. The runner then waits for the competitors to finish their last trace writes.
Only successful games with a confirmed result reach the merge and export steps.
A failed seat cancels its own table. The command reports per-game errors and returns a nonzero status for a partial batch.
Tournament matches award wins only for completed, exported games with a winner. A draw leaves the match undecided.

`skipPostGamePrompts` disables automatic export and analysis, as in the free CPU config.
The tournament runner handles those steps itself to associate each replay with the bracket.
The [log directory](logging.md) contains structured game data. The old `--observer` and `--record` switches have been removed.
[Existing videos](youtube.md) can still be uploaded manually.

### Play Pi against the pilot

From the checkout root, use Java 21, uv and a local Docker Engine running Linux containers.
These commands make **no paid calls** and require no API key.

```sh
make test-golden K=test_golden_pi
make pi-duel-config
```

The first command runs the [Pi SDK](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/sdk.md)
and the production pilot against XMage with scripted model responses. Docker downloads the pinned
images and npm dependencies on the first build. The test fixes the draw order and exercises the
real MCP endpoints, session, shell, workspace, trace export and blunder decision extraction.
Open [the scripted duel](https://mage-bench.com/golden/pi_jumpstart) under **Internals → Golden tests**
to watch the exported game in the standard replay viewer. Expand the first two agent traces
to inspect the shell step, the mulligan and the associated MCP calls. CI compares the full
replay against a fresh run. The replies and usage numbers are scripted, so the result
doesn't measure playing strength or cost.

The second command builds the same [Pi 1.12.0 adapter](../agents/pi/player.mjs) and writes
`tmp/pi-duel/pi-jumpstart.json` and its deck. Both seats use the same 40-card Goblins + Lightning
Jumpstart list, the `gpt54n-low` game instructions and seven game tools. Both request
`openai/gpt-5.4-nano` through OpenRouter with OpenAI as the only upstream, standard tier,
low reasoning effort and a 20,000-token output limit. The live game uses normal shuffling.
The pilot prefetches the opening decision. Pi gets a prompt to call `pass_priority` and
adds its model and working directory to the shared instructions. Its single session also
has `bash`, `read`, `edit` and `write`. After Pi compacts context, the adapter requests fresh
card references until it receives a decision. Only the MCP text goes back to Pi as the game tool result.

**Live play spends OpenRouter credits for both seats.** For one trial, budget $2 combined.
At [Nano's rates](https://openrouter.ai/openai/gpt-5.4-nano) of $0.20 per million input tokens
and $1.25 per million output tokens, the 50 most recent two-pilot Limited duels through
`game_20260327_070751_g2` would have cost a median $0.57 and a maximum $1.30 without cache discounts.
Pi may use more context. The runner records costs but does not enforce a dollar limit.
Before running, set `OPENROUTER_API_KEY` on the host to a dedicated key with an approved
[credit limit](https://openrouter.ai/docs/api/reference/limits). A limit can end the game early.

```sh
uv run python -m magebench.cli --config tmp/pi-duel/pi-jumpstart.json
```

The config sets `skipPostGamePrompts` to keep the game local and skip paid annotation.
Check the printed game directory for the winner, both cost files and [trace logs](logging.md#what-replay-can-show).
The pilot estimates cost at the full input rate. Pi reports SDK costs, which can also include estimates.
Check OpenRouter for actual charges.

The [Pi vs. pilot exhibition](https://mage-bench.com/games/game_20261231_080407) lasted 21 turns.
The observer expired on turn 19 and the runner failed to finalize. XMage recorded the complete
game and both seats received game over. The replay uses the server log and both seat traces.
OpenRouter billed **$0.1742** across both seats. The published costs use the 178 request receipts,
matched by seat, request order and token counts.
Pi used more input tokens but paid less because it had more cache hits.
Cache reuse and game length can vary, so keep the spending limit in place.

| Seat | Responses | Input tokens | Cached input | Output tokens | Billed |
| --- | ---: | ---: | ---: | ---: | ---: |
| Pi | 93 | 1,377,041 | 93.2% | 5,843 | $0.0517 |
| Pilot | 85 | 724,023 | 21.9% | 4,960 | $0.1225 |

### Run Codex locally

[The example duel](../configs/jumpstart-codex.json) pairs GPT-6.3 Astra through Codex CLI
0.180.0 with XMage MAD on random Jumpstart decks. It uses the host's existing ChatGPT
login at `xhigh` effort to get more summary coverage. Set `reasoningEffort` to `medium`
to reduce plan usage. Install the pinned CLI and run the scripted integration test first. These commands require no model credentials or credits.

```sh
npm ci --prefix agents/codex --ignore-scripts --no-audit --no-fund
make test-golden K=test_codex_jumpstart
```

[Watch the scripted GPT-5.5 duel](https://mage-bench.com/golden/codex_jumpstart) in the standard replay viewer.
The test runs XMage, the production pilot and the real CLI against local scripted model replies.
It checks both seats against the replay and sends a synthetic position through the structured
analysis path. No game or verdict is published.

Choose one route explicitly in the player config. Each invocation starts in an empty directory
and runs the [Codex app server](https://developers.openai.com/codex/app-server/) over stdio with
a read-only sandbox, shell and image tools disabled, no subagents or web search and no user
configuration. The only configured MCP server in play is a fixed stdio adapter to the assigned
seat. Java enforces the seat's tool list. The adapter forwards the rendered decision text because
Codex prefers structured content when both are present. The original JSON stays in the bridge log.
A local socket connects the CLI event stream to the MCP adapter. Before forwarding a call,
the adapter matches the name and arguments to the started event and supplies the response
sequence and native call ID. This lets the viewer connect each decision to its agent trace.

- `chatgpt` uses [official ChatGPT sign-in](https://developers.openai.com/codex/auth/).
  Run the orchestrator as the signed-in user on the Docker host. The pinned CLI runs on
  the host and reads its own login from `~/.codex` or the explicitly selected absolute
  `CODEX_HOME`. The runner checks `codex login status` and requires a ChatGPT login.
  Games require file-based sign-in. The runner links only the host's `auth.json` into
  a temporary Codex home. No login directory enters a player container. The game
  disables user configuration, hooks, project instructions and host skill discovery.
- `openrouter` uses the [OpenRouter Responses provider](https://openrouter.ai/docs/cookbook/coding-agents/codex-cli)
  and requires `OPENROUTER_API_KEY`. This route **spends API credits**. Use a capped key.
  The runner gives this CLI a fresh home with no saved login. Neither route retries on the other.

For personal ChatGPT use, run the following from the repository root. The last command starts
a real game and uses your plan allowance. If the status check fails, sign in directly with
`agents/codex/node_modules/.bin/codex login`. On a headless machine you can use
`login --device-auth` if your account supports device authorization.

```sh
agents/codex/node_modules/.bin/codex login status
uv run python -m magebench.cli --config configs/jumpstart-codex.json
```

The ChatGPT route accepts `openai/gpt-6.3-astra`, `openai/gpt-6.1-sol` and `openai/gpt-5.5`
when available to the account. The OpenRouter route accepts `openai/gpt-5.5`.
Both support `low`, `medium` and `high` effort. ChatGPT also allows `xhigh`. The runner checks the pinned
CLI's bundled model metadata before attaching credentials and stops if the model or effort
is missing. It uses the qualified ID for OpenRouter and removes `openai/` for ChatGPT.
Game tools are exposed directly. The runner disables code mode, the Node REPL, tool search
and file patching. The scripted test checks the outgoing model ID, effort and game tools.

For a live check, inspect the completed game's `game_meta.json` for the route, model and
effort. Compare each `seat-0-mcp.jsonl` call with the corresponding CLI tool event in
`Codex_llm_trace.jsonl` and the exported call by player and `mcp_seq`. Verify the winner
against the server log and the final board in the standard replay. Keep personal logs private.

Availability and [usage limits](https://developers.openai.com/codex/pricing/) depend on
your account, model, context and tools. A game can exhaust your allowance. Check your usage
and credit settings before playing. The CLI reports aggregate usage for one turn spanning
many game actions. It supplies no dollar receipt. Missing cost data does not mean zero cost.

The ChatGPT route requests detailed [reasoning summaries](https://developers.openai.com/api/docs/guides/reasoning/).
The runner records public summary fragments by item and part number. It merges the fragments
with completed summaries so a part streamed and repeated at completion appears once. A part
that appears only in the stream still reaches the replay. Concurrent summary delivery is
disabled on ChatGPT to avoid an early cutoff. Waiting for summaries can add latency.
Higher effort can increase plan usage and still produce only short headings or no text.

Each game keeps its [private session files and seat trace](logging.md#querying-with-jq)
in the game log directory. They can contain prompts, card choices and personal session
metadata. Keep them out of the website and out of Git.

Keep `skipPostGamePrompts` enabled. These are private, non-tournament runs. Review the
[Terms of Use](https://openai.com/policies/terms-of-use/) and your account terms before
running. The personal terms restrict automated extraction. Personal sign-in gives no blanket
permission to collect outputs in bulk or publish traces. Keep the account and traces private.
Use an appropriate API agreement for automated benchmarking.

For an isolated analysis, supply one player-visible decision as text on stdin to
`uv run python -m magebench.cli.analysis.codex_decision --route chatgpt --model openai/gpt-6.3-astra --effort medium`.
This still uses the selected model. The CLI receives no game endpoint, tools or replay files.
The command prints one JSON annotation or `null` and does not modify a game.

### Run Antigravity locally

The [Gemini example](../configs/jumpstart-antigravity.json) plays a private Jumpstart
duel against XMage MAD. Use Linux with Bubblewrap (`bwrap`), unprivileged user namespaces,
system Python 3, the system CA bundle at `/etc/ssl/certs/ca-certificates.crt` and
[Antigravity CLI](https://antigravity.google/docs/cli/) 1.6.7 on PATH.
Sign in on the host with your own personal Google AI account.

```sh
agy --version
agy login --status
agy models
agy usage
uv run python -m magebench.cli --config configs/jumpstart-antigravity.json
```

If signed out, run `agy login` first. The runner mounts the CLI's existing file login
read-only inside a fresh home. Refresh an expired login on the host. The official CLI
handles authentication and runs its own agent loop. Each run has a private filesystem
and process namespace with shared networking for Google and the loopback seat.
It does not use host projects, MCP settings, API keys or the shared language server.
The game agent gets a single stdio game server and the configured tool definitions.
Commands, file access and web requests by the agent are denied.

Choose `type: "antigravity"`, `route: "google-ai"`, `model: "google/gemini-4-neon"`
and `reasoningEffort` of `medium`, `high` or `xhigh`. The example selects
`gemini-4-neon-high`. Check availability in `agy models`. The runner verifies the
model ID against the available models reported by the [Agent Client Protocol (ACP)](https://antigravity.google/docs/ide/extensions/acp/)
session and selects it explicitly. The CLI does not identify a more precise backend revision. Only local exhibitions with `skipPostGamePrompts` enabled are supported.

Review Google's [terms](https://antigravity.google/terms/) and
[plan limits](https://antigravity.google/docs/plans/) first. Use the unmodified
CLI and keep credentials inside its runtime. Use only game data you can share with
Google. The session sets `useG1Credits` to false to disable AI credit overages.
Playing and judging both consume plan quota. Only token counts are available for
accounting. The replay shows [editor summaries, tool arguments and total usage](logging.md#querying-with-jq).

To check a single player-visible position, send it on stdin to
`uv run python -m magebench.cli.analysis.antigravity_decision --route google-ai --model google/gemini-4-neon --effort high`.
This agent receives no seat, game files or tools. The command validates one JSON
verdict and prints the annotation or `null`. It never writes to the game.

### Run Claude Code locally

The [Claude example](../configs/jumpstart-claude.json) plays a private Jumpstart
duel against XMage MAD. Use the unmodified Claude Code 2.1.358 binary on PATH,
Linux with Bubblewrap, unprivileged user namespaces, system Python 3 and the
system CA bundle at `/etc/ssl/certs/ca-certificates.crt`. The example selects Opus 5.6 at high effort on your
personal plan. Sign in directly on the host as the user running the game.

```sh
claude auth login
claude auth status
uv run python -m magebench.cli --config configs/jumpstart-claude.json
```

Keep `skipPostGamePrompts` enabled. The `claude` player accepts
`anthropic/claude-opus-5.6` on `claude-ai` and `anthropic/claude-sonnet-5.6` on
either route. Both support `medium` or `high` effort in local exhibitions. Choose the billing route explicitly.

- `claude-ai` requires an individual subscription. The runner mounts only
  `~/.claude/.credentials.json` read-only into a fresh home for the official
  CLI. It verifies the sign-in through `claude auth status`. If the login
  expires, refresh it on the host. Review Anthropic's
  [usage terms](https://code.claude.com/docs/en/legal-and-compliance) and
  [plan limits](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan).
  Headless sessions consume your allowance. Disable extra usage in your account
  before playing to prevent charges. The runner stops if the CLI reports overage,
  which can happen after a request. Keep personal games and traces private.
- `openrouter` **spends API credits**. Supply a capped `OPENROUTER_API_KEY`.
  The [Anthropic-compatible route](https://openrouter.ai/docs/guides/coding-agents/claude-code-integration)
  uses a fresh home without a login, the qualified model ID, and only the
  [Anthropic upstream](https://openrouter.ai/docs/guides/routing/provider-selection)
  at the default service tier with provider fallback disabled.

Each route runs one headless session. The CLI receives only the assigned
game tools, with built-ins, skills, other MCP servers and parallel tool calls
disabled. The runner checks the model, connection and tool list at startup.
A fixed [PostToolUse hook](https://code.claude.com/docs/en/hooks) stops the
session when the adapter sees a terminal game result. This avoids another
inference request after the game ends. The hook checks only a local marker.
See [Claude logging](logging.md#querying-with-jq) for summary coverage,
per-model token counts and how to match calls to the standard replay.

For a separate read-only evaluation, pipe a single player-visible decision to
`uv run python -m magebench.cli.analysis.claude_decision --route claude-ai --model anthropic/claude-sonnet-5.6 --effort high`.
This uses the selected route with no tools, seat or game files. It writes the
validated annotation or `null` to stdout and per-model usage to stderr.

### Unrated exhibitions

The [Games archive](https://mage-bench.com/games?season=exhibition) includes standard game exports
in `website/public/games/exhibitions/`. Only the top-level `game_*` files in `website/public/games/`
feed season results, matchmaking and tournament qualification. Preserve the recorded season,
deck type and game ID in an exhibition export. The directory determines whether it is rated.
Use an empty `annotations` array and `blunder_script_version: 0` for an unanalyzed game.
The archive rejects duplicate replay IDs and tournament entries in the exhibition directory.

### Schedule a private Jumpstart preseason

Plan a round from the repository root. Planning reads the local deck catalog and runner configurations.
It starts no games and requires no login.

```sh
uv run python -m magebench.cli.preseason plan trial --seed 42 --players codex claude antigravity mad monte-carlo
```

Inspect `~/.mage-bench/preseason/trial/schedule.json` before running. Each round samples four distinct
themes and combines their first variants into two fixed 40-card decks. Every pair plays four games.
Each competitor plays first and second with each deck. Five competitors yield 40 games per round.
Use `--rounds N` for additional deck pairs. The seed fixes the schedule. XMage still shuffles each library.

For a CPU-only check, plan and play a separate round with a fresh name.

```sh
uv run python -m magebench.cli.preseason plan practice --seed 42 --players mad monte-carlo
uv run python -m magebench.cli.preseason run practice
MAGEBENCH_PRESEASON=practice make website
```

The final command makes the replays available **to anyone who can reach your development server**.
Open `/games/?season=exhibition` on that server or use `/games/<game_id>/`.
This uses the standard viewer, including game chat and model traces. Production builds ignore the variable.
Schedules, inputs, logs, results and complete exhibition exports stay under the named local directory.
No game enters the rated archive, matchmaking, qualification or automatic blunder analysis.

To play the larger plan, configure all three local logins first. Running
`uv run python -m magebench.cli.preseason run trial` consumes subscription allowances.
The OpenRouter estimate and limit are both $0. Only built-in CPUs and the native subscription
routes above are supported. The runner rechecks the plan, including prompts, tools, versions and
match rules. It plays serially on one service, stops on failure and refuses to restart a used plan.
Choose a new name for another run.

After each game, `results.json` records the fixture number, game ID and elapsed time, with totals
by matchup. Failures and draws are separate. Win rates and approximate 95% Wilson intervals use
decisive games only. Treat the intervals as descriptive since games share decks.
Counts include successful and failed tool calls, responses with visible reasoning and reported token usage.
Check receipt counts before comparing totals. Missing dollar receipts are listed separately from
reported zero charges. Failed games may lack usage and charge data.

### Run an external CLI in Docker

Use an `external` entry in the benchmark config's `players` array. This requires a local Docker Engine
running Linux containers. The built-in pilot, replay, sleepwalker and CPU players run as before.
For a working offline example, run `make test-golden K=seat_runtime`. The
[scripted CLI](../tests/fixtures/seat_client.py) plays a full duel using a pinned Python image.

For your own agent, replace the image and command below. Choose a trusted image containing `python3`
(3.11 or later with the standard library), the CLI and all the tools it needs. Pin the image by digest.
For a local build, the full `sha256:…` image ID from `docker build --iidfile` also works. The runner never pulls an ID.
Use a clean image without credentials or declared volumes. The runner executes `command` as an argument
list inside the image with stdin closed. Include the CLI's unattended tool approval options here.

```json
{
  "type": "external",
  "name": "Alpha",
  "harness": {"name": "example-cli", "version": "2.3.1"},
  "deck": "tests/decks/bolt_and_burn.dck",
  "image": "registry.example/player@sha256:<64 lowercase hex digits>",
  "command": ["/opt/player/bin/play", "--unattended"],
  "inference": {"provider": "openrouter", "model": "vendor/model"},
  "objective": "Win this Magic game as Alpha.",
  "tools": ["pass_priority", "get_action_choices", "choose_action", "get_game_state"],
  "decisionTimeoutSeconds": 120
}
```

Every external seat declares its harness, either inline as above or as a name in
[`presets.json`](../puppeteer/presets.json) under `harnesses`. The model preset and the harness
are independent. A pilot uses the built-in `pilot` harness. The Pi duel resolves the `pi` preset
and writes the version and settings into the generated config alongside the image digest.
Only name, version, output limit (`max_output_tokens`) and built-in CLI tools (`native_tools`)
belong in a harness declaration. Keep credentials out of the entire config, which the host
copies into the private game directory. See [competitor identity](export-schema.md#competitor-identity).

Each seat starts as a non-root user with no capabilities, a read-only image and a fresh writable `/work`
as both home and working directory. Shell commands and scripts can use `/work` (256 MiB) and `/tmp` (64 MiB).
Each container has [limits](https://docs.docker.com/engine/containers/resource_constraints/) of one CPU,
1 GiB of memory and 128 processes. There are no host mounts or published ports.
[Docker's isolated network](https://docs.docker.com/engine/network/drivers/none/) provides loopback only.
The runner removes the container, including background tools and scratch files, when the seat closes.

| Variable | Value |
| --- | --- |
| `MAGEBENCH_PLAYER_NAME` | Name at this table |
| `MAGEBENCH_GAME_OBJECTIVE` | Instructions for this player |
| `MAGEBENCH_SEAT_ENDPOINT` | Loopback MCP URL for this seat |
| `MAGEBENCH_GAME_TOOLS` | JSON array of allowed MCP tool names |
| `MAGEBENCH_TRACE_FD` | Write-only file descriptor for optional [native events](#send-native-events) |
| `MAGEBENCH_INFERENCE_BASE_URL` | Loopback OpenAI-compatible base URL ending in `/v1`, only for configured inference |
| `MAGEBENCH_MODEL` | The allowed model, only for configured inference |
| `MAGEBENCH_REASONING_EFFORT` | The required effort when `inference.reasoningEffort` is set |

The loopback server sends requests through Docker's attached standard streams. The host chooses the destination
and builds a new HTTP request for every call. It allows MCP initialization, tool discovery and calls to the
listed tools on this seat. Only the host knows the Java URL. The agent has no route to other players,
the operator view, game administration or spectator logs.

Set `"inference": null` for offline play. Otherwise set the provider and model and supply the usual API key
on the host (`OPENROUTER_API_KEY` in the example). Point the CLI at `MAGEBENCH_INFERENCE_BASE_URL` and use
`MAGEBENCH_MODEL`. Only `POST /v1/chat/completions` for that model is available. Streaming and function tools
are supported. The host ignores guest headers and attaches the real key upstream. If an SDK requires a key,
use a dummy string in the guest. Any process in that container can spend against the configured route.
Keep secrets out of the image, config and command arguments. The runner saves the config and combines
stdout and stderr in `<name>_external.log`.

For a [pinned OpenRouter route](https://openrouter.ai/docs/guides/routing/provider-selection), set
`openrouterProvider` to one upstream slug in the external player's `inference` object or directly on a pilot.
The host selects the standard tier and disables provider fallback. A pilot cannot combine this
with other provider preferences. For external OpenRouter seats, `reasoningEffort` requires the guest to send a matching
`reasoning.effort` of `low`, `medium` or `high`.

Send MCP `initialize` within 60 seconds. Use `tools/list` and `tools/call` as described [below](#drive-an-agent).
Return exit code zero on game end, elimination or HTTP 410. A nonzero exit fails the game.
A clean exit from a still-active seat also fails the game. Java retains the seat until the controller cancels the table or the game ends.
On cancellation, the controller releases the table to unblock pending MCP calls, removes the containers and stops built-in players.

The controller polls the seat's read-only JSON-RPC method `magebench/seatStatus` outside the game tool list.
It reports `initializing`, `waiting`, `deciding` with a decision number, or `finished`.
Only a pending decision counts toward `decisionTimeoutSeconds` (a positive integer). Built-in runners allow 600 seconds per decision.
Reading the board and retrying an invalid choice leave the same clock running. Waiting for an opponent consumes none of it.
The table deadline and XMage match clocks apply independently. After a completed game the players share up to 150 seconds to flush their logs and exit.

### Send native events

A trusted adapter can read its agent's supported event stream or session log
and write one UTF-8 JSON object per line to `MAGEBENCH_TRACE_FD`. Flush each
line and keep the descriptor out of child tools. Leave the stream empty when
the agent exposes no trace. The runner never scans terminal output or files
in the agent's workspace. The bridge still records every game call.

For example, an adapter for a scripted player can report a shell invocation
and a response that requests two game tools in the same agent turn.

```jsonl
{"type":"shell","session_id":"s1","turn_id":"t1","ts":"2026-12-01T09:00:00Z","native":{"command":"./plan"},"public":{"latency_ms":42}}
{"type":"llm_response","session_id":"s1","turn_id":"t1","ts":"2026-12-01T09:00:01Z","native":{"id":"r1","summary":"Keep the hand."},"model_call_ids":["a","b"],"public":{"reasoning_summary":"Keep the hand.","usage":{"completion_tokens":12}}}
```

- Give each event its native timestamp with an offset. Include session and
  turn IDs as nonempty strings when available. The runner owns game and seat
  identity. The export assigns each session a per-seat number and each
  agent turn a number within that session.
- For a game tool, send `_meta.response_seq` equal to the one-based **line
  number** of the issuing response, counting all events from the start of
  this game. Include `_meta.model_call_id` for the individual call. The two
  tools above both use `response_seq: 2` with IDs `a` and `b`. Order
  `model_call_ids` as emitted. Use an empty list for a response with no calls.
  If the agent exposes no individual call IDs, omit both ID fields and
  link the response by its line number alone.
  Keep counting across `compaction` and `restart`. The public call links to
  the exported per-player response sequence and uses a zero-based
  `model_call_index` for multi-call responses.
- Supply a credential-free `native` object and an explicit `public` object,
  which may be empty. Only `llm_response` can publish `assistant_text`,
  `reasoning_text` or `reasoning_summary`. Approve only game text that the
  integration permits sharing. Keep commands, files, private prompts, tool
  results and subagent transcripts out of these text fields.
- `shell`, `tool`, `subagent`, `compaction` and `restart` expose just their
  category and metrics. All events may include nonnegative integer
  `latency_ms` and `usage` counts for `prompt_tokens`, `completion_tokens`,
  `cached_tokens` or `reasoning_tokens`. Omit unavailable metrics.
  An `llm_response` or `compaction` may include a finite, nonnegative `cost_usd`
  for that event. The runner accumulates those amounts in the seat's cost file.
- Strip credentials before writing. The collector also removes known auth
  fields and redacts the host's seat URL and provider key. An invalid record fails the run.
  [Logging](logging.md#what-replay-can-show) describes the public fields.

## Start a service

From the repository root, build once and start two tables with up to two agents each.

```sh
make build-game-service
run=$(mktemp -d)
java -jar Mage.GameService/target/mage-game-service.jar "$run/service" 2 2 &
service_pid=$!
```

The three arguments are a new service directory, the table count (1–10) and the number of agent seats per table (zero for CPU-only use).
The service creates the directory. Its parent must already exist.
Keep the jar alongside its `lib/` directory and run it from the checkout root to load `Mage.Server/config/config.xml`.
For the two example decks below you can shorten startup by adding `-Dxmage.sets.allowed=9ED,M10,KLD` before `-jar`.

Wait for the ready message. The service publishes `service.json` atomically after all workers connect.
The following examples use `jq` and `curl`.

```sh
url=$(jq -er .url "$run/service/service.json")
token=$(jq -er .token "$run/service/service.json")
control() {
    local method="$1"
    local route="$2"
    shift 2
    curl --fail-with-body --silent --show-error -X "$method" "$url$route" \
        -H "Authorization: Bearer $token" -H 'Content-Type: application/json' "$@"
}
```

This is a local test service with a loopback XMage server in test mode.
Keep the operator token, game directories and worker files private.
Give each agent just its own MCP URL. Treat that URL as a credential until it is revoked.

## Watch games in a terminal

From the repo root, run `uv run mage-watch` with the service directory in a second terminal.
Omit the game ID to list active games. Add the service game ID from the list to follow one table.
The service prints the complete watch command for each new game. Python also prints
the `watchCommand` returned by `POST /games` when it launches a game.

```sh
uv run mage-watch "$run/service"
uv run mage-watch "$run/service" "$id"
uv run mage-watch "$run/service" "$id" --once
```

Use the directory from the printed command if the other shell has no `run` variable.
The viewer shows the turn, phase, active player, who is deciding, life totals,
visible hands, battlefield, stack and the last 24 actions or chat messages.
Use **j** and **k** or the arrow keys to scroll, **Home** to return to the top and **q** or
**Ctrl-C** to leave. Run the same command to reconnect. Use `--once` for a single
snapshot, or pipe the command to get a stream of changed boards without terminal controls.
The final output reports the winner, draw, cancellation or failure. Finished games
remain available by ID until the service stops.

The viewer reads only `watch.json` in the service directory. Its bearer token only
authorizes `GET /watch` and `GET /watch/{gameId}/api/state` on loopback. Keep both
credential files and the service directory outside agent containers. The watch view
can include every hand. Never put the token in a URL or give it to a player.

Each poll reads the latest callback from the existing observer. It never registers
another spectator, calls a player tool, tails logs or sends a command on exit.
Before the first view, the response carries the game ID, names and status.
At release the service keeps the final board with the result, independent of table reuse.

The board uses the same player, stack and sequenced event fields consumed by
`/games/live`. A trusted local proxy could supply the watch credential and forward
its `/api/state` requests to this route. The browser has no direct token access.
The terminal works without a web server, desktop or video capture.

## Create a game

```sh
jq -n --arg dir "$run/cpu" --arg decks "$PWD/tests/decks" '{
    gameDir: $dir,
    gameType: "Two Player Duel",
    deckType: "Constructed - Legacy",
    choosingPlayer: "Alpha",
    skipInitShuffling: true,
    matchTimeLimit: "NONE",
    matchBufferTime: "NONE",
    customStartLife: 3,
    timeoutSeconds: 120,
    players: [
        {name: "Alpha", type: "cpu", ai: "COMPUTER_MAD", deck: ($decks + "/two_savannah_lions.dck")},
        {name: "Bravo", type: "cpu", ai: "COMPUTER_MONTE_CARLO", deck: ($decks + "/filler_opponent.dck")}
    ]
}' > "$run/request.json"
control POST /games --data-binary "@$run/request.json" > "$run/created.json"
id=$(jq -er .gameId "$run/created.json")
control GET "/games/$id/await?timeout=120" | jq .
```

Use a new absolute directory for each game and absolute paths to existing deck files.
All fields in the example are required. Player names must be unique ignoring case.
Use an empty `choosingPlayer` string to let XMage pick the chooser.
For an unrated two-seat test exhibition, an optional `startingPlayer` names the seat that takes turn one directly.
It requires an empty `choosingPlayer` and bypasses the play-or-draw choice.
With `skipInitShuffling` set, XMage keeps the seat and deck order and starts each game with seed 42.
Each game gets a separate random stream, including when two games overlap or reuse the same server thread.
CPU search tasks get their own seeds at submission, so a simulated roll cannot change the next real roll.
Time-limited CPU searches can still make different decisions under load.
The game and deck types must exist on the server. Each match is one game.
Game configs and service requests must specify all three match settings.
Use XMage enum names such as `MIN__60` for `matchTimeLimit` and `SEC__10` for `matchBufferTime`.
Set both to `NONE` for untimed play. Set `customStartLife` to `0` for the format's starting life or a positive integer to override it.
Agent seats may specify a positive `maxInteractionsPerTurn` for loop protection. The bridge uses 25 when omitted and enforces a minimum of five.
To restrict an agent seat, include a nonempty `tools` array of distinct player tool names. The bridge enforces the same list for discovery and direct calls.
Omitting `tools` grants all game tools. The benchmark runner always sends an explicit list for an external player.
A restricted pilot needs `pass_priority` for its opening prompt and `get_game_state` for context compaction.
The wall-clock deadline covers setup and play. Cleanup can take additional time.

Use `cpu` for a server AI or `agent` for a bridge. They can share a table.
Every CPU seat requires an explicit `ai` of `COMPUTER_MAD` or `COMPUTER_MONTE_CARLO`.
The server reports each CPU's concrete Java class in the `game_start` event.
The benchmark checks it against the requested engine. CPU seats need no credentials or MCP endpoints.
The existing harness seat types `bot`, `bridge`, `pilot`, `sleepwalker` and `replay` also work.

## Drive an agent

```sh
jq --arg dir "$run/duel" '.gameDir = $dir | .players[].type = "agent"' \
    "$run/request.json" > "$run/duel.json"
control POST /games --data-binary "@$run/duel.json" > "$run/active.json"
duel=$(jq -er .gameId "$run/active.json")
alpha=$(jq -er '.seats[] | select(.name == "Alpha").endpoint' "$run/active.json")
curl --fail-with-body --silent --show-error "$alpha" -H 'Content-Type: application/json' \
    --data '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"pass_priority","arguments":{}}}' | jq .
control DELETE "/games/$duel" | jq .
```

Each entry in `seats` gives the requested player `name`, the warm client's server `login` and a game-specific `endpoint`.
An agent can list and call player tools through JSON-RPC over HTTP POST.
There is no join, startup, administration or spectator operation on that listener.
Drive seats concurrently because a tool may be waiting for another player's decision.
In a duel, a final `pass_priority` reports `game_over` and the final view's `game_seq` for both players.
The losing seat also gets `player_dead`. In multiplayer, elimination can report `player_dead` alone while opponents keep playing.
Game end revokes the URL. Requests to a revoked URL return HTTP 410 while that bridge is running, even after it takes a new seat.

For each successful `tools/call`, display `result.content[0].text` and read `result.structuredContent` for automation and logging.
When `action_pending` is true, the text shows the decision, including legal choices and how to respond.
This applies to `pass_priority`, `get_action_choices` and follow-up decisions returned directly by `choose_action`.
Other results, including rejected choices, have JSON text. The Python MCP SDK exposes the structured object as `result.structured_content`.

Pass the seat's last `board_cursor` back to `pass_priority` or `get_action_choices` to omit an unchanged board from the structured result.
The text still summarizes that board with hand counts. Only a full board lists the acting player's hand.
The bridge shows Oracle text once per card name per seat. After discarding conversation history, send
`"_meta": {"reset_card_references": true}` alongside `name` and `arguments` on the next decision request to see those references again.
Omit `board_cursor` to request the full hand as well. Each game starts with a fresh board and card history.

## Operator API

All routes require the bearer token. A missing or invalid token returns HTTP 403.

| Request | Result |
| --- | --- |
| `POST /games` | Waits for readiness or a terminal startup result. HTTP 201 includes the game record. Check its `status` before using the seats. |
| `GET /games` | Lists active games, including those starting or closing. |
| `GET /games/{gameId}` | Returns the current or final record. Records remain available for the service lifetime. |
| `GET /games/{gameId}/await?timeout=N` | Waits up to N seconds. HTTP 200 returns a final record. HTTP 202 returns the current record and leaves the game running. Zero polls once. |
| `DELETE /games/{gameId}` | Cancels the whole table and waits for cleanup. An already finished game keeps its result. |
| `POST /shutdown` | Stops admitting games, cancels active tables and closes clients. Wait for the service process to exit before removing files. |

Use the service's `gameId` in these routes. The separate `xmageGameId` is assigned by XMage during startup.
HTTP 400 indicates a malformed request or a directory that already exists. HTTP 409 indicates there is no free slot or shutdown has begun.
An unknown game returns HTTP 404.

A game goes through `starting`, `running` and `closing`. The terminal statuses are as follows.

- `completed` includes the server's `winner`, or null for a draw.
- `cancelled` means the operator or shutdown interrupted the game. XMage records `cancelled: true` and a null winner when a running game is cancelled.
- `failed` includes `error` and no winner. Causes include a rejected join, engine failure, missed deadline and cleanup failure.

Terminal records contain no player URLs. The service closes log writers and drains admitted calls before exposing the result.
If it cannot confirm a clean release it retires the affected slot. Other tables continue playing.
A completed game directory contains `server_game_events.jsonl` ending in `game_end` and `game_events.jsonl` ending in `game_over`.
Bridge callback logs use `seat-0.jsonl`, `seat-1.jsonl` and so on in agent order.
Each seat also writes a [game call log](logging.md#game-calls-in-seat-n-mcpjsonl)
such as `seat-0-mcp.jsonl`. Release revokes the URL, drains in-flight requests,
then closes the writer. An incomplete write fails release.
After `GAME_OVER`, each bridge saves its player-visible state and history in
`seat-0-final.json`, `seat-1-final.json` and so on. These files let the operator
check the final view after revocation. Interrupted games may have partial logs.
Worker directories under the service directory contain `pid`, `port` and `process.log` for diagnostics.
At startup the server takes an online H2 backup of its card catalog. Each client gets
a private copy so its first lookup avoids loading every card class and never shares a live
database lock with another worker. The service deletes the backup after startup and
removes the databases when the workers exit.

```sh
control POST /shutdown
wait "$service_pid"
```

Run `make test-java PL=Mage.GameService` to exercise the service, including two CPU games and concurrent agent duels.
