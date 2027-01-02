/** @typedef {import('../types/game-export').LlmEvent & {_origIdx?: number, _issuedTools?: {call: string, label?: string}[]}} LlmEvent */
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
  // A call can be the only public part of a response. Keep its arguments
  // with the decision even when the result arrives on a later board.
  const hasText = event.thinking || event.reasoning || event.reasoning_summary;
  const hasUsage = event.agent_session != null && event.usage;
  if (!activity && !context && !hasText && !hasUsage && !event._issuedTools?.length) return "";

  const parts = [];
  if (activity || context) parts.push(activity || context);
  if (event.agent_session > 1 || event.agent_turn > 1) {
    if (event.agent_session != null) parts.push("Session " + event.agent_session);
    if (event.agent_turn != null) parts.push("Agent turn " + event.agent_turn);
  }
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
  for (const [label, text] of [['Reasoning summary', event.reasoning_summary], ['Assistant', event.reasoning]]) {
    if (!text) continue;
    const full = '<div class="agent-text"><strong>' + label + '</strong>' + escapeHtml(text) + '</div>';
    if (text.length > 360 || text.split('\n').length > 6) {
      html += '<details class="agent-expand"><summary>' + label +
        '<span class="agent-preview">' + escapeHtml(text.slice(0, 180).trimEnd()) +
        '…</span></summary>' + full + '</details>';
    } else {
      html += full;
    }
  }
  for (const { call, label } of event._issuedTools ?? []) {
    if (label) html += '<div class="agent-choice">' + escapeHtml(label) + '</div>';
    html += '<div class="agent-tools">MCP ' + escapeHtml(call) + '</div>';
  }
  return html + '</div>';
}
