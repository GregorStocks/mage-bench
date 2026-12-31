import fs from 'node:fs';
import path from 'node:path';
import type { GameEntry } from './load-games';

const labelsDir = path.resolve('../src/magebench/analysis/blunder/ground_truth');

type Replay = Pick<GameEntry, 'id' | 'replayTitle' | 'decisionCount'>;

export interface ReviewGroup {
  id: string;
  title: string;
  pending: number[];
  reviewed: number[];
}

// Build-time only. Publish decision numbers, never historical verdicts or notes.
export function loadReviewQueue(games: Replay[], directory = labelsDir) {
  const byId = new Map(games.map(game => [game.id, game]));
  const groups = new Map<string, ReviewGroup>();
  for (const game of games) {
    groups.set(game.id, { id: game.id, title: game.replayTitle, pending: [], reviewed: [] });
  }

  let missingGames = 0;
  let missingDecisions = 0;
  for (const file of fs.readdirSync(directory)) {
    if (!file.endsWith('.json')) continue;
    const id = path.basename(file, '.json');
    const entries: unknown = JSON.parse(fs.readFileSync(path.join(directory, file), 'utf-8'));
    if (!Array.isArray(entries)) throw new Error(`${file}: expected a list of review candidates`);
    const game = byId.get(id);
    if (!game) {
      missingGames += entries.length;
      continue;
    }
    if (game.decisionCount === undefined) throw new Error(`${id}: review queue requires decisions`);
    const group = groups.get(id)!;
    const seen = new Set<number>();
    for (const entry of entries as unknown[]) {
      if (typeof entry !== 'object' || entry === null || !('decision_index' in entry)) {
        throw new Error(`${file}: missing decision index`);
      }
      const index = entry.decision_index;
      const verdict = 'verdict' in entry ? entry.verdict : null;
      if (typeof index !== 'number' || !Number.isInteger(index) || index < 0 || seen.has(index)) {
        throw new Error(`${file}: invalid or duplicate decision ${index}`);
      }
      seen.add(index);
      if (index >= game.decisionCount) {
        missingDecisions++;
        continue;
      }
      if (verdict == null) group.pending.push(index);
      else if (verdict === 'blunder' || verdict === 'not_blunder' || verdict === 'questionable') group.reviewed.push(index);
      else throw new Error(`${file}: invalid verdict for decision ${index}`);
    }
    group.pending.sort((a, b) => a - b);
    group.reviewed.sort((a, b) => a - b);
  }
  return { groups, missingGames, missingDecisions };
}
