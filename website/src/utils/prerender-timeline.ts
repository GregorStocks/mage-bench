// Generate escaped log rows once. Static pages include their visibility
// boundaries so the viewer can navigate without loading raw event data.

import type { GameExportV9, Decision, Annotation } from '../types/game-export';
import { chosenDisplayText, escapeHtml, formatToolCall, tryFormatJson } from '../scripts/game-log-helpers';
import { agentTraceHtml } from '../scripts/agent-trace.js';
import { MAX_CHAT_UNITS } from './replay-chat';
import { buildTimeline, indexDecisions } from './replay-timeline';
import type { MergedLlmEvent, ModelEvent, TimelineEntry } from './replay-timeline';

const PLAYER_COLORS = ['player-0', 'player-1', 'player-2', 'player-3'];

// ── HTML rendering ──

function colorizePlayerNames(message: string, playerColorMap: Record<string, number>): string {
  let escaped = escapeHtml(message);
  const names = Object.keys(playerColorMap);
  names.sort((a, b) => b.length - a.length);
  for (const name of names) {
    const cls = 'action-' + PLAYER_COLORS[playerColorMap[name]];
    const escapedName = escapeHtml(name);
    escaped = escaped.split(escapedName).join('<span class="' + cls + '">' + escapedName + '</span>');
  }
  return escaped;
}

function playerSpan(playerName: string, playerColorMap: Record<string, number>): string {
  const idx = playerColorMap[playerName];
  const cls = idx != null ? 'action-' + PLAYER_COLORS[idx] : '';
  return '<span class="llm-player ' + cls + '">' + escapeHtml(playerName) + '</span>';
}

function playerColorClass(playerName: string, playerColorMap: Record<string, number>): string {
  const idx = playerColorMap[playerName];
  return idx != null ? 'llm-player-' + idx : '';
}

function renderToolResultHtml(
  tc: ModelEvent,
  byCall: Record<number, Decision> | null,
): string | null {
  const decision = byCall?.[tc._origIdx];
  if (decision && tc.tool === 'get_action_choices') return null;
  if (typeof tc.tool !== 'string') throw new Error('Missing tool name for call ' + tc._origIdx);

  const chat = tc.tool === 'send_chat_message';
  const call = escapeHtml(formatToolCall(tc.tool, tc.args));
  const result = tc.result ? '<pre>' + escapeHtml(tryFormatJson(tc.result)) + '</pre>' : '';
  if (byCall && (chat || (decision && tc.tool === 'choose_action'))) {
    const message = tc.args?.message;
    const limit = chat && typeof message === 'string' && message.length > MAX_CHAT_UNITS
      ? ` · too long (${message.length}/${MAX_CHAT_UNITS} UTF-16 units)` : '';
    const taken = decision?.action_result?.action_taken;
    const resultOnly = tc._labelAtRequest && !decision?.action_result?.error &&
      decision?.action_result?.success !== false && !decision?.action_result?.failed &&
      !(typeof taken === "string" && /^(auto_|cancelled)/.test(taken));
    const text = resultOnly ? 'Result #' + tc.mcp_seq : decision ? chosenDisplayText(decision) : tc.tool + limit;
    const cls = resultOnly ? 'agent-result' : 'decision-action-text';
    return '<span class="llm-decision-display"><span class="log-badge badge-mcp">mcp</span>'
      + '<span class="' + cls + '">' + escapeHtml(text) + '</span>'
      + '<details class="llm-tool-raw"><summary>raw</summary><div>'
      + '<div class="llm-tool-raw-call">' + call + '</div>' + result
      + '</div></details></span>';
  }

  const timing = byCall || tc.latency_ms == null ? '' : `<span class="llm-cost"> ${(tc.latency_ms / 1000).toFixed(1)}s</span>`;
  return '<span class="llm-tool-default"><span class="log-badge badge-llm">llm</span>'
    + '<details class="llm-tool-detail"><summary>' + call + timing + '</summary>'
    + result + '</details></span>';
}

