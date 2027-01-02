// Scan the archive once. Keep metadata and only the compressed assets
// needed by replay pages that exceed the inline limit.
//
// Reading and parsing every game JSON5 (~375 files, 1 GB) takes 4-5 s.
// This module caches the result on globalThis so the scan runs once per
// Node process — subsequent SSR requests in the Vite dev server reuse it.

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import zlib from 'node:zlib';

import type { GameExportV9 } from '../types/game-export';
import { normalizeGameExport } from './normalize-game-export';
import { parseJSON5 } from './parse-json5';
import { replayAsset, type ReplayAsset } from './replay-data';
import type { ReplayBlunderSummary } from './replay-metadata';
import { buildReplayTitle, summarizeReplayBlunders } from './replay-metadata';

export interface GameEntry {
  filename: string;
  preseason?: string;
  asset: ReplayAsset | null;
  id: string;
  collection: 'season' | 'exhibition';
  timestamp: string;
  total_turns: number;
  decisionCount?: number;
  winner: string | null;
  players: GameExportV9['players'];
  responses: Record<string, { ms: number; samples: number }>;
  deck_type: string;
  harness_epoch: number;
  season: number;
  tournament?: string | null;
  youtube_url?: string;
  blunderScoreByPlayer?: Record<string, number>;
  blunder_script_version?: number | null;
  replayTitle: string;
  replayBlunderSummary: ReplayBlunderSummary | null;
  errors: NonNullable<GameExportV9['errors']>;
}

const CACHE_KEY = Symbol.for('mage-bench:games-metadata:v4');
type BlunderSeverity = GameExportV9['annotations'][number]['severity'];
const BLUNDER_WEIGHTS: Record<BlunderSeverity, number> = {
  questionable: 0,
  minor: 1,
  moderate: 2,
  major: 4,
};
type GamesCacheGlobal = typeof globalThis & { [CACHE_KEY]?: GameEntry[] };

function invariant(condition: unknown, message: string): asserts condition {
  if (!condition) {
    throw new Error(message);
  }
}

function assertPlayer(player: unknown, file: string, index: number): asserts player is GameExportV9['players'][number] {
  invariant(player != null && typeof player === 'object', `${file}: player ${index} must be an object`);
  const candidate = player as Record<string, unknown>;
  invariant(typeof candidate.name === 'string', `${file}: player ${index} missing name`);
  invariant(typeof candidate.type === 'string', `${file}: player ${index} missing type`);
  invariant(Number.isInteger(candidate.tool_calls_ok), `${file}: player ${index} missing tool_calls_ok`);
  invariant(Number.isInteger(candidate.tool_calls_failed), `${file}: player ${index} missing tool_calls_failed`);
  invariant(typeof candidate.thinking_time_secs === 'number', `${file}: player ${index} missing thinking_time_secs`);
}

function assertAnnotation(
  annotation: unknown,
  file: string,
  index: number,
): asserts annotation is GameExportV9['annotations'][number] {
  invariant(annotation != null && typeof annotation === 'object', `${file}: annotation ${index} must be an object`);
  const candidate = annotation as Record<string, unknown>;
  invariant(candidate.type === 'blunder', `${file}: annotation ${index} has invalid type`);
  invariant(typeof candidate.player === 'string', `${file}: annotation ${index} missing player`);
  invariant(Number.isInteger(candidate.decision_index), `${file}: annotation ${index} missing decision_index`);
  invariant(typeof candidate.description === 'string', `${file}: annotation ${index} missing description`);
  invariant(typeof candidate.action_taken === 'string', `${file}: annotation ${index} missing action_taken`);
  invariant(typeof candidate.better_line === 'string', `${file}: annotation ${index} missing better_line`);
  invariant(
    typeof candidate.severity === 'string' && candidate.severity in BLUNDER_WEIGHTS,
    `${file}: annotation ${index} has invalid severity`,
  );
}

function assertGameExport(data: unknown, file: string): asserts data is GameExportV9 {
  invariant(data != null && typeof data === 'object', `${file}: export must be an object`);
  const candidate = data as Record<string, unknown>;
  invariant(candidate.version === 9, `${file}: expected export version 9`);
  invariant(typeof candidate.id === 'string', `${file}: missing id`);
  invariant(typeof candidate.timestamp === 'string', `${file}: missing timestamp`);
  invariant(typeof candidate.total_turns === 'number', `${file}: missing total_turns`);
  invariant(candidate.winner === null || typeof candidate.winner === 'string', `${file}: invalid winner`);
  invariant(typeof candidate.deck_type === 'string', `${file}: missing deck_type`);
  invariant(Number.isInteger(candidate.harness_epoch), `${file}: missing harness_epoch`);
  invariant(Number.isInteger(candidate.season), `${file}: missing season`);
  invariant('tournament' in candidate, `${file}: missing tournament`);
  invariant(candidate.tournament === null || typeof candidate.tournament === 'string', `${file}: invalid tournament`);
  invariant(Array.isArray(candidate.players), `${file}: players must be an array`);
  candidate.players.forEach((player, index) => assertPlayer(player, file, index));
  invariant(Array.isArray(candidate.annotations), `${file}: annotations must be an array`);
  candidate.annotations.forEach((annotation, index) => assertAnnotation(annotation, file, index));
}

