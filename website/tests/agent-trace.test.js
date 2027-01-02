import { describe, expect, it } from "vitest";
import "../src/scripts/game-renderer.js";
import "../src/scripts/game-viewer.js";
import { indexDecisions, mergeLlmEvents } from "../src/utils/replay-timeline.ts";
import { prerenderTimeline } from "../src/utils/prerender-timeline.ts";

const response = {
  type: "llm_response", player: "Alice", seq: 2, game_seq: 5,
  agent_session: 1, agent_turn: 1, latency_ms: 850, usage: { prompt_tokens: 12, completion_tokens: 3 },
  reasoning_status: "summary", reasoning_summary: "Play <first> & keep.", reasoning: "<img src=x>Ready",
};
const call = {
  type: "tool_call", tool: "choose_action", player: "Alice", args: { choice: "no" },
  mcp_seq: 2, seq: 3, game_seq: 5, result: "{}", response_seq: 2,
};

function gameFixture() {
  return {
    version: 9,
    deck_type: "Limited",
    players: [{ name: "Alice" }, { name: "Bob" }],
    actions: [],
    snapshots: [5, 7, 9].map(seq => ({ seq, turn: 1, players: [], stack: [], active_player: "Alice" })),
    llm_events: [
      { type: "tool_call", player: "Alice", seq: 1, game_seq: 5, mcp_seq: 1, tool: "pass_priority", result: "{}" },
      { ...response },
      { ...response, player: "Bob", reasoning: "Bob only", reasoning_summary: "Do not cross seats." },
      { ...call, game_seq: 7 },
      { type: "agent_activity", player: "Alice", seq: 4, game_seq: 7, activity: "shell", latency_ms: 27 },
      { type: "agent_activity", player: "Alice", seq: 5, game_seq: 7, activity: "compaction" },
      { type: "agent_activity", player: "Alice", seq: 6, game_seq: 7, activity: "restart" },
      { type: "llm_response", player: "Alice", seq: 7, game_seq: 7, agent_session: 2, agent_turn: 1,
        reasoning_status: "unavailable", reasoning: "Hello", usage: { reasoning_tokens: 35 } },
      { ...call, mcp_seq: 3, seq: 8, game_seq: 9, response_seq: 7 },
      { type: "tool_call", player: "Bob", mcp_seq: 1, seq: 3, game_seq: 9, tool: "pass_priority", result: "{}" },
    ],
    decisions: [
      { player: "Alice", snapshot_index: 0, message: "Mulligan down to 6 cards?", chosen: false, llm_event_indices: [0, 1, 3] },
      { player: "Alice", snapshot_index: 1, message: "Play spells and abilities", chosen: false, llm_event_indices: [3, 4, 5, 6, 7, 8] },
      { player: "Bob", snapshot_index: 2, message: "Play spells and abilities", chosen: null, llm_event_indices: [9] },
    ],
  };
}

