"""Evaluate one supplied player-visible decision. No live seat, game lookup or writes."""

import argparse
import json
import sys

from magebench.cli.analysis.decision_verdict import SCHEMA, decision_prompt, parse_verdict
from magebench.pilot.antigravity import AntigravityRoute, execute


def analyze(route: AntigravityRoute, decision: str) -> dict | None:
    prompt = decision_prompt(decision)
    # agy's schema repair uses additional turns and tools. Require one
    # machine-readable answer with the tool-free agent and validate it locally.
    prompt += f"\n\nReturn only one JSON object matching this schema, without Markdown.\n{json.dumps(SCHEMA)}"
    return parse_verdict(execute(route, prompt), "Antigravity")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--route", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", required=True)
    args = parser.parse_args()
    route = AntigravityRoute(args.route, args.model, args.effort)
    print(json.dumps(analyze(route, sys.stdin.read())))


if __name__ == "__main__":
    main()
