"""Run the production pilot CLI against the same script as the external fixture."""

import sys

from openai.types.chat import ChatCompletion

from magebench.pilot import pilot
from tests.fixtures.seat_client import MOVES
from tests.golden_helpers import _CapturedPilotRequest, _ScriptedOpenAIClient


class OfflineClient(_ScriptedOpenAIClient):
    def __init__(self, **_kwargs):
        super().__init__(MOVES, _CapturedPilotRequest())
        self.script = self.chat.completions.create
        self.chat.completions.create = self.respond

    async def respond(self, **kwargs):
        data = (await self.script(**kwargs)).model_dump()
        choice = data["choices"][0]
        choice["index"] = 0
        message = choice["message"]
        message["role"] = "assistant"
        tool = message["tool_calls"][0]
        tool["type"] = "function"
        if tool["id"] == "call_2":
            message["reasoning_details"] = [
                {"type": "reasoning.text", "text": "We have lethal.", "signature": "private-signature"},
                {"type": "reasoning.summary", "summary": "Choose to play first."},
                {"type": "reasoning.encrypted", "data": "private-encrypted"},
            ]
        if tool["id"] == "call_6":
            message["content"] = "Keep."
        return ChatCompletion(id=tool["id"], model="test/script", object="chat.completion", created=0, **data)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        pass


if __name__ == "__main__":
    pilot.load_prices = dict
    pilot.AsyncOpenAI = OfflineClient
    sys.exit(pilot.main())