describe("agent replay", () => {
  it("separates the same model’s harness labels and excludes subscription seats from API badges", () => {
    const game = gameFixture();
    game.players = [
      { name: "Alice", type: "external", model: "v/model", harness: { name: "pi", version: "2" }, inference: { billing: "subscription" } },
      { name: "Bob", type: "pilot", model: "v/model", harness: { name: "pilot", version: "1" }, inference: { billing: "api" } },
    ];
    for (const snapshot of game.snapshots) {
      snapshot.players = game.players.map(p => ({
        name: p.name, life: 20, library_size: 40, battlefield: [], hand: [], graveyard: [], exile: [],
      }));
    }
    game.decisions = [];
    game.llm_events = [{ ...response, cost_usd: 0.25 }, { ...response, player: "Bob", cost_usd: 0.1 }];
    const root = document.createElement("div");
    const viewer = window.GameViewer.create(root, game);
    try {
      viewer.goTo(2);
      expect([...root.querySelectorAll(".player-harness")].map(el => el.textContent)).toEqual(["Pi 2 · Subscription", "Pilot 1"]);
      expect([...root.querySelectorAll(".player-cost")].map(el => el.textContent)).toEqual(["$0.10"]);
    } finally {
      viewer.destroy();
    }
  });

  it.each([
    ["xmage-mad", "XMage MAD"],
    ["xmage-monte-carlo", "XMage Monte Carlo"],
  ])("keeps the %s badge separate from the pilot and its running costs", (name, label) => {
    const game = gameFixture();
    game.players = [
      { name: "Alice", type: "pilot", model: "test/model" },
      { name: "Bob", type: "cpu", harness: { name, version: "1.4.64" } },
    ];
    for (const snapshot of game.snapshots) {
      snapshot.players = game.players.map(p => ({
        name: p.name, life: 20, library_size: 40, battlefield: [], hand: [], graveyard: [], exile: [],
      }));
    }
    game.decisions = [];
    game.llm_events = [{ ...response, cost_usd: 0.25 }];
    const root = document.createElement("div");
    const viewer = window.GameViewer.create(root, game);
    try {
      for (const index of [0, 2, 1]) {
        viewer.goTo(index);
        expect(root.querySelector(".player-cpu").textContent).toBe(label + " · 1.4.64 (AI)");
        expect([...root.querySelectorAll(".player-model")].map(el => el.textContent)).toEqual(["model"]);
        expect([...root.querySelectorAll(".player-cost")].map(el => el.textContent)).toEqual(["$0.25"]);
      }
    } finally {
      viewer.destroy();
    }
  });

  it.each(["sequence", "timestamp"])("shows only costs incurred by the selected board using %s order", (clock) => {
    const game = gameFixture();
    game.players = [{ name: "Alice", model: "a" }, { name: "Bob", model: "b" }];
    const time = n => `2026-12-31T08:00:0${n}Z`;
    for (const snapshot of game.snapshots) {
      snapshot.players = game.players.map(p => ({
        name: p.name, life: 20, library_size: 40, battlefield: [], hand: [], graveyard: [], exile: [],
      }));
      if (clock === "timestamp") snapshot.ts = time(snapshot.seq);
    }
    game.decisions = [];
    const position = seq => clock === "timestamp" ? { ts: time(seq) } : { game_seq: seq, ts: time(1) };
    game.llm_events = [
      { type: "llm_response", player: "Bob", cost_usd: 0.5, ...position(7) },
      { type: "llm_response", player: "Alice", cost_usd: 0.25, ...position(6) },
      { type: "agent_activity", activity: "compaction", player: "Alice", cost_usd: 0.125, ...position(9) },
    ];
    const { runningCostBySnapshot } = prerenderTimeline(game);
    expect(runningCostBySnapshot).toEqual([
      { Alice: 0.25, Bob: 0 }, { Alice: 0.25, Bob: 0.5 }, { Alice: 0.375, Bob: 0.5 },
    ]);
    for (const precomputed of [false, true]) {
      const root = document.createElement("div");
      const viewer = window.GameViewer.create(root,
        precomputed ? { ...game, llm_events: [] } : game,
        precomputed ? { runningCostBySnapshot } : {});
      const costs = () => [...root.querySelectorAll(".player-cost")].map(el => el.textContent);
      try {
        expect(costs()).toEqual(["$0.25", "$0.00"]);
        viewer.goTo(2);
        expect(costs()).toEqual(["$0.38", "$0.50"]);
        viewer.goTo(1);
        expect(costs()).toEqual(["$0.25", "$0.50"]);
      } finally {
        viewer.destroy();
      }
    }
  });

  it("links by seat and response, preserves multiple calls and never reveals a later board early", () => {
    const linked = { ...response, firstSnap: 0 };
    const answer = { ...call, firstSnap: 0 };
    const later = { ...answer, mcp_seq: 4, game_seq: 7, firstSnap: 1 };
    const unlinked = { ...answer, mcp_seq: 5, response_seq: undefined };
    const merged = mergeLlmEvents([
      linked, { ...linked, player: "Bob" }, answer, { ...answer, mcp_seq: 3 }, later, unlinked,
    ]);
    expect(merged[0].toolResults.map(e => e.mcp_seq)).toEqual([2, 3]);
    expect(merged[0].game_seq).toBe(5);
    expect(merged[1].toolResults).toEqual([]);
    expect(merged[2].game_seq).toBe(7);
    expect(merged[2].toolResults).toEqual([later]);
    expect(merged[3].toolResults).toEqual([unlinked]);
    const wrong = mergeLlmEvents([linked, { ...answer, response_seq: 9 }]);
    expect(wrong[0].toolResults).toEqual([]);
    const separate = mergeLlmEvents([linked, unlinked]);
    expect(separate[0].toolResults).toEqual([]);
  });

  it("keeps the answer with its original prompt and excludes rejected attempts", () => {
    const game = gameFixture();
    const byCall = indexDecisions(game.llm_events, game.decisions);
    expect(byCall[3]).toBe(game.decisions[0]);
    expect(byCall[8]).toBe(game.decisions[1]);
    const retry = indexDecisions([game.llm_events[0], call, call], [{ llm_event_indices: [0, 1, 2] }]);
    expect(Object.keys(retry)).toEqual(["2"]);
  });

  it.each([
    {
      args: { attackers: "p4" },
      declared: [],
      failed: [{ id: "p4", reason: "not a valid attacker" }],
      label: "Rejected p4 (not a valid attacker)",
    },
    {
      args: { blockers: "p5:p12,p25:p59" },
      declared: [{ id: "p25", blocks: "p59" }],
      failed: [{ id: "p5", reason: "not a valid blocker" }],
      label: "Muxus blocks Goblin Commando · Rejected p5 (not a valid blocker)",
    },
  ])("shows the combat result in both replay paths for $args", ({ args, declared, failed, label }) => {
    const game = gameFixture();
    const result = { success: false, error_code: "batch_failed", action_pending: true, declared, failed };
    Object.assign(game.llm_events[3], { args, result: JSON.stringify(result) });
    Object.assign(game.decisions[0], {
      message: args.attackers ? "Select attackers" : "Select blockers",
      chosen: null, chosen_args: args, action_result: result,
      choices: [{ id: "p25", name: "Muxus" }],
      pilot_context: { incoming_attackers: [{ id: "p59", name: "Goblin Commando" }] },
    });
    const prerendered = document.createElement("div");
    prerendered.innerHTML = prerenderTimeline(game).entries.join("");
    const dynamic = document.createElement("div");
    const viewer = window.GameViewer.create(dynamic, game);
    try {
      // The tool result is delivered on the next board.
      expect(dynamic.querySelector(".decision-action-text")).toBeNull();
      viewer.goTo(1);
      for (const root of [prerendered, dynamic]) {
        expect(root.querySelector(".decision-action-text").textContent).toBe(label);
        expect(root.querySelector(".llm-tool-raw-call").textContent).toContain(Object.values(args)[0]);
        expect(JSON.parse(root.querySelector(".llm-tool-raw pre").textContent)).toEqual(result);
      }
    } finally {
      viewer.destroy();
    }
  });

  it.each(["p5", "[broken", "p5:p12,p6"])("keeps invalid blockers %s and the later rejection", blockers => {
    const game = gameFixture();
    const args = { blockers };
    const result = { success: false, error_code: "invalid_blockers", error: "Invalid blockers" };
    Object.assign(game.llm_events[3], { args, result: JSON.stringify(result) });
    Object.assign(game.decisions[0], { message: "Select blockers", chosen: null, chosen_args: args, action_result: result });
    const root = document.createElement("div");
    root.innerHTML = prerenderTimeline(game).entries.join("");
    const trace = root.querySelector('[data-agent-event="1"]');
    expect(trace.querySelector(".agent-choice")).toBeNull();
    expect(trace.querySelector(".agent-tools").textContent).toContain("blockers=" + blockers);
    expect(root.querySelector(".decision-action-text").textContent).toBe("Rejected (invalid blockers)");
  });

  it("shows each retry with its full recorded arguments, escaped in both views", () => {
    const game = gameFixture();
    const mana = "p26,p5,p6,p8:1,p7,p34,".repeat(3) + "<img src=x>";
    game.llm_events = [
      response,
      { ...call, args: { auto_tap: false, choice: "p4", mana_plan: mana }, result: '{"success":false}' },
      { ...response, seq: 4 },
      { ...call, args: { choice: "p9" }, mcp_seq: 3, seq: 5, response_seq: 4 },
    ];
    game.decisions = [];
    const root = document.createElement("div");
    root.innerHTML = prerenderTimeline(game).entries.join("");
    const first = "choose_action(auto_tap=false, choice=p4, mana_plan=" + mana + ")";
    expect([...root.querySelectorAll(".agent-tools")].map(el => el.textContent)).toEqual([
      "MCP #2 " + first, "MCP #3 choose_action(choice=p9)",
    ]);
    expect(root.querySelector(".llm-tool-detail summary").textContent).toContain(first);
    expect(root.querySelector("img")).toBeNull();
  });

  it("keeps the arguments of a textless move without duplicate tool completions", () => {
    const game = gameFixture();
    game.llm_events = [
      { ...response, reasoning_status: "unavailable", reasoning_summary: undefined, reasoning: undefined,
        usage: undefined, latency_ms: undefined },
      { ...call },
      { type: "agent_activity", player: "Alice", activity: "tool", agent_session: 1, agent_turn: 1 },
      { type: "agent_activity", player: "Alice", activity: "tool", latency_ms: 20 },
    ];
    game.decisions = [];
    const root = document.createElement("div");
    const timeline = prerenderTimeline(game);
    expect(timeline.traceCoverage).toEqual(["Alice · 1 response · 0 reasoning summaries · 0 assistant messages"]);
    root.innerHTML = timeline.entries.join("");
    expect(root.querySelectorAll(".llm-tool-detail")).toHaveLength(1);
    expect(root.querySelector(".llm-tool-detail").textContent).toContain("choose_action");
    expect([...root.querySelectorAll(".agent-event")].map(el => el.textContent)).toEqual([
      "MCP #2 choose_action(choice=no)", "Agent tool · 20 ms",
    ]);
    expect(root.textContent).not.toMatch(/unavailable|Session 1|Agent turn 1|agent_activity/);
  });

  it.each(["dynamic", "prerendered"])("shows the same decision trace in the %s viewer", (mode) => {
    const game = gameFixture();
    const root = document.createElement("div");
    document.body.appendChild(root);
    if (mode === "prerendered") {
      // Hydrate the same viewer skeleton the static page supplies. It omits llm_events.
      const skeleton = document.createElement("div");
      const viewer = window.GameViewer.create(skeleton, gameFixture());
      root.innerHTML = skeleton.innerHTML;
      viewer.destroy();
      const actionList = root.querySelector("#action-list");
      actionList.dataset.prerendered = "";
      actionList.innerHTML = prerenderTimeline(game).entries.join("");
      game.llm_events = [];
    }
    const viewer = window.GameViewer.create(root, game);
    try {
      expect([...root.querySelectorAll(".trace-coverage")].map(el => el.textContent)).toEqual([
        "Alice · 2 responses · 1 reasoning summary · 2 assistant messages",
        "Bob · 1 response · 1 reasoning summary · 1 assistant message",
      ]);
      const trace = () => root.querySelector(".decision-prompt").textContent;
      expect(trace()).toContain("Reasoning summaryPlay <first> & keep.");
      expect(trace()).toContain("Assistant<img src=x>Ready");
      expect(trace()).toContain("850 ms · 12 tokens in · 3 tokens out");
      expect(trace()).toContain("MCP #2 choose_action(choice=no)");
      expect(trace()).not.toContain("Bob only");
      expect(root.querySelector(".agent-event img, .agent-event first")).toBeNull();
      viewer.goTo(1);
      expect(trace()).toMatch(/Shell.*Context compacted.*Session restarted.*Session 2.*35 reasoning tokens.*AssistantHello/);
      expect(trace()).not.toContain("Reasoning unavailable");
      expect(trace()).not.toContain("Ready");
      viewer.goTo(2);
      expect(root.querySelector(".decision-trace")).toBeNull();
      expect(trace()).not.toContain("Reasoning unavailable");
      expect(trace()).not.toContain("Hello");
      expect([...root.querySelectorAll("#action-list .agent-choice")].map(el => el.textContent)).toEqual(["Keep hand", "Pass"]);
    } finally {
      viewer.destroy();
      root.remove();
    }
  });
});

