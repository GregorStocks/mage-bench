"""Production pilot with a scripted Chat Completions transport. Never contact a provider."""

import json
import re
import sys
from itertools import count

import httpx2
from openai import AsyncOpenAI

from magebench.pilot import pilot

_turns = count(1)


def respond(request):
    body = json.loads(request.content)
    seq = next(_turns)
    assert seq < 100
    prompt = body["messages"][-1]["content"]
    # Keep, play a land whenever possible and leave the attackers unblocked.
    mountain = re.search(r"Mountain \[id=(p\d+), land", prompt)
    if "Mulligan" in prompt:
        name, args = "choose_action", {"choice": "no"}
    elif mountain:
        name, args = "choose_action", {"choice": mountain[1]}
    elif "discard" in prompt.lower():
        name, args = "choose_action", {"choice": "0"}
    else:
        name, args = "pass_priority", {"until": "end_of_turn"}
    call = {"id": f"pilot_{seq}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
    return httpx2.Response(
        200,
        json={
            "id": f"response_{seq}",
            "object": "chat.completion",
            "created": 0,
            "model": body["model"],
            "choices": [
                {"index": 0, "message": {"role": "assistant", "tool_calls": [call]}, "finish_reason": "tool_calls"}
            ],
            "usage": {"prompt_tokens": 52, "completion_tokens": 11, "total_tokens": 63},
        },
    )


def offline_client(**options):
    return AsyncOpenAI(http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(respond)), **options)


if __name__ == "__main__":
    pilot.load_prices = lambda: {"openai/gpt-5.4-nano": (0.2, 1.25)}
    pilot.AsyncOpenAI = offline_client
    sys.exit(pilot.main())