function renderLlmEventHtml(
  event: MergedLlmEvent,
  byCall: Record<number, Decision> | null,
  playerColorMap: Record<string, number>,
): string | null {
  const type = event.type;
  // A bare CLI tool completion duplicates the actual MCP result.
  if (type === 'agent_activity' && event.activity === 'tool' &&
      event.latency_ms == null && event.cost_usd == null && !event.usage) return null;
  let header = playerSpan(event.player, playerColorMap);
  if (!byCall && event.cost_usd != null) {
    header += '<span class="llm-cost">$' + event.cost_usd.toFixed(4) + '</span>';
  }
  const tools = (event.toolResults ?? []).map(tc => renderToolResultHtml(tc, byCall)).join('');
  const trace = agentTraceHtml(event, escapeHtml);
  if (trace) {
    const cls = 'llm-event llm-thought ' + playerColorClass(event.player, playerColorMap);
    return '<div class="' + cls + '">' + header + trace + tools + '</div>';
  }

  if (type === 'llm_merged') {
    return tools ? '<div class="llm-event llm-compact">' + header + tools + '</div>' : null;
  }

  if (type === 'system_message') {
    return '<div class="llm-event llm-system-message">'
      + '<span class="log-badge badge-llm">llm</span>'
      + header
      + ' <span class="system-message-text">' + escapeHtml(event.message || '') + '</span>'
      + '</div>';
  }

  // Metadata events
  let metaText: string;
  if (type === 'stall') {
    metaText = event.player + ' stalled (' + (event.turns_without_progress || 0) + ' turns without progress)';
  } else if (type === 'llm_error') {
    metaText = event.player + ' error: ' + (event.error_type || '') + ' ' + (event.error_message || '');
  } else if (type === 'auto_pilot_mode') {
    metaText = event.player + ' switched to auto-pilot: ' + (event.reason || '');
  } else {
    metaText = event.player + ' ' + type;
  }

  return '<div class="llm-event llm-meta">'
    + '<span class="log-badge badge-llm">llm</span>'
    + escapeHtml(metaText)
    + '</div>';
}

function renderAnnotationHtml(ann: Annotation): string {
  let html = '<div class="annotation-header">';
  html += '<span class="annotation-badge severity-' + ann.severity + '">';
  html += ann.severity === 'questionable' ? 'questionable' : ann.severity + ' blunder';
  html += '</span></div>';

  const descText = ann.description || '';
  const COLLAPSE_THRESHOLD = 120;
  if (descText.length <= COLLAPSE_THRESHOLD) {
    html += '<div class="annotation-description">' + escapeHtml(descText) + '</div>';
  } else {
    const firstSentEnd = descText.indexOf('. ');
    const summaryText = firstSentEnd > 0 && firstSentEnd < COLLAPSE_THRESHOLD
      ? descText.slice(0, firstSentEnd + 1)
      : descText.slice(0, COLLAPSE_THRESHOLD) + '\u2026';
    html += '<details class="annotation-description-details">';
    html += '<summary class="annotation-description">' + escapeHtml(summaryText) + '</summary>';
    html += '<div class="annotation-description">' + escapeHtml(descText) + '</div>';
    html += '</details>';
  }

  html += '<details class="annotation-details"><summary>Analysis</summary><div>';
  html += '<div class="annotation-field"><strong>Action taken:</strong> ' + escapeHtml(ann.action_taken) + '</div>';
  html += '<div class="annotation-field"><strong>Better line:</strong> ' + escapeHtml(ann.better_line) + '</div>';
  if (ann.llm_reasoning) {
    html += '<div class="annotation-field"><strong>Why the LLM erred:</strong> ' + escapeHtml(ann.llm_reasoning) + '</div>';
  }
  html += '</div></details>';

  return '<div class="annotation-block severity-' + ann.severity + '">' + html + '</div>';
}

export interface PrerenderResult {
  /** HTML strings for all timeline entries, in display order */
  entries: string[];
  /** Per-agent totals before tool merging or removal of blank rows. */
  traceCoverage: string[];
  /** Total number of snapshots */
  snapshotCount: number;
  /** Whether the game has LLM events */
  hasLlm: boolean;
  /** Whether the game has chat messages */
  hasChat: boolean;
  /** Whether the game has blunder annotations */
  hasAnnotations: boolean;
  /** Precomputed running LLM costs per snapshot index, keyed by player name.
   *  Allows stripping llm_events from the inline JSON. */
  runningCostBySnapshot: Record<string, number>[];
}

const chatTitles = {
  observer: 'Recorded in game chat',
  recipient: 'Recorded in a player’s received chat',
  request: 'The send request succeeded. Delivery is unconfirmed.',
};

