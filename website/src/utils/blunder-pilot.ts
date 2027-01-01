// Build-time only. Send one seat's decision at a time. A spectator snapshot
// can still show a card in hand after it was played, even at the same seq.
import assert from 'node:assert/strict';
import pilot from '../../../src/magebench/analysis/blunder/pilot-v1.json';
import type { CardMetadata, CombatCreature, Decision, GameExportV9, Permanent } from '../types/game-export';
import { chosenDisplayText } from '../scripts/game-log-helpers';

export { pilot };

type Sample = typeof pilot[number]['cases'][number];
type Card = Permanent & { rules?: string[] };
interface Seat {
  name: string;
  is_you: boolean;
  is_active: boolean;
  life: number;
  library_size: number;
  hand_size: number;
  hand?: Card[];
  battlefield: Card[];
  graveyard?: Card[];
  exile?: Card[];
  mana_pool?: Record<string, number>;
}

interface Prompt {
  action_pending: boolean;
  message: string;
  game_seq: number;
  choices: Decision['choices'];
  context: string;
  board: Seat[];
  stack?: unknown[];
  land_drops_used?: number;
  untapped_lands?: number;
  incoming_attackers?: CombatCreature[];
  combat?: { attackers: CombatCreature[]; blockers?: CombatCreature[]; blocked: boolean }[];
}

function creature(c: CombatCreature) {
  return `${c.name} ${c.power}/${c.toughness}`;
}

function action(d: Decision, prompt: Prompt) {
  const chosen: unknown = d.chosen;
  if (d.chosen_args?.choice === 'no') {
    assert(chosen === false && d.action_result?.action_taken === 'passed_priority');
    if (d.message === 'Select attackers') return 'No attacks';
    if (d.message === 'Select blockers') {
      return prompt.combat?.some(g => g.blocked) ? 'No additional blocks' : 'No blocks';
    }
    return 'Pass priority';
  }
  if (d.chosen_args?.blockers) {
    assert.deepEqual(prompt.incoming_attackers, d.pilot_context?.incoming_attackers);
  } else if (!d.chosen_args?.attackers) {
    assert(typeof chosen === 'number' && d.choices[chosen].id === d.chosen_args?.choice);
    assert(d.action_result?.action_taken === `selected_${chosen}`);
  }
  return chosenDisplayText(d);
}

