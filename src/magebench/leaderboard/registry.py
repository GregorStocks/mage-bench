"""Registry and display-name helpers for leaderboard generation."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from magebench.game.competitors import CPU_ENGINES, Harness, competitor_key
from magebench.game.game_export_types import Player
from magebench.game.presets import (
    BUILTIN_DECISION_SECONDS,
    configured_harness,
    cpu_harness,
    load_prompts,
    load_toolsets,
    resolve_harness,
)

_ROOT = Path(__file__).resolve().parents[3]

_PROVIDER_DISPLAY: dict[str, str] = {
    "anthropic": "Anthropic",
    "google": "Google",
    "openai": "OpenAI",
    "mistralai": "Mistral AI",
    "deepseek": "DeepSeek",
    "meta-llama": "Meta",
    "x-ai": "xAI",
}


def capitalize_provider(slug: str) -> str:
    """Convert provider slug to display name."""
    return _PROVIDER_DISPLAY.get(slug, slug.title())


def derive_display_name(model_id: str) -> str:
    """Derive a display name from a model ID not in the registry."""
    slug = model_id.split("/", 1)[-1]
    return slug.replace("-", " ").title()


def load_model_registry(models_json: Path) -> dict[str, str]:
    """Load model ID -> display name mapping from models.json."""
    if not models_json.exists():
        return {}
    data = json.loads(models_json.read_text())
    assert isinstance(data, dict), f"{models_json}: expected JSON object"
    models = data["models"]
    assert isinstance(models, list), f"{models_json}: models must be a list"
    registry: dict[str, str] = {}
    for index, model in enumerate(models):
        assert isinstance(model, dict), f"{models_json}: models[{index}] must be an object"
        model_id = model.get("id")
        model_name = model.get("name")
        assert isinstance(model_id, str) and model_id, f"{models_json}: models[{index}] missing id"
        assert isinstance(model_name, str) and model_name, f"{models_json}: models[{index}] missing name"
        registry[model_id] = model_name
    return registry


def historical_key(model: str, reasoning_effort: str | None = None) -> str:
    """The only identity recorded for pilots before versioned exports."""
    if reasoning_effort:
        return f"{model}::{reasoning_effort}"
    return model


def rating_key(player: Player) -> str | None:
    """Recognize historical pilots and identified competitors. Scripts have no rating."""
    if player.competitor_key is not None:
        if player.type == "cpu" or player.model is not None:
            return player.competitor_key
        return None
    if player.type == "pilot":
        assert player.model
        return historical_key(player.model, player.reasoning_effort)
    return None


def api_cost(player: Player) -> float | None:
    """Pre-versioning pilots recorded API spend without a separate billing field."""
    if player.inference is not None and player.inference.billing != "api":
        return None
    return player.total_cost_usd


def competitor_name(model: str | None, effort: str | None, harness: Harness | None, names: dict[str, str]) -> str:
    if model is None:
        assert harness and harness.name in {engine.harness_name for engine in CPU_ENGINES.values()}
        engine_name = {"xmage-mad": "MAD", "xmage-monte-carlo": "Monte Carlo"}[harness.name]
        return f"XMage {engine_name} {harness.version} (AI)"

    name = names[model] if model in names else derive_display_name(model)
    if effort:
        name += f" ({effort})"
    if harness is not None:
        name += f" · {harness.name.capitalize()} {harness.version}"
    return name


def competitor_metadata(player: Player, names: dict[str, str]) -> dict[str, Any]:
    """Keep presentation data separate from the opaque key used for joins."""
    model = player.model
    metadata: dict[str, Any] = {
        "modelId": model,
        "modelName": competitor_name(model, player.reasoning_effort, player.harness, names),
        "provider": "XMage" if model is None else capitalize_provider(model.split("/", 1)[0]),
    }
    if player.reasoning_effort:
        metadata["reasoningEffort"] = player.reasoning_effort
    if player.harness is not None:
        metadata.update(
            competitorKey=player.competitor_key,
            harnessName=player.harness.name,
            harnessVersion=player.harness.version,
        )
    return metadata


def standings_key(row: dict[str, Any]) -> str:
    if "competitorKey" in row:
        key = row["competitorKey"]
        assert isinstance(key, str) and key
        return key
    return historical_key(row["modelId"], row.get("reasoningEffort"))


@dataclass(frozen=True)
class Competitor:
    key: str
    model: str | None
    effort: str | None
    harness: Harness
    status: str

    @property
    def historical_pilot(self) -> str | None:
        if self.harness.name != "pilot":
            return None
        assert self.model
        return historical_key(self.model, self.effort)

    def label(self, names: dict[str, str]) -> str:
        return competitor_name(self.model, self.effort, self.harness, names)


def load_competitors(presets_path: Path) -> dict[str, Competitor]:
    """Resolve the same prompt, tools, release and decision settings as game export."""
    data = json.loads(presets_path.read_text())
    prompts = load_prompts(presets_path)
    toolsets = load_toolsets(presets_path)
    pilots = data["presets"]

    def agent(preset: dict, harness: Harness, timeout: int, status: str) -> Competitor:
        model = preset["model"]
        effort = preset.get("reasoning_effort")
        configured = configured_harness(harness, prompts[preset["system_prompt"]], timeout)
        key = competitor_key(configured, model, effort, toolsets[preset["toolset"]])
        return Competitor(key, model, effort, configured, status)

    pilot = resolve_harness("pilot", data)
    roster = {name: agent(preset, pilot, BUILTIN_DECISION_SECONDS, preset["status"]) for name, preset in pilots.items()}
    # Comparison seats are explicitly selectable. The scheduled pool still launches pilots only.
    for name, spec in data["comparisons"].items():
        if name in roster:
            raise ValueError(f"Duplicate competitor name: {name}")
        if "ai" in spec:
            engine = cpu_harness(spec["ai"], _ROOT)
            roster[name] = Competitor(competitor_key(engine, None, None, None), None, None, engine, "comparison")
        else:
            harness = resolve_harness(spec["harness"], data)
            assert harness.name != "pilot" and not harness.name.startswith("xmage-"), (
                f"Expected external runner: {name}"
            )
            roster[name] = agent(pilots[spec["preset"]], harness, spec["decision_timeout_seconds"], "comparison")
    return roster


def preset_index(roster: dict[str, Competitor]) -> dict[str, str]:
    """Index exact keys plus unambiguous historical pilot names, never external aliases."""
    historical = Counter(seat.historical_pilot for seat in roster.values())
    index: dict[str, str] = {}
    for name, seat in roster.items():
        if seat.key in index:
            raise ValueError(f"{name} and {index[seat.key]} identify the same competitor")
        index[seat.key] = name
        legacy = seat.historical_pilot
        if legacy is not None and historical[legacy] == 1:
            index[legacy] = name
    return index


def load_inactive_statuses(presets_json: Path) -> dict[str, str] | None:
    if not presets_json.exists():
        return None
    roster = load_competitors(presets_json)
    return {
        key: roster[name].status
        for key, name in preset_index(roster).items()
        if roster[name].status not in {"active", "comparison"}
    }
