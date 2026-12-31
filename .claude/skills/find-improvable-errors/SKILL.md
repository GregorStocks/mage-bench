---
name: find-improvable-errors
description: Audit MCP tool error messages across game exports for high stuck-rate or low recovery-rate errors, tighten wording in the Java bridge, and regenerate `website/src/data/mcp-tools.json5`.
---

# Find Improvable Errors

1. Run `uv run python -m magebench.analysis.toolbox.mcp_errors <export_path_or_dir>` to surface high stuck-rate / low recovery-rate errors (prioritize by volume).
2. Inspect sample failures from exports and trace the exact error string in `Mage.Client.Bridge`.
3. Tighten the message so it names the expected action/params or next tool call concisely.
4. Run `make regen-mcp-tools` (updates `website/src/data/mcp-tools.json5`) and `make check`.
