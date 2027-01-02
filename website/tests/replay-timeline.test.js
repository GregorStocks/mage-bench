import { describe, expect, it } from "vitest";
import "../src/scripts/game-renderer.js";
import "../src/scripts/game-viewer.js";
import { initGoldenViewerPage } from "../src/scripts/init-golden-viewer.js";
import { buildTimeline } from "../src/utils/replay-timeline.ts";
import { prerenderTimeline } from "../src/utils/prerender-timeline.ts";

const time = i => `2026-02-10T02:00:0${i}.000-08:00`;

function gameAt(clock) {
  const pos = n => clock === "time" ? { ts: time(n) } : { game_seq: n };
  const server = n => clock === "time" ? { seq: n, ts: time(n) } : { seq: n };
  const player = "Alice";
  return {
    version: 9, deck_type: "Limited", players: [{ name: player }, { name: "Bob" }],
    snapshots: [1, 4, 7].map((seq, i) => ({
      ...server(seq), turn: 1, active_player: i === 2 ? "Bob" : player,
      phase: "MAIN", step: i === 0 ? "UPKEEP" : "PRECOMBAT_MAIN", players: [], stack: [],
    })),
    actions: [
      { ...server(1), message: "Opening" },
      { ...server(4), message: "New board" },
      { ...server(5), type: "chat", from: "Bob", message: "Fish &amp; Chips" },
    ],
    llm_events: [
      { ...pos(2), type: "llm_response", player, reasoning: "First thought", cost_usd: 0.25 },
      { ...pos(4), type: "tool_call", player, tool: "get_game_state", result: '{"text":"Later result"}' },
      { ...pos(5), type: "tool_call", player: "Bob", tool: "send_chat_message", args: { message: "Fish & Chips" }, result: '{"success":true}' },
      { ...pos(7), type: "llm_response", player: "Bob", reasoning: "Last thought", cost_usd: 0.5 },
    ],
    decisions: [], annotations: [], winner: "Bob",
  };
}

function goldenReplay(viewer, data) {
  const root = viewer.cloneNode(true);
  root.insertAdjacentHTML("beforeend", `
    <button id="btn-start"></button><button id="btn-end"></button>
    <button id="btn-prev-turn"></button><button id="btn-next-turn"></button>
    <select id="turn-select"></select><select id="player-filter"></select>
    <select id="event-type-filter"></select><input id="llm-toggle" type="checkbox" checked>
    <label id="llm-toggle-label"></label><pre id="mcp-json-block"></pre><span id="snapshot-counter"></span>`);
  root.dataset.game = JSON.stringify(data);
  root.dataset.fixture = "{}";
  initGoldenViewerPage({ root });
  return root;
}

function goldenText(root, index) {
  const slider = root.querySelector("#slider");
  slider.value = String(index);
  slider.dispatchEvent(new Event("input"));
  // Diagnostic headers carry extra timestamps and costs. Chat tool
  // calls use an expanded label in the normal replay.
  const list = root.querySelector("#action-list").cloneNode(true);
  for (const el of list.querySelectorAll(".entry-ts, .llm-cost")) el.remove();
  return visible(list);
}

function visible(list) {
  return [...list.children].filter(el => !el.classList.contains("hidden")).map(el => {
    const call = el.querySelector(".llm-tool-raw-call, .llm-tool-detail summary");
    if (call?.textContent.startsWith("send_chat_message(")) return call.textContent + el.querySelector("pre").textContent;
    return el.textContent;
  });
}

