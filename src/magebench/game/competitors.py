"""Public per-seat identity. No commands, image IDs, credentials or private prompts."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, fields

from magebench.common.llm_cost import SUPPORTED_LLM_PROVIDERS, pinned_openrouter_route

_SLUG = re.compile(r"[a-z0-9][a-z0-9._-]*")
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+_-]*")


@dataclass(frozen=True)
class CpuEngine:
    harness_name: str
    server_class: str


CPU_ENGINES = {
    "COMPUTER_MAD": CpuEngine("xmage-mad", "mage.player.ai.ComputerPlayerControllableProxy"),
    "COMPUTER_MONTE_CARLO": CpuEngine("xmage-monte-carlo", "mage.player.ai.ComputerPlayerMCTS"),
}


def _check_names(names: list[str] | None, field: str) -> None:
    if names is not None and (
        not isinstance(names, list)
        or not names
        or not all(isinstance(item, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", item) for item in names)
        or len(set(names)) != len(names)
    ):
        raise ValueError(f"{field} must contain distinct nonempty names")


@dataclass(frozen=True, kw_only=True)
class Harness:
    """A versioned implementation and its effective playing settings."""

    name: str
    version: str
    max_output_tokens: int | None = None
    native_tools: list[str] | None = None
    decision_timeout_seconds: int | None = None
    max_interactions_per_turn: int | None = None
    prompt_sha256: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not _SLUG.fullmatch(self.name):
            raise ValueError("Expected a harness name")
        if not isinstance(self.version, str) or not _VERSION.fullmatch(self.version):
            raise ValueError("Expected a harness version")
        for key in ("max_output_tokens", "decision_timeout_seconds", "max_interactions_per_turn"):
            value = getattr(self, key)
            if value is not None and (type(value) is not int or value <= 0):
                raise ValueError(f"{key} must be a positive integer")
        _check_names(self.native_tools, "native_tools")
        if self.prompt_sha256 is not None and (
            not isinstance(self.prompt_sha256, str) or not re.fullmatch("[0-9a-f]{64}", self.prompt_sha256)
        ):
            raise ValueError("Expected a SHA-256 prompt fingerprint")

    @classmethod
    def parse(cls, value: object, source: str) -> Harness:
        if (
            not isinstance(value, dict)
            or not {"name", "version"} <= value.keys() <= {f.name for f in fields(cls)}
            or None in value.values()
        ):
            raise ValueError(f"{source}: expected a named, versioned harness with only public settings")
        return cls(**value)


@dataclass(frozen=True, kw_only=True)
class Inference:
    """Billing and routing are observation metadata, independent of playing identity."""

    provider: str
    billing: str
    openrouter_provider: str | None = None
    service_tier: str | None = None
    provider_order: list[str] | None = None
    ignore_providers: list[str] | None = None

    def __post_init__(self) -> None:
        if self.provider not in SUPPORTED_LLM_PROVIDERS or self.billing not in ("api", "subscription"):
            raise ValueError("Expected a known inference provider and billing mode")
        if self.provider == "openrouter" and self.billing != "api":
            raise ValueError("OpenRouter requires API billing")
        if self.provider != "openrouter" and any(
            v is not None for v in (self.openrouter_provider, self.provider_order, self.ignore_providers)
        ):
            raise ValueError("Upstream routing requires OpenRouter")
        if (self.openrouter_provider is not None) != (self.service_tier is not None):
            raise ValueError("A pinned OpenRouter route requires both the upstream and service tier")
        if self.openrouter_provider is not None:
            if not isinstance(self.openrouter_provider, str) or not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9./_-]*", self.openrouter_provider
            ):
                raise ValueError("Invalid pinned OpenRouter provider")
            if self.service_tier != pinned_openrouter_route(self.openrouter_provider)["service_tier"]:
                raise ValueError("Invalid pinned OpenRouter service tier")
            if self.provider_order is not None or self.ignore_providers is not None:
                raise ValueError("A pinned route cannot also have provider preferences")
        _check_names(self.provider_order, "provider_order")
        _check_names(self.ignore_providers, "ignore_providers")

    @classmethod
    def api(
        cls,
        provider: str,
        upstream: str | None,
        *,
        provider_order: list[str] | None = None,
        ignore_providers: list[str] | None = None,
    ) -> Inference:
        return cls(
            provider=provider,
            billing="api",
            openrouter_provider=upstream,
            service_tier=pinned_openrouter_route(upstream)["service_tier"] if upstream is not None else None,
            provider_order=provider_order,
            ignore_providers=ignore_providers,
        )

    @classmethod
    def parse(cls, value: object, source: str) -> Inference:
        if (
            not isinstance(value, dict)
            or not {"provider", "billing"} <= value.keys() <= {f.name for f in fields(cls)}
            or None in value.values()
        ):
            raise ValueError(f"{source}: expected an inference provider, billing mode and public routing fields")
        return cls(**value)


def competitor_key(harness: Harness, model: str | None, reasoning_effort: str | None, tools: list[str] | None) -> str:
    """Identify a playing configuration independently of the seat, deck, route and billing."""
    settings = {k: v for k, v in asdict(harness).items() if v is not None}
    if harness.native_tools is not None:
        settings["native_tools"] = sorted(harness.native_tools)
    identity = [model, reasoning_effort, settings, sorted(tools) if tools is not None else None]
    canonical = json.dumps(identity, sort_keys=True, separators=(",", ":"))
    return f"{harness.name}@{harness.version}:{hashlib.sha256(canonical.encode()).hexdigest()}"
