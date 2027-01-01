import fs from 'node:fs';
import path from 'node:path';
import { normalizeGameExport } from './normalize-game-export';
import { parseJSON5 } from './parse-json5';

const exportsDir = path.resolve(process.cwd(), '..', 'tests', 'golden', 'exports');

export function goldenSlugs(): string[] {
  return fs.readdirSync(exportsDir).filter(f => f.endsWith('.json5')).map(f => f.slice(0, -6));
}

export function loadGoldenExport(slug: string) {
  const file = path.join(exportsDir, slug + '.json5');
  const game = normalizeGameExport(parseJSON5(fs.readFileSync(file, 'utf-8')));
  // Golden comparisons expand serialized tool results for stable key ordering.
  // Restore the same shape as game exports at the fixture boundary.
  for (const event of game.llm_events) {
    if (event.type === 'tool_call') event.result = JSON.stringify(event.result);
  }
  return game;
}
