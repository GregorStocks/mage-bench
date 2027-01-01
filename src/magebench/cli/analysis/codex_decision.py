"""Evaluate one supplied player-visible decision. No live seat, game lookup or writes."""

import argparse
import json
import sys

from magebench.analysis.blunder.blunder_llm import LLM_REQUIRED_FIELDS
from magebench.analysis.blunder.blunder_prompts import PER_DECISION_SYSTEM
from magebench.pilot.codex import CodexRoute, execute

_SEVERITIES = ["questionable", "minor", "moderate", "major"]
_SCHEMA = {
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


def analyze(route: CodexRoute, decision: str) -> dict | None:
    if not decision.strip():
        raise ValueError("Supply a player-visible decision on stdin")
    prompt = (
        f"{PER_DECISION_SYSTEM}\n\nFor structured output, wrap the answer in an object with a single "
        f"field named annotation. Use null in that field for a reasonable play.\n\n{decision}"
    )
    result = json.loads(execute(route, prompt, schema=_SCHEMA))
    if not isinstance(result, dict) or set(result) != {"annotation"}:
        raise ValueError("Expected exactly one Codex annotation")
    annotation = result["annotation"]
    if annotation is None:
        return None
    if (
        not isinstance(annotation, dict)
        or annotation.keys() != LLM_REQUIRED_FIELDS
        or annotation["severity"] not in _SEVERITIES
        or any(not isinstance(v, str) or not v.strip() for v in annotation.values())
    ):
        raise ValueError("Malformed Codex annotation")
    return annotation


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--route", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", required=True)
    args = parser.parse_args()
    route = CodexRoute(args.route, args.model, args.effort)
    print(json.dumps(analyze(route, sys.stdin.read())))


if __name__ == "__main__":
    main()
