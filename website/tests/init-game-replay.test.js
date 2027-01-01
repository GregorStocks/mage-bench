import { gzipSync } from "node:zlib";
import { afterEach, describe, expect, it, vi } from "vitest";
import { initGameReplayPage } from "../src/scripts/init-game-replay.js";
import { replayJson } from "../src/utils/replay-data.ts";

const game = { id: "duel", actions: [{}], llm_events: [{}], snapshots: [{ seq: 1 }, { seq: 4 }] };
const costs = [{ Alice: 0 }, { Alice: 0.25 }];
const asset = { gzip: "/replay-data/one.bin" };

function page(source, scripted = false) {
  const create = vi.spyOn(window.GameViewer, "create").mockReturnValue({});
  const config = { gameId: game.id, source, pending: [], scripted };
  document.body.innerHTML = `
    <div id="visualizer"><div class="hidden" id="error"></div><div id="viewer-container"></div></div>
    <script type="application/json" id="game-replay-config">${JSON.stringify(config)}</script>
    ${scripted ? "" : `<script type="application/json" id="running-costs">${JSON.stringify(costs)}</script>`}
  `;
  return create;
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  document.body.innerHTML = "";
  history.replaceState(null, "", "/");
});

describe("replay data sources", () => {
  it("loads the declared gzip asset and respects the snapshot link and running costs", async () => {
    const create = page(asset);
    const fetch = vi.fn().mockResolvedValue(new Response(gzipSync(replayJson(game))));
    vi.stubGlobal("fetch", fetch);
    history.replaceState(null, "", "/games/exhibition/?s=1");
    await initGameReplayPage();

    expect(fetch).toHaveBeenCalledExactlyOnceWith(asset.gzip);
    expect(document.getElementById("error").textContent).toBe("");
    const [, data, options] = create.mock.calls[0];
    expect(data).toEqual({ ...game, actions: [], llm_events: [] });
    expect(options).toMatchObject({ initialSnapshot: 1, runningCostBySnapshot: costs });
  });

  it.each(["", "-1", "2", "1abc", "1.5"])("rejects an invalid snapshot link s=%s without showing a different board", async (raw) => {
    const create = page("inline");
    const json = replayJson(game);
    document.body.insertAdjacentHTML("beforeend", `<script type="application/json" id="game-data">${json}</script>`);
    history.replaceState(null, "", "/games/duel/?s=" + raw);
    await initGameReplayPage();
    expect(create).not.toHaveBeenCalled();
    expect(document.getElementById("error").textContent).toContain("Invalid snapshot");
  });

  it("keeps the scripted inline board safe and free of prices and requests", async () => {
    const create = page("inline", true);
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    const json = replayJson({ ...game, note: "</script><bad>" });
    expect(json).not.toContain("<");
    document.body.insertAdjacentHTML("beforeend", `<script type="application/json" id="game-data">${json}</script>`);
    await initGameReplayPage();
    expect(fetch).not.toHaveBeenCalled();
    const [, data, options] = create.mock.calls[0];
    expect(data.note).toBe("</script><bad>");
    expect(options.runningCostBySnapshot).toBeNull();
  });

  it.each([
    [200, "text/html"],
    [404, "application/octet-stream"],
  ])("reports an invalid asset response (%i, %s) without probing other filenames", async (status, type) => {
    const create = page(asset);
    const fetch = vi.fn().mockResolvedValue(new Response("missing", { status, headers: { "Content-Type": type } }));
    vi.stubGlobal("fetch", fetch);
    await initGameReplayPage();
    expect(fetch).toHaveBeenCalledExactlyOnceWith(asset.gzip);
    expect(create).not.toHaveBeenCalled();
    expect(document.getElementById("error").textContent).toContain(asset.gzip);
    expect(document.getElementById("error").classList.contains("hidden")).toBe(false);
  });

  it.each([
    [{ ...game, id: "another" }, "does not match duel"],
    [{ ...game, snapshots: [{ seq: 1 }] }, "costs do not match"],
  ])("does not initialize the viewer with mismatched data", async (data, message) => {
    const create = page(asset);
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(gzipSync(replayJson(data)))));
    await initGameReplayPage();
    expect(create).not.toHaveBeenCalled();
    expect(document.getElementById("error").textContent).toContain(message);
  });

  it("rejects a missing inline board before contacting the server", async () => {
    const create = page("inline");
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    await initGameReplayPage();
    expect(fetch).not.toHaveBeenCalled();
    expect(create).not.toHaveBeenCalled();
    expect(document.getElementById("error").textContent).toContain("#game-data");
  });
});
