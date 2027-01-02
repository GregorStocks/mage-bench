import { test, expect, describe } from "vitest";
import { Window } from "happy-dom";
import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import zlib from "node:zlib";
import { parseJSON5 } from "../../src/utils/parse-json5.ts";
import { normalizeGameExport } from "../../src/utils/normalize-game-export.ts";
import { loadAvailableSeasons, loadLatestCompletedTournament, loadSeasonState } from "../../src/utils/season-data.ts";
import {
  buildReplayTitle,
  formatReplayBlunderSummary,
  summarizeReplayBlunders,
} from "../../src/utils/replay-metadata.ts";

const distDir = path.join(process.cwd(), "dist");

function readPage(pagePath) {
  // Root page is index.html, subpages are pagePath/index.html
  const filePath = pagePath === "/"
    ? path.join(distDir, "index.html")
    : path.join(distDir, pagePath, "index.html");
  return fs.readFileSync(filePath, "utf-8");
}

function readBuiltFile(relativePath) {
  return fs.readFileSync(path.join(distDir, relativePath), "utf-8");
}

function readBuiltJson(relativePath) {
  return JSON.parse(readBuiltFile(relativePath));
}

function escapeHtml(text) {
  return text
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function readGameExport(slug) {
  const publicGamesDir = path.join(process.cwd(), "public", "games");
  const json5Path = path.join(publicGamesDir, `${slug}.json5`);
  if (fs.existsSync(json5Path)) {
    return normalizeGameExport(parseJSON5(fs.readFileSync(json5Path, "utf-8")));
  }

  const gzPath = path.join(publicGamesDir, `${slug}.json5.gz`);
  if (fs.existsSync(gzPath)) {
    return normalizeGameExport(parseJSON5(zlib.gunzipSync(fs.readFileSync(gzPath)).toString("utf-8")));
  }

  throw new Error(`Missing game export for ${slug}`);
}

describe("static build exists", () => {
  test("dist directory exists", () => {
    expect(fs.existsSync(distDir)).toBe(true);
  });
});

describe("top-level pages load with expected content", () => {
  test("home page", () => {
    const html = readPage("/");
    expect(html).toContain("mage-bench");
    expect(html).toContain("LLMs play Magic");
  });

  test("home page counts and top five follow the active season, even before its first game", () => {
    const { currentSeason } = loadSeasonState();
    const season = readBuiltJson(`data/benchmark-results-season-${currentSeason}.json`);
    const formats = Object.entries(season.formats).filter(([name, pool]) => name !== "combined" && pool.totalGames > 0);
    const models = new Set(formats.flatMap(([, pool]) => pool.models.map(m => m.modelId).filter(id => id != null)));
    const home = new Window().document.createElement("div");
    home.innerHTML = readPage("/");

    expect(home.querySelector(".stats-qualifier").textContent).toBe(`Season ${currentSeason}`);
    expect([...home.querySelectorAll(".stat-number")].map(el => el.textContent)).toEqual(
      [season.totalGames, models.size, formats.length].map(String),
    );
    const leaders = season.formats.combined.models.slice(0, 5);
    const link = home.querySelector(".leaderboard-preview a");
    if (leaders.length === 0) {
      expect(home.querySelector(".leaderboard-preview")).toBeNull();
    } else {
      expect(link.getAttribute("href")).toBe(`/season/${currentSeason}/rankings`);
    }
    const rows = [...home.querySelectorAll(".mini-row")].map(row => [
      row.querySelector(".mini-name").textContent,
      row.querySelector(".mini-rating").textContent,
    ]);
    expect(rows).toEqual(leaders.map(model => [model.modelName, String(model.rating)]));
  });

  test("home page championship banner follows current season data", () => {
    const html = readPage("/");
    const championship = loadLatestCompletedTournament();

    if (championship == null) {
      expect(html).not.toContain('class="champ-banner"');
      return;
    }

    expect(html).toContain(`/season/${championship.season}/results`);
    expect(html).toContain(`Season ${championship.season} Champion`);
  });

  test("season rankings page", () => {
    const html = readPage("season/1/rankings");
    expect(html).toContain("Leaderboard");
    expect(html).toContain("leaderboard-table");
  });

  test("games index page", () => {
    const html = readPage("games");
    expect(html).toContain("Games");
    expect(html).toContain("Replay past mage-bench games");
  });

  test("scoring page", () => {
    const html = readPage("scoring");
    expect(html).toContain("Scoring");
    expect(html).toContain("Ratings");
  });

  test("contact page", () => {
    const html = readPage("contact");
    expect(html).toContain("Contact");
  });

  test("internals page", () => {
    const html = readPage("internals");
    expect(html).toContain("Internals");
    expect(html).toContain('data-data-url="/internals/data/trends.json"');
    expect(html).toContain('data-data-url="/internals/data/model-stats.json"');
    expect(html).toContain('data-data-url="/internals/data/blunder.json"');
    expect(html).toContain('href="/internals/audit/"');
    expect(html).not.toContain('id="model-stats-data"');
    expect(html).not.toContain('id="internals-data"');
    expect(html).not.toContain('id="blunder-data"');
  });
});

describe("internals data endpoints", () => {
  test("internals dashboard JSON endpoints are prerendered", () => {
    const trendData = readBuiltJson("internals/data/trends.json");
    const modelStatsData = readBuiltJson("internals/data/model-stats.json");
    const blunderData = readBuiltJson("internals/data/blunder.json");

    expect(Array.isArray(trendData.games)).toBe(true);
    expect(typeof modelStatsData.models).toBe("object");
    expect(Array.isArray(blunderData.runs)).toBe(true);
  });
});

describe("season rankings has data", () => {
  test.each(loadAvailableSeasons())("season %i counts only rated games in the subtitle", (season) => {
    const { formats } = readBuiltJson(`data/benchmark-results-season-${season}.json`);
    const ratedGames = Object.entries(formats)
      .filter(([name, pool]) => name !== "combined" && !pool.exhibition)
      .reduce((sum, [, pool]) => sum + pool.totalGames, 0);
    const html = readPage(`season/${season}/rankings`);
    expect(formats.combined.totalGames).toBe(ratedGames);
    const versioned = Object.values(formats).some(pool => pool.models.some(m => m.competitorKey));
    const subject = versioned ? "Competitor" : "Model";
    expect(html).toContain(`${subject} ratings based on ${ratedGames.toLocaleString()} rated games.`);
  });

  test("rankings table has at least one model row", () => {
    const html = readPage("season/1/rankings");
    // Each model row has a data-model-id attribute
    const modelRows = html.match(/data-model-id=/g);
    expect(modelRows).not.toBeNull();
    expect(modelRows.length).toBeGreaterThan(0);
  });
});

describe("benchmark-results excluded games count is consistent", () => {
  test("excludedGames matches actual count of games below minEpoch", () => {
    const benchmarkPath = path.join(process.cwd(), "src", "data", "benchmark-results.json");
    const data = JSON.parse(fs.readFileSync(benchmarkPath, "utf-8"));
    const { excludedGames, minEpoch, epochCounts } = data;
    if (!minEpoch || !epochCounts) return; // skip if fields missing
    const countBelow = Object.entries(epochCounts)
      .filter(([epoch]) => parseInt(epoch) < minEpoch)
      .reduce((sum, [, count]) => sum + count, 0);
    expect(excludedGames).toBe(countBelow);
  });
});

describe("game pages", () => {
  test("the deployed archive includes both format rating changes for each scored duel", () => {
    const history = readBuiltJson("data/ratings.json");
    const archive = readPage("games");
    const ratings = Object.values(history).flatMap(game => Object.values(game));
    expect(ratings.length).toBeGreaterThan(0);
    expect(archive.match(/class="player-rating[ "]/g)).toHaveLength(ratings.length);
    expect(archive).toContain("1600 → 1616");
    expect(archive).toContain("1600 → 1584");
    expect(history).not.toHaveProperty("game_20261231_080407");
  });

  test("the paid Pi exhibition is replayable outside the season and has no rating or blunder score", () => {
    const id = "game_20261231_080407";
    const archive = readPage("games");
    const position = archive.indexOf(`data-game-id="${id}"`);
    expect(position).toBeGreaterThan(0);
    const card = archive.slice(archive.lastIndexOf("<article", position), archive.indexOf("</article>", position));
    expect(card).toContain(`href="/games/${id}"`);
    expect(card).toContain('data-season="exhibition"');
    expect(card).toContain("Jumpstart (Exhibition)");
    expect(card).not.toContain("data-rating-key");
    expect(card).not.toContain("Blunder Index");
    expect(card).toContain("Total cost: $0.17");
    expect(card).toContain("Pilot 1");
    expect(card).toContain("Pi 1.12.0");
    expect(readPage("season/2/games")).not.toContain(id);
    const html = readPage(`games/${id}`);
    expect(html).toContain('data-spectator-mode="replay"');
    expect(html).toContain("Exhibition · Unrated");
    const costs = JSON.parse(html.match(/id="running-costs"[^>]*>([^<]+)<\/script>/)[1]);
    expect(costs).toHaveLength(375);
    expect(costs[0].Pilot).toBe(0);
    expect(costs[0].PiAgent).toBeCloseTo(0.00076882, 8);
    expect(costs.at(-1).Pilot).toBeCloseTo(0.12252716, 8);
    expect(costs.at(-1).PiAgent).toBeCloseTo(0.05166683, 8);
    expect(html).toContain("Rejected p4 (not a valid attacker)");
    expect(html).toContain("Muxus, Goblin Grandee blocks Goblin Commando · Rejected p5 (not a valid blocker)");
    expect(html).toContain("PiAgent</span> wins the game!");
  });

  test("the scripted Codex game opens in the standard replay without entering the season", () => {
    expect(readPage("internals")).toContain('href="/golden/codex_jumpstart"');
    expect(readPage("games")).not.toContain("codex_jumpstart");
    const html = readPage("golden/codex_jumpstart");
    expect(html).toContain("Codex · 26 responses · 25 reasoning summaries · 1 assistant message");
    expect(html).toContain('data-spectator-mode="replay"');
    expect(html).toContain('Plan 2</div><div class="agent-choice">Codex</div><div class="agent-tools">MCP #2 choose_action(choice=p1)</div>');
    expect(html).toContain("Codex</span> wins the game!");
    expect(html).not.toContain("offline-only");
  });

  test("the scripted Pi duel uses the standard replay from Internals and stays out of Games", () => {
    expect(readPage("internals")).toContain('href="/golden/pi_jumpstart"');
    expect(readPage("games")).not.toContain("pi_jumpstart");
    const html = readPage("golden/pi_jumpstart");
    expect(html).toContain('data-spectator-mode="replay"');
    expect(html).toContain("Scripted duel");
    expect(html).not.toContain('id="review-toggle"');
    expect(html).not.toContain('id="running-costs"');
    expect(html).toContain("Check the opening decision.");
    expect(html).toContain("Shell · Session 1");
    expect(html).toContain("MCP #2 choose_action");
    expect(html).toContain("Keep the hand.");
    expect(html).toContain("&quot;game_over&quot;: true");
    expect(html).toContain("PiAgent</span> wins the game!");
    expect(html).not.toContain("[object Object]");
    expect(html).not.toContain("private-");
    expect(readPage("golden/initial_decision")).toContain('data-spectator-mode="golden"');
  });

  test("at least one game page exists", () => {
    const gamesDir = path.join(distDir, "games");
    const entries = fs.readdirSync(gamesDir, { withFileTypes: true });
    const gameDirs = entries.filter(
      (e) => e.isDirectory() && e.name.startsWith("game_")
    );
    expect(gameDirs.length).toBeGreaterThan(0);
  });

  test.each(["game_20260225_174042_g2", "game_20260302_195212_g2"])(
    "oversized replay %s has one compressed board asset and a cost per snapshot",
    (id) => {
      const html = readPage(`games/${id}`);
      const script = name => JSON.parse(html.split(`id="${name}">`)[1].split("</script>")[0]);
      const { gameId, source } = script("game-replay-config");
      expect(gameId).toBe(id);
      expect(html).not.toContain('id="game-data"');
      expect(source.gzip).toMatch(/^\/replay-data\/[a-f0-9]+\.bin$/);
      const file = fs.readFileSync(path.join(distDir, source.gzip));
      const hash = createHash("sha256").update(file).digest("hex");
      expect(source.gzip).toBe(`/replay-data/${hash}.bin`);
      expect(file.byteLength).toBeLessThan(25_000_000);
      expect(Buffer.byteLength(html)).toBeLessThan(25_000_000);

      const original = readGameExport(id);
      const game = JSON.parse(zlib.gunzipSync(file).toString("utf-8"));
      expect(game.id).toBe(id);
      expect(game.actions).toEqual([]);
      expect(game.llm_events).toEqual([]);
      expect(game.snapshots).toHaveLength(original.snapshots.length);
      expect(game.snapshots[0]).toEqual(original.snapshots[0]);
      expect(game.snapshots.at(-1)).toEqual(original.snapshots.at(-1));
      const costs = script("running-costs");
      expect(costs).toHaveLength(original.snapshots.length);
      for (const player of original.players) {
        expect(costs.at(-1)[player.name]).toBeCloseTo(player.total_cost_usd, 4);
      }
    },
  );

  test("first game page has visualizer shell", () => {
    const gamesDir = path.join(distDir, "games");
    const entries = fs.readdirSync(gamesDir, { withFileTypes: true });
    const gameDirs = entries
      .filter((e) => e.isDirectory() && e.name.startsWith("game_"))
      .sort((a, b) => a.name.localeCompare(b.name));
    const firstGame = gameDirs[0].name;
    const html = readPage(`games/${firstGame}`);
    expect(html).toContain('id="visualizer"');
    expect(html).toContain('data-spectator-mode="replay"');
    expect(html).toContain('id="viewer-container"');
    expect(html).toContain('id="game-replay-config"');
    expect(html).toContain("/_astro/");
    expect(html).not.toContain('<div id="game-title"></div>');
  });

  test("first game page server-renders replay metadata", () => {
    const gamesDir = path.join(distDir, "games");
    const entries = fs.readdirSync(gamesDir, { withFileTypes: true });
    const gameDirs = entries
      .filter((e) => e.isDirectory() && e.name.startsWith("game_"))
      .sort((a, b) => a.name.localeCompare(b.name));
    const firstGame = gameDirs[0].name;
    const html = readPage(`games/${firstGame}`);
    const game = readGameExport(firstGame);
    const replayTitle = buildReplayTitle(game.players);
    const escapedReplayTitle = escapeHtml(replayTitle);

    expect(html).toContain(`<title>${escapedReplayTitle} | mage-bench</title>`);
    expect(html).toContain(escapedReplayTitle);
    expect(html).toContain(`Season ${game.season}`);

    if (game.youtube_url) {
      expect(html).toContain("Watch on YouTube");
    }

    const blunderSummary = summarizeReplayBlunders(game.annotations);
    if (blunderSummary != null) {
      expect(html).toContain(formatReplayBlunderSummary(blunderSummary));
    }

    if (game.errors && game.errors.length > 0) {
      expect(html).toContain(
        `${game.errors.length} critical error${game.errors.length === 1 ? "" : "s"}`,
      );
    }

    if (game.season === 0) {
      expect(html).toContain("This is a Season 0 game.");
    }
  });

  test("first game JSON has turns", () => {
    const publicGamesDir = path.join(process.cwd(), "public", "games");
    const gameFiles = fs
      .readdirSync(publicGamesDir)
      .filter((f) => f.startsWith("game_") && f.endsWith(".json5"))
      .sort();
    expect(gameFiles.length).toBeGreaterThan(0);
    const data = normalizeGameExport(parseJSON5(
      fs.readFileSync(path.join(publicGamesDir, gameFiles[0]), "utf-8")
    ));
    expect(data.total_turns).toBeGreaterThan(0);
    expect(data.snapshots.length).toBeGreaterThan(0);
  });

  test("games index server-renders game cards", () => {
    const html = readPage("games");
    const gameCards = html.match(/class="game-card surface-card"/g);
    expect(gameCards).not.toBeNull();
    expect(gameCards.length).toBeGreaterThan(0);
    expect(html).not.toContain("Loading games...");
  });

  test("season results server-renders tournament game cards", () => {
    const html = readPage("season/1/results");
    expect(html).toContain("Tournament Games");
    expect(html).toContain('id="tournament-games-list"');
    expect(html).toContain("Tournament</span>");
    expect(html).toContain('class="game-card surface-card"');
  });
});
