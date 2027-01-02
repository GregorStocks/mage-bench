// Shared pure-function helpers used by the game viewer, golden viewer,
// and prerender-timeline.  Deduplicated here so changes stay in sync.

import { characterEntitiesHtml4 } from 'character-entities-html4';
import type { Choice, Decision } from '../types/game-export';

export function escapeHtml(str: string): string {
  return str
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

// MageServerImpl uses HtmlEscape.escapeHtml4. Match only these references,
// in one pass, without interpreting decoded text as markup.
const htmlEntity = new RegExp('&(' + Object.keys(characterEntitiesHtml4).join('|') + '|#[0-9]+|#x[0-9a-fA-F]+);', 'g');

export function decodeHtmlEntitiesOnce(str: string): string {
  return str.replace(htmlEntity, (_, entity: string) => {
    if (entity.startsWith('#x')) return String.fromCodePoint(parseInt(entity.slice(2), 16));
    if (entity.startsWith('#')) return String.fromCodePoint(Number(entity.slice(1)));
    return characterEntitiesHtml4[entity];
  });
}

// Only strip XMage's presentation tags. A generic <...> pattern also eats
// card comparisons. Decode last so escaped tags stay literal text.
export function plainDecisionText(text: string): string {
  if (!/[<&]/.test(text)) return text;
  const plain = text
    .replace(/<\/?(?:font|i|span)(?:\s[^<>]*)?>/gi, '')
    .replace(/<br\s*\/?>|<\/?div(?:\s[^<>]*)?>/gi, ' ')
    .replace(/\s+/g, ' ').trim();
  return decodeHtmlEntitiesOnce(plain);
}

// Use the recorded request in both the decision trace and the raw timeline.
// A later successful retry can have different arguments from the first attempt.
export function formatToolCall(tool: string, args: Record<string, unknown> | undefined | null): string {
  if (!args) return tool + '()';
  const params = tool === 'send_chat_message' ? JSON.stringify(args)
    : Object.entries(args).map(([name, value]) =>
        name + '=' + (typeof value === 'object' ? JSON.stringify(value) : String(value))
      ).join(', ');
  return tool + '(' + params + ')';
}

export function tryFormatJson(str: string | undefined | null): string {
  if (!str || typeof str !== 'string') return str || '';
  try {
    return JSON.stringify(JSON.parse(str), null, 2);
  } catch {
    return str;
  }
}

function choiceText(choice: Choice, token: string): string {
  const name = choice.name || plainDecisionText(choice.description || token);
  if (choice.action === 'cast') return 'Cast ' + name + (choice.mana_cost ? ' ' + choice.mana_cost : '');
  if (choice.action === 'land') return 'Play ' + name;
  if (choice.action === 'activate') return 'Activate ' + name;
  return name;
}

function hasEntries(list: unknown): list is string | unknown[] {
  return (Array.isArray(list) || typeof list === 'string') && list.length > 0;
}

function combatText(decision: Decision, attack: boolean, entries: unknown, action_result?: Decision['action_result']): string {
  const { choices, pilot_context } = decision;
  const cards = new Map<string, Choice>();
  for (const c of choices) {
    if (c.id) cards.set(c.id, c);
  }
  if (pilot_context?.incoming_attackers) {
    for (const a of pilot_context.incoming_attackers) {
      if (typeof a !== 'string' && a.id && !cards.has(a.id)) cards.set(a.id, a);
    }
  }
  function nameOf(id: string): string {
    const c = cards.get(id);
    return c?.name || c?.description || id;
  }
  function attackerName(id: string): string {
    const c = cards.get(id);
    const name = nameOf(id);
    return c?.power != null && c.toughness != null ? `${name} ${c.power}/${c.toughness}` : name;
  }

  function field(entry: unknown, key: 'id' | 'blocks' | 'reason'): string {
    if (entry && typeof entry === 'object') {
      const value = (entry as Record<string, unknown>)[key];
      if (typeof value === 'string' && value) return value;
    }
    throw new Error(`Invalid combat ${key} at decision #${decision.index}`);
  }

  if (typeof entries === 'string') {
    entries = entries.trimStart().startsWith('[') ? JSON.parse(entries) : entries.split(',').map(s => s.trim());
  }
  if (!Array.isArray(entries)) throw new Error(`Decision #${decision.index} has no combat declarations`);

  // Earlier servers could mark a batch successful even with individual rejections.
  const failed = action_result?.failed;
  if (action_result?.error_code === 'batch_failed' && (!Array.isArray(failed) || !failed.length)) {
    throw new Error(`Decision #${decision.index} has a failed batch with no rejections`);
  }
  const parts: string[] = [];
  if (attack && entries.length) {
    const ids = entries.map((entry: unknown) =>
      typeof entry === 'string' && entry ? entry : field(entry, 'id'));
    if (ids.length === 1 && ids[0] === 'all') {
      const names = choices.flatMap(c => c.id && c.id !== 'all' ? [attackerName(c.id)] : []);
      parts.push(names.length ? 'Attack with all (' + names.join(', ') + ')' : 'Attack with all creatures');
    } else {
      parts.push('Attack with ' + ids.map(attackerName).join(', '));
    }
  } else if (entries.length) {
    const blocks = entries.map((entry: unknown) => {
      if (typeof entry === 'string') {
        const [id, blocks] = entry.split(':', 2);
        entry = { id, blocks };
      }
      return nameOf(field(entry, 'id')) + ' blocks ' + nameOf(field(entry, 'blocks'));
    });
    parts.push(blocks.join(', '));
  }
  if (failed != null) {
    if (!Array.isArray(failed)) throw new Error(`Invalid combat failures at decision #${decision.index}`);
    for (const rejection of failed as unknown[]) {
      parts.push(`Rejected ${field(rejection, 'id')} (${field(rejection, 'reason')})`);
    }
  }
  if (!parts.length) return attack ? 'No attacks' : 'No blocks';
  return parts.join(' · ');
}

/** Describe an issued request using only information available on the prompt board. */
export function requestedChoice(decision: Decision, args: Record<string, unknown>): string | undefined {
  const { choice, text, attackers, blockers } = args;
  if (hasEntries(attackers) || hasEntries(blockers)) {
    // Requests are untrusted input. Only format complete MCP declarations.
    // The replay always shows the original arguments, including invalid input.
    const attack = hasEntries(attackers);
    const raw = attack ? attackers : blockers;
    const entries = typeof raw === 'string' ? raw.split(',').map(id => id.trim()) : raw;
    const syntax = attack ? /^(?:all|p\d+)$/ : /^p\d+:p\d+$/;
    if (!Array.isArray(entries) || !entries.every(e => typeof e === 'string' && syntax.test(e))) return undefined;
    return combatText(decision, attack, entries);
  }
  if (typeof text === 'string') return text;
  if (choice === 'yes' || choice === 'no') {
    if (/mulligan/i.test(decision.message)) return choice === 'yes' ? 'Mulligan' : 'Keep hand';
    if (choice === 'yes') return /^Play /.test(decision.message) ? 'Confirm' : 'Yes';
    if (/blocker/i.test(decision.message)) return 'No blocks';
    if (/attacker/i.test(decision.message)) return 'No attacks';
    return /^Play /.test(decision.message) ? 'Pass' : 'No';
  }
  if (typeof choice !== 'string') return undefined;
  const matches = decision.choices.filter(c => c.id === choice || String(c.index) === choice);
  if (matches.length === 1) return choiceText(matches[0], choice);
  return undefined;
}

/** Show the recorded action. Historical callers filled unused arguments
 * with empty combat lists, false answers and index zero on the same call. */
export function chosenDisplayText(decision: Decision): string {
  const { action_result: result, chosen_args: args, message, choices } = decision;
  const chosen = decision.chosen as unknown;
  const taken = result?.action_taken;
  if (result && (taken === 'batch_attack' || taken === 'batch_block' || result.error_code === 'batch_failed')) {
    const attack = taken === 'batch_attack' || (taken === undefined && hasEntries(args?.attackers));
    return combatText(decision, attack, result.declared, result);
  }
  if (result && (result.success === false || 'error' in result)) {
    return typeof result.error_code === 'string' ? `Rejected (${result.error_code.replaceAll('_', ' ')})` : 'Action failed';
  }

  if (typeof taken === 'string') {
    switch (taken) {
      case 'yes':
      case 'no':
        if (/mulligan/i.test(message)) return taken === 'yes' ? 'Mulligan' : 'Keep hand';
        return taken === 'yes' ? 'Yes' : 'No';
      case 'confirmed': return 'Confirm';
      case 'passed_priority': return /select blockers/i.test(message) ? 'No blocks' : 'Pass';
      case 'auto_passed_loop_detected': return 'Auto-pass (loop detected)';
      case 'auto_selected_required_target': return 'Target selected automatically';
      case 'cancelled': return 'Cancel';
      case 'cancelled_spell': return 'Cancel spell';
      case 'multi_amount':
        if (!Array.isArray(args?.amounts) || !args.amounts.length) {
          throw new Error(`Decision #${decision.index} has no amounts`);
        }
        return (args.amounts.length === 1 ? 'Amount ' : 'Amounts ') + args.amounts.join(', ');
    }
    if (taken.startsWith('amount_')) return taken.slice('amount_'.length);
    if (taken.startsWith('selected_choice_text_')) return taken.slice('selected_choice_text_'.length);
    if (taken.startsWith('selected_pile_')) return 'Pile ' + taken.slice('selected_pile_'.length);

    // Some old prompts have no choices or a different list than the one
    // the server acted on. Only name a card when the two indices agree.
    const match = /^selected_(?:(?:ability|target|choice)_)?(\d+)$/.exec(taken);
    if (match) {
      const index = Number(match[1]);
      if (!choices[index] || String(chosen) !== match[1]) {
        return `Selected index ${index} (no matching recorded choice)`;
      }
      return choiceText(choices[index], match[1]);
    }
  } else {
    if (hasEntries(args?.attackers)) return combatText(decision, true, args.attackers);
    if (hasEntries(args?.blockers)) return combatText(decision, false, args.blockers);
  }

  if (typeof chosen === 'boolean') {
    if (/mulligan/i.test(message)) return chosen ? 'Mulligan' : 'Keep hand';
    if (!chosen) return /blocker/i.test(message) ? 'No blocks' : 'Pass';
    return String(chosen);
  }
  if (chosen == null) {
    if (typeof args?.choice === 'string' && args.choice && args.choice !== 'no') {
      const choice = choices.find(c => c.id === args.choice);
      return choice ? choiceText(choice, args.choice) : args.choice;
    }
    return 'Pass';
  }
  if (typeof chosen === 'number' && choices[chosen]) return choiceText(choices[chosen], String(chosen));
  return String(chosen);
}