function renderRow(
  entry: TimelineEntry,
  byCall: Record<number, Decision> | null,
  colors: Record<string, number>,
): string | null {
  switch (entry.kind) {
    case 'llm':
      return renderLlmEventHtml(entry.data, byCall, colors);
    case 'game':
      return '<div class="action-line"><span class="log-badge badge-game">game</span>'
        + colorizePlayerNames(entry.data.message, colors) + '</div>';
    case 'chat': {
      const { from, message, source } = entry.data;
      const cls = colors[from] != null ? 'action-' + PLAYER_COLORS[colors[from]] : '';
      const badge = source === 'request' ? 'chat request' : 'chat';
      return `<div class="chat-line"><span class="chat-badge" title="${chatTitles[source]}">${badge}</span>`
        + '<span class="chat-from ' + cls + '">' + escapeHtml(from) + ':</span> '
        + escapeHtml(message) + '</div>';
    }
    case 'annotation':
      return renderAnnotationHtml(entry.data);
    case 'turn-sep':
    case 'phase-sep': {
      const cls = entry.kind === 'turn-sep' ? 'turn-separator' : 'phase-separator';
      return `<div class="${cls}">— ${escapeHtml(entry.label)} —</div>`;
    }
    case 'after-board':
      return '<div class="after-board">After the last recorded board</div>';
    case 'result': {
      const { player, timedOut } = entry;
      const cls = colors[player] != null ? 'action-' + PLAYER_COLORS[colors[player]] : '';
      return '<div class="game-result-line' + (timedOut ? ' game-result-timeout' : '') + '">'
        + '<span class="' + cls + '">' + escapeHtml(player) + '</span>'
        + (timedOut ? ' ran out of time' : ' wins the game!') + '</div>';
    }
  }
}

// Golden diagnostics retain every raw tool result, including the prompts
// a normal replay folds into a decision label.
export function renderTimeline(game: GameExportV9, mode: 'replay' | 'diagnostic') {
  const colors = Object.fromEntries(game.players.map((p, i) => [p.name, i % PLAYER_COLORS.length]));
  const byCall = mode === 'replay' ? indexDecisions(game.llm_events, game.decisions ?? []) : null;
  const { entries, turns, hasChat, runningCostBySnapshot } = buildTimeline(game, byCall);
  const rows: { entry: TimelineEntry; html: string }[] = [];
  for (const entry of entries) {
    const html = renderRow(entry, byCall, colors);
    if (html !== null) rows.push({ entry, html });
  }
  return { rows, turns, hasChat, runningCostBySnapshot };
}

function traceCoverage(game: GameExportV9): string[] {
  const lines: string[] = [];
  for (const { name } of game.players) {
    const responses = game.llm_events.filter(e =>
      e.type === 'llm_response' && e.player === name && e.agent_session != null);
    if (!responses.length) continue;
    const summaries = responses.filter(e => e.reasoning_summary).length;
    const emitted = responses.filter(e => e.thinking).length;
    const messages = responses.filter(e => e.reasoning).length;
    const parts = [
      responses.length + (responses.length === 1 ? ' response' : ' responses'),
      summaries + (summaries === 1 ? ' reasoning summary' : ' reasoning summaries'),
    ];
    if (emitted) parts.push(emitted + ' with emitted reasoning');
    parts.push(messages + (messages === 1 ? ' assistant message' : ' assistant messages'));
    lines.push(name + ' · ' + parts.join(' · '));
  }
  return lines;
}

export function prerenderTimeline(game: GameExportV9): PrerenderResult {
  const { rows, hasChat, runningCostBySnapshot } = renderTimeline(game, 'replay');
  const entries = rows.map(({ entry, html }) => {
    const kind = entry.kind === 'result' || entry.kind === 'after-board' ? 'game' : entry.kind;
    const hidden = entry.firstSnap > 0 ? ' class="hidden"' : '';
    return `<div data-first-snap="${entry.firstSnap}" data-kind="${kind}"${hidden}>${html}</div>`;
  });
  return {
    entries, snapshotCount: game.snapshots.length,
    traceCoverage: traceCoverage(game),
    hasLlm: game.llm_events.length > 0, hasChat, hasAnnotations: !!game.annotations?.length,
    runningCostBySnapshot,
  };
}
