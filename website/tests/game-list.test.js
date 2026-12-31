import { beforeEach, describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";

await import("../src/scripts/game-list.js");

const GameList = window.GameList;

describe("GameList", () => {
  beforeEach(() => {
    document.body.innerHTML = `
      <div data-game-list-root data-show-season-filter="1">
        <div id="season-filter"></div>
        <div id="format-tabs"></div>
        <div id="model-tabs"></div>
        <div id="filter-bar" hidden></div>
        <div id="games-list">
          <article
            class="game-card"
            data-game-id="game_test_123"
            data-format="jumpstart"
            data-season="1"
            data-model-entries='[{"key":"openai/gpt-5::medium","label":"gpt-5 (medium)","model":"openai/gpt-5","effort":"medium"}]'
          >
            <a href="/games/game_test_123" class="game-card-main">
              <div class="game-players">
                <div class="player-cell" data-rating-key="openai/gpt-5::medium"></div>
              </div>
            </a>
          </article>
          <article
            class="game-card"
            data-game-id="game_test_456"
            data-format="commander"
            data-season="0"
            data-model-entries='[{"key":"anthropic/claude-opus","label":"claude-opus","model":"anthropic/claude-opus"}]'
          >
            <a href="/games/game_test_456" class="game-card-main">
              <div class="game-players">
                <div class="player-cell" data-rating-key="anthropic/claude-opus"></div>
              </div>
            </a>
          </article>
        </div>
        <p id="games-empty-message" class="no-games" hidden>No games match the current filters.</p>
      </div>
    `;

    window.history.replaceState({}, "", "/games?format=commander");
  });

  it("keeps same-model harnesses separate when filtering the archive", () => {
    window.history.replaceState({}, "", "/games");
    const cards = document.querySelectorAll(".game-card");
    cards[0].dataset.modelEntries = JSON.stringify([{ key: "pilot@1:a", model: "v/x", label: "X · Pilot 1" }]);
    cards[1].dataset.modelEntries = JSON.stringify([{ key: "pi@2:b", model: "v/x", label: "X · Pi 2" }]);
    GameList.init({ showSeasonFilter: true });
    const buttons = [...document.querySelectorAll(".model-tab")];
    expect(buttons).toHaveLength(2);
    buttons.find(btn => btn.textContent.includes("Pi 2")).click();
    expect(new URLSearchParams(window.location.search).get("competitor")).toBe("pi@2:b");
    expect(cards[0].hidden).toBe(true);
    expect(cards[1].hidden).toBe(false);
    expect(document.querySelector("#filter-bar").textContent).toContain("X · Pi 2");
    document.querySelector(".filter-chip-remove").click();
    expect(cards[0].hidden).toBe(false);
  });

  it("links standings to the counted seats, keeping incomplete games and Commander out of the combined pool", () => {
    const cards = document.querySelectorAll(".game-card");
    const entry = { key: "pi@1:b", label: "Pi 1" };
    for (const card of cards) {
      card.dataset.scored = "1";
      card.dataset.modelEntries = JSON.stringify([entry]);
    }
    cards[1].dataset.modelEntries = JSON.stringify([entry, entry]);
    const incomplete = cards[0].cloneNode(true);
    incomplete.dataset.scored = "0";
    incomplete.dataset.gameId = "partial";
    document.getElementById("games-list").appendChild(incomplete);
    window.history.replaceState({}, "", "/games?competitor=pi%401%3Ab&standings=1");
    GameList.init({ showSeasonFilter: true });
    expect(cards[0].hidden).toBe(false);
    expect(incomplete.hidden).toBe(true);
    expect(cards[1].hidden).toBe(true);
    document.querySelector('[data-format="commander"].format-tab').click();
    expect(cards[1].hidden).toBe(false);
    expect(cards[0].hidden).toBe(true);
    expect(document.querySelector('.filter-count').textContent).toBe('2 appearances in 1 game');
  });

  it("lists exhibitions separately from numbered seasons", () => {
    const styles = document.createElement("style");
    styles.textContent = readFileSync("src/styles/game-list.css", "utf8");
    document.body.appendChild(styles);
    window.history.replaceState({}, "", "/games");
    const cards = document.querySelectorAll(".game-card");
    cards[1].dataset.season = "exhibition";
    GameList.init({ showSeasonFilter: true });
    const exhibitions = document.querySelector('#season-filter [data-season="exhibition"]');
    expect(exhibitions.textContent).toContain("Exhibitions");
    exhibitions.click();
    expect(getComputedStyle(cards[0]).display).toBe("none");
    expect(getComputedStyle(cards[1]).display).not.toBe("none");
    expect(window.location.search).toBe("?season=exhibition");
    expect(document.querySelector("#filter-bar").textContent).toContain("Exhibitions");
    document.querySelector('#season-filter [data-season="1"]').click();
    expect(getComputedStyle(cards[0]).display).not.toBe("none");
    expect(getComputedStyle(cards[1]).display).toBe("none");
  });

  it("filters pre-rendered cards while preserving replay links", () => {
    GameList.init({ showSeasonFilter: true });

    expect(document.querySelector("#format-tabs .format-tab.active")).not.toBeNull();

    const cards = Array.from(document.querySelectorAll(".game-card"));
    const links = Array.from(document.querySelectorAll(".game-card-main"));
    expect(cards).toHaveLength(2);
    expect(links[0].getAttribute("href")).toBe("/games/game_test_123");
    expect(links[0].href).toBe("http://localhost:3000/games/game_test_123");
    expect(cards[0].hidden).toBe(true);
    expect(cards[1].hidden).toBe(false);
    expect(document.getElementById("filter-bar").hidden).toBe(false);
  });
});
