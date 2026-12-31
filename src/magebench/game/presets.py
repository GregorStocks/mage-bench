"""Catalog settings shared by seat construction, matchmaking and rating reports."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path
from xml.etree import ElementTree

from magebench.game.competitors import CPU_ENGINES, Harness

# A pilot decision can include several requests and provider retries.
BUILTIN_DECISION_SECONDS = 600


def _load_json_file(name: str, config_file: Path | None) -> dict:
    """Load a JSON file by name, searching config dir then puppeteer/.

    Returns empty dict if no file found.
    """
    candidates: list[Path] = []
    if config_file is not None:
        candidates.append(config_file.parent / name)
    candidates.append(Path(f"puppeteer/{name}"))

    for candidate in candidates:
        if candidate.exists():
            with open(candidate) as f:
                data = json.load(f)
            assert isinstance(data, dict), f"{candidate}: expected JSON object"
            return data
    return {}


def load_personalities(config_file: Path | None) -> dict[str, dict]:
    """Load personality definitions from personalities.json."""
    return _load_json_file("personalities.json", config_file)


def load_models(config_file: Path | None) -> dict:
    """Load model definitions from models.json."""
    return _load_json_file("models.json", config_file)


def load_presets(config_file: Path | None) -> dict:
    """Load preset definitions from presets.json."""
    return _load_json_file("presets.json", config_file)


def resolve_harness(value: object, presets: dict) -> Harness:
    """Resolve a named harness independently of the model preset, or an inline pin."""
    if isinstance(value, str):
        if "harnesses" not in presets or value not in presets["harnesses"]:
            raise ValueError(f"Unknown harness preset {value!r}")
        value = presets["harnesses"][value]
    if not isinstance(value, dict) or value.keys() - {"name", "version", "max_output_tokens", "native_tools"}:
        raise ValueError("Expected a harness preset or public runner settings")
    return Harness.parse(value, "harness")


def load_prompts(config_file: Path | None) -> dict[str, str]:
    """Load prompt definitions from prompts/ dir and prompts.json.

    Scans for .md files in a ``prompts/`` directory (sibling to config file,
    then ``puppeteer/prompts/``).  Each file's stem becomes a prompt key with
    the file contents as the value.  Then loads ``prompts.json`` (if present)
    and merges on top, so JSON entries override .md files with the same name.
    """
    result: dict[str, str] = {}

    # Scan prompts/ directories for .md files
    prompt_dirs: list[Path] = []
    if config_file is not None:
        prompt_dirs.append(config_file.parent / "prompts")
    prompt_dirs.append(Path("puppeteer/prompts"))

    for prompt_dir in prompt_dirs:
        if prompt_dir.is_dir():
            for md_file in sorted(prompt_dir.glob("*.md")):
                key = md_file.stem
                if key not in result:
                    result[key] = md_file.read_text().strip()

    # JSON overrides .md files
    json_prompts = _load_json_file("prompts.json", config_file)
    result.update(json_prompts)

    return result


def load_toolsets(config_file: Path | None) -> dict[str, list[str]]:
    """Load toolset definitions from toolsets.json."""
    return _load_json_file("toolsets.json", config_file)


def cpu_harness(ai: str, project_root: Path) -> Harness:
    version = ElementTree.parse(project_root / "pom.xml").findtext("{*}version")
    assert version, "Missing XMage version"
    return Harness(name=CPU_ENGINES[ai].harness_name, version=version)


def configured_harness(harness: Harness, prompt: str, timeout: int, interaction_limit: int | None = None) -> Harness:
    """Resolve the performance settings that a seat actually uses."""
    return replace(
        harness,
        decision_timeout_seconds=timeout,
        max_interactions_per_turn=interaction_limit if harness.name == "pilot" else harness.max_interactions_per_turn,
        prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
    )
