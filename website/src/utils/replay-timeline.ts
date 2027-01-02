import type { Annotation, Decision, GameExportV9, LlmEvent } from '../types/game-export';
import { formatToolCall, requestedChoice } from '../scripts/game-log-helpers';
import { replayChat, type ChatLine } from './replay-chat';
import { replayTurns } from './game-turns';

interface Position {
  seq: number;
  ts?: string;
  firstSnap: number;
}

export interface ModelEvent extends LlmEvent {
  _origIdx: number;
  _issuedTools?: { call: string; label?: string }[];
  _labelAtRequest?: boolean;
  game_seq: number;
  firstSnap: number;
}

export interface MergedLlmEvent extends Pick<ModelEvent,
  'player' | 'seq' | 'ts' | 'game_seq' | 'firstSnap' | 'reasoning' | 'thinking' | 'reasoning_status' |
  'reasoning_summary' | 'agent_session' | 'agent_turn' | 'latency_ms' | 'activity' | 'usage' | 'cost_usd' |
  'turns_without_progress' | 'error_type' | 'error_message' | 'reason' | '_issuedTools'
> {
  type: LlmEvent['type'] | 'llm_merged' | 'system_message';
  _origIdx?: number;
  toolResults?: ModelEvent[];
  message?: string;
}

export type TimelineEntry = Position & (
  | { kind: 'game'; data: { message: string } }
  | { kind: 'chat'; data: ChatLine }
  | { kind: 'llm'; data: MergedLlmEvent }
  | { kind: 'annotation'; data: Annotation }
  | { kind: 'turn-sep' | 'phase-sep'; label: string }
  | { kind: 'after-board' }
  | { kind: 'result'; player: string; timedOut: boolean }
);

const SPAM_RE = / skip attack$|^Attacker: .+ unblocked$/;
const priority = {
  'turn-sep': -2, 'phase-sep': -1, game: 0, chat: 0, llm: 0, annotation: 1, 'after-board': 2, result: 3,
};

// A capture uses one clock throughout. Retain the full fractional precision
// of timestamps, including sub-millisecond positions on the same board.
function replayClock({ id, snapshots }: GameExportV9) {
  const timed = snapshots[0].ts != null;
  const times = new Map<string, string>();
  function position(seq: number, ts?: string) {
    if (!timed) return seq;
    if (!ts) throw new Error('Missing timestamp in a timestamped replay');
    let key = times.get(ts);
    if (!key) {
      // ISO offsets and the number of fractional digits may differ. Date
      // handles the offset but truncates the server's nanosecond precision.
      const seconds = new Date(ts).toISOString().slice(0, 19);
      const fraction = ts.match(/\.(\d+)/)?.[1] ?? '';
      key = seconds + '.' + fraction.padEnd(9, '0');
      times.set(ts, key);
    }
    return key;
  }

  // Decisions and annotations refer to snapshot indices. Sorting just the
  // timeline would show those plays on the wrong boards.
  const boundaries: (number | string)[] = [];
  for (const [index, snap] of snapshots.entries()) {
    const at = position(snap.seq, snap.ts);
    const previous = boundaries.at(-1);
    if (previous !== undefined && at < previous) {
      throw new Error(`${id}: Snapshot ${index} precedes snapshot ${index - 1} (${at} < ${previous})`);
    }
    boundaries.push(at);
  }

  function firstSnap(seq: number, ts: string | undefined, source: 'action' | 'model') {
    const at = position(seq, ts);
    let lo = 0;
    let hi = boundaries.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (boundaries[mid] < at || (source === 'model' && boundaries[mid] === at)) lo = mid + 1;
      else hi = mid;
    }
    // Actions are on the first board that includes them. A model can
    // respond until the next board, exclusively, or through game end.
    return source === 'action' ? lo : Math.max(0, lo - 1);
  }

  function compare(a: Position, b: Position) {
    const left = position(a.seq, a.ts);
    const right = position(b.seq, b.ts);
    return left < right ? -1 : left > right ? 1 : 0;
  }
  return { firstSnap, compare };
}

