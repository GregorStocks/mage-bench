import { afterEach, describe, it, expect, vi } from "vitest";
import "../src/scripts/game-renderer.js";

const gameViewerModule = await import("../src/scripts/game-viewer.js");
const GV = gameViewerModule.default ?? gameViewerModule.GameViewer ?? window.GameViewer;

describe("replay viewer lifetime", () => {
  function create(root) {
    const player = { name: "Alice", life: 20, battlefield: [], hand: [], graveyard: [] };
    const snapshots = [1, 2, 3].map(seq => ({
      seq, turn: 1, active_player: player.name, players: [player], stack: [],
    }));
    return GV.create(root, {
      version: 9, deck_type: "Limited", players: [{ name: player.name }], actions: [], llm_events: [], snapshots,
    });
  }

  afterEach(() => vi.useRealTimers());

  it("leaves no keyboard handler behind if the initial render fails", () => {
    const root = document.createElement("div");
    const render = vi.spyOn(window.GameRenderer, "renderPlayers").mockImplementationOnce(() => {
      throw new Error("bad board");
    });
    try {
      expect(() => create(root)).toThrow("bad board");
      const event = new KeyboardEvent("keydown", { key: "ArrowRight", cancelable: true });
      root.dispatchEvent(event);
      expect(event.defaultPrevented).toBe(false);
    } finally {
      render.mockRestore();
    }
  });

  it("only sends shortcuts and autoplay to the new game in a reused container", () => {
    vi.useFakeTimers();
    const root = document.createElement("div");
    const first = create(root);
    first.destroy();
    const second = create(root);
    try {
      root.dispatchEvent(new KeyboardEvent("keydown", { key: " " }));
      vi.advanceTimersByTime(500);
      expect(second.getCurrentIndex()).toBe(1);
      expect(first.getCurrentIndex()).toBe(0);
    } finally {
      second.destroy();
    }
    root.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight" }));
    vi.advanceTimersByTime(500);
    expect(second.getCurrentIndex()).toBe(1);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("stops moving a detached preview without disabling the current one", () => {
    const root = document.createElement("div");
    const first = create(root);
    const previous = root.querySelector("#card-preview");
    previous.classList.remove("hidden");
    first.destroy();
    const second = create(root);
    try {
      const active = root.querySelector("#card-preview");
      active.classList.remove("hidden");
      document.dispatchEvent(new MouseEvent("mousemove", { clientX: 40, clientY: 60 }));
      expect(active.style.left).toBe("60px");
      expect(previous.style.left).toBe("");
      window.dispatchEvent(new Event("blur"));
      expect(active.classList.contains("hidden")).toBe(true);
      expect(previous.classList.contains("hidden")).toBe(false);
    } finally {
      second.destroy();
    }
  });

  it("coalesces pending log layout and cancels it when the board is destroyed", () => {
    vi.useFakeTimers();
    const root = document.createElement("div");
    const viewer = create(root);
    try {
      viewer.goTo(1);
      viewer.goTo(2);
      expect(vi.getTimerCount()).toBe(1);
      vi.advanceTimersByTime(50);
      expect(root.querySelector("#action-list").style.minHeight).toBe("400px");
      viewer.goTo(0);
    } finally {
      viewer.destroy();
    }
    expect(vi.getTimerCount()).toBe(0);
  });
});

describe("replay card images", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it.each([true, false])("loads only rendered cards and previews (idle callbacks available: %s)", (idle) => {
    vi.useFakeTimers();
    vi.stubGlobal("requestIdleCallback", idle ? callback => setTimeout(callback, 10) : undefined);
    // Watch src assignments even on detached images that never reach the board.
    const images = vi.spyOn(HTMLImageElement.prototype, "src", "set");
    const requested = () => new Set(images.mock.calls.map(([url]) => url));
    const root = document.createElement("div");
    const player = { name: "Alice", life: 20, hand: [], battlefield: [], graveyard: [] };
    const island = { name: "Island", id: "p1" };
    const board = { turn: 1, active_player: player.name };
    const cardImages = {
      Island: "https://example.org/island?version=small",
      Opt: "https://example.org/opt?version=small",
      Swamp: "https://example.org/swamp?version=small",
    };
    const viewer = GV.create(root, {
      version: 9, deck_type: "Limited", players: [{ name: player.name }], actions: [], llm_events: [],
      card_images: cardImages, card_data: { Opt: { oracle_text: "Scry 1. Draw a card." } },
      snapshots: [
        { ...board, seq: 1, players: [{ ...player, hand: [island] }], stack: [] },
        { ...board, seq: 2, players: [{ ...player, battlefield: [island] }], stack: [{ name: "Opt" }] },
      ],
    });
    try {
      vi.advanceTimersByTime(1000);
      expect(root.querySelector(".hand-zone img").src).toBe(cardImages.Island);
      expect(requested()).toEqual(new Set([cardImages.Island]));
      viewer.goTo(1);
      expect(root.querySelector(".battlefield-zone img").src).toBe(cardImages.Island);
      expect(root.querySelector("#stack-cards img").src).toBe(cardImages.Opt);
      expect(requested()).toEqual(new Set([cardImages.Island, cardImages.Opt]));
      root.querySelector("#stack-cards .card-thumb").dispatchEvent(new MouseEvent("mouseenter"));
      expect(root.querySelector("#preview-image").src).toBe("https://example.org/opt?version=normal");
      expect(root.querySelector("#preview-rules").textContent).toBe("Scry 1. Draw a card.");
      viewer.goTo(0);
      expect(root.querySelector(".hand-zone img").src).toBe(cardImages.Island);
    } finally {
      viewer.destroy();
    }
    vi.advanceTimersByTime(1000);
    expect(requested()).not.toContain(cardImages.Swamp);
  });
});

describe("replay command zones", () => {
  const player = { name: "Alice", life: 40, hand: [], battlefield: [], graveyard: [] };

  function create(root, deckType, boards, metadata) {
    const snapshots = boards.map((fields, seq) => ({
      seq, turn: 1, active_player: player.name, players: [{ ...player, ...fields }], stack: [],
    }));
    return GV.create(root, {
      version: 9, deck_type: deckType, players: [metadata], snapshots, actions: [], llm_events: [],
    });
  }

  it("uses each board's recorded cards and keeps an empty command zone after casting", () => {
    const root = document.createElement("div");
    const card = { name: "Daxos the Returned", id: "p5" };
    const viewer = create(root, "Variant Magic - Freeform Commander", [
      { command_zone: [card] },
      { battlefield: [card] },
    ], { name: "Alice", deck_name: "Call the Spirits" });
    try {
      const zone = () => root.querySelector(".commander-zone");
      expect(zone().querySelector("img").alt).toBe(card.name);
      expect(zone().querySelector(".card-thumb").dataset.cardId).toBe(card.id);
      viewer.goTo(1);
      expect(zone().textContent).toBe("Command zone (0)");
      expect(zone().querySelector(".card-thumb")).toBeNull();
      expect(root.querySelector(".battlefield-zone img").alt).toBe(card.name);
      viewer.goTo(0);
      expect(zone().querySelector("img").alt).toBe(card.name);
    } finally {
      viewer.destroy();
    }
  });

  it("shows all named command objects, including a dungeon", () => {
    const root = document.createElement("div");
    const commanders = ["Sefris of the Hidden Ways", "Dungeon of the Mad Mage"];
    const viewer = create(root, "Variant Magic - Commander", [{ commanders }], { name: "Alice" });
    try {
      expect([...root.querySelectorAll(".commander-zone img")].map(img => img.alt)).toEqual(commanders);
      expect(root.querySelector(".commander-zone .zone-title").textContent).toBe("Command zone (2)");
    } finally {
      viewer.destroy();
    }
  });

  it("shows an emblem only while present in a duel, regardless of old deck metadata", () => {
    const root = document.createElement("div");
    const viewer = create(root, "Constructed - Standard", [{}, { commanders: ["Emblem Kaito"] }],
      { name: "Alice", commander: "A deck name" });
    try {
      expect(root.querySelector(".commander-zone")).toBeNull();
      viewer.goTo(1);
      expect(root.querySelector(".commander-zone img").alt).toBe("Emblem Kaito");
    } finally {
      viewer.destroy();
    }
  });
});

// ── chosenDisplayText ─────────────────────────────────────────

describe("chosenDisplayText", () => {
  it("renders cast with mana cost", () => {
    expect(GV.chosenDisplayText({
      chosen: 0,
      chosen_args: { choice: "p3" },
      message: "Play spells and abilities",
      choices: [{ name: "Lightning Bolt", index: 0, action: "cast", id: "p3", mana_cost: "{R}" }],
    })).toBe("Cast Lightning Bolt {R}");
  });

  it("renders cast without mana cost", () => {
    expect(GV.chosenDisplayText({
      chosen: 0,
      chosen_args: { choice: "p10" },
      message: "Play spells and abilities",
      choices: [{ name: "Evoke Elemental", index: 0, action: "cast", id: "p10" }],
    })).toBe("Cast Evoke Elemental");
  });

  it("renders land drop", () => {
    expect(GV.chosenDisplayText({
      chosen: 0,
      chosen_args: { choice: "p10" },
      message: "Play spells and abilities",
      choices: [{ name: "Forest", index: 0, action: "land", id: "p10" }],
    })).toBe("Play Forest");
  });

  it("renders activate", () => {
    expect(GV.chosenDisplayText({
      chosen: 0,
      chosen_args: { choice: "p3" },
      message: "Play spells and abilities",
      choices: [{ name: "Blighted Bat", index: 0, action: "activate", id: "p3" }],
    })).toBe("Activate Blighted Bat");
  });

  it("renders pass via false chosen on play message", () => {
    expect(GV.chosenDisplayText({
      chosen: false,
      chosen_args: { choice: "no" },
      message: "Play spells and abilities",
      choices: [{ name: "Forest", index: 0, action: "land", id: "p42" }],
    })).toBe("Pass");
  });

  it("renders pass via false chosen on instants message", () => {
    expect(GV.chosenDisplayText({
      chosen: false,
      chosen_args: { choice: "no" },
      message: "Play instants and activated abilities",
      choices: [],
    })).toBe("Pass");
  });

  it("renders pass via null chosen with empty args", () => {
    expect(GV.chosenDisplayText({
      chosen: null,
      chosen_args: {},
      message: "Play spells and abilities",
      choices: [{ name: "Forest", index: 0, action: "land", id: "p42" }],
    })).toBe("Pass");
  });

  it("renders mulligan yes", () => {
    expect(GV.chosenDisplayText({
      chosen: true,
      chosen_args: { answer: true },
      message: "Mulligan down to 6 cards?",
      choices: [],
    })).toBe("Mulligan");
  });

  it("renders keep hand", () => {
    expect(GV.chosenDisplayText({
      chosen: false,
      chosen_args: { choice: "no" },
      message: "Mulligan down to 5 cards?",
      choices: [],
    })).toBe("Keep hand");
  });

  it("renders no blocks via false chosen", () => {
    expect(GV.chosenDisplayText({
      chosen: false,
      chosen_args: { choice: "no" },
      message: "Select blockers",
      choices: [
        { name: "Goblin Token", index: 0, choice_type: "blocker", id: "p28", power: "1", toughness: "1" },
      ],
    })).toBe("No blocks");
  });

  it("keeps a chosen card when the other arguments include empty combat lists", () => {
    const decision = {
      chosen: 1,
      chosen_args: { index: 1, id: "p16", attackers: [], blockers: [], answer: false },
      message: "Select a land card",
      choices: [{ name: "Bojuka Bog" }, { name: "Windswept Heath", id: "p16" }],
    };
    expect(GV.chosenDisplayText(decision)).toBe("Windswept Heath");
    decision.action_result = { success: true, action_taken: "selected_target_1" };
    expect(GV.chosenDisplayText(decision)).toBe("Windswept Heath");
  });

  it.each([
    ["yes", "Mulligan down to 6 cards?", "Mulligan"],
    ["no", "Mulligan down to 6 cards?", "Keep hand"],
    ["no", "Pay 2 life?", "No"],
    ["confirmed", "Select attackers", "Confirm"],
    ["passed_priority", "Play spells and abilities", "Pass"],
    ["auto_passed_loop_detected", "Play spells and abilities", "Auto-pass (loop detected)"],
    ["selected_choice_text_Blue", "Choose a color", "Blue"],
    ["amount_5", "Announce the value of X", "5"],
    ["multi_amount", "Assign damage", "Amounts 1, 0"],
  ])("uses %s before interpreting a default index as a choice", (taken, message, expected) => {
    expect(GV.chosenDisplayText({
      chosen: 0, message, choices: [{ name: "Forest", action: "land" }],
      chosen_args: { index: 0, attackers: [], blockers: [], amounts: [1, 0] },
      action_result: { success: true, action_taken: taken },
    })).toBe(expected);
  });

  it("keeps the server index visible when the recorded prompt and response disagree", () => {
    const decision = {
      chosen: 1, chosen_args: { index: 0, id: "p14", attackers: [], blockers: [] },
      choices: [{ name: "Forest" }, { name: "Shadowspear", id: "p14" }],
      action_result: { success: true, action_taken: "selected_4" },
    };
    expect(GV.chosenDisplayText(decision)).toBe("Selected index 4 (no matching recorded choice)");
    decision.action_result.action_taken = "selected_0";
    expect(GV.chosenDisplayText(decision)).toBe("Selected index 0 (no matching recorded choice)");
  });

  it("keeps a real attack separate from a stray attacker argument on a pass", () => {
    const decision = {
      chosen_args: { attackers: ["p1", "p2"], blockers: [] },
      choices: [{ name: "Bear", id: "p1" }, { name: "Fox", id: "p2" }],
      action_result: { success: true, action_taken: "batch_attack", declared: ["p2"] },
    };
    expect(GV.chosenDisplayText(decision)).toBe("Attack with Fox");
    decision.action_result = { success: true, action_taken: "passed_priority" };
    expect(GV.chosenDisplayText(decision)).toBe("Pass");
  });

  it.each([
    [{ action_taken: "batch_attack" }, "no combat declarations"],
    [{ action_taken: "batch_block", declared: [{ id: "p1" }] }, "Invalid combat blocks"],
    [{ error_code: "batch_failed", declared: [] }, "no rejections"],
    [{ action_taken: "multi_amount" }, "no amounts"],
  ])("rejects incomplete recorded results %j", (result, message) => {
    expect(() => GV.chosenDisplayText({ index: 7, action_result: result, choices: [] })).toThrow(message);
  });

  it("uses the declared blockers even when the request contained a default attacker list", () => {
    const decision = {
      chosen: 0, message: "Select blockers",
      choices: [{ name: "Bear", id: "p1" }], pilot_context: { incoming_attackers: [{ name: "Fox", id: "p2" }] },
      chosen_args: { attackers: [], blockers: ['{"id":"p1","blocks":"p2"}'] },
      action_result: { success: true, action_taken: "batch_block", declared: [{ id: "p1", blocks: "p2" }] },
    };
    expect(GV.chosenDisplayText(decision)).toBe("Bear blocks Fox");
    decision.action_result.declared = [];
    expect(GV.chosenDisplayText(decision)).toBe("No blocks");
    decision.action_result.failed = [{ id: "p1", reason: "unknown short ID" }];
    expect(GV.chosenDisplayText(decision)).toBe("Rejected p1 (unknown short ID)");
  });

  it("preserves partial results with string attacker IDs from early games", () => {
    expect(GV.chosenDisplayText({
      message: "Select attackers", choices: [{ id: "p2", name: "Fox" }],
      chosen_args: { attackers: ["p2", "p5"], blockers: [] },
      action_result: {
        success: true, action_taken: "batch_attack",
        declared: ["p2"], failed: [{ id: "p5", reason: "not a valid attacker" }],
      },
    })).toBe("Attack with Fox · Rejected p5 (not a valid attacker)");
  });

  it("does not show a requested card as played on a failed call", () => {
    expect(GV.chosenDisplayText({
      message: "Play spells and abilities", chosen: 0, choices: [{ name: "Forest", action: "land" }],
      chosen_args: { attackers: [], blockers: [], index: 0 },
      action_result: { success: false, error_code: "no_pending_action", error: "No pending action" },
    })).toBe("Rejected (no pending action)");
  });

  it("renders batch attack with names and stats", () => {
    expect(GV.chosenDisplayText({
      chosen: null,
      chosen_args: { attackers: "p12,p30" },
      message: "Select attackers",
      choices: [
        { name: "Feral Prowler", index: 0, choice_type: "attacker", id: "p12", power: "2", toughness: "4" },
        { name: "Pouncing Cheetah", index: 1, choice_type: "attacker", id: "p30", power: "3", toughness: "2" },
        { name: "All attack", index: 2, choice_type: "special", id: "all" },
      ],
    })).toBe("Attack with Feral Prowler 2/4, Pouncing Cheetah 3/2");
  });

  it("renders attack all", () => {
    expect(GV.chosenDisplayText({
      chosen: null,
      chosen_args: { attackers: "all" },
      message: "Select attackers",
      choices: [
        { name: "Bear", id: "p1", power: "2", toughness: "2" },
        { name: "All attack", id: "all", choice_type: "special" },
      ],
    })).toBe("Attack with all (Bear 2/2)");
  });

  it("renders blockers with attacker names from pilot_context", () => {
    expect(GV.chosenDisplayText({
      chosen: null,
      chosen_args: { blockers: "p28:p12,p29:p30" },
      message: "Select blockers",
      choices: [
        { name: "Goblin Token", id: "p28", power: "1", toughness: "1" },
        { name: "Goblin Token", id: "p29", power: "1", toughness: "1" },
      ],
      pilot_context: {
        incoming_attackers: [
          { name: "Feral Prowler", id: "p12", power: "2", toughness: "4" },
          { name: "Pouncing Cheetah", id: "p30", power: "3", toughness: "2" },
        ],
      },
    })).toBe("Goblin Token blocks Feral Prowler, Goblin Token blocks Pouncing Cheetah");
  });

  it("renders choice by ID when chosen is null", () => {
    expect(GV.chosenDisplayText({
      chosen: null,
      chosen_args: { choice: "p42" },
      message: "Play spells and abilities",
      choices: [
        { name: "Orazca Frillback", index: 4, action: "cast", id: "p42", mana_cost: "{2}{G}", power: "4", toughness: "2" },
      ],
    })).toBe("Cast Orazca Frillback {2}{G}");
  });

  it("renders choice by ID for land when chosen is null", () => {
    expect(GV.chosenDisplayText({
      chosen: null,
      chosen_args: { choice: "p5" },
      message: "Play spells and abilities",
      choices: [{ name: "Forest", index: 0, action: "land", id: "p5" }],
    })).toBe("Play Forest");
  });

  it("falls back to choice ID when not found in choices", () => {
    expect(GV.chosenDisplayText({
      chosen: null,
      chosen_args: { choice: "p99" },
      message: "Play spells and abilities",
      choices: [],
    })).toBe("p99");
  });

  it("falls back to description for old exports", () => {
    expect(GV.chosenDisplayText({
      chosen: 1,
      chosen_args: { index: 1 },
      message: "Play spells and abilities",
      choices: [
        { index: 0, description: "Temple of the False God [Land]" },
        { index: 1, description: "Forest [Land]" },
      ],
    })).toBe("Forest [Land]");
  });

  it("renders boolean true for non-mulligan questions", () => {
    expect(GV.chosenDisplayText({
      chosen: true,
      chosen_args: { answer: true },
      message: "Choose: yes or no",
      choices: [],
    })).toBe("true");
  });

  it("renders generic choice name without action", () => {
    expect(GV.chosenDisplayText({
      chosen: 1,
      chosen_args: { choice: "p18" },
      message: "Select up to one creature",
      choices: [
        { name: "Canopy Stalker", index: 0, id: "p17" },
        { name: "Feral Prowler", index: 1, id: "p18" },
      ],
    })).toBe("Feral Prowler");
  });
});
