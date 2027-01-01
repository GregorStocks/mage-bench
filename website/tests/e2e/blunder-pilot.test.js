// @vitest-environment happy-dom
import { readFileSync } from 'node:fs';
import { expect, test, vi } from 'vitest';
import { initBlunderPilot } from '../../src/scripts/blunder-pilot';
import { pilot } from '../../src/utils/blunder-pilot';
import { loadFullGame } from '../../src/utils/load-games';

const path = '/internals/blunder-pilot/';
const read = file => readFileSync('dist' + file, 'utf8');
const html = read(path + 'index.html');
const byId = id => document.getElementById(id);

test('all 35 built positions and 17 critiques are separate and anonymized', () => {
  expect(html).not.toMatch(/game_20|decision_index|better_line|action_taken|game-data/);
  let positions = 0;
  let attachments = 0;
  let critiques = 0;
  for (const [batch, { game_id, cases }] of pilot.entries()) {
    const game = loadFullGame({ collection: 'season', filename: game_id + '.json5' });
    const dir = path + (batch + 1) + '/';
    const answers = read(dir + 'critiques.json');
    expect(JSON.parse(answers).map(a => a.case)).toEqual(cases.flatMap((c, i) => c.judge ? [i + 1] : []));
    critiques += JSON.parse(answers).length;
    for (const [i, sample] of cases.entries()) {
      const raw = read(dir + (i + 1) + '.json');
      for (const { name } of game.players) {
        expect(raw).not.toContain(name);
        expect(answers).not.toContain(name);
      }
      expect(raw).not.toMatch(/game_20|"judge"|"severity"|"winner"|"model"|better_line|reasoning|recent_chat|subsequent_actions/);
      const view = JSON.parse(raw);
      expect(view.case).toBe(i + 1);
      for (const { battlefield } of view.players) {
        for (const card of battlefield.filter(c => c.attached_to)) {
          expect(battlefield.some(c => c.id === card.attached_to)).toBe(true);
          attachments++;
        }
      }
      expect(view.action).not.toMatch(/\bp\d+\b|undefined|\[object Object\]/);
      expect(view.players[0].hand).toEqual([]);
      const d = game.decisions[sample.decision_index];
      const prompt = JSON.parse(game.llm_events[d.llm_event_indices[0]].result);
      const names = prompt.board.flatMap(p => [p.battlefield, p.graveyard, p.exile, p.is_you ? p.hand : []]
        .flat().filter(Boolean).map(c => c.name));
      expect(Object.keys(view.images).sort()).toEqual([...new Set(names)].sort());
      expect(Object.keys(view.cardData).every(name => names.includes(name))).toBe(true);
      positions++;
    }
  }
  expect([positions, critiques, attachments]).toEqual([35, 17, 22]);
});

