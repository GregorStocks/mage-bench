"""Strict, single-decision input and output shared by the read-only CLI agents."""

import json

from magebench.analysis.blunder.blunder_llm import LLM_REQUIRED_FIELDS
from magebench.analysis.blunder.blunder_prompts import PER_DECISION_SYSTEM

_SEVERITIES = ["questionable", "minor", "moderate", "major"]
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["annotation"],
    "properties": {
        "annotation": {
            "type": ["object", "null"],
            "additionalProperties": False,
            "required": sorted(LLM_REQUIRED_FIELDS),
            "properties": {
                "severity": {"type": "string", "enum": _SEVERITIES},
                "description": {"type": "string"},
                "action_taken": {"type": "string"},
                "better_line": {"type": "string"},
            },
        }
    },
}


def decision_prompt(decision: str) -> str:
    if not decision.strip():
        raise ValueError("Supply a player-visible decision on stdin")
    return (
        f"{PER_DECISION_SYSTEM}\n\nFor structured output, wrap the answer in an object with a single "
        f"field named annotation. Use null in that field for a reasonable play.\n\n{decision}"
    )


def parse_verdict(output: str, agent: str) -> dict | None:
    result = json.loads(output)
    if not isinstance(result, dict) or set(result) != {"annotation"}:
        raise ValueError(f"Expected exactly one {agent} annotation")
    annotation = result["annotation"]
    if annotation is None:
        return None
    if (
        not isinstance(annotation, dict)
        or annotation.keys() != LLM_REQUIRED_FIELDS
        or annotation["severity"] not in _SEVERITIES
        or any(not isinstance(v, str) or not v.strip() for v in annotation.values())
    ):
        raise ValueError(f"Malformed {agent} annotation")
    return annotation
