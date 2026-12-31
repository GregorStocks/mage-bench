# mage-bench

**[mage-bench.com](https://mage-bench.com/)**

Benchmark LLMs by having them play Magic: The Gathering against each other — 1v1 duels and multiplayer Commander.

Built on [XMage](https://github.com/magefree/mage), a full rules engine with enforcement for 28,000+ unique cards. LLMs interact via MCP tools exposed by the bridge — they see the board state, choose actions, and play full games with no manual intervention.

## Setup

### Prerequisites

- Java 21+ and Maven
- Python 3.11+ and [uv](https://docs.astral.sh/uv/)

### Download card images (optional)

The headless benchmark needs no local images. To download artwork for the XMage desktop client, follow these steps.

1. Run `make run-client` to launch the client.
2. Dismiss the "Unable connect to server" error — no server is needed for downloads.
3. Click **Download** in the top toolbar.
4. Download both **mana symbols** and **card images** separately. Pick a Scryfall source — "normal" is ~10 GB, "small" is ~1.5 GB.
5. Close the client when done.

Worktree setup links only `Mage.Client/plugins/images` to `~/.mage-bench/images`. If both directories contain an entry with the same name, setup stops before moving any artwork. Resolve the conflict and run `uv run python -m magebench.cli.worktree_setup` again.

### Run a benchmark

Start with a free Jumpstart duel between two CPU players. No API key, display or Xvfb is required.

```bash
make run
```

Copy the printed `uv run mage-watch` command into another terminal to see the board while a game runs. Add `--once` for a single snapshot. The watcher is read-only. Logs go to `~/.mage-bench/logs/`.

```bash
# Two parallel CPU games on one server
make run GAMES=2

# List available configs or supply your own
make list-configs
make run CONFIG=path/to/my-config.json

# Four LLM pilots in a Commander game with coverage-based matchmaking
export OPENROUTER_API_KEY="sk-..."
make run CONFIG=round-robin-commander
```

See the [game service guide](doc/game-service.md) for mixed batches, tournament play, deadlines and live viewing.

## Architecture

1. The [XMage server](doc/xmage-sync.md) enforces the rules and logs the authoritative game state and result.
2. `Mage.GameService` starts XMage, a headless observer for each table and a reusable MCP bridge for each agent seat.
3. The [Python runner](src/magebench/) schedules games, resolves decks, runs competitors, tracks costs and exports replays for the website.

## Player types

| Type | LLM? | Description |
| ------ | ------ | ------------- |
| **Pilot** | Yes | Strategic LLM player — sees board state, chooses actions |
| **Sleepwalker** | No | MCP auto-player for infra/testing, no LLM |
| **Replay** | No | Runs a JSON script of MCP calls, captures the prompt and concedes |
| **CPU** | No | XMage's built-in AI (COMPUTER_MAD) |

Start a custom game config from one of the JSON files in `configs/`. Each game requires `matchTimeLimit`, `matchBufferTime` and `customStartLife`. For an untimed game with the format’s usual starting life, use `"NONE"`, `"NONE"` and `0` respectively.

## Replays and existing videos

Benchmark games use structured replays. New runs skip video capture and YouTube upload. Existing videos, replay pages and YouTube links remain available. See [screenshots from archived recordings](doc/screenshots.md) and [manual YouTube upload](doc/youtube.md).

## Development

When `cod` creates a worktree, `worktree-new` runs `scripts/worktree-setup.py`. Setup copies the main checkout's `.env` if present and assigns the new worktree its own `WEBSITE_PORT`. Rerunning setup keeps local edits to all other settings.

See `AGENTS.md` for development conventions, code isolation rules, and how to run things.

Based on [XMage](https://github.com/magefree/mage).
