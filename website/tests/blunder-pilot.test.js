import { expect, test } from 'vitest';
import { pilot, pilotCase } from '../src/utils/blunder-pilot';
import { loadFullGame } from '../src/utils/load-games';

const load = ({ game_id }) => loadFullGame({ collection: 'season', filename: game_id + '.json5' });
const game = load(pilot[0]);

test('the source prompt can be newer than the spectator board at the very same seq', () => {
  const sample = pilot[0].cases[0];
  const d = game.decisions[sample.decision_index];
  const observer = game.snapshots[d.snapshot_index];
  expect(observer.seq).toBe(sample.game_seq);
  expect(observer.players.find(p => p.name === d.player).hand).toHaveLength(6);
  const { position } = pilotCase(game, sample, 1);
  const [opponent, player] = position.players;
  expect(opponent).toMatchObject({ name: 'Opponent', hand: [], hand_count: 5 });
  expect(player.hand).toHaveLength(5);
  expect(player.battlefield.filter(c => c.name === 'Forest')).toHaveLength(4);
  expect(player.battlefield.find(c => c.name === 'Elven Bow').type_line).toContain('Equipment');
  expect(position.action).toBe('Cast Elvish Archdruid {1}{G}{G}');
  expect(pilotCase(game, pilot[0].cases[4], 5).position.context).toContain('Declare Attackers');
});

test('show the combat state when passing would leave a previous block intact', () => {
  const { position, critique } = pilotCase(game, pilot[0].cases[2], 3);
  expect(position.action).toBe('No additional blocks');
  expect(position.combat).toEqual(['Brushstrider 3/1 unblocked', "Turntimber Basilisk 3/2 blocked by Dwynen's Elite 2/2"]);
  expect(critique.case).toBe(3);
  const block = pilotCase(load(pilot[2]), pilot[2].cases[3], 4);
  expect(block.position.action).toBe('King of the Pride blocks Skilled Animator');
});

test('a blind position can only use fields visible to the deciding seat', () => {
  const sample = pilot[0].cases[1];
  const d = game.decisions[sample.decision_index];
  const { position, critique } = pilotCase(game, sample, 2);
  const events = [...game.llm_events];
  const i = d.llm_event_indices[0];
  const prompt = JSON.parse(events[i].result);
  prompt.board[1].hand = [{ name: 'SECRET' }];
  prompt.board[1].battlefield[0].private = 'SECRET';
  prompt.recent_chat = ['SECRET'];
  events[i] = { ...events[i], result: JSON.stringify(prompt) };
  const snapshots = [];
  const { seq, players } = game.snapshots[d.snapshot_index];
  snapshots[d.snapshot_index] = { seq, players: players.map(({ battlefield }) => ({
    battlefield, hand: [{ name: 'SECRET' }], life: -1,
  })) };
  const modified = { ...game, snapshots, llm_events: events, annotations: [], winner: 'SECRET', actions: [],
    card_images: { ...game.card_images, SECRET: 'SECRET' }, card_data: { ...game.card_data, SECRET: {} } };
  const differentJudge = { ...sample, judge: { ...sample.judge, description: 'SECRET' } };
  expect(pilotCase(modified, differentJudge, 2).position).toEqual(position);
  expect(critique.description).toBe(sample.judge.description);
  expect(JSON.stringify(position)).not.toContain(critique.description);
});

test('fail the build on a mismatched prompt, chosen action or sequence number', () => {
  const sample = pilot[0].cases[0];
  const d = game.decisions[sample.decision_index];
  const changed = { ...game, decisions: [...game.decisions] };
  expect(() => pilotCase(game, { ...sample, game_seq: 0 }, 1)).toThrow();
  for (const edit of [{ choices: [] }, { chosen_args: { choice: 'no' } }, { chosen: 1 }]) {
    changed.decisions[d.index] = { ...d, ...edit };
    expect(() => pilotCase(changed, sample, 1)).toThrow();
  }
});

test('link only public permanents with matching identities on the same board', () => {
  const sample = pilot[0].cases[2];
  const d = game.decisions[sample.decision_index];
  const board = structuredClone(game.snapshots[d.snapshot_index]);
  const snapshots = [];
  snapshots[d.snapshot_index] = board;
  const fromBoard = () => pilotCase({ ...game, snapshots }, sample, 3).position;
  const cards = fromBoard().players[1].battlefield;
  expect(cards.find(c => c.name === 'Presence of Gond').attached_to).toBe('p43');
  expect(cards.find(c => c.id === 'p43').name).toBe('Elf Warrior Token');
  const aura = board.players.flatMap(p => p.battlefield).find(c => c.name === 'Presence of Gond');
  board.seq++;
  expect(fromBoard).toThrow();
  board.seq--;
  aura.attached_to = 'hidden-card';
  expect(fromBoard).toThrow();
  aura.attached_to = 'p43';
  board.players.flatMap(p => p.battlefield).find(c => c.id === 'p43').name = 'Wrong creature';
  expect(fromBoard).toThrow();
});