describe.each(["time", "sequence"])("log positions by %s", clock => {
  it("rejects boards that run backwards on the replay clock", () => {
    const game = gameAt(clock);
    if (clock === "time") game.snapshots[2].ts = time(2);
    else game.snapshots[2].seq = 2;
    expect(() => buildTimeline(game)).toThrow("Snapshot 2 precedes snapshot 1");
  });

  it("keeps each result on its own board and renders the same replay from data and from static HTML", () => {
    const data = gameAt(clock);
    const original = structuredClone(data);
    const result = prerenderTimeline(data);
    const plain = document.createElement("div");
    const dynamic = window.GameViewer.create(plain, data);
    const golden = goldenReplay(plain, data);
    const stored = document.createElement("div");
    stored.innerHTML = plain.innerHTML;
    const list = stored.querySelector("#action-list");
    list.dataset.prerendered = "";
    list.innerHTML = result.entries.join("");
    const hydrated = window.GameViewer.create(stored, { ...data, actions: [], llm_events: [] },
      { runningCostBySnapshot: result.runningCostBySnapshot });
    try {
      for (const i of [0, 1, 2, 0]) {
        dynamic.goTo(i);
        hydrated.goTo(i);
        const lines = visible(list);
        expect(visible(plain.querySelector("#action-list"))).toEqual(lines);
        expect(goldenText(golden, i)).toEqual(lines);
        expect(golden.querySelector("#turn-select").selectedIndex).toBe(i === 2 ? 1 : 0);
        expect(lines.join(" ")).toContain("First thought");
        expect(lines.some(text => text.includes("Later result"))).toBe(i >= 1);
        expect(lines.some(text => text.startsWith("send_chat_message("))).toBe(i >= 1);
        expect(lines.some(text => text.includes("Last thought"))).toBe(i === 2);
        expect(lines.filter(text => text.startsWith("chat"))).toHaveLength(i === 2 ? 1 : 0);
        if (i >= 1) {
          const row = lines.findIndex(text => text.includes("New board"));
          expect(lines[row - 1]).toContain("Precombat Main");
          expect(lines[row + 1]).toContain("Later result");
        }
        if (i === 2) {
          expect(lines.join(" ")).toContain("Bob's Turn 1");
          expect(lines.at(-1)).toContain("wins the game");
        }
      }
      expect(data).toEqual(original);
    } finally {
      dynamic.destroy();
      hydrated.destroy();
    }
  });
});

it("orders instants with different offsets, retaining sub-millisecond precision", () => {
  const game = gameAt("time");
  game.snapshots[1].ts = "2026-02-10T10:00:04.000000002Z";
  game.llm_events[0].ts = "2026-02-10T02:00:04.000000001-08:00";
  game.llm_events[1].ts = "2026-02-10T02:00:04.000000002-08:00";
  const { entries, runningCostBySnapshot } = buildTimeline(game);
  expect(entries.filter(e => e.kind === "llm").map(e => e.firstSnap)).toEqual([0, 1, 1, 2]);
  expect(runningCostBySnapshot[0]).toEqual({ Alice: 0.25, Bob: 0 });
  delete game.llm_events[0].ts;
  expect(() => buildTimeline(game)).toThrow("Missing timestamp");
});

it("shows system notices on the board where the tool first returned them", () => {
  const game = gameAt("sequence");
  const event = game.llm_events[1];
  event.result = JSON.stringify({ recent_chat: ["[System] <img src=x>"] });
  game.llm_events.unshift({ ...event, result: "{}", game_seq: 1 });
  const list = document.createElement("div");
  list.innerHTML = prerenderTimeline(game).entries.join("");
  const notice = list.querySelector(".system-message-text");
  expect(notice.textContent).toBe("<img src=x>");
  expect(notice.closest("[data-first-snap]").dataset.firstSnap).toBe("1");
  expect(notice.querySelector("img")).toBeNull();
});

