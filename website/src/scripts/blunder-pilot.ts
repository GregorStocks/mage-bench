import type { Critique, Position } from '../utils/blunder-pilot';
import { getRequiredElement } from './internals/dom';
import type * as GameRenderer from './game-renderer.js';
import { buildPlayerColorMap, getGameRenderer, getPreviewElements, setupPreviewLifecycle } from './spectator-runtime.js';

const find = <T extends HTMLElement = HTMLElement>(id: string) => getRequiredElement<T>(document, '#' + id);

function list(id: string, lines: string[]) {
  find(id).replaceChildren(...lines.map(line => {
    const item = document.createElement('li');
    item.textContent = line;
    return item;
  }));
}

function renderBoard(position: Position) {
  const renderer = getGameRenderer() as typeof GameRenderer;
  const previewEls = getPreviewElements(document);
  renderer.hidePreview(previewEls);
  renderer.preloadCardData(position.cardData);
  const grid = find('players-grid');
  renderer.renderPlayers(grid, position.players, {
    cardImages: position.images, playerColorMap: buildPlayerColorMap(position.players),
    previewEls, priorityPlayerName: 'Player',
  });
  const phase = document.createElement('div');
  phase.id = 'phase-bar';
  phase.textContent = position.context;
  grid.insertBefore(phase, grid.children[1]);

  find('mobile-action').textContent = find('action').textContent = 'Player chose · ' + position.action;
  find('prompt').textContent = position.message;
  const resources = ['Empty stack'];
  if (position.untapped != null) resources.push(`${position.untapped} untapped land${position.untapped === 1 ? '' : 's'}`);
  if (position.landDrops != null) resources.push(position.landDrops ? 'Land played' : 'Land drop available');
  if (position.mana) resources.push('Floating ' + Object.entries(position.mana).map(([color, n]) => n + color).join(' '));
  find('resources').textContent = resources.join(' · ');
  list('combat', position.combat ?? []);
  list('options', position.options);
  const attachments: string[] = [];
  for (const { battlefield } of position.players) {
    for (const card of battlefield) {
      if (!('attached_to' in card)) continue;
      const host = battlefield.find(c => c.id === card.attached_to);
      if (!host) throw new Error(`Missing target for ${card.name}`);
      attachments.push(`${card.name} → ${host.name}`);
    }
  }
  list('attachments', attachments);

  // Keyboard and touch users can inspect cards without hovering. Include
  // engine state (such as counters) that isn't printed on the card face.
  find<HTMLDetailsElement>('card-info').open = false;
  const cards = find('card-list');
  cards.replaceChildren();
  for (const seat of position.players) {
    for (const zone of ['battlefield', 'hand', 'graveyard', 'exile'] as const) {
      for (const card of seat[zone]) {
        const row = document.createElement('p');
        const label = document.createElement('strong');
        const state = [seat.name + ' ' + zone, card.name];
        if (card.power != null) state.push(`${card.power}/${card.toughness}`);
        if (card.tapped) state.push('tapped');
        if (card.summoning_sick) state.push('summoning sick');
        if (card.counters) {
          for (const [name, n] of Object.entries(card.counters)) state.push(`${String(n)} × ${name}`);
        }
        label.textContent = state.join(' · ');
        row.append(label, ' ', position.cardData[card.name]?.mana_cost ?? '', ' ', position.cardData[card.name]?.type_line ?? '');
        if (card.rules) row.append(' ', card.rules.join(' ').replaceAll('{this}', card.name));
        cards.append(row);
      }
    }
  }
}

function clipboard() {
  const copy = find<HTMLButtonElement>('review-copy');
  const json = find<HTMLTextAreaElement>('review-json');
  const details = find<HTMLDetailsElement>('export');
  const status = find('review-status');
  let copied = '';
  window.addEventListener('beforeunload', event => {
    if (json.value !== copied) event.preventDefault();
  });
  function mark(value: string) {
    copied = value;
    status.textContent = value === json.value ? 'Copied' : 'Answers changed. Copy again.';
  }
  json.addEventListener('copy', event => {
    if (event.isTrusted && json.selectionStart === 0 && json.selectionEnd === json.value.length) mark(json.value);
  });
  copy.addEventListener('click', async () => {
    const value = json.value;
    if (!navigator.clipboard?.writeText) {
      details.open = true;
      json.select();
      status.textContent = 'Press Ctrl+C or ⌘C to copy the selection.';
      return;
    }
    copy.disabled = true;
    try {
      await navigator.clipboard.writeText(value);
      mark(value);
    } catch (error) {
      status.textContent = `Copy failed. ${String(error)}`;
      details.open = true;
      json.select();
    } finally {
      copy.disabled = false;
    }
  });
  return (value: string, plays: number, critiques: number) => {
    if (!json.value) copy.disabled = false;
    json.value = value;
    find('answer-count').textContent = `${plays} play${plays === 1 ? '' : 's'} · ${critiques} critique${critiques === 1 ? '' : 's'}`;
    status.textContent = copied ? 'Changed since last copy' : 'Uncopied';
    details.hidden = false;
  };
}

