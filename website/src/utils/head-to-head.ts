import { formatKeyForDeckType, measuredCost, playerKey, playerLabel, standingsKey } from './competitors';
import type { GameEntry } from './load-games';
import type { BenchmarkModel } from './season-data';

interface Result {
  key: string;
  won: boolean;
  completed: boolean;
  cost: number | null;
  subscription: boolean;
  responseMs: number;
  responses: number;
}

interface Duel {
  id: string;
  format: string;
  players: Result[];
}

export function comparisonData(games: GameEntry[], standings: BenchmarkModel[]) {
  const labels = new Map(standings.map(row => [standingsKey(row), row.modelName]));
  const names = new Map<string, string>();
  const duels: Duel[] = [];
  for (const game of games) {
    if (game.collection !== 'season' || game.tournament || game.players.length !== 2) continue;
    const format = formatKeyForDeckType(game.deck_type);
    if (format === 'commander') continue;
    const players: Result[] = [];
    for (const player of game.players) {
      const key = playerKey(player);
      if (!key) continue;
      // Unfinished games can include competitors with no standings row.
      names.set(key, labels.has(key) ? labels.get(key)! : playerLabel(player));
      const timing = game.responses[player.name];
      players.push({
        key,
        won: game.winner === player.name,
        completed: game.winner != null && !player.timed_out,
        cost: measuredCost(player),
        subscription: player.inference?.billing === 'subscription',
        responseMs: timing?.ms ?? 0,
        responses: timing?.samples ?? 0,
      });
    }
    if (players.length === 2 && players[0].key !== players[1].key) {
      duels.push({ id: game.id, format, players });
    }
  }
  return { duels, names: Object.fromEntries(names) };
}

export function summarize(results: Result[]) {
  let responseMs = 0;
  let responses = 0;
  let spend = 0;
  let apiGames = 0;
  for (const seat of results) {
    responseMs += seat.responseMs;
    responses += seat.responses;
    if (seat.cost != null) {
      spend += seat.cost;
      apiGames++;
    }
  }
  return {
    wins: results.filter(r => r.won).length,
    completed: results.filter(r => r.completed).length,
    games: results.length,
    meanResponseMs: responses ? responseMs / responses : null,
    responses,
    apiGames,
    meanCost: apiGames ? spend / apiGames : null,
    subscriptions: results.filter(r => r.subscription).length,
  };
}
