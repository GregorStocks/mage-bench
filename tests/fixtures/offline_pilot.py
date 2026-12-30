"""Run the production pilot CLI against the same script as the external fixture."""

import sys

from magebench.pilot import pilot
from tests.fixtures.seat_client import MOVES
from tests.golden_helpers import _CapturedPilotRequest, _ScriptedOpenAIClient


class OfflineClient(_ScriptedOpenAIClient):
    def __init__(self, **_kwargs):
        super().__init__(MOVES, _CapturedPilotRequest())

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        pass


if __name__ == "__main__":
    pilot.load_prices = dict
    pilot.AsyncOpenAI = OfflineClient
    sys.exit(pilot.main())
