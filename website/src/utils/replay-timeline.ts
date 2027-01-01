import type { Annotation, Decision, GameExportV9, LlmEvent, Snapshot } from '../types/game-export';
import { decodeHtmlEntitiesOnce, extractSystemMessages } from '../scripts/game-log-helpers';
import { replayTurns } from './game-turns';

interface Position {
  seq: number;
  ts?: string;
  firstSnap: number;
}

export interface ModelEvent extends LlmEvent {
  _origIdx: number;
  _issuedTools?: string[];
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
  | { kind: 'chat'; data: { from: string; message: string } }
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
function replayClock(snapshots: Snapshot[]) {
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

  // Entries stay visible once encountered, even if a later snapshot
  // repeats an earlier server position.
  const boundaries: (number | string)[] = [];
  for (const snap of snapshots) {
    const at = position(snap.seq, snap.ts);
    const previous = boundaries.at(-1);
    boundaries.push(previous !== undefined && previous > at ? previous : at);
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

function positionEvents(events: LlmEvent[], clock: ReturnType<typeof replayClock>) {
  const issued = new Map<string, string[]>();
  for (const event of events) {
    if (event.type !== 'tool_call' || event.response_seq == null) continue;
    const key = event.player + ':' + event.response_seq;
    const calls = issued.get(key) ?? [];
    calls.push('#' + event.mcp_seq + ' ' + event.tool);
    issued.set(key, calls);
  }

  // Agent activity between observations belongs at the last recorded
  // server position. Copy before adding viewer-only metadata.
  let seq = 0;
  return events.map((event, i): ModelEvent => {
    if (event.game_seq != null) seq = event.game_seq;
    const firstSnap = clock.firstSnap(seq, event.ts, 'model');
    const row: ModelEvent = { ...event, game_seq: seq, _origIdx: i, firstSnap };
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

export function buildTimeline(game: GameExportV9) {
  const { snapshots, actions, llm_events } = game;
  const clock = replayClock(snapshots);
  const events = positionEvents(llm_events, clock);
  const entries: TimelineEntry[] = [];
  const turns = replayTurns(snapshots);
  const seenChat = new Set<string>();

  for (const action of actions) {
    if (action.type === 'turn_change' || action.type === 'phase_change') continue;
    const { seq, ts } = action;
    const firstSnap = clock.firstSnap(seq, ts, 'action');
    if (action.type === 'chat') {
      const { from } = action;
      if (!from || action.message == null) throw new Error('Missing chat sender or message at ' + seq);
      const message = decodeHtmlEntitiesOnce(action.message);
      seenChat.add(JSON.stringify([from, message]));
      entries.push({ kind: 'chat', seq, ts, firstSnap, data: { from, message } });
    } else if (action.message && !SPAM_RE.test(action.message)) {
      entries.push({ kind: 'game', seq, ts, firstSnap, data: { message: action.message } });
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

  const merged = mergeLlmEvents(events);
  for (const event of events) {
    if (event.type !== 'tool_call') continue;
    const { player, ts, game_seq, firstSnap } = event;
    if (event.tool === 'send_chat_message') {
      if (!event.result) throw new Error('Missing send_chat_message result');
      const result = JSON.parse(event.result) as { success?: boolean };
      if (result.success) {
        const message = event.args?.message;
        if (typeof message !== 'string') throw new Error('Missing sent chat message');
        // A server echo records the actual delivery. Keep the raw tool
        // call even when the message was echoed or the send was rejected.
        if (!seenChat.has(JSON.stringify([player, message]))) {
          entries.push({ kind: 'chat', seq: game_seq, ts, firstSnap, data: { from: player, message } });
        }
      }
    }
    // The first evidence for a system message is the result that contains it.
    for (const text of extractSystemMessages(event)) {
      merged.push({ type: 'system_message', message: text, player, ts, game_seq, firstSnap });
    }
  }
  for (const data of merged) {
    entries.push({ kind: 'llm', data, seq: data.game_seq, ts: data.ts, firstSnap: data.firstSnap });
  }

  for (const data of game.annotations ?? []) {
    const firstSnap = game.decisions![data.decision_index].snapshot_index;
    const { seq, ts } = snapshots[firstSnap];
    entries.push({ kind: 'annotation', seq, ts, firstSnap, data });
  }
  for (const { kind, label, index } of turns.transitions) {
    const { seq, ts } = snapshots[index];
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
