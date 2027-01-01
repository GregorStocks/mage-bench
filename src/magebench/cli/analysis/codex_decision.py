"""Evaluate one supplied player-visible decision. No live seat, game lookup or writes."""

import argparse
import json
import sys

from magebench.cli.analysis.decision_verdict import SCHEMA, decision_prompt, parse_verdict
from magebench.pilot.codex import CodexRoute, execute


def analyze(route: CodexRoute, decision: str) -> dict | None:
    return parse_verdict(execute(route, decision_prompt(decision), schema=SCHEMA), "Codex")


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