it("decodes only the server echo, escapes it once, and keeps failed sends out of chat", () => {
  const game = gameAt("sequence");
  const message = "<img src=x> — &lt; &#39;";
  game.actions[2].message = "&lt;img src=x&gt; &mdash; &amp;lt; &amp;#39;";
  const chat = game.llm_events[2];
  chat.args.message = message;
  game.llm_events.push({ ...chat, args: { message: "rejected" }, result: '{"success":false}' });
  const list = document.createElement("div");
  list.innerHTML = prerenderTimeline(game).entries.join("");
  expect(list.querySelectorAll(".chat-line")).toHaveLength(1);
  expect(list.querySelector(".chat-line").textContent).toContain(message);
  expect(list.querySelector("img")).toBeNull();
  expect(list.querySelectorAll(".llm-tool-raw")).toHaveLength(2);
  expect(list.textContent).toContain("rejected");
});

it("keeps a rejected call with the empty name the model actually sent", () => {
  const data = gameAt("sequence");
  const event = data.llm_events[1];
  event.tool = "";
  event.result = '{"error":"Unknown tool: "}';
  const list = document.createElement("div");
  list.innerHTML = prerenderTimeline(data).entries.join("");
  expect(list.querySelector(".llm-tool-detail summary").textContent).toBe("()");
  expect(JSON.parse(list.querySelector(".llm-tool-detail pre").textContent)).toEqual({ error: "Unknown tool: " });
  delete event.tool;
  expect(() => prerenderTimeline(data)).toThrow("Missing tool name");
});

describe.each(["time", "sequence"])("events following the last captured board by %s", clock => {
  it("keeps the final actions and chat visible before the outcome only on the final board", () => {
    const game = gameAt(clock);
    game.players[0].timed_out = true;
    // The send was acknowledged earlier. The server echo and game
    // action arrive out of file order after the last snapshot.
    Object.assign(game.actions[2], { seq: 9, ts: time(9) });
    game.actions.push({ seq: 8, ts: time(8), message: "Alice loses 3 life" });
    const source = structuredClone(game);
    const root = document.createElement("div");
    const viewer = window.GameViewer.create(root, game);
    const golden = goldenReplay(root, game);
    const list = root.querySelector("#action-list");
    const staticRows = document.createElement("div");
    staticRows.innerHTML = prerenderTimeline(game).entries.join("");
    try {
      expect(viewer.getSnapshotCount()).toBe(3);
      for (const index of [1, 2, 1, 2]) {
        viewer.goTo(index);
        const rows = visible(list);
        expect(goldenText(golden, index)).toEqual(rows);
        const expected = [...staticRows.children].filter(el => Number(el.dataset.firstSnap) <= index);
        expect([...list.children].map(el => el.textContent)).toEqual(expected.map(el => el.textContent));
        if (index === 2) {
          expect(rows.slice(-5)).toEqual([
            "After the last recorded board", "gameAlice loses 3 life", "chatBob: Fish & Chips",
            "Bob wins the game!", "Alice ran out of time",
          ]);
          expect(list.querySelectorAll(".chat-line")).toHaveLength(1);
        } else {
          expect(rows.join(" ")).not.toMatch(/After the last|loses 3 life|wins the game|ran out of time/);
          expect(list.querySelector(".chat-line")).toBeNull();
        }
      }
      const filter = root.querySelector("#filter-game");
      filter.checked = false;
      filter.dispatchEvent(new Event("change"));
      expect(list.textContent).not.toMatch(/After the last|loses 3 life|wins the game|ran out of time/);
      expect(list.querySelector(".chat-line").textContent).toContain("Fish & Chips");
      expect(game).toEqual(source);
    } finally {
      viewer.destroy();
    }
  });
});

it("does not require a winner or a second board and ignores filtered post-game noise", () => {
  const game = gameAt("sequence");
  game.snapshots = [game.snapshots[0]];
  game.winner = null;
  game.llm_events = [];
  game.actions = [
    { seq: 1, message: "At the board" },
    { seq: 2, type: "phase_change", step: "DECLARE_ATTACKERS" },
    { seq: 3, message: "Alice skip attack" },
  ];
  expect(buildTimeline(game).entries.map(row => row.kind)).toEqual(["game"]);
  game.actions.push({ seq: 4, type: "chat", from: "Alice", message: "Game aborted" });
  const rows = buildTimeline(game).entries;
  expect(rows.map(row => row.firstSnap)).toEqual([0, 0, 0]);
  expect(rows.map(row => row.kind)).toEqual(["game", "after-board", "chat"]);
});