test('review plays before critiques, revise earlier answers and copy the batch', async () => {
  history.replaceState(null, '', path + '?batch=1');
  const template = document.createElement('template');
  template.innerHTML = html;
  document.body.append(template.content.querySelector('#pilot'));
  const requests = [];
  vi.stubGlobal('fetch', async url => {
    requests.push(url);
    return new Response(read(url));
  });
  const write = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue(undefined);
  const answers = () => JSON.parse(byId('review-json').value);
  const choose = value => document.querySelector(`input[value="${value}"]`).click();
  const advance = () => byId('rating').requestSubmit();
  const canLeave = () => window.dispatchEvent(new Event('beforeunload', { cancelable: true }));
  try {
    await initBlunderPilot();
    expect(byId('review-copy').disabled).toBe(true);
    expect(document.querySelectorAll('.player-header')).toHaveLength(2);
    expect(document.querySelector('.top-player .hand-zone img')).toBeNull();
    expect(byId('action').textContent).toContain('Cast Elvish Archdruid');
    expect(byId('advance').disabled).toBe(true);
    expect(byId('back').hidden).toBe(true);
    choose('minor');
    byId('notes').value = '   ';
    byId('notes').dispatchEvent(new Event('input'));
    expect(byId('advance').disabled).toBe(true);
    advance();
    expect(requests).toHaveLength(1);
    byId('notes').value = 'Synthetic better line';
    byId('notes').dispatchEvent(new Event('input'));
    for (let n = 1; n <= 5; n++) {
      expect(byId('critique').hidden).toBe(true);
      expect(requests).toHaveLength(n);
      expect(requests.at(-1)).toBe(path + `1/${n}.json`);
      if (n === 3) {
        expect(byId('attachments').textContent).toContain('Presence of Gond → Elf Warrior Token');
        const group = document.querySelector('.card-with-attachments');
        expect(group.querySelector('.attachment-card img').alt).toBe('Presence of Gond');
        expect(group.querySelector('.main-card img').alt).toBe('Elf Warrior Token');
      }
      if (n === 2) {
        byId('notes').value = 'Unfinished note';
        byId('back').click();
        expect(byId('progress').textContent).toBe('Play 1 of 5');
        expect(byId('notes').value).toBe('Synthetic better line');
        expect(document.querySelector('input:checked').value).toBe('minor');
        advance();
        expect(byId('notes').value).toBe('Unfinished note');
        expect(byId('advance').disabled).toBe(true);
        expect(requests).toHaveLength(2);
      }
      if (n !== 1) choose('reasonable');
      expect(byId('advance').disabled).toBe(false);
      advance();
      expect(answers().plays).toHaveLength(n);
      expect(answers().critiques).toEqual([]);
      expect(canLeave()).toBe(false);
      await vi.waitFor(() => expect(byId('rating').hidden).toBe(false));
      expect(byId('advance').disabled).toBe(true);
    }
    expect(requests.at(-1)).toBe(path + '1/critiques.json');
    expect(byId('verdicts').hidden).toBe(true);
    expect(byId('progress').textContent).toContain('Play 2');
    expect(byId('severity').textContent).toContain('questionable');
    const original = answers().plays;
    expect(original[0]).toEqual({ case: 1, verdict: 'minor', notes: 'Synthetic better line' });
    for (const value of ['unclear', 'publish', 'severity']) {
      choose(value);
      advance();
    }
    expect(answers()).toEqual({
      pilot: 'blunder-01-v1', batch: 1, plays: original,
      critiques: [
        { case: 2, rating: 'unclear', notes: '' },
        { case: 3, rating: 'publish', notes: '' },
        { case: 5, rating: 'severity', notes: '' },
      ],
    });
    expect(byId('complete').hidden).toBe(false);
    expect(write).not.toHaveBeenCalled();
    write.mockRejectedValueOnce(new Error('blocked'));
    byId('review-copy').click();
    await vi.waitFor(() => expect(byId('review-status').textContent).toContain('blocked'));
    expect(canLeave()).toBe(false);
    byId('review-copy').click();
    await vi.waitFor(() => expect(canLeave()).toBe(true));
    expect(write).toHaveBeenLastCalledWith(byId('review-json').value);
    // Return from the completion screen through the critiques to a play.
    for (let i = 0; i < 4; i++) byId('back').click();
    expect(byId('progress').textContent).toBe('Play 5 of 5');
    expect(byId('critique').hidden).toBe(true);
    expect(document.querySelector('input:checked').value).toBe('reasonable');
    choose('questionable');
    byId('notes').value = 'Revised judgment';
    advance();
    expect(canLeave()).toBe(false);
    expect(answers().plays.slice(0, 4)).toEqual(original.slice(0, 4));
    expect(answers().plays[4]).toEqual({ case: 5, verdict: 'questionable', notes: 'Revised judgment' });
    expect(document.querySelector('input:checked').value).toBe('unclear');
    choose('bad_line');
    advance();
    advance();
    expect(byId('your-call').textContent).toContain('questionable Revised judgment');
    advance();
    expect(byId('complete').hidden).toBe(false);
    expect(answers().critiques.map(c => c.rating)).toEqual(['bad_line', 'publish', 'severity']);
    byId('review-copy').click();
    await vi.waitFor(() => expect(canLeave()).toBe(true));
    expect(requests).toHaveLength(6);
  } finally {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    document.body.replaceChildren();
  }
});