function gameDirectory(collection: GameEntry['collection'], preseason?: string): string {
  if (preseason !== undefined) {
    invariant(import.meta.env.DEV && collection === 'exhibition' && /^[A-Za-z0-9_-]+$/.test(preseason),
      'Expected a local preseason name in development');
    return path.join(os.homedir(), '.mage-bench', 'preseason', preseason, 'exhibitions');
  }
  const root = path.join(process.cwd(), 'public', 'games');
  return collection === 'exhibition' ? path.join(root, 'exhibitions') : root;
}

// Indexing and prerendering must use the exact same export, even if both
// compressed and plain versions exist.
export function loadFullGame({ collection, filename, preseason }: Pick<GameEntry, 'collection' | 'filename' | 'preseason'>): GameExportV9 {
  const file = path.join(gameDirectory(collection, preseason), filename);
  const raw = filename.endsWith('.gz')
    ? zlib.gunzipSync(fs.readFileSync(file)).toString()
    : fs.readFileSync(file, 'utf-8');
  return normalizeGameExport(parseJSON5(raw));
}

function scanGames(collection: GameEntry['collection'], preseason?: string): GameEntry[] {
  const gamesDir = gameDirectory(collection, preseason);
  invariant(fs.existsSync(gamesDir), `Missing games directory: ${gamesDir}`);

  const games: GameEntry[] = [];

  // Build set of .json5.gz stems to deduplicate
  const gzStems = new Set<string>();
  const files = fs.readdirSync(gamesDir).filter(f => f.startsWith('game_')).sort();
  for (const f of files) {
    if (f.endsWith('.json5.gz')) gzStems.add(f.replace('.json5.gz', '.json5'));
  }

  for (const file of files) {
    if (gzStems.has(file)) continue;
    if (!file.endsWith('.json5') && !file.endsWith('.json5.gz')) continue;
    const data = loadFullGame({ collection, filename: file, preseason });
    assertGameExport(data, file);
    invariant(collection === 'season' || data.tournament === null, `${file}: exhibitions cannot be tournament games`);
    const players = data.players;
    // Canonical decision indices are array positions. Validate once while the archive is open.
    if (data.decisions?.some((decision, i) => decision.index !== i)) {
      throw new Error(`${file}: decisions are out of order`);
    }

    // Use measured response times only. The gap between events includes the other seat's turn.
    const responses = Object.create(null) as GameEntry['responses'];
    for (const event of data.llm_events) {
      if (event.type !== 'llm_response' || event.latency_ms == null) continue;
      const timing = responses[event.player] ??= { ms: 0, samples: 0 };
      timing.samples++;
      timing.ms += event.latency_ms;
    }

    const entry: GameEntry = {
      filename: file,
      preseason,
      asset: replayAsset(data),
      id: data.id,
      collection,
      timestamp: data.timestamp,
      total_turns: data.total_turns,
      decisionCount: data.decisions?.length,
      winner: data.winner,
      players,
      responses,
      deck_type: data.deck_type,
      harness_epoch: data.harness_epoch,
      season: data.season,
      replayTitle: buildReplayTitle(players),
      replayBlunderSummary: summarizeReplayBlunders(data.annotations),
      errors: data.errors ?? [],
    };
    if (data.youtube_url) entry.youtube_url = data.youtube_url;
    if (data.tournament) entry.tournament = data.tournament;

    // Compute blunder scores from annotations
    const annotations = data.annotations;
    if (annotations != null) {
      entry.blunder_script_version = data.blunder_script_version ?? null;
      const total_turns = data.total_turns;
      if (total_turns && total_turns > 0 && (annotations.length > 0 || data.blunder_script_version > 0)) {
        const weightedByPlayer: Record<string, number> = {};
        for (const p of players) {
          weightedByPlayer[p.name] = 0;
        }
        for (const a of annotations) {
          if (a.type !== 'blunder') continue;
          const player = a.player || 'Unknown';
          weightedByPlayer[player] = (weightedByPlayer[player] || 0) + BLUNDER_WEIGHTS[a.severity];
        }
        const scoreByPlayer: Record<string, number> = {};
        for (const [player, weight] of Object.entries(weightedByPlayer)) {
          scoreByPlayer[player] = Math.round((weight / total_turns) * 100) / 100;
        }
        entry.blunderScoreByPlayer = scoreByPlayer;
      }
    }

    games.push(entry);
  }

  games.sort((a, b) => b.id.localeCompare(a.id));
  return games;
}

/** Only games from the benchmark directory belong on season and tournament pages. */
export function loadAllGames(): GameEntry[] {
  const cacheGlobal = globalThis as GamesCacheGlobal;
  if (cacheGlobal[CACHE_KEY] == null) {
    cacheGlobal[CACHE_KEY] = scanGames('season');
  }
  return cacheGlobal[CACHE_KEY];
}

/** The Games archive and standard replay routes also include unrated exhibitions. */
export function loadGameArchive(): GameEntry[] {
  const games = [...loadAllGames(), ...scanGames('exhibition')];
  if (import.meta.env.DEV && process.env.MAGEBENCH_PRESEASON !== undefined) {
    games.push(...scanGames('exhibition', process.env.MAGEBENCH_PRESEASON));
  }
  const ids = new Set<string>();
  for (const game of games) {
    invariant(!ids.has(game.id), `Duplicate replay ID: ${game.id}`);
    ids.add(game.id);
  }
  return games.sort((a, b) => b.id.localeCompare(a.id));
}
