import { decodeHtmlEntitiesOnce } from '../scripts/game-log-helpers';
import type { Action, GameExportV9 } from '../types/game-export';
import type { ModelEvent } from './replay-timeline';

// MageServerImpl checks Java String.length() before escaping. JavaScript
// counts the same UTF-16 code units, including two for a supplementary character.
export const MAX_CHAT_UNITS = 500;

export interface ChatLine {
  from: string;
  message: string;
  source: 'observer' | 'recipient' | 'request';
}

interface Delivery {
  line: ChatLine;
  receipt?: ModelEvent;
  readers: Set<string>;
  paired: boolean;
}

function key(from: string, message: string) {
  // The observer export strips surrounding whitespace. Keep the
  // original wording for display.
  return JSON.stringify([from, message.trim()]);
}

class Broadcasts {
  private readonly byText = new Map<string, Delivery[]>();
  private readonly truncated: { prefix: string; copy: Delivery }[] = [];
  readonly received: Delivery[] = [];

  record(from: string, wire: string, receipt?: ModelEvent): ChatLine {
    const message = decodeHtmlEntitiesOnce(wire);
    const id = key(from, message);
    const copies = this.byText.get(id) ?? [];
    // One broadcast may appear in several players' tool results. A
    // second copy for the same reader is a separate observation.
    if (receipt) {
      const existing = copies.find(d => !d.readers.has(receipt.player));
      if (existing) {
        existing.readers.add(receipt.player);
        return existing.line;
      }
    }

    const line: ChatLine = { from, message, source: receipt ? 'recipient' : 'observer' };
    const copy: Delivery = { line, receipt, readers: new Set(), paired: false };
    copies.push(copy);
    this.byText.set(id, copies);
    if (receipt) {
      copy.readers.add(receipt.player);
      this.received.push(copy);
    }
    // ChatManagerImpl also caps the escaped text. The boundary can fall
    // inside an entity. Ignore its fragment only for pairing, never for display.
    if (wire.startsWith(' (rest of message truncated)', MAX_CHAT_UNITS)) {
      const prefix = decodeHtmlEntitiesOnce(wire.slice(0, MAX_CHAT_UNITS).replace(/&[#a-zA-Z0-9]*$/, ''));
      this.truncated.push({ prefix, copy });
    }
    return line;
  }

  pair(from: string, message: string) {
    const exact = this.byText.get(key(from, message))?.find(d => !d.paired);
    const copy = exact ?? this.truncated.find(({ prefix, copy: candidate }) =>
      !candidate.paired && candidate.line.from === from
      && message.length > prefix.length && message.startsWith(prefix))?.copy;
    if (copy) copy.paired = true;
    return copy;
  }
}

export function replayChat(game: GameExportV9, events: ModelEvent[]) {
  const observed = new Map<Action, ChatLine>();
  const broadcasts = new Broadcasts();
  const requests: { at: ModelEvent; message: string }[] = [];
  const notices: { at: ModelEvent; text: string }[] = [];
  const last = new Map<string, string>();
  const names = new Set(game.players.map(p => p.name));
  // GamePool names warm logins seat_<table>_<bridge>. Config.players
  // preserves the same bridge order in the match request and the export.
  const seats = game.players.filter(p => p.type !== 'cpu');
  function senderName(sender: string) {
    const login = !names.has(sender) && /^seat_\d+_(\d+)$/.exec(sender);
    if (!login) return sender;
    const seat = seats[Number(login[1])];
    if (!seat) throw new Error('Missing chat seat for ' + sender);
    return seat.name;
  }

  for (const action of game.actions) {
    if (action.type !== 'chat') continue;
    if (!action.from || action.message == null) throw new Error('Missing chat sender or message at ' + action.seq);
    observed.set(action, broadcasts.record(senderName(action.from), action.message));
  }

  for (const at of events) {
    if (at.type !== 'tool_call') continue;
    const send = at.tool === 'send_chat_message';
    if (!send && !at.result?.includes('"recent_chat"')) continue;
    if (!at.result) throw new Error('Missing send_chat_message result');
    const result = JSON.parse(at.result) as { success?: boolean; recent_chat?: string[] };
    if (send && result.success === true) {
      const message = at.args?.message;
      if (typeof message !== 'string') throw new Error('Missing sent chat message');
      // A void server return appears successful even for an oversized
      // request or a consecutive duplicate from the same sender.
      if (message.length <= MAX_CHAT_UNITS && last.get(at.player) !== message) {
        last.set(at.player, message);
        requests.push({ at, message });
      }
    }

    if (result.recent_chat === undefined) continue;
    if (!Array.isArray(result.recent_chat)) throw new Error('Invalid recent_chat for ' + at.player);
    for (const raw of result.recent_chat) {
      if (raw.startsWith('[System] ')) {
        notices.push({ at, text: raw.slice('[System] '.length) });
        continue;
      }
      const split = raw.indexOf(': ');
      if (split < 1) throw new Error('Missing sender in recent_chat for ' + at.player);
      broadcasts.record(senderName(raw.slice(0, split)), raw.slice(split + 2), at);
    }
  }

  const messages: { at: ModelEvent; line: ChatLine }[] = [];
  for (const { at, message } of requests) {
    const copy = broadcasts.pair(at.player, message);
    if (copy) {
      // Preserve the observer's timestamp. With only tool logs we know
      // when the request was made and what the recipient actually saw.
      if (copy.receipt) messages.push({ at, line: copy.line });
    } else {
      messages.push({ at, line: { from: at.player, message, source: 'request' } });
    }
  }
  // Pilot notices and other sends without a tool call first become
  // visible in the result that recorded them.
  for (const copy of broadcasts.received) {
    if (copy.receipt && !copy.paired) messages.push({ at: copy.receipt, line: copy.line });
  }
  return { observed, messages, notices };
}
