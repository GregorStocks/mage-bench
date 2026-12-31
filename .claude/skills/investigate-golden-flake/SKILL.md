---
name: investigate-golden-flake
description: Debug a failing or flaky golden test from GitHub Actions logs and fix the root cause without papering over nondeterminism. Do not use for authoring new goldens (`golden-test`).
---

# Investigate Golden Flake

- **Priority serialization:** Only one player has priority at a time; identical decks and decisions must replay deterministically. Never add `until=` yields to dodge flaky `pass_priority()` calls.
- **Block for decisions, not callbacks:** `choose_action()` and `pass_priority()` must return at a real decision point or terminal condition. Warnings like `Action changed before choices were fetched` indicate a broken handoff.
- **No hacks:** Never re-run CI to dodge a failure, never strip fields from `_strip_volatile` to mask drift (it also preserves canonical `llm_events` order), and never add fixed post-action waits or silent fallbacks.
- When reproducing callback ordering locally, delay only callback enqueue (never block the callback thread) and remove the probe before submitting.
- Verify with `make build`, `make check`, and **5 consecutive runs** of `make test-golden K=<test_name>`.
