// @vitest-environment happy-dom
import { readFileSync } from "node:fs";
import { afterEach, expect, test, vi } from "vitest";
import { initLiveGamePage } from "../../src/scripts/init-live-game.js";

const template = document.createElement("template");
template.innerHTML = readFileSync("dist/games/live/index.html", "utf8");

function openLive(query = "") {
  history.replaceState(null, "", "/games/live/?api=https://table.test&pollMs=500" + query);
  document.body.append(template.content.querySelector("#live-visualizer").cloneNode(true));
  vi.useFakeTimers();
  vi.stubGlobal("fetch", vi.fn());
}

function snapshot(turn, activePlayer, events = []) {
  return Response.json({
    turn, activePlayer, events,
    priorityPlayer: activePlayer ? "Beta" : "",
    phase: activePlayer ? "COMBAT" : "",
    step: activePlayer ? "COMBAT_DAMAGE" : "",
    players: [], stack: [],
  });
}

function expectTurn(label) {
  expect(document.querySelector("#turn-info").textContent.split(" | ")[0]).toBe(label);
  const markers = document.querySelectorAll("#log-list .turn-separator");
  expect(markers[markers.length - 1].textContent).toBe(`— ${label} —`);
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  document.body.replaceChildren();
});

test("mock mode shows both Bolt targets and links to the same replay board without polling", async () => {
  openLive("&mock=1");
  initLiveGamePage();
  await vi.advanceTimersByTimeAsync(0);
  expect(fetch).not.toHaveBeenCalled();
  expect(document.querySelector("#game-ui").classList.contains("hidden")).toBe(false);
  expect(document.querySelector("#sample-title").classList.contains("hidden")).toBe(false);
  expect(document.querySelector("#live-title").classList.contains("hidden")).toBe(true);
  expectTurn("Game turn 3 · TestPlayer");
  const targets = document.querySelectorAll("#stack-cards .stack-target");
  expect([...targets].map(el => el.textContent)).toEqual(["→ Memnite", "→ Opponent"]);
  const log = document.querySelector("#log-list").textContent;
  expect(log).toContain("casts Lightning Bolt targeting Memnite");
  expect(log).not.toContain("concede");
  const replay = new URL(document.querySelector("#sample-title a").href);
  expect(replay.pathname).toBe("/golden/bolt_on_stack/");
  const golden = document.createElement("template");
  golden.innerHTML = readFileSync("dist/golden/bolt_on_stack/index.html", "utf8");
  const game = JSON.parse(golden.content.querySelector("#visualizer").dataset.game);
  const call = game.llm_events.find(e => e.type === "tool_call" && e.tool === "get_game_state");
  expect(game.snapshots[Number(replay.searchParams.get("s"))].seq).toBe(call.game_seq);
  await vi.advanceTimersByTimeAsync(5000);
  expect(fetch).not.toHaveBeenCalled();
  expect(document.querySelector(".stack-target")).toBe(targets[0]);
});

