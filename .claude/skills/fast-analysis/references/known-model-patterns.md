# Known Model-Only Error Patterns

Recurring LLM mistakes that are **not** platform bugs. Record them in analysis notes for tracking, and only file an issue if the error rate spikes abnormally or a bridge error message is actively misleading.

- **Thriving land color text**: Models pass `text="White"` or oracle text instead of `index=N` for Thriving land color choices (often seen across G31FL, GPT5, Llama4, MstLg, MiniMx, MstMed).
- **`GAME_CHOOSE_ABILITY` forced choice**: Models send `choice="no"` or `{}` trying to decline a forced single-option ability choice that requires `index=N`.
- **Stale `pN` IDs**: Models reuse permanent IDs that left the battlefield (died, bounced, exiled). Some models (Grok, MstLg) retry the same stale ID 3–4 times.
- **`attackers` in wrong phase**: Models pass `attackers=` during `GAME_SELECT` priority phases instead of `choice=pN`.
- **`choice="all"` / `attackers="all"`**: Invalid shorthand; must pass specific IDs during the declare-attackers prompt.
- **Hallucinated engine bugs**: GptOSS-120b frequently blames the tool/server/simulation for its own invalid arguments.
- **Echoing tool results as args**: GptOSS-120b occasionally sends the previous JSON tool output back as the next call's arguments (e.g., `{"success": true, "action_taken": "selected_0", ...}`), causing cascading validation errors.