it("keeps the requested play with its trace and reveals a later result only after stepping", () => {
  const game = gameFixture();
  const long = "Evaluate the blocks. ".repeat(50) + "<script>never</script>";
  game.llm_events[1].reasoning_summary = long;
  game.actions = [{ seq: 6, message: "Alice plays Mountain" }];
  Object.assign(game.llm_events[3], { args: { choice: "p8" }, result: '{"success":true,"message":"New prompt"}' });
  Object.assign(game.decisions[0], {
    message: "Play spells and abilities", choices: [{ id: "p8", index: 0, name: "Mountain", action: "land" }],
    chosen_args: { choice: "p8" }, chosen: 0, action_result: { action_taken: "selected_0" },
  });
  const root = document.createElement("div");
  const viewer = window.GameViewer.create(root, game);
  try {
    const list = root.querySelector("#action-list");
    const first = list.querySelector('[data-agent-event="1"]');
    expect(first.querySelector(".agent-choice").textContent).toBe("Play Mountain");
    expect(first.querySelector(".agent-tools").textContent).toBe("MCP #2 choose_action(choice=p8)");
    expect(list.querySelector('[data-agent-event="2"] .agent-choice')).toBeNull();
    for (const item of [first, root.querySelector(".decision-trace")]) {
      const details = item.querySelector(".agent-expand");
      expect(details.open).toBe(false);
      expect(details.querySelector("summary").textContent.length).toBeLessThan(230);
      details.open = true;
      expect(details.querySelector(".agent-text").textContent).toBe("Reasoning summary" + long);
      expect(details.querySelector("script")).toBeNull();
    }
    expect(list.textContent).not.toMatch(/Alice plays Mountain|New prompt/);
    viewer.goTo(1);
    expect(list.textContent).toMatch(/Play Mountain.*Alice plays Mountain.*Result #2.*New prompt.*Hello/s);
    expect(list.querySelectorAll(".agent-choice")[1].textContent).toBe("Pass");
    viewer.goTo(0);
    expect(list.textContent).not.toContain("New prompt");
    expect(first.querySelector(".agent-expand").open).toBe(true);
  } finally {
    viewer.destroy();
  }
});

it("keeps system notices before a retry on the same board", () => {
  const game = gameFixture();
  game.decisions = [];
  game.llm_events = [
    response,
    { ...call, result: JSON.stringify({ recent_chat: ["[System] Spell cancelled"] }) },
    { ...response, seq: 4, reasoning: "Retry" },
    { ...call, mcp_seq: 3, seq: 5, response_seq: 4 },
  ];
  expect(prerenderTimeline(game).entries.join("")).toMatch(/MCP #2.*Spell cancelled.*Retry.*MCP #3/s);
});

it("never labels a batch using choices revealed after the model response", () => {
  const game = gameFixture();
  game.llm_events[8].response_seq = 2;
  game.llm_events[8].args = { choice: "p5" };
  Object.assign(game.decisions[1], {
    choices: [{ id: "p5", index: 0, name: "Future card" }], chosen: 0,
  });
  const root = document.createElement("div");
  root.innerHTML = prerenderTimeline(game).entries.join("");
  const trace = root.querySelector('[data-agent-event="1"]');
  expect(trace.textContent).toMatch(/Keep hand.*MCP #2.*MCP #3/);
  expect(trace.textContent).not.toContain("Future card");
  expect(root.querySelector(".decision-action-text").textContent).toBe("Future card");
});