test("live observations distinguish commanders, emblems, spells and triggered abilities", async () => {
  openLive();
  const player = { name: "Alpha", life: 20, isActive: true };
  const commander = { id: "p3", name: "Savannah Lions", type: "commander" };
  const emblem = { type: "emblem", name: "Emblem Kaito" };
  const board = { turn: 4, activePlayer: "Alpha", priorityPlayer: "Alpha" };
  const ability = "When Emancipation Angel enters, return a permanent you control to its owner's hand.";
  const polls = vi.fn().mockResolvedValueOnce(Response.json({
    ...board,
    players: [{ ...player, command_zone: [commander, emblem] }],
    stack: [{ name: "Emancipation Angel", owner: "Alpha", source_card: "Emancipation Angel", ability_text: ability }],
  })).mockResolvedValueOnce(Response.json({
    ...board,
    players: [{ ...player, command_zone: [emblem] }],
    stack: [{ id: "p3", name: "Savannah Lions" }],
  }));
  fetch.mockImplementation(async url => {
    if (url === "https://table.test/api/state") return polls();
    return Response.json({ type_line: "Creature — Angel", oracle_text: "Flying" });
  });
  initLiveGamePage();
  await vi.advanceTimersByTimeAsync(0);
  const cards = document.querySelectorAll(".commander-zone .card-thumb");
  expect(cards).toHaveLength(1);
  expect(cards[0].dataset.cardId).toBe("p3");
  expect(document.querySelector("#stack-cards .ability-source-name").textContent).toBe("Emancipation Angel");
  expect(document.querySelector("#stack-cards .ability-text").textContent).toContain("return a permanent you control");
  document.querySelector(".ability-thumb").dispatchEvent(new MouseEvent("mouseenter"));
  await vi.advanceTimersByTimeAsync(0);
  expect(fetch).toHaveBeenCalledWith("https://api.scryfall.com/cards/named?exact=Emancipation%20Angel");
  expect(document.querySelector("#preview-type").textContent).toBe("Ability — Alpha");
  expect(document.querySelector("#preview-rules").textContent).toContain("return a permanent you control");
  await vi.advanceTimersByTimeAsync(500);
  expect(document.querySelector(".commander-zone")).toBeNull();
  expect(document.querySelector("#stack-cards .ability-thumb")).toBeNull();
  expect(document.querySelector("#stack-cards .stack-item").dataset.cardId).toBe("p3");
});

test("joining midgame and missing polls use game turns, including consecutive turns for one player", async () => {
  openLive();
  const events = [{ seq: 12, type: "game_action", message: "Beta plays a Swamp" }];
  fetch.mockResolvedValueOnce(snapshot(13, "Alpha", events))
    .mockResolvedValueOnce(snapshot(17, "Alpha", events))
    .mockResolvedValueOnce(snapshot(18, "Alpha"));
  initLiveGamePage();
  await vi.advanceTimersByTimeAsync(0);
  expect(fetch).toHaveBeenCalledWith("https://table.test/api/state", { cache: "no-store" });
  expect(document.querySelector("#sample-title").classList.contains("hidden")).toBe(true);
  expect(document.querySelector("#live-title").classList.contains("hidden")).toBe(false);
  expectTurn("Game turn 13 · Alpha");
  expect(document.querySelector("#log-list").firstElementChild.textContent).toBe("Beta plays a Swamp");
  await vi.advanceTimersByTimeAsync(500);
  expectTurn("Game turn 17 · Alpha");
  await vi.advanceTimersByTimeAsync(500);
  expectTurn("Game turn 18 · Alpha");
  expect(document.querySelectorAll(".action-line")).toHaveLength(1);
  expect(document.querySelectorAll(".turn-separator")).toHaveLength(3);
});

test("pregame, the first active player and reconnects update both labels exactly once", async () => {
  openLive();
  fetch.mockResolvedValueOnce(snapshot(1, ""))
    .mockResolvedValueOnce(snapshot(1, "Alpha"))
    .mockResolvedValueOnce(new Response(null, { status: 503 }))
    .mockResolvedValueOnce(snapshot(22, "Beta"))
    .mockResolvedValueOnce(snapshot(22, "Beta"));
  initLiveGamePage();
  await vi.advanceTimersByTimeAsync(0);
  expectTurn("Pregame");
  await vi.advanceTimersByTimeAsync(500);
  expectTurn("Game turn 1 · Alpha");
  await vi.advanceTimersByTimeAsync(500);
  const status = document.querySelector("#connection-status");
  expect(status.classList.contains("hidden")).toBe(false);
  await vi.advanceTimersByTimeAsync(500);
  expect(status.classList.contains("hidden")).toBe(true);
  expectTurn("Game turn 22 · Beta");
  await vi.advanceTimersByTimeAsync(500);
  expectTurn("Game turn 22 · Beta");
  expect(document.querySelectorAll(".turn-separator")).toHaveLength(3);
});
