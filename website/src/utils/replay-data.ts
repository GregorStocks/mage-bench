import { createHash } from 'node:crypto';
import { gzipSync } from 'node:zlib';
import type { GameExportV9 } from '../types/game-export';

// Reserve room for the prerendered log, running costs and page chrome.
const INLINE_BYTES = 15_000_000;

export function replayJson(game: GameExportV9): string {
  // The timeline already contains the actions and model events.
  return JSON.stringify({ ...game, actions: [], llm_events: [] }).replaceAll('<', '\\u003c');
}

export interface ReplayAsset {
  hash: string;
  bytes: Uint8Array<ArrayBuffer>;
}

export function replayAsset(game: GameExportV9): ReplayAsset | null {
  const json = replayJson(game);
  if (Buffer.byteLength(json) <= INLINE_BYTES) return null;

  const bytes = gzipSync(json);
  if (bytes.length > 25_000_000) throw new Error(`Replay asset for ${game.id} exceeds the Pages file limit`);
  const hash = createHash('sha256').update(bytes).digest('hex');
  return { hash, bytes };
}
