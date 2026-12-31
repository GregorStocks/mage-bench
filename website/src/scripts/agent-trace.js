// Also served directly by the standalone audit viewer (no TypeScript build).
/** @typedef {import('../types/game-export').LlmEvent & {_origIdx?: number, _issuedTools?: string[]}} LlmEvent */
/** @typedef {import('../types/game-export').Decision} Decision */
/** @typedef {import('./game-log-helpers').MergedLlmEvent} MergedLlmEvent */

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
 * Charge responses before the next board, using the same clock as the snapshots.
 * Sequence-based games already have their opening responses positioned by the timeline.
 * @param {import('../types/game-export').Snapshot[]} snapshots
 * @param {LlmEvent[]} events
 * @returns {Record<string, number>[]}
 */
export function runningCostsBySnapshot(snapshots, events) {
  const timestamped = snapshots[0]?.ts != null;
  const charges = [];
  /** @type {Record<string, number>} */
  const totals = Object.create(null);
  for (const event of events) {
    if (event.cost_usd == null) continue;
    const at = timestamped ? event.ts : event.game_seq;
    if (at == null) throw new Error("Missing replay position for charge to " + event.player);
    charges.push({ at, player: event.player, cost: event.cost_usd });
    totals[event.player] = 0;
  }
  charges.sort((a, b) => a.at < b.at ? -1 : a.at > b.at ? 1 : 0);

  let cursor = 0;
  return snapshots.map((_, index) => {
    const next = snapshots[index + 1];
    const cutoff = timestamped ? next?.ts : next?.seq;
    if (next && cutoff == null) throw new Error("Missing replay position for snapshot " + (index + 1));
    while (cursor < charges.length && (cutoff == null || charges[cursor].at < cutoff)) {
      const charge = charges[cursor++];
      totals[charge.player] += charge.cost;
    }
    return { ...totals };
  });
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

/**
 * A choose_action result can both answer one prompt and contain the next.
 * Its label belongs to the answer. Failed retries retain their raw tool display.
 * @param {LlmEvent[]} events
 * @param {Decision[]} decisions
 * @returns {Record<number, Decision>}
 */
export function indexDecisions(events, decisions) {
  /** @type {Record<number, Decision>} */
  const byCall = {};
  // Show the calls the response issued, even when their results arrive on
  // different boards. Never include later arguments or results in the trace.
  const issued = new Map();
  events.forEach((event, i) => {
    event._origIdx = i;
    if (event.type === "tool_call" && event.response_seq != null) {
      const key = event.player + ":" + event.response_seq;
      if (!issued.has(key)) issued.set(key, []);
      issued.get(key).push("#" + event.mcp_seq + " " + event.tool);
    }
  });
  for (const event of events) {
    if (event.type === "llm_response") event._issuedTools = issued.get(event.player + ":" + event.seq);
  }
  for (const decision of decisions) {
    const indices = decision.llm_event_indices;
    for (const i of indices) {
      const call = events[i];
      if (call.tool === "get_action_choices" ||
          (call.tool === "choose_action" && i !== indices[0] && i === indices.at(-1))) {
        byCall[i] = decision;
      }
    }
  }
  return byCall;
}

/**
 * Keep native events at the position where the agent saw the board. Never
 * move a later tool result back across a snapshot or a same-seat activity.
 * @param {LlmEvent[]} events
 * @returns {MergedLlmEvent[]}
 */
export function mergeLlmEvents(events) {
  /** @type {MergedLlmEvent[]} */
  const merged = [];
  const lastResponse = new Map();
  for (const e of events) {
    const seq = e.game_seq ?? 0;
    const previous = lastResponse.get(e.player);
    if (e.type === "tool_call" && previous) {
      const sameResponse = e.mcp_seq != null
        ? e.response_seq != null && e.response_seq === previous.seq && previous.game_seq === seq
        : merged.at(-1) === previous;
      if (sameResponse) {
        previous.toolResults.push(e);
        if (!previous.game_seq) previous.game_seq = seq;
        previous.maxGameSeq = Math.max(previous.maxGameSeq, seq);
        continue;
      }
    }
    lastResponse.delete(e.player);
    const base = { ts: e.ts ?? "", game_seq: seq, maxGameSeq: seq, player: e.player };
    if (e.type === "llm_response") {
      const response = { ...e, ...base, type: "llm_merged", toolResults: [] };
      lastResponse.set(e.player, response);
      merged.push(response);
    } else if (e.type === "tool_call") {
      merged.push({ ...base, type: "llm_merged", toolResults: [e] });
    } else {
      merged.push({ ...e, ...base });
    }
  }
  return merged;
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
