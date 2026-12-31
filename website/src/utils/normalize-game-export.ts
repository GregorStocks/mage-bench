import type { GameExportV9 } from '../types/game-export';

const CURRENT_VERSION = 9;

function invariant(condition: unknown, message: string): asserts condition {
  if (!condition) {
    throw new Error(message);
  }
}

function objectValue(value: unknown, context: string): Record<string, unknown> {
  invariant(value != null && typeof value === 'object' && !Array.isArray(value), `${context} must be an object`);
  return value as Record<string, unknown>;
}

function arrayValue(value: unknown, context: string): unknown[] {
  invariant(Array.isArray(value), `${context} must be an array`);
  return value;
}

export function normalizeGameExport(data: unknown): GameExportV9 {
  const raw = objectValue(data, 'game export');
  const version = raw.version;
  invariant(typeof version === 'number', 'game export version must be a number');
  invariant(version === CURRENT_VERSION, `unsupported game export version ${String(version)}`);
  for (const value of arrayValue(raw.players, 'players')) {
    const player = objectValue(value, 'player');
    if (player.type === 'cpu' || player.type === 'external' || 'harness' in player || 'inference' in player || 'competitor_key' in player) {
      const harness = objectValue(player.harness, 'player.harness');
      invariant(typeof harness.name === 'string' && typeof harness.version === 'string', 'invalid harness');
      invariant(
        typeof player.competitor_key === 'string'
          && player.competitor_key.startsWith(`${harness.name}@${harness.version}:`),
        'invalid competitor_key',
      );
      if (player.type === 'cpu') {
        invariant(!('model' in player || 'total_cost_usd' in player || 'tools' in player), 'invalid CPU usage');
      }
      if ('model' in player) {
        const route = objectValue(player.inference, 'player.inference');
        invariant(typeof route.provider === 'string', 'missing inference provider');
        invariant(route.billing === 'api' || route.billing === 'subscription', 'invalid inference billing');
      } else {
        invariant(!('inference' in player), 'inference requires a model');
      }
    }
  }
  arrayValue(raw.snapshots, 'snapshots');
  arrayValue(raw.actions, 'actions');
  arrayValue(raw.llm_events, 'llm_events');
  if (raw.annotations != null) {
    arrayValue(raw.annotations, 'annotations');
  }
  if (raw.decisions != null) {
    arrayValue(raw.decisions, 'decisions');
  }
  if (raw.errors != null) {
    arrayValue(raw.errors, 'errors');
  }
  return raw as unknown as GameExportV9;
}
