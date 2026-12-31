import type { Decision, GameExportV9, Snapshot } from '../types/game-export';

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

// Match load_ground_truth() exactly. Use the recorded annotation version, even
// for old games. No new analysis runs when a reviewer selects a verdict.
export function reviewJson(game: ReviewGame, reviews: ReadonlyMap<number, Review>): string {
  const entries = [...reviews].sort(([a], [b]) => a - b).map(([index, review]) => {
    if (game.decisions[index]?.index !== index) throw new Error(`Unknown decision #${index} in ${game.id}`);
    const annotation = game.annotations.find(a => a.decision_index === index);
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
