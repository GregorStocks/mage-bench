// @vitest-environment happy-dom
import { readFileSync } from "node:fs";
import { afterEach, expect, test, vi } from "vitest";
import { initGameReplayPage } from "../../src/scripts/init-game-replay.js";

const id = "game_20260327_070751_g2";
const html = readFileSync(`dist/games/${id}/index.html`, "utf8");
const template = replayTemplate(html);

function replayTemplate(source) {
  const page = document.createElement("template");
  page.innerHTML = source;
  return page;
}

const byId = name => document.getElementById("review-" + name);
const vote = value => document.querySelector(`[data-verdict="${value}"]`).click();
const batch = () => JSON.parse(byId("json").value)[id];

let currentViewer;

function mount(query, page = template) {
  const { gameId } = JSON.parse(page.content.querySelector("#game-replay-config").textContent);
  history.replaceState(null, "", `/games/${gameId}/${query}`);
  for (const key of ["visualizer", "game-replay-config", "game-data", "running-costs"]) {
    document.body.append(page.content.querySelector("#" + key).cloneNode(true));
  }
  vi.stubGlobal("fetch", vi.fn());
  return vi.spyOn(window.GameViewer, "create");
}

async function open(query, page = template) {
  const create = mount(query, page);
  await initGameReplayPage();
  expect(document.getElementById("error").textContent).toBe("");
  expect(fetch).not.toHaveBeenCalled();
  expect(create).toHaveBeenCalledOnce();
  expect(byId("toggle").disabled).toBe(false);
  currentViewer = create.mock.results[0].value;
  return currentViewer;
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
  currentViewer?.destroy();
  currentViewer = undefined;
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

test("the board works before review loads and keeps focus when the panel becomes ready", async () => {
  const create = window.GameViewer.create;
  const board = Promise.withResolvers();
  mount("?s=42").mockImplementationOnce((...args) => {
    const viewer = create(...args);
    board.resolve(viewer);
    return viewer;
  });
  const toggle = byId("toggle");
  expect(toggle.disabled).toBe(true);

  // Viewer creation precedes the awaited panel import, even with a warm module cache.
  const loading = initGameReplayPage();
  currentViewer = await board.promise;
  expect(toggle.disabled).toBe(true);
  const jump = document.getElementById("snapshot-jump");
  jump.focus();
  jump.value = "44";
  jump.dispatchEvent(new Event("change"));
  await loading;
  expect(currentViewer.getCurrentIndex()).toBe(43);
  expect(document.activeElement).toBe(jump);
  expect(toggle.disabled).toBe(false);
  toggle.click();
  expect(byId("panel").hidden).toBe(false);
});

test("a linked decision that fails to initialize leaves review disabled", async () => {
  const create = mount("?d=101");
  byId("critique").remove();
  await initGameReplayPage();
  currentViewer = create.mock.results[0].value;
  expect(document.getElementById("error").textContent).toContain("#review-critique");
  expect(byId("toggle").disabled).toBe(true);
  expect(byId("toggle").getAttribute("aria-expanded")).toBe("false");
  expect(byId("panel").hidden).toBe(true);
});

test("the panel is opt-in and the ordinary replay keeps its own navigation", async () => {
  const viewer = await open("?s=42");
  expect(byId("panel").hidden).toBe(true);
  expect(viewer.getCurrentIndex()).toBe(42);
  byId("toggle").click();
  expect(byId("panel").hidden).toBe(false);
  byId("toggle").click();
  expect(byId("panel").hidden).toBe(true);
  expect(new URL(location.href).searchParams.has("d")).toBe(false);
});

test("the picker, board matches and replay agree on plain prompt text", async () => {
  const replay = replayTemplate(readFileSync("dist/games/game_20260214_142305_g3/index.html", "utf8"));
  const data = replay.content.querySelector("#game-data");
  const game = JSON.parse(data.textContent);
  const untrusted = 'Power < 3 &lt;img src=x&gt; <img src=x onerror="alert(1)">';
  game.decisions[2].message = untrusted;
  data.textContent = JSON.stringify(game);
  await open("?d=3", replay);

  const prompt = "Mulligan down to 6 cards?";
  expect(byId("message").textContent).toBe(prompt);
  expect(byId("decision").selectedOptions[0].textContent).toContain(prompt);
  vote("questionable");
  expect(byId("decision").selectedOptions[0].textContent).toContain(prompt);
  byId("before").click();
  const messages = () => [...document.querySelectorAll(".decision-message")].map(el => el.textContent);
  expect(messages()).toContain(" — " + prompt);
  byId("current").click();
  const matches = [...byId("matches").querySelectorAll("button")];
  expect(matches.some(button => button.textContent.includes(prompt))).toBe(true);
  matches.find(button => button.textContent.startsWith("#2 ")).click();
  const literal = 'Power < 3 <img src=x> <img src=x onerror="alert(1)">';
  expect(byId("message").textContent).toBe(literal);
  byId("before").click();
  expect(messages()).toContain(" — " + literal);
  expect(document.querySelector("#review-panel img, .decision-message img")).toBeNull();
  expect(JSON.parse(document.getElementById("game-data").textContent).decisions[3].message).toContain("<font");
  expect(fetch).not.toHaveBeenCalled();
});

test("the selected action and its log label omit engine formatting", async () => {
  const replay = replayTemplate(readFileSync("dist/games/game_20260214_090914_g3/index.html", "utf8"));
  await open("?d=39", replay);
  const action = "Cast with Impending 5 alternative cost: {1}{B} (source: Overlord of the Balemurk [145])";
  expect(byId("chosen").textContent).toContain(action);
  const labels = [...document.querySelectorAll("#action-list .decision-action-text")].map(el => el.textContent);
  expect(labels).toContain(action);
  const game = JSON.parse(document.getElementById("game-data").textContent);
  expect(game.decisions[39].choices[0].description).toContain("<font");
});

test("the selected critique follows one verdict through edits, navigation and copying", async () => {
  const gameId = "game_20260210_074307";
  const replay = replayTemplate(readFileSync(`dist/games/${gameId}/index.html`, "utf8"));
  const viewer = await open("?d=29", replay);
  const board = viewer.getCurrentIndex();
  const game = JSON.parse(document.getElementById("game-data").textContent);
  const [first, second] = game.annotations.filter(a => a.decision_index === 29);
  const picker = byId("critique");
  const select = (input, value) => {
    input.value = String(value);
    input.dispatchEvent(new Event("change"));
  };
  const exportRows = () => {
    byId("export").click();
    return JSON.parse(byId("json").value)[gameId];
  };
  expect(byId("analysis").open).toBe(false);
  expect(byId("analysis-summary").textContent).toContain("1 of 2");
  expect(picker.options).toHaveLength(2);
  expect(byId("annotations").textContent).toContain(first.description);
  select(picker, 1);
  expect(byId("export").disabled).toBe(true);
  expect(viewer.getCurrentIndex()).toBe(board);
  expect(byId("analysis-summary").textContent).toContain("2 of 2");
  expect(byId("annotations").textContent).toContain(second.description);
  expect(byId("annotations").textContent).not.toContain(first.description);

  vote("questionable");
  byId("notes").value = "Keep this note";
  byId("notes").dispatchEvent(new Event("input"));
  select(byId("decision"), 30);
  expect(byId("critique-picker").hidden).toBe(true);
  expect(byId("analysis-summary").textContent).toBe("Existing analysis");
  const unannotated = game.decisions.find(d => !game.annotations.some(a => a.decision_index === d.index));
  select(byId("decision"), unannotated.index);
  expect(byId("analysis").hidden).toBe(true);
  expect(byId("annotations").textContent).toBe("");
  expect(picker.options).toHaveLength(0);
  select(byId("decision"), 29);
  expect(picker.value).toBe("1");
  vote("not_blunder");
  const write = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
  expect(exportRows()).toEqual([{
    decision_index: 29, verdict: "not_blunder", human_notes: "Keep this note",
    annotation_version: game.blunder_script_version,
    annotation_severity: second.severity, annotation_description: second.description,
  }]);
  byId("copy").click();
  await vi.waitFor(() => expect(byId("status").textContent).toBe("Copied"));
  expect(write).toHaveBeenCalledWith(byId("json").value);
  byId("dialog").close();
  select(picker, 0);
  expect(byId("status").textContent).toBe("Changed since last copy");
  expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(false);
  select(picker, 1);
  expect(byId("status").textContent).toBe("Copied");
  expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(true);
  select(picker, 0);
  expect(exportRows()).toMatchObject([{
    decision_index: 29, verdict: "not_blunder", human_notes: "Keep this note",
    annotation_severity: first.severity, annotation_description: first.description,
  }]);
  byId("dialog").close();
  byId("remove").click();
  expect(byId("export").disabled).toBe(true);
  expect(fetch).not.toHaveBeenCalled();
});

test("the Mox Diamond discard and the following Zenith cast keep their own boards and critiques", async () => {
  const gameId = "game_20260223_175632_g2";
  const replay = replayTemplate(readFileSync(`dist/games/${gameId}/index.html`, "utf8"));
  const viewer = await open("?d=10", replay);
  const { snapshots } = JSON.parse(document.getElementById("game-data").textContent);
  const board = () => snapshots[viewer.getCurrentIndex()];
  expect(board().seq).toBe(29);
  byId("before").click();
  expect(board()).toMatchObject({ seq: 25, turn: 2 });
  expect(byId("chosen").textContent).toContain("Green Sun's Zenith");
  vote("questionable");

  byId("decision").value = "9";
  byId("decision").dispatchEvent(new Event("change"));
  expect(board().seq).toBe(25);
  byId("before").click();
  expect(board().seq).toBe(20);
  expect(byId("chosen").textContent).toContain("Windswept Heath");
  const actions = [...document.querySelectorAll("#action-list .decision-action-text")].map(el => el.textContent);
  expect(actions).toContain("Windswept Heath");
  expect(actions).not.toContain("Attack with ");
  vote("not_blunder");
  byId("export").click();
  expect(JSON.parse(byId("json").value)[gameId]).toMatchObject([
    { decision_index: 9, verdict: "not_blunder", annotation_description: expect.stringContaining("Windswept Heath") },
    { decision_index: 10, verdict: "questionable", annotation_description: expect.stringContaining("Green Sun's Zenith") },
  ]);
});

test("the last decision shows the closing log without claiming another board was captured", async () => {
  const ending = replayTemplate(readFileSync("dist/games/game_20260211_221356/index.html", "utf8"));
  const viewer = await open("?d=299", ending);
  const log = () => [...document.querySelectorAll("#action-list > :not(.hidden)")].map(el => el.textContent);
  expect(viewer.getCurrentIndex()).toBe(104);
  expect(byId("before").textContent).toBe("Before · 105");
  expect(byId("after").hidden).toBe(true);
  expect(byId("no-after").hidden).toBe(false);
  const lines = log();
  const boundary = lines.indexOf("After the last recorded board");
  expect(boundary).toBeGreaterThan(0);
  const damage = line => line.includes("loses 3 life at combat from Orc Army Token");
  expect(lines.slice(boundary + 1).filter(damage)).toHaveLength(1);
  expect(lines.at(-1)).toContain("Gem3F Stoic wins the game!");

  byId("decision").value = "298";
  byId("decision").dispatchEvent(new Event("change"));
  expect(byId("after").hidden).toBe(false);
  expect(byId("no-after").hidden).toBe(true);
  byId("before").click();
  expect(viewer.getCurrentIndex()).toBe(103);
  const earlier = log();
  expect(earlier).not.toContain("After the last recorded board");
  expect(earlier.filter(damage)).toHaveLength(2);
  expect(earlier.some(line => line.includes("Gem3F Stoic wins the game!"))).toBe(false);
  byId("after").click();
  expect(log()).toEqual(lines);
});

test("a malformed decision link is rejected instead of targeting a different play", async () => {
  const viewer = await open("?d=101abc");
  expect(byId("location").textContent).toContain("missing");
  expect(byId("form").hidden).toBe(true);
  expect(byId("export").disabled).toBe(true);
  expect(viewer.getCurrentIndex()).toBe(0);
});

test.each([
  ["?d=101", 126],
  ["?d=101&s=123", 123],
  ["?s=126&d=101", 126],
  ["?d=101&s=0", 0],
  ["?d=101&s=42", 42],
])("review link %s opens directly at snapshot %i and stays there", async (query, index) => {
  const viewer = await open(query);
  expect(window.GameViewer.create.mock.calls[0][2].initialSnapshot).toBe(index);
  expect(viewer.getCurrentIndex()).toBe(index);
  expect(byId("decision").value).toBe("101");
  byId("toggle").click();
  byId("toggle").click();
  expect(viewer.getCurrentIndex()).toBe(index);
  expect(byId("decision").value).toBe("101");
  const params = new URLSearchParams(location.search);
  expect(params.get("d")).toBe("101");
  expect(params.get("s")).toBe(String(index));
});

test("stepping back to the first board keeps an explicit index in a review link", async () => {
  const viewer = await open("?d=101&s=1");
  document.getElementById("btn-prev").click();
  expect(viewer.getCurrentIndex()).toBe(0);
  expect(new URLSearchParams(location.search).get("s")).toBe("0");
  expect(byId("decision").value).toBe("101");
});

test("play navigation, notes, corrections and removal stay tied to decision numbers", async () => {
  const viewer = await open("?d=101");
  expect(viewer.getCurrentIndex()).toBe(126);
  expect(byId("decision").value).toBe("101");
  const game = JSON.parse(document.getElementById("game-data").textContent);
  byId("before").click();
  expect(viewer.getCurrentIndex()).toBe(game.decisions[101].snapshot_index);
  expect(new URL(location.href).searchParams.get("s")).toBe("123");
  byId("after").click();
  expect(viewer.getCurrentIndex()).toBe(126);
  expect(new URL(location.href).searchParams.get("s")).toBe("126");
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
