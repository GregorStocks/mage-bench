import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import batch from "../../tests/fixtures/blunder_review.json";
import { aftermathIndex, decisionsAtBoard, indexCritiques, reviewJson } from "../src/utils/review-decisions.ts";
import { loadReviewQueue } from "../src/utils/review-queue.ts";

const id = Object.keys(batch)[0];
const snapshots = [5, 7, 7, 9].map(seq => ({ seq }));
const decision = { index: 0, snapshot_index: 0, action_seq: 7, message: "Declare attackers", choices: [] };
const decisions = [decision, { ...decision, index: 1, snapshot_index: 1 }, { ...decision, index: 2, snapshot_index: 3 }];
const game = {
  id, snapshots, decisions, blunder_script_version: 15,
  annotations: [
    { decision_index: 0, severity: "minor", description: "Missed an attack" },
    { decision_index: 0, severity: "major", description: "Second annotation" },
  ],
};

describe("replay review", () => {
  it("uses the first board strictly after action_seq, starting at the decision's board", () => {
    expect(aftermathIndex(decision, snapshots)).toBe(3);
    expect(aftermathIndex({ ...decision, snapshot_index: 2, action_seq: 1 }, snapshots)).toBe(2);
    expect(aftermathIndex({ snapshot_index: 0 }, snapshots)).toBe(1);
    expect(aftermathIndex({ snapshot_index: 3, action_seq: 10 }, snapshots)).toBe(3);
    expect(() => aftermathIndex({ ...decision, snapshot_index: 4 }, snapshots)).toThrow("no board");
  });

  it("finds all decisions before and after a play without guessing between them", () => {
    expect(decisionsAtBoard(game, 0)).toEqual([decision]);
    expect(decisionsAtBoard(game, 2)).toEqual([]);
    expect(decisionsAtBoard(game, 3)).toEqual(decisions);
  });

  it("omits forced, rolled back and mana-only actions from the board picker", () => {
    const mana = { ...decision, message: "Choose ability", choices: [{ description: "Add {W}" }] };
    const mixed = { ...mana, choices: [...mana.choices, { name: "Draw a card" }] };
    const choices = [
      { ...decision, is_forced: true }, { ...decision, cast_rolled_back: true }, mana, mixed,
      { ...decision, message: "Choose which mana to produce from Plains" },
    ];
    expect(decisionsAtBoard({ ...game, decisions: choices }, 0)).toEqual([mixed]);
  });

  it("exports only this reviewer's decisions in the order and format the Python reader expects", () => {
    const reviews = new Map([
      [2, { verdict: "not_blunder", notes: " " }],
      [0, { verdict: "blunder", notes: " Both blockers were tapped. " }],
    ]);
    const critiques = indexCritiques(game);
    expect(JSON.parse(reviewJson(game, reviews, critiques))).toEqual(batch);
    expect(JSON.parse(reviewJson(game, new Map(), critiques))).toEqual({ [id]: [] });
    critiques.get(0).selected = 1;
    const [changed, unannotated] = JSON.parse(reviewJson(game, reviews, critiques))[id];
    expect(changed).toEqual({ ...batch[id][0], annotation_severity: "major", annotation_description: "Second annotation" });
    expect(unannotated).toEqual(batch[id][1]);
    expect(JSON.parse(reviewJson(game, reviews, indexCritiques(game)))).toEqual(batch);
    reviews.set(10, { verdict: "questionable", notes: "" });
    expect(() => reviewJson(game, reviews, critiques)).toThrow("Unknown decision #10");
  });

  it("rejects a critique that does not belong to the reviewed play", () => {
    const reviews = new Map([[2, { verdict: "blunder", notes: "" }]]);
    const critiques = indexCritiques(game);
    critiques.set(2, critiques.get(0));
    expect(() => reviewJson(game, reviews, critiques)).toThrow("Invalid critique for decision #2");
  });
});

describe("build-time review queue", () => {
  const games = [{ id, replayTitle: "Duel", decisionCount: 5 }];
  let root;
  function load(entries, replays = games) {
    root = mkdtempSync(join(tmpdir(), "review-queue-"));
    writeFileSync(join(root, id + ".json"), JSON.stringify(entries));
    return loadReviewQueue(replays, root);
  }
  afterEach(() => rmSync(root, { recursive: true }));

  it("keeps old verdicts and notes out of the site and includes the last decision", () => {
    const groups = load([...batch[id], { decision_index: 4 }, { decision_index: 1 }]);
    expect(groups.get(id)).toEqual({ id, title: "Duel", pending: [1, 4], reviewed: [0, 2] });
  });

  it("identifies the file referring to a missing game", () => {
    expect(() => load([{ decision_index: 0 }], [])).toThrow(`${id}.json: missing game export`);
  });

  it("rejects references to a game without decisions", () => {
    expect(() => load(batch[id], [{ id, replayTitle: "Duel" }])).toThrow(`${id}: review queue requires decisions`);
  });

  it.each([{ decision_index: 5 }, { ...batch[id][0], decision_index: 6 }])(
    "stops the build on an out-of-range review candidate %#",
    entry => {
      expect(() => load([entry])).toThrow(`${id}.json: decision ${entry.decision_index} out of range (5 decisions)`);
    },
  );

  it.each([
    [[{ decision_index: 0 }, { decision_index: 0 }], "duplicate"],
    [[{ decision_index: "3" }], "invalid"],
    [[{ decision_index: -1 }], "invalid"],
    [[{ decision_index: 1, verdict: "maybe" }], "invalid verdict"],
    [[{}], "missing decision"],
  ])("rejects malformed entries %j", (entries, message) => {
    expect(() => load(entries)).toThrow(message);
  });
});
