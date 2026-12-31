import { describe, expect, it } from "vitest";
import { comparisonData, summarize } from "../src/utils/head-to-head";
import { playerKey, standingsKey } from "../src/utils/competitors";
import { loadBenchmarkResults, parseBenchmarkResults } from "../src/utils/season-data";

const pilot = {
  type: "pilot", name: "Seat one", model: "v/test", reasoning_effort: "low",
  harness: { name: "pilot", version: "1" }, competitor_key: "pilot@1:a",
  inference: { billing: "api" }, total_cost_usd: 0.1,
};
const pi = {
  ...pilot, type: "external", name: "Seat #2", harness: { name: "pi", version: "2" },
  competitor_key: "pi@2:b", inference: { billing: "subscription" },
};
const mad = {
  type: "cpu", name: "Server AI", harness: { name: "xmage-mad", version: "1" },
  competitor_key: "xmage-mad@1:c",
};
const game = {
  id: "g1", collection: "season", players: [pilot, pi], deck_type: "Limited", winner: pi.name,
  responses: { [pilot.name]: { ms: 640, samples: 2 } },
};

describe("competitor comparisons", () => {
  it("compares the correct seats through a name and side change, counting failed games only in completion", () => {
    const alias = { ...pilot, name: "Another name", timed_out: true, total_cost_usd: 0 };
    const unfinished = {
      ...game, id: "g2", players: [pi, alias], winner: null,
      responses: { [alias.name]: { ms: 110, samples: 1 } },
    };
    const { names, duels } = comparisonData([
      game, unfinished,
      { ...game, collection: "exhibition" },
      { ...game, tournament: "season-3" },
      { ...game, deck_type: "Variant Magic - Commander" },
      { ...game, players: [pilot, alias] },
    ], []);
    expect(duels.map(g => g.id)).toEqual(["g1", "g2"]);
    expect(names[pilot.competitor_key]).toMatch(/Pilot 1/);
    expect(names[pi.competitor_key]).toMatch(/Pi 2/);
    const stats = key => summarize(duels.flatMap(g => g.players.filter(p => p.key === key)));
    expect(stats(pilot.competitor_key)).toEqual({
      games: 2, wins: 0, completed: 1, responses: 3, meanResponseMs: 250,
      apiGames: 2, meanCost: 0.05, subscriptions: 0,
    });
    expect(stats(pi.competitor_key)).toEqual({
      games: 2, wins: 1, completed: 1, responses: 0, meanResponseMs: null,
      apiGames: 0, meanCost: null, subscriptions: 2,
    });
  });

  it("does not count a timer loss as a completed seat or assign API statistics to CPUs", () => {
    const { names, duels } = comparisonData([{
      ...game, players: [{ ...pilot, timed_out: true }, mad], winner: mad.name,
    }], []);
    const [a, b] = duels[0].players;
    expect(a.completed).toBe(false);
    expect(names[b.key]).toContain("MAD 1 (AI)");
    expect(b).toMatchObject({ won: true, completed: true, cost: null, subscription: false, responses: 0 });
    expect(playerKey({ type: "pilot", model: "v/test", reasoning_effort: "low" })).toBe("v/test::low");
  });

  it("reads a baseline row without manufacturing a model or zero-dollar price", () => {
    const benchmark = structuredClone(loadBenchmarkResults());
    const row = {
      ...benchmark.models[0], modelId: null, competitorKey: mad.competitor_key,
      harnessName: mad.harness.name, harnessVersion: mad.harness.version,
      apiCostSamples: 0, subscriptionGames: 0, avgApiCost: null,
    };
    benchmark.models = [row];
    const [parsed] = parseBenchmarkResults(benchmark).models;
    expect(standingsKey(parsed)).toBe(mad.competitor_key);
    expect(parsed.avgApiCost).toBeNull();
    row.harnessVersion = "2";
    expect(() => parseBenchmarkResults(benchmark)).toThrow(/mismatched harness/);
  });
});
