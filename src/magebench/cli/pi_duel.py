"""Prepare a matched Jumpstart game without starting any inference."""

import json
import subprocess
from pathlib import Path

from magebench.game.game_export_types import game_export_to_jsonable
from magebench.game.jumpstart import generate_dck, load_jumpstart_themes
from magebench.game.presets import load_presets, load_prompts, load_toolsets, resolve_harness
from magebench.orchestration.config import (
    PilotPlayer,
    resolve_preset,
)
from magebench.pilot.pilot import MAX_TOKENS


def build_image(directory: Path) -> str:
    """Run the same image locally and in the scripted duel, without publishing it."""
    image = directory / "image.id"
    subprocess.run(["docker", "build", "--iidfile", str(image), "agents/pi"], check=True)
    return image.read_text().strip()


def write_matchup(directory: Path, image_id: str) -> Path:
    """Share the pilot's preset and the exact same 40 cards across both seats."""
    path = directory / "pi-jumpstart.json"
    presets = load_presets(path)
    comparison = presets["comparisons"]["gpt54n-low-pi"]
    pilot = PilotPlayer("Pilot", preset=comparison["preset"])
    resolve_preset(pilot, presets, load_prompts(path), load_toolsets(path))
    pi = resolve_harness(comparison["harness"], presets)
    package = json.loads(Path("agents/pi/package.json").read_text())
    assert pi.name == "pi" and pi.version == package["dependencies"]["@earendil-works/pi-coding-agent"]
    assert pi.max_output_tokens == MAX_TOKENS
    assert pilot.system_prompt and pilot.model and pilot.tools and pilot.reasoning_effort
    themes = {half.theme: half for half in load_jumpstart_themes(Path.cwd())}
    deck = directory / "Goblins+Lightning.dck"
    deck.write_text(generate_dck(themes["Goblins"], themes["Lightning"]))
    route = {"provider": "openrouter", "openrouterProvider": "openai"}
    config = {
        "gameType": "Two Player Duel",
        "deckType": "Limited",
        "matchTimeLimit": "MIN__60",
        "matchBufferTime": "NONE",
        "customStartLife": 0,
        # Keep this experiment local. No automatic publication or paid annotation.
        "skipPostGamePrompts": True,
        "players": [
            {"type": "pilot", "name": pilot.name, "deck": str(deck), "preset": pilot.preset, **route},
            {
                "type": "external",
                "name": "PiAgent",
                "harness": game_export_to_jsonable(pi),
                "deck": str(deck),
                "image": image_id,
                "command": ["node", "/opt/pi/player.mjs", str(MAX_TOKENS)],
                "objective": pilot.system_prompt,
                "tools": pilot.tools,
                "decisionTimeoutSeconds": comparison["decision_timeout_seconds"],
                "inference": {**route, "model": pilot.model, "reasoningEffort": pilot.reasoning_effort},
            },
        ],
    }
    path.write_text(json.dumps(config, indent=2) + "\n")
    return path


if __name__ == "__main__":
    folder = Path("tmp/pi-duel")
    folder.mkdir(parents=True, exist_ok=True)
    print(write_matchup(folder, build_image(folder)))