// A choose_action can answer one prompt and contain the next prompt.
// Keep its label with the answer. Failed retries retain the raw call.
export function indexDecisions(events: LlmEvent[], decisions: Decision[]) {
  const byCall: Record<number, Decision> = {};
  for (const decision of decisions) {
    const indices = decision.llm_event_indices;
    for (const i of indices) {
      const call = events[i];
      if (call.tool === 'get_action_choices' ||
          (call.tool === 'choose_action' && i !== indices[0] && i === indices.at(-1))) {
        byCall[i] = decision;
      }
    }
  }
  return byCall;
}

function positionEvents(events: LlmEvent[], clock: ReturnType<typeof replayClock>, byCall: Record<number, Decision> | null) {
  const issued = new Map<string, NonNullable<ModelEvent['_issuedTools']>>();
  const labelled = new Set<number>();
  const responses = new Map<string, number>();
  for (const [i, e] of events.entries()) {
    if (e.type === 'llm_response') responses.set(e.player + ':' + e.seq, i);
  }
  for (const [i, event] of events.entries()) {
    if (event.type !== 'tool_call' || event.response_seq == null) continue;
    const key = event.player + ':' + event.response_seq;
    const calls = issued.get(key) ?? [];
    if (typeof event.tool !== 'string') throw new Error('Missing tool name for MCP call ' + event.mcp_seq);
    const call = '#' + event.mcp_seq + ' ' + formatToolCall(event.tool, event.args);
    // One response can dispatch several calls. A later prompt may contain
    // options the model had not seen when it issued this request.
    const decision = byCall?.[i];
    const response = responses.get(key);
    const label = decision && event.tool === 'choose_action' && event.args && response !== undefined &&
      decision.llm_event_indices[0] < response
      ? requestedChoice(decision, event.args) : undefined;
    if (label) labelled.add(i);
    calls.push({ call, label });
    issued.set(key, calls);
  }

  // Agent activity between observations belongs at the last recorded
  // server position. Copy before adding viewer-only metadata.
  let seq = 0;
  return events.map((event, i): ModelEvent => {
    if (event.game_seq != null) seq = event.game_seq;
    const firstSnap = clock.firstSnap(seq, event.ts, 'model');
    const row: ModelEvent = { ...event, game_seq: seq, _origIdx: i, firstSnap };
    if (labelled.has(i)) row._labelAtRequest = true;
    if (event.type === 'llm_response') row._issuedTools = issued.get(event.player + ':' + event.seq);
    return row;
  });
}

// Merge only calls that belong on the same board as their response.
// Native calls link by seat + response. Older logs link adjacent calls.
export function mergeLlmEvents(events: ModelEvent[]) {
  const merged: MergedLlmEvent[] = [];
  const lastResponse = new Map<string, MergedLlmEvent>();
  for (const event of events) {
    const previous = lastResponse.get(event.player);
    if (event.type === 'tool_call' && previous && previous.firstSnap === event.firstSnap) {
      const sameResponse = event.mcp_seq != null
        ? event.response_seq != null && event.response_seq === previous.seq && previous.game_seq === event.game_seq
        : merged.at(-1) === previous;
      if (sameResponse) {
        previous.toolResults!.push(event);
        continue;
      }
    }
    lastResponse.delete(event.player);
    if (event.type === 'llm_response') {
      const response: MergedLlmEvent = { ...event, type: 'llm_merged', toolResults: [] };
      lastResponse.set(event.player, response);
      merged.push(response);
    } else if (event.type === 'tool_call') {
      const { player, ts, game_seq, firstSnap } = event;
      merged.push({ player, ts, game_seq, firstSnap, type: 'llm_merged', toolResults: [event] });
    } else {
      merged.push(event);
    }
  }
  return merged;
}

function runningCosts(events: ModelEvent[], count: number) {
  const totals = Object.create(null) as Record<string, number>;
  const charges = Array.from({ length: count }, () => [] as ModelEvent[]);
  for (const event of events) {
    if (event.cost_usd == null) continue;
    totals[event.player] = 0;
    charges[event.firstSnap].push(event);
  }
  return charges.map(board => {
    for (const event of board) totals[event.player] += event.cost_usd!;
    return { ...totals };
  });
}