export async function initBlunderPilot() {
  const links = [...document.querySelectorAll<HTMLAnchorElement>('#pilot nav a')];
  const batch = Number(new URLSearchParams(location.search).get('batch') ?? '1');
  const size = Number(find('pilot').dataset.size);
  const form = find<HTMLFormElement>('rating');
  const notes = find<HTMLTextAreaElement>('notes');
  const lock = find<HTMLButtonElement>('lock');
  const progress = find('progress');
  const plays: { case: number; verdict: string; notes: string }[] = [];
  const critiques: { case: number; rating: string; notes: string }[] = [];
  const positions: Position[] = [];
  const updateExport = clipboard();
  let revealed: Critique[];

  async function load<T>(part: string) {
    const response = await fetch(`/internals/blunder-pilot/${batch}/${part}.json`);
    if (!response.ok) throw new Error(`Could not load ${part} (HTTP ${response.status})`);
    return await response.json() as T;
  }

  function updateForm() {
    const data = new FormData(form);
    const verdict = data.get('verdict');
    notes.required = ['minor', 'moderate', 'major'].includes(String(verdict));
    find('note-label').textContent = notes.required ? 'Give a better legal line and why it helps (required)' : 'Notes (optional)';
    lock.disabled = (!verdict && !data.has('rating')) || (notes.required && !notes.value.trim());
  }

  function focusQuestion() {
    progress.focus({ preventScroll: true });
    window.scrollTo(0, 0);
  }

  async function next() {
    lock.disabled = true;
    form.reset();
    form.hidden = true;
    try {
      if (plays.length < size) {
        const number = plays.length + 1;
        const position = await load<Position>(String(number));
        if (position.case !== number) throw new Error('Wrong blind position');
        positions.push(position);
        renderBoard(position);
        progress.textContent = `Play ${number} of ${size}`;
        lock.textContent = number === size ? 'Lock and reveal critiques' : 'Lock and continue';
      } else {
        // Every play is irrevocably recorded before the first critique request.
        if (!critiques.length) {
          revealed = await load<Critique[]>('critiques');
          find('verdicts').replaceWith(find<HTMLTemplateElement>('critique-ratings').content);
          find('critique').hidden = false;
        }
        if (critiques.length === revealed.length) {
          progress.textContent = `Batch ${batch} complete`;
          find('action').textContent = '';
          find('game-left').classList.add('hidden');
          find('play').hidden = find('instructions').hidden = true;
          find('complete').hidden = false;
          focusQuestion();
          return;
        }
        const critique = revealed[critiques.length];
        const answer = plays[critique.case - 1];
        renderBoard(positions[critique.case - 1]);
        find('instructions').textContent = 'Check the facts, suggested line and severity. Your play judgments are locked.';
        progress.textContent = `Critique ${critiques.length + 1} of ${revealed.length} · Play ${answer.case}`;
        find('locked').textContent = `Your call · ${answer.verdict} ${answer.notes}`;
        find('severity').textContent = 'Judge · ' + critique.severity;
        find('reported').textContent = critique.action;
        find('description').textContent = critique.description;
        find('alternative').textContent = 'Suggested line · ' + critique.alternative;
        lock.textContent = critiques.length + 1 === revealed.length ? 'Lock and finish' : 'Lock and continue';
      }
      updateForm();
      find('question').hidden = form.hidden = false;
      if (plays.length) focusQuestion();
    } catch (error) {
      find('pilot-error').textContent = String(error);
      throw error;
    }
  }

  if (!links[batch - 1]) {
    find('pilot-error').textContent = 'Invalid batch. Choose a number above.';
    return;
  }
  links[batch - 1].setAttribute('aria-current', 'page');
  find('stack-section').classList.add('hidden');
  setupPreviewLifecycle(getGameRenderer(), getPreviewElements(document), {});
  form.addEventListener('change', updateForm);
  notes.addEventListener('input', updateForm);
  form.addEventListener('submit', event => {
    event.preventDefault();
    if (lock.disabled || form.hidden || !form.reportValidity()) return;
    const data = new FormData(form);
    if (plays.length < size) {
      plays.push({ case: plays.length + 1, verdict: String(data.get('verdict')), notes: notes.value.trim() });
    } else {
      critiques.push({ case: revealed[critiques.length].case, rating: String(data.get('rating')), notes: notes.value.trim() });
    }
    updateExport(JSON.stringify({ pilot: 'blunder-01-v1', batch, plays, critiques }, null, 2), plays.length, critiques.length);
    void next();
  });
  await next();
}