describe.each(["time", "sequence"])("chat delivery by %s", clock => {
  function recording() {
    const game = gameAt(clock);
    const [,, call] = game.llm_events;
    game.actions = [];
    game.llm_events = [];
    const add = (player, at, fields) => game.llm_events.push({
      ...call, player, ...(clock === "time" ? { ts: time(at) } : { game_seq: at }), ...fields,
    });
    const send = (message, at = 2, player = "Bob") => add(player, at, { args: { message } });
    const receive = (player, ...messages) => add(player, 7, {
      tool: "get_action_choices", args: {}, result: JSON.stringify({ recent_chat: messages }),
    });
    return { game, send, receive };
  }

  it("keeps the full attempted arguments and distinguishes a request from a delivery", () => {
    const { game, send } = recording();
    const limit = "a".repeat(498) + "🔥";
    const long = limit + "!";
    send(long);
    send(limit);
    send(limit);
    send(limit, 4, "Alice");
    send("<img src=x>\n& echo", 5);
    send(limit, 6);
    const original = structuredClone(game);
    const root = document.createElement("div");
    const viewer = window.GameViewer.create(root, game);
    try {
      const golden = goldenReplay(root, game);
      viewer.goTo(2);
      expect(goldenText(golden, 2)).toEqual(visible(root.querySelector("#action-list")));
      const raw = [...root.querySelectorAll(".llm-tool-raw-call")];
      expect(raw.map(el => el.textContent)).toEqual(
        game.llm_events.map(e => "send_chat_message(" + JSON.stringify(e.args) + ")"),
      );
      expect(root.querySelector(".decision-action-text").textContent).toContain("501/500");
      const rows = [...root.querySelectorAll(".chat-line")];
      expect(rows.map(el => el.textContent)).toEqual([
        "chat requestBob: " + limit, "chat requestAlice: " + limit,
        "chat requestBob: <img src=x>\n& echo", "chat requestBob: " + limit,
      ]);
      expect(root.querySelector("img[src=x]")).toBeNull();
      expect(game).toEqual(original);
    } finally {
      viewer.destroy();
    }
  });

  it("retains the actual observer text, including a cut entity, on its recorded board", () => {
    const { game, send, receive } = recording();
    const pos = clock === "time" ? { seq: 6, ts: time(6) } : { seq: 6 };
    const wire = "&amp;".repeat(99) + "&#128 (rest of message truncated)";
    const decoded = "&".repeat(99) + "&#128 (rest of message truncated)";
    const attempted = "&".repeat(99) + "🔥 and a long ending";
    game.actions = [wire, "hello", "Pilot notice"].map(message => ({ ...pos, type: "chat", from: "Bob", message }));
    send(attempted);
    send(" hello\n");
    receive("Alice", "Bob: " + wire, "Bob:  hello\n", "Bob: Pilot notice");
    const rows = buildTimeline(game).entries.filter(e => e.kind === "chat");
    expect(rows.map(row => [row.data.message, row.firstSnap])).toEqual([
      [decoded, 2], ["hello", 2], ["Pilot notice", 2],
    ]);
  });

  it("uses recipient text once across players and only treats a leading [System] as a notice", () => {
    const { game, send, receive } = recording();
    const prefix = "&amp;".repeat(100);
    const receipt = "Bob: " + prefix + " (rest of message truncated)\n";
    game.players.push({ name: "Carol" });
    send("&".repeat(100) + "lost suffix");
    receive("Alice", receipt, "Bob: [System] hello", "[System] Cancelled", "Bob: [System] hello");
    receive("Carol", receipt, "Bob: [System] hello");
    const list = document.createElement("div");
    list.innerHTML = prerenderTimeline(game).entries.join("");
    const lines = [...list.querySelectorAll(".chat-line")];
    expect(lines.map(el => el.textContent)).toEqual([
      "chatBob: " + "&".repeat(100) + " (rest of message truncated)\n",
      "chatBob: [System] hello", "chatBob: [System] hello",
    ]);
    expect(lines.map(el => el.parentElement.dataset.firstSnap)).toEqual(["0", "2", "2"]);
    expect([...list.querySelectorAll(".system-message-text")].map(el => el.textContent)).toEqual(["Cancelled"]);
  });
});

