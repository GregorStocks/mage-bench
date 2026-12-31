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
  return normalizeGameExport(parseJSON5(fs.readFileSync(file, 'utf-8')));
}
