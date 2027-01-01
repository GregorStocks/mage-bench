# Screenshots

New benchmarks use the website replay viewer. To check a live table, use the printed [watch command](game-service.md#watch-games-in-a-terminal).

## Archived Swing recordings

For an older game with a `recording.mov`, install FFmpeg and pass the game directory explicitly.
The default captures a frame half a second before the end and writes `screenshot.png` inside that directory.

```bash
make screenshot GAME=~/.mage-bench/logs/game_20260208_220934
make screenshot GAME=~/.mage-bench/logs/game_20260208_220934 T=5 FILE=./my-screenshot.png
```

A positive `T` counts seconds from the start. A negative `T` counts from the end.

## Website Visualizer

The website has a game renderer that can display replays and live games. Use Chrome browser automation (MCP tools) to navigate and screenshot.

### Prerequisites

Start the dev server:

```bash
make website
```

### Mock data (no running game needed)

Open `/games/live/?mock=1` on the URL printed by `make website`. The live viewer displays a single board from the `bolt_on_stack` golden test without contacting a game server. The upper Lightning Bolt targets Memnite and the lower one targets Opponent. Use **View replay** to inspect the same position in the full replay.

### Game replay

After running a game, export it for the website:

```bash
make export-game GAME=game_20260208_220934
```

Then navigate Chrome to:

```text
http://localhost:4321/games/game_20260208_220934
```

### Chrome automation steps

1. `tabs_context_mcp` — get current browser context
2. `tabs_create_mcp` — create a new tab
3. `navigate` to the URL
4. `computer screenshot` — capture the page

## Website checks

- Verifying CSS/JS changes to `game-renderer.js` or `game-renderer.css`
- Testing with mock data (no game needed)
- Interactive debugging with hover/click
- Checking the replay UI (transport controls, life graph, etc.)
