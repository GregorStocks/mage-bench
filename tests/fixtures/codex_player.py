"""Run the production Codex adapter with inference confined to the test server."""

import os

from magebench.pilot import codex

if __name__ == "__main__":
    port = int(os.environ["TEST_RESPONSES_PORT"])
    codex.llm_base_url = lambda _provider: f"http://127.0.0.1:{port}/v1"
    codex.main()
