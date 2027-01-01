// @vitest-environment happy-dom
import { readFileSync } from "node:fs";
import { afterEach, expect, test, vi } from "vitest";
import { initLiveGamePage } from "../../src/scripts/init-live-game.js";

const template = document.createElement("template");
template.innerHTML = readFileSync("dist/games/live/index.html", "utf8");

function openLive() {
  history.replaceState(null, "", "/games/live/?api=https://table.test&pollMs=500");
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

test("joining midgame and missing polls use game turns, including consecutive turns for one player", async () => {
  openLive();
  const events = [{ seq: 12, type: "game_action", message: "Beta plays a Swamp" }];
  fetch.mockResolvedValueOnce(snapshot(13, "Alpha", events))
    .mockResolvedValueOnce(snapshot(17, "Alpha", events))
    .mockResolvedValueOnce(snapshot(18, "Alpha"));
  initLiveGamePage();
  await vi.advanceTimersByTimeAsync(0);
  expect(fetch).toHaveBeenCalledWith("https://table.test/api/state", { cache: "no-store" });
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