it("does not pair a shorter request with a longer broadcast that shares its prefix", () => {
  const game = gameAt("sequence");
  game.actions[2].message = "&amp;".repeat(100) + " (rest of message truncated)";
  game.llm_events[2].args.message = "&".repeat(100);
  const rows = buildTimeline(game).entries.filter(row => row.kind === "chat");
  expect(rows.map(row => row.data.source)).toEqual(["observer", "request"]);
});

it("resolves pooled bridge logins without treating a CPU or an actual player named like a login as a seat", () => {
  const game = gameAt("sequence");
  game.players.unshift({ name: "CPU", type: "cpu" });
  game.players.push({ name: "seat_0_0", type: "pilot" });
  game.actions = [];
  const result = game.llm_events[1];
  result.result = JSON.stringify({ recent_chat: ["seat_9_1: Fish &amp; Chips", "seat_0_0: Hello"] });
  const rows = buildTimeline(game).entries.filter(e => e.kind === "chat");
  expect(rows.map(row => row.data.from).sort()).toEqual(["Bob", "seat_0_0"]);
  expect(rows.map(row => row.data.source)).toEqual(["recipient", "recipient"]);
  game.actions.push({ type: "chat", from: "seat_9_1", message: "Fish &amp; Chips", seq: 7 });
  const withObserver = buildTimeline(game).entries.filter(row => row.kind === "chat");
  expect(withObserver.map(row => row.data.source).sort()).toEqual(["observer", "recipient"]);
  expect(withObserver.find(row => row.data.source === "observer").data.from).toBe("Bob");
  result.result = JSON.stringify({ recent_chat: ["seat_9_8: Missing"] });
  expect(() => buildTimeline(game)).toThrow("Missing chat seat");
  result.result = JSON.stringify({ recent_chat: ["Missing"] });
  expect(() => buildTimeline(game)).toThrow("Missing sender");
});

it("puts a turn heading before its opening draw even when the first prompt skips the draw step", () => {
  const data = gameAt("sequence");
  data.llm_events = [];
  data.snapshots = [
    { seq: 1, turn: 1, active_player: "Alice", step: "END_TURN" },
    { seq: 5, turn: 2, active_player: "Bob", step: "PRECOMBAT_MAIN" },
    { seq: 9, turn: 3, active_player: "Bob", step: "DRAW" },
  ];
  data.actions = [
    { seq: 2, message: "Alice loses 1 life" },
    { seq: 3, message: "Bob draws a card" },
    { seq: 4, type: "turn_change", active_player: "Bob", turn: 2 },
    { seq: 6, message: "Bob draws a card" },
    { seq: 7, message: "Bob draws a card" },
    { seq: 8, type: "turn_change", active_player: "Bob", turn: 3 },
  ];
  const rows = buildTimeline(data).entries.filter(e => e.kind === "turn-sep" || e.kind === "game");
  expect(rows.map(e => e.label ?? e.data.message)).toEqual([
    "Alice loses 1 life", "Bob's Turn 1", "Bob draws a card", "Bob draws a card", "Bob's Turn 2", "Bob draws a card",
  ]);
  expect(rows.map(e => e.firstSnap)).toEqual([1, 1, 1, 2, 2, 2]);
});