export function pilotCase(game: GameExportV9, sample: Sample, number: number) {
  const d = game.decisions?.[sample.decision_index];
  assert(d && d.index === sample.decision_index && !d.is_forced && !d.cast_rolled_back);
  const first = game.llm_events[d.llm_event_indices[0]];
  const last = game.llm_events[d.llm_event_indices[d.llm_event_indices.length - 1]];
  assert(first.type === 'tool_call' && first.player === d.player && first.result && first.game_seq === sample.game_seq);
  assert(last.tool === 'choose_action' && last.player === d.player && last.result);
  assert.deepEqual(last.args, d.chosen_args);
  const result = JSON.parse(last.result) as { success: boolean; action_taken: string };
  assert(result.success && d.action_result?.success && result.action_taken === d.action_result.action_taken);
  const prompt = JSON.parse(first.result) as Prompt;
  assert(prompt.action_pending && prompt.game_seq === sample.game_seq && prompt.message === d.message);
  assert.deepEqual(prompt.choices, d.choices);
  assert(!prompt.stack?.length && prompt.choices.length > 0);
  const [player, opponent] = prompt.board;
  assert(prompt.board.length === 2 && player.is_you && !opponent.is_you && player.name === d.player);
  assert(player.is_active !== opponent.is_active && player.hand?.length === player.hand_size);
  const mask = (s: string) => s.replaceAll(player.name, 'Player').replaceAll(opponent.name, 'Opponent');

  const images: Record<string, string> = {};
  const cardData: Record<string, CardMetadata> = {};
  function visible({ name, tapped, token, summoning_sick, power, toughness, rules, counters, face_down }: Card) {
    assert(!face_down && game.card_images[name], `Missing visible card ${name}`);
    images[name] = game.card_images[name];
    const data = game.card_data?.[name];
    if (data) {
      const { mana_cost, type_line, oracle_text, loyalty, defense } = data;
      cardData[name] = { mana_cost, type_line, oracle_text, loyalty, defense, power: data.power, toughness: data.toughness };
    } else {
      assert(token, `Missing card text for ${name}`);
    }
    return { name, type_line: data?.type_line, tapped, token, summoning_sick, power, toughness, rules: rules?.map(mask), counters };
  }
  // These seat prompts omit attachment links. Read just that public relation
  // from the matching observer board, never its hand, card state or next frame.
  const snapshot = game.snapshots[d.snapshot_index];
  assert(snapshot.seq === sample.game_seq);
  const publicCards = snapshot.players.flatMap(p => p.battlefield).filter(c => typeof c !== 'string');
  function battlefield(p: Seat) {
    return p.battlefield.map(card => {
      const { id, name } = card;
      assert(id);
      const view = { ...visible(card), id };
      const types = view.type_line?.split(' ');
      if (!types?.includes('Aura') && !types?.includes('Equipment')) return view;
      const source = publicCards.find(c => c.id === id);
      assert(source && !source.face_down && source.name === name);
      const target = source.attached_to;
      if (target == null && types.includes('Equipment')) return view;
      assert(typeof target === 'string', `Missing attachment for ${name}`);
      const host = publicCards.find(c => c.id === target);
      assert(host && !host.face_down && p.battlefield.some(c => c.id === target && c.name === host.name));
      return { ...view, attached_to: target };
    });
  }

  function seat(p: Seat) {
    return {
      name: mask(p.name), life: p.life, is_active: p.is_active, library_size: p.library_size,
      hand_count: p.hand_size, hand: p.is_you ? p.hand!.map(visible) : [],
      // Empty graveyards and exile zones are omitted on the wire.
      battlefield: battlefield(p),
      graveyard: (p.graveyard ?? []).map(visible), exile: (p.exile ?? []).map(visible),
    };
  }

  const position = {
    case: number,
    context: mask(prompt.context).replace('Precombat Main/Precombat Main', 'Precombat Main').replace(/ YOUR_MAIN$/, ''),
    message: prompt.message,
    players: [seat(opponent), seat(player)],
    cardData, images,
    landDrops: prompt.land_drops_used,
    untapped: prompt.untapped_lands,
    mana: player.mana_pool,
    combat: prompt.combat?.map(group => {
      const attackers = group.attackers.map(creature).join(', ');
      if (!group.blocked) return attackers + ' unblocked';
      assert(group.blockers?.length);
      return attackers + ' blocked by ' + group.blockers.map(creature).join(', ');
    }),
    options: prompt.choices.filter(c => c.id !== 'all').map(c => {
      assert(c.name);
      const abilities = c.playable_abilities as string[] | undefined;
      const label = [c.action, c.name, c.mana_cost].filter(Boolean).join(' ');
      const option = label[0].toUpperCase() + label.slice(1);
      return abilities ? option + ' · ' + abilities.join(', ').replaceAll('{this}', c.name) : option;
    }),
    action: action(d, prompt),
  };
  const json = JSON.stringify(position);
  assert(![game.id, player.name, opponent.name].some(id => json.includes(id)), 'Identity leaked into blind position');

  const judge = sample.judge;
  const critique = judge && {
    case: number, severity: judge.severity, description: mask(judge.description),
    action: mask(judge.action_taken), alternative: mask(judge.better_line),
  };
  return { position, critique };
}

export type Position = ReturnType<typeof pilotCase>['position'];
export type Critique = NonNullable<ReturnType<typeof pilotCase>['critique']>;