export function buildTimeline(game: GameExportV9, byCall: Record<number, Decision> | null = null) {
  const { snapshots, actions, llm_events } = game;
  const clock = replayClock(game);
  const events = positionEvents(llm_events, clock, byCall);
  const entries: TimelineEntry[] = [];
  const turns = replayTurns(snapshots);
  const chat = replayChat(game, events);

  const draws = new Map<number, Position>();
  for (const [i, action] of actions.entries()) {
    if (action.type === 'turn_change' || action.type === 'phase_change') continue;
    const { seq, ts } = action;
    const firstSnap = clock.firstSnap(seq, ts, 'action');
    if (action.type === 'chat') {
      entries.push({ kind: 'chat', seq, ts, firstSnap, data: chat.observed.get(action)! });
    } else if (action.message && !SPAM_RE.test(action.message)) {
      entries.push({ kind: 'game', seq, ts, firstSnap, data: { message: action.message } });
      // The first captured board of the draw step can follow the actual draw.
      const snap = snapshots[firstSnap];
      // Require the adjacent transition. An end-step draw can also share
      // the next turn's first snapshot, especially on an extra turn.
      const next = actions[i + 1];
      if (snap && (next?.type === 'turn_change' || (next?.type === 'phase_change' && next.step === 'DRAW')) &&
          next.active_player === snap.active_player && next.turn === snap.turn &&
          action.message === snap.active_player + ' draws a card') {
        draws.set(firstSnap, { seq, ts, firstSnap });
      }
    }
  }

  // A snapshot captures a prompt. Damage, losses and chat can still be
  // logged after the last prompt, with no further board to reveal them.
  const lastIndex = snapshots.length - 1;
  const closingActions = entries.filter(entry => entry.firstSnap > lastIndex);
  if (closingActions.length) {
    for (const entry of closingActions) entry.firstSnap = lastIndex;
    const { seq, ts } = snapshots[lastIndex];
    entries.push({ kind: 'after-board', seq, ts, firstSnap: lastIndex });
  }

  for (const { at, line } of chat.messages) {
    entries.push({ kind: 'chat', seq: at.game_seq, ts: at.ts, firstSnap: at.firstSnap, data: line });
  }
  // Keep receipts immediately after the tool that delivered them, even when
  // a retry and its response share the same server sequence.
  const notices = new Map<ModelEvent, string[]>();
  for (const { at, text } of chat.notices) {
    const messages = notices.get(at) ?? [];
    messages.push(text);
    notices.set(at, messages);
  }
  for (const data of mergeLlmEvents(events)) {
    entries.push({ kind: 'llm', data, seq: data.game_seq, ts: data.ts, firstSnap: data.firstSnap });
    for (const tool of data.toolResults ?? []) {
      const { player, ts, game_seq, firstSnap } = tool;
      for (const message of notices.get(tool) ?? []) {
        entries.push({ kind: 'llm', seq: game_seq, ts, firstSnap,
          data: { type: 'system_message', message, player, ts, game_seq, firstSnap } });
      }
    }
  }

  for (const data of game.annotations ?? []) {
    const firstSnap = game.decisions![data.decision_index].snapshot_index;
    const { seq, ts } = snapshots[firstSnap];
    entries.push({ kind: 'annotation', seq, ts, firstSnap, data });
  }
  for (const { kind, label, index } of turns.transitions) {
    const { seq, ts } = draws.get(index) ?? snapshots[index];
    entries.push({ kind, label, firstSnap: index, seq, ts });
  }
  entries.sort((a, b) => clock.compare(a, b) || priority[a.kind] - priority[b.kind]);

  const end = { seq: Infinity, firstSnap: lastIndex };
  if (game.winner) entries.push({ ...end, kind: 'result', player: game.winner, timedOut: false });
  for (const player of game.players) {
    if (player.timed_out) entries.push({ ...end, kind: 'result', player: player.name, timedOut: true });
  }

  return {
    entries, turns,
    hasChat: entries.some(entry => entry.kind === 'chat'),
    runningCostBySnapshot: runningCosts(events, snapshots.length),
  };
}
