import type { Annotation, Decision, GameExportV9, Snapshot } from '../types/game-export';

export type ReviewGame = GameExportV9 & { decisions: Decision[] };
export type Verdict = 'blunder' | 'not_blunder' | 'questionable';
export interface Review {
  verdict: Verdict;
  notes: string;
}

// Mirror compute_aftermath_index in blunder_eval_common. action_seq is the
// last known board *before* the action, so equal sequences are still too early.
export function aftermathIndex(decision: Decision, snapshots: Snapshot[]): number {
  const start = decision.snapshot_index;
  if (!snapshots[start]) throw new Error(`Decision #${decision.index} has no board at ${start}`);
  const seq = decision.action_seq;
  if (typeof seq === 'number' && seq > 0) {
    for (let i = start; i < snapshots.length; i++) {
      if (snapshots[i].seq > seq) return i;
    }
  }
  return Math.min(start + 1, snapshots.length - 1);
}

export type LinkedDecision = Decision | 'missing' | null;

// Queue links name a decision. Shared replay links can also name a particular
// board, independently of the decision being reviewed.
export function replayStart(game: GameExportV9, rawSnapshot: string | null, rawDecision: string | null) {
  let linkedDecision: LinkedDecision = null;
  if (rawDecision !== null) {
    const index = Number(rawDecision);
    const decision = game.decisions?.[index];
    linkedDecision = /^\d+$/.test(rawDecision) && decision?.index === index ? decision : 'missing';
  }

  let initialSnapshot = 0;
  if (rawSnapshot !== null) {
    initialSnapshot = Number(rawSnapshot);
    if (!/^\d+$/.test(rawSnapshot) || initialSnapshot >= game.snapshots.length) {
      throw new Error(`Invalid snapshot link for ${game.id}.`);
    }
  } else if (linkedDecision && linkedDecision !== 'missing') {
    initialSnapshot = aftermathIndex(linkedDecision, game.snapshots);
  }
  return { initialSnapshot, linkedDecision };
}

function isManaChoice(d: Decision) {
  if (d.message.startsWith('Choose which mana to produce from')) return true;
  return (d.message.startsWith('Choose spell or ability') || d.message.startsWith('Choose ability'))
    && d.choices.length > 0
    && d.choices.every(choice => choice.name?.includes('Add {') || choice.description?.includes('Add {'));
}

export function decisionsAtBoard(game: ReviewGame, index: number) {
  return game.decisions.filter(d => !d.is_forced && !d.cast_rolled_back && !isManaChoice(d)
    && (d.snapshot_index === index || aftermathIndex(d, game.snapshots) === index));
}

interface Critiques {
  annotations: Annotation[];
  selected: number;
}

// The clipboard format stores one critique per verdict. Preserve the first
// linked critique as the initial selection and keep edits local to this replay.
export function indexCritiques(game: ReviewGame) {
  const groups = new Map<number, Critiques>();
  for (const annotation of game.annotations) {
    const index = annotation.decision_index;
    const group = groups.get(index);
    if (group) group.annotations.push(annotation);
    else groups.set(index, { annotations: [annotation], selected: 0 });
  }
  return groups;
}

export function selectedCritique(index: number, group: Critiques) {
  const annotation = group.annotations[group.selected];
  if (annotation?.decision_index !== index) throw new Error(`Invalid critique for decision #${index}`);
  return annotation;
}

// Match load_ground_truth() exactly. Use the recorded annotation version, even
// for old games. No new analysis runs when a reviewer selects a verdict.
export function reviewJson(
  game: ReviewGame, reviews: ReadonlyMap<number, Review>, critiques: ReadonlyMap<number, Critiques>,
): string {
  const entries = [...reviews].sort(([a], [b]) => a - b).map(([index, review]) => {
    if (game.decisions[index]?.index !== index) throw new Error(`Unknown decision #${index} in ${game.id}`);
    const group = critiques.get(index);
    const annotation = group && selectedCritique(index, group);
    return {
      decision_index: index,
      annotation_version: game.blunder_script_version,
      annotation_severity: annotation ? annotation.severity : null,
      annotation_description: annotation ? annotation.description : null,
      verdict: review.verdict,
      human_notes: review.notes.trim() === '' ? null : review.notes.trim(),
    };
  });
  return JSON.stringify({ [game.id]: entries }, null, 2);
}
