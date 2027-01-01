import type { Decision } from '../types/game-export';
import { aftermathIndex, decisionsAtBoard, indexCritiques, reviewJson, selectedCritique } from '../utils/review-decisions';
import type { LinkedDecision, Review, ReviewGame, Verdict } from '../utils/review-decisions';
import { plainDecisionText } from './game-log-helpers';
import { getRequiredElement } from './internals/dom';

interface Viewer {
  goTo(_index: number): void;
  getCurrentIndex(): number;
}

function decisionLabel(d: Decision) {
  return `#${d.index} · T${d.turn} · ${d.player} · ${plainDecisionText(d.message)}`;
}

export function attachReviewPanel(
  root: HTMLElement, game: ReviewGame, viewer: Viewer, pending: number[],
  chosenText: (_decision: Decision) => string, linkedDecision: LinkedDecision,
) {
  const find = <T extends HTMLElement = HTMLElement>(id: string) =>
    getRequiredElement<T>(root, '#review-' + id);
  const toggle = find<HTMLButtonElement>('toggle');
  const panel = find('panel');
  const select = find<HTMLSelectElement>('decision');
  const previous = find<HTMLButtonElement>('prev');
  const next = find<HTMLButtonElement>('next');
  const location = find('location');
  const matches = find('matches');
  const form = find('form');
  const buttons = [...form.querySelectorAll<HTMLButtonElement>('button[data-verdict]')];
  const beforeButton = find<HTMLButtonElement>('before');
  const afterButton = find<HTMLButtonElement>('after');
  const notes = find<HTMLTextAreaElement>('notes');
  const remove = find<HTMLButtonElement>('remove');
  const status = find('status');
  const exportButton = find<HTMLButtonElement>('export');
  const dialog = find<HTMLDialogElement>('dialog');
  const json = find<HTMLTextAreaElement>('json');
  const copyButton = find<HTMLButtonElement>('copy');
  const copyStatus = find('copy-status');

  // One page owns one game. The selected decision is independent of the
  // transport so inspecting the board never retargets a note or verdict.
  const reviews = new Map<number, Review>();
  const critiques = indexCritiques(game);
  let selected: Decision | undefined;
  let copied: string | undefined;
  let copyPending = false;

  function uncopied() {
    return reviews.size > 0 && reviewJson(game, reviews, critiques) !== copied;
  }

  function updateCopyStatus() {
    status.textContent = uncopied() ? 'Changed since last copy' : 'Copied';
  }

  function protectBatch(event: BeforeUnloadEvent) {
    if (uncopied()) event.preventDefault();
  }

  function updateControls() {
    const review = selected && reviews.get(selected.index);
    for (const button of buttons) {
      button.setAttribute('aria-pressed', String(button.dataset.verdict === review?.verdict));
    }
    remove.disabled = notes.disabled = !review;
    notes.placeholder = review ? 'Notes (optional)' : 'Choose a verdict to add notes (optional)';
    const remaining = pending.filter(index => !reviews.has(index));
    previous.disabled = next.disabled = !remaining.some(i => i !== selected?.index);
    find('remaining').textContent = `${remaining.length} unreviewed in queue`;
    exportButton.disabled = reviews.size === 0;
    exportButton.textContent = `Export decisions (${reviews.size})`;
  }

  function setDecisionParam(index?: number) {
    const url = new URL(window.location.href);
    if (index === undefined) url.searchParams.delete('d');
    else {
      url.searchParams.set('d', String(index));
      url.searchParams.set('s', String(viewer.getCurrentIndex()));
    }
    if (url.href !== window.location.href) history.replaceState(null, '', url);
  }

  function showAnalysis(index: number) {
    const analysis = find<HTMLDetailsElement>('analysis');
    const summary = find('analysis-summary');
    const picker = find<HTMLSelectElement>('critique');
    const annotations = find('annotations');
    const group = critiques.get(index);
    analysis.open = false;
    analysis.hidden = !group;
    picker.onchange = null;
    picker.replaceChildren();
    annotations.replaceChildren();
    summary.textContent = 'Existing analysis';
    find('critique-picker').hidden = !group || group.annotations.length === 1;
    if (!group) return;

    const text = document.createElement('p');
    annotations.append(text);
    const render = () => {
      const a = selectedCritique(index, group);
      text.textContent = [a.severity, a.description, a.action_taken, a.better_line].join('\n');
      if (group.annotations.length > 1) {
        summary.textContent = `Existing analysis · Export critique ${group.selected + 1} of ${group.annotations.length}`;
      }
    };
    render();
    if (group.annotations.length === 1) return;
    for (const [i, a] of group.annotations.entries()) {
      const option = document.createElement('option');
      option.value = String(i);
      option.textContent = `${i + 1} · ${a.severity} · ${a.action_taken}`;
      picker.append(option);
    }
    picker.selectedIndex = group.selected;
    picker.onchange = () => {
      group.selected = picker.selectedIndex;
      render();
      if (reviews.has(index) && copied !== undefined) updateCopyStatus();
    };
  }

  function choose(d: Decision, board: 'after' | 'current' = 'after') {
    const after = aftermathIndex(d, game.snapshots);
    const player = game.snapshots[d.snapshot_index].players.find(p => p.name === d.player);
    if (!player) throw new Error(`Missing ${d.player} at decision #${d.index}`);
    selected = d;
    matches.replaceChildren();
    location.textContent = '';
    select.value = String(d.index);
    find('message').textContent = plainDecisionText(d.message);
    find('chosen').textContent = `${d.player} · ${chosenText(d)}`;
    find('hand').textContent = player.hand.length
      ? player.hand.map(c => typeof c === 'string' ? c : c.name).join(', ') : 'Empty';
    beforeButton.textContent = `Before · ${d.snapshot_index + 1}`;
    afterButton.hidden = d.snapshot_index === game.snapshots.length - 1;
    find('no-after').hidden = !afterButton.hidden;
    afterButton.textContent = `After · ${after + 1}`;
    beforeButton.onclick = () => viewer.goTo(d.snapshot_index);
    afterButton.onclick = () => viewer.goTo(after);
    showAnalysis(d.index);
    const review = reviews.get(d.index);
    notes.value = review ? review.notes : '';
    form.hidden = false;
    updateControls();
    if (board === 'after') viewer.goTo(after);
    setDecisionParam(d.index);
  }

  function atBoard() {
    const index = viewer.getCurrentIndex();
    const candidates = decisionsAtBoard(game, index);
    if (candidates.length === 1) {
      choose(candidates[0]);
      return;
    }
    // Never guess which of several decisions on a single board to label.
    selected = undefined;
    select.value = '';
    form.hidden = true;
    setDecisionParam();
    updateControls();
    matches.replaceChildren();
    location.textContent = candidates.length
      ? `Choose a decision at board ${index + 1}`
      : `No non-forced decision at board ${index + 1}. Choose a decision above.`;
    for (const d of candidates) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = decisionLabel(d);
      button.addEventListener('click', () => choose(d));
      matches.append(button);
    }
  }

  function advance(direction: 1 | -1) {
    const sorted = direction === 1 ? pending : [...pending].reverse();
    const available = sorted.filter(i => !reviews.has(i) && i !== selected?.index);
    if (!available.length) return;
    const current = selected?.index;
    const adjacent = available.findIndex(i => current === undefined || (i - current) * direction > 0);
    // Wrap at the ends of the queue.
    choose(game.decisions[available[adjacent === -1 ? 0 : adjacent]]);
  }

  function record(verdict?: Verdict) {
    if (!selected) return;
    if (verdict) reviews.set(selected.index, { verdict, notes: notes.value });
    else {
      reviews.delete(selected.index);
      notes.value = '';
    }
    const option = select.selectedOptions[0];
    option.textContent = (verdict ? '✓ ' : '') + decisionLabel(selected);
    status.textContent = '';
    if (reviews.size > 0) window.addEventListener('beforeunload', protectBatch);
    else window.removeEventListener('beforeunload', protectBatch);
    updateControls();
  }

  for (const button of buttons) {
    button.addEventListener('click', () => record(button.dataset.verdict as Verdict));
  }
  notes.addEventListener('input', () => {
    if (!selected) throw new Error('No decision selected');
    const review = reviews.get(selected.index);
    if (!review) throw new Error('Choose a verdict before entering notes');
    review.notes = notes.value;
    status.textContent = '';
  });
  remove.addEventListener('click', () => record());
  previous.addEventListener('click', () => advance(-1));
  next.addEventListener('click', () => advance(1));
  select.addEventListener('change', () => choose(game.decisions[Number(select.value)]));
  find('current').addEventListener('click', atBoard);

  // Always show the exact JSON. Browsers on a plain HTTP LAN address do
  // not offer the secure Clipboard API, but users can copy selected text.
  exportButton.addEventListener('click', () => {
    json.value = reviewJson(game, reviews, critiques);
    const canCopy = typeof navigator.clipboard?.writeText === 'function';
    copyButton.disabled = copyPending || !canCopy;
    copyStatus.textContent = copyPending ? 'Copy in progress…'
      : canCopy ? 'Use the button or copy the selected text.'
      : 'Automatic copying is unavailable here. Press Ctrl+C or ⌘C to copy the selected text.';
    dialog.showModal();
    json.select();
    json.scrollTop = 0;
  });

  function markCopied(batch: string) {
    copied = batch;
    updateCopyStatus();
    copyStatus.textContent = batch === json.value ? 'Copied to clipboard.' : 'The batch has changed. Copy again.';
  }

  json.addEventListener('copy', event => {
    if (event.isTrusted && json.selectionStart === 0 && json.selectionEnd === json.value.length) {
      markCopied(json.value);
    }
  });
  copyButton.addEventListener('click', async () => {
    const batch = json.value;
    copyPending = copyButton.disabled = true;
    copyStatus.textContent = 'Copying…';
    try {
      await navigator.clipboard.writeText(batch);
      markCopied(batch);
    } catch (error) {
      if (batch === json.value) {
        copyStatus.textContent = `Copy failed. ${String(error)}`;
        json.select();
      } else {
        copyStatus.textContent = 'The previous copy failed. Copy the current selection.';
      }
    } finally {
      copyPending = copyButton.disabled = false;
    }
  });

  function open(decision: LinkedDecision) {
    if (select.options.length === 1) {
      for (const d of game.decisions) {
        const option = document.createElement('option');
        option.value = String(d.index);
        option.textContent = decisionLabel(d);
        select.append(option);
      }
    }
    if (decision === null) {
      atBoard();
    } else if (decision === 'missing') {
      location.textContent = 'This decision is missing from the replay. Choose a decision above.';
      updateControls();
    } else {
      choose(decision, 'current');
    }
    panel.hidden = false;
    toggle.setAttribute('aria-expanded', 'true');
  }

  toggle.addEventListener('click', () => {
    if (panel.hidden) open(selected ?? null);
    else {
      panel.hidden = true;
      toggle.setAttribute('aria-expanded', 'false');
      setDecisionParam();
    }
  });
  root.addEventListener('keydown', event => {
    if (panel.hidden || dialog.open || event.altKey || event.metaKey || event.ctrlKey || event.defaultPrevented) return;
    if (event.target instanceof Element && event.target.closest('input, textarea, select, [contenteditable]')) return;
    switch (event.key.toLowerCase()) {
      case 'b': record('blunder'); break;
      case 'n': record('not_blunder'); break;
      case '?': record('questionable'); break;
      case 'm': atBoard(); break;
      case 'k': advance(-1); break;
      case 'j':
      case 's': advance(1); break;
      default: return;
    }
    event.preventDefault();
  });

  if (linkedDecision !== null) open(linkedDecision);
  toggle.disabled = false;
}
