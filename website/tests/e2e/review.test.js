// @vitest-environment happy-dom
import { readFileSync } from "node:fs";
import { afterEach, expect, test, vi } from "vitest";
import { initGameReplayPage } from "../../src/scripts/init-game-replay.js";

const id = "game_20260327_070751_g2";
const html = readFileSync(`dist/games/${id}/index.html`, "utf8");
const template = document.createElement("template");
template.innerHTML = html;

const byId = name => document.getElementById("review-" + name);
const vote = value => document.querySelector(`[data-verdict="${value}"]`).click();
const batch = () => JSON.parse(byId("json").value)[id];

async function open(query) {
  history.replaceState(null, "", `/games/${id}/${query}`);
  for (const key of ["visualizer", "game-replay-config", "game-data", "running-costs"]) {
    document.body.append(template.content.querySelector("#" + key).cloneNode(true));
  }
  const viewer = { goTo: vi.fn(), getCurrentIndex: () => 126 };
  vi.spyOn(window.GameViewer, "create").mockReturnValue(viewer);
  vi.stubGlobal("fetch", vi.fn());
  await initGameReplayPage();
  expect(document.getElementById("error").textContent).toBe("");
  expect(fetch).not.toHaveBeenCalled();
  return viewer;
}

afterEach(() => {
  if (byId("dialog")?.open) byId("dialog").close();
  if (byId("decision")) {
    for (const option of [...byId("decision").options]) {
      if (!option.textContent.startsWith("✓")) continue;
      byId("decision").value = option.value;
      byId("decision").dispatchEvent(new Event("change"));
      byId("remove").click();
    }
  }
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test("queue links open the ordinary replay with no private labels or note text", () => {
  const queue = readFileSync("dist/internals/audit/index.html", "utf8");
  expect(queue).not.toMatch(/human_notes|annotation_description|data-verdict/);
  expect(queue).toContain(`data-game="${id}"`);
  expect(queue).not.toContain("game_20260226_085801_g5");
  expect(html).not.toContain("/api/audit");
  expect(html).toContain('id="review-panel"');
});

test("the panel is opt-in and the ordinary replay keeps its own navigation", async () => {
  const viewer = await open("?s=42");
  expect(byId("panel").hidden).toBe(true);
  expect(viewer.goTo).not.toHaveBeenCalled();
  byId("toggle").click();
  expect(byId("panel").hidden).toBe(false);
  byId("toggle").click();
  expect(byId("panel").hidden).toBe(true);
  expect(new URL(location.href).searchParams.has("d")).toBe(false);
});

test("a malformed decision link is rejected instead of targeting a different play", async () => {
  const viewer = await open("?d=101abc");
  expect(byId("location").textContent).toContain("missing");
  expect(byId("form").hidden).toBe(true);
  expect(byId("export").disabled).toBe(true);
  expect(viewer.goTo).not.toHaveBeenCalled();
});

test("play navigation, notes, corrections and removal stay tied to decision numbers", async () => {
  const viewer = await open("?d=101");
  expect(viewer.goTo).toHaveBeenLastCalledWith(126);
  expect(byId("decision").value).toBe("101");
  const game = JSON.parse(document.getElementById("game-data").textContent);
  byId("before").click();
  expect(viewer.goTo).toHaveBeenLastCalledWith(game.decisions[101].snapshot_index);
  byId("after").click();
  expect(viewer.goTo).toHaveBeenLastCalledWith(126);
  vote("blunder");
  byId("notes").value = "  Keep this note  ";
  byId("notes").dispatchEvent(new Event("input"));
  byId("next").click();
  expect(byId("decision").value).toBe("109");
  expect(new URL(location.href).searchParams.get("d")).toBe("109");
  expect(byId("notes").value).toBe("");
  vote("questionable");
  byId("decision").value = "101";
  byId("decision").dispatchEvent(new Event("change"));
  expect(byId("notes").value).toBe("  Keep this note  ");
  vote("not_blunder");
  byId("export").click();
  expect(batch()).toMatchObject([
    { decision_index: 101, verdict: "not_blunder", human_notes: "Keep this note" },
    { decision_index: 109, verdict: "questionable", human_notes: null },
  ]);
  byId("dialog").close();
  byId("remove").click();
  byId("export").click();
  expect(batch().map(row => row.decision_index)).toEqual([109]);
  expect(fetch).not.toHaveBeenCalled();
});

test("finishing an earlier copy cannot mark newer verdicts exported", async () => {
  await open("?d=101");
  const { promise, resolve } = Promise.withResolvers();
  const write = vi.spyOn(navigator.clipboard, "writeText").mockReturnValue(promise);
  vote("blunder");
  byId("export").click();
  byId("copy").click();
  expect(write).toHaveBeenCalledExactlyOnceWith(byId("json").value);
  byId("dialog").close();
  byId("next").click();
  vote("questionable");
  resolve();
  await promise;
  expect(byId("status").textContent).toContain("Changed");
  const leave = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(leave);
  expect(leave.defaultPrevented).toBe(true);
  byId("export").click();
  expect(batch()).toHaveLength(2);
  byId("copy").click();
  await promise;
  expect(byId("status").textContent).toBe("Copied");
  expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(true);
  expect(fetch).not.toHaveBeenCalled();
});

test("clipboard rejection keeps the JSON visible and allows retry", async () => {
  await open("?d=101");
  const write = vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("denied"));
  vote("questionable");
  byId("export").click();
  byId("copy").click();
  await vi.waitFor(() => expect(byId("copy-status").textContent).toContain("denied"));
  expect(byId("copy").disabled).toBe(false);
  expect(byId("dialog").open).toBe(true);
  expect(batch()[0].decision_index).toBe(101);
  expect(write).toHaveBeenCalledTimes(1);
  expect(byId("status").textContent).not.toBe("Copied");
});

test("a delayed failure leaves the new selection and batch intact", async () => {
  await open("?d=101");
  const { promise, reject } = Promise.withResolvers();
  vi.spyOn(navigator.clipboard, "writeText").mockReturnValue(promise);
  vote("blunder");
  byId("export").click();
  byId("copy").click();
  byId("dialog").close();
  byId("next").click();
  vote("not_blunder");
  byId("export").click();
  expect(byId("copy").disabled).toBe(true);
  reject(new Error("denied"));
  await vi.waitFor(() => expect(byId("copy").disabled).toBe(false));
  expect(byId("copy-status").textContent).toContain("previous copy failed");
  expect(byId("decision").value).toBe("109");
  expect(batch().map(row => row.verdict)).toEqual(["blunder", "not_blunder"]);
});

test("the LAN copy dialog selects the full JSON when the Clipboard API is unavailable", async () => {
  await open("?d=101");
  vi.stubGlobal("navigator", {});
  vote("blunder");
  byId("export").click();
  expect(byId("copy").disabled).toBe(true);
  expect(byId("copy-status").textContent).toContain("Ctrl+C");
  expect(byId("json").selectionStart).toBe(0);
  expect(byId("json").selectionEnd).toBe(byId("json").value.length);
});
