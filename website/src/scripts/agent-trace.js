/** @typedef {import('../types/game-export').LlmEvent & {_origIdx?: number, _issuedTools?: string[]}} LlmEvent */
/** @typedef {import('../types/game-export').Decision} Decision */
/** @typedef {import('../utils/replay-timeline').MergedLlmEvent} MergedLlmEvent */

/** @param {import('../types/game-export').Harness | undefined} harness */
export function cpuLabel(harness) {
  if (harness?.name === "xmage-mad") return "XMage MAD";
  if (harness?.name === "xmage-monte-carlo") return "XMage Monte Carlo";
  throw new Error(`Unknown XMage CPU harness ${harness?.name}`);
}

/** @param {import('../types/game-export').Harness} harness */
export function harnessLabel(harness) {
  return harness.name.charAt(0).toUpperCase() + harness.name.slice(1) + " " + harness.version;
}

/**
 * A failed batch may still advance combat with some declarations applied.
 * @param {NonNullable<Decision["action_result"]>} result
 * @param {(id: string) => string} nameOf
 */
export function failedCombatText(result, nameOf) {
  const { declared, failed } = result;
  if (!Array.isArray(declared) || !Array.isArray(failed) || !failed.length) {
    throw new Error("batch_failed requires declared combatants and at least one failure");
  }
  const applied = declared.map(({ id, blocks }) => blocks == null
    ? "Attack with " + nameOf(id)
    : nameOf(id) + " blocks " + nameOf(blocks));
  const rejected = failed.map(({ id, reason }) => "Rejected " + id + " (" + reason + ")");
  return [...applied, ...rejected].join(" · ");
}

const activityLabels = {
  shell: "Shell", tool: "Agent tool", subagent: "Subagent",
  compaction: "Context compacted", restart: "Session restarted",
};

/**
 * Only public fields. This fragment is reused by the decision panel and the
 * log, including on static pages that omit llm_events from the inline JSON.
 * @param {LlmEvent | MergedLlmEvent} event
 * @param {(text: string) => string} escapeHtml
 */
export function agentTraceHtml(event, escapeHtml) {
  const activity = event.type === "agent_activity" ? activityLabels[event.activity] : null;
  const context = event.type === "context_trim" ? "Context trimmed" : event.type === "context_reset" ? "Context reset" : null;
  if (!activity && !context && !event.reasoning_status && !event.thinking && !event.reasoning && !event.reasoning_summary) return "";

  const parts = [];
  if (activity || context) parts.push(activity || context);
  if (event.agent_session != null) parts.push("Session " + event.agent_session);
  if (event.agent_turn != null) parts.push("Agent turn " + event.agent_turn);
  if (event.latency_ms != null) parts.push(event.latency_ms + " ms");
  const usage = event.usage;
  if (usage?.prompt_tokens != null) parts.push(usage.prompt_tokens + " tokens in");
  if (usage?.completion_tokens != null) parts.push(usage.completion_tokens + " tokens out");
  if (usage?.cached_tokens != null) parts.push(usage.cached_tokens + " cached");
  if (usage?.reasoning_tokens != null) parts.push(usage.reasoning_tokens + " reasoning tokens");

  const index = Number.isInteger(event._origIdx) ? ' data-agent-event="' + event._origIdx + '"' : "";
  let html = '<div class="agent-event"' + index + '>';
  if (parts.length) html += '<div class="agent-meta">' + escapeHtml(parts.join(" · ")) + '</div>';
  if (context && event.reason) html += '<span>' + escapeHtml(event.reason) + '</span>';
  if (event.thinking) {
    html += '<details class="llm-thinking-block"><summary>Emitted reasoning</summary>'
      + '<pre class="llm-thinking-text">' + escapeHtml(event.thinking) + '</pre></details>';
  }
  if (event.reasoning_summary) {
    html += '<div class="agent-text"><strong>Reasoning summary</strong>' + escapeHtml(event.reasoning_summary) + '</div>';
  }
  if (event.reasoning_status === "unavailable") {
    html += '<span class="agent-unavailable">Reasoning unavailable</span>';
  }
  if (event.reasoning) {
    html += '<div class="agent-text"><strong>Assistant</strong>' + escapeHtml(event.reasoning) + '</div>';
  }
  if (event._issuedTools) {
    html += '<div class="agent-tools">MCP ' + escapeHtml(event._issuedTools.join(" · ")) + '</div>';
  }
  return html + '</div>';
}
