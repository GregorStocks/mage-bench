import { cpuLabel, harnessLabel } from '../scripts/agent-trace.js';
import type { Player } from '../types/game-export';
import type { BenchmarkModel } from './season-data';

export type FormatKey = 'standard' | 'modern' | 'legacy' | 'commander' | 'jumpstart';

const DECK_TYPE_FORMATS: Record<string, FormatKey> = {
  'Constructed - Standard': 'standard',
  'Constructed - Modern': 'modern',
  'Constructed - Legacy': 'legacy',
  'Variant Magic - Freeform Commander': 'commander',
  'Variant Magic - Commander': 'commander',
  Limited: 'jumpstart',
};

export const FORMAT_DISPLAY: Record<FormatKey, string> = {
  standard: 'Standard',
  modern: 'Modern',
  legacy: 'Legacy',
  commander: 'Commander (Exhibition)',
  jumpstart: 'Jumpstart',
};

export function formatKeyForDeckType(deckType: string): FormatKey {
  const formatKey = DECK_TYPE_FORMATS[deckType];
  if (!formatKey) throw new Error(`Unsupported deck type: ${deckType}`);
  return formatKey;
}

export function historicalPilot(model: string, effort?: string) {
  return effort ? `${model}::${effort}` : model;
}

export function playerKey(player: Player): string | null {
  if (player.competitor_key && (player.model || player.type === 'cpu')) return player.competitor_key;
  if (player.type === 'pilot' && player.model) return historicalPilot(player.model, player.reasoning_effort);
  return null;
}

export function standingsKey(row: BenchmarkModel): string {
  if (row.competitorKey) return row.competitorKey;
  if (!row.modelId) throw new Error('A historical pilot must have a model');
  return historicalPilot(row.modelId, row.reasoningEffort);
}

export function playerLabel(player: Player): string {
  if (player.type === 'cpu') return `${cpuLabel(player.harness)} ${player.harness!.version} (AI)`;
  if (!player.model) return player.name;
  let name = player.model.slice(player.model.indexOf('/') + 1);
  if (player.reasoning_effort) name += ` (${player.reasoning_effort})`;
  if (player.harness) name += ` · ${harnessLabel(player.harness)}`;
  return name;
}

export function measuredCost(player: Player): number | null {
  if (player.inference?.billing === 'subscription' || player.total_cost_usd == null) return null;
  return player.total_cost_usd;
}
