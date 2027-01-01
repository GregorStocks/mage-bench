import "./game-renderer.js";
import "./game-viewer.js";
import { replayStart } from "../utils/review-decisions.ts";
import { getRequiredElement } from "./spectator-runtime.js";

function scriptData(id) {
  return JSON.parse(getRequiredElement(document, "#" + id).textContent);
}

async function readGame(source) {
  if (source === "inline") return scriptData("game-data");
  if (!source?.gzip || document.getElementById("game-data")) {
    throw new Error("Expected exactly one replay data source.");
  }

  const response = await fetch(source.gzip);
  if (!response.ok || !response.body || response.headers.get("content-type")?.includes("text/html")) {
    throw new Error("Cannot load replay asset " + source.gzip + " (HTTP " + response.status + ").");
  }
  const json = response.body.pipeThrough(new DecompressionStream("gzip"));
  return new Response(json).json();
}

export async function initGameReplayPage(options) {
  const visualizer = options && options.root ? options.root : document.getElementById("visualizer");
  if (!visualizer) {
    return;
  }

  const errorEl = getRequiredElement(visualizer, "#error");
  const viewerContainer = getRequiredElement(visualizer, "#viewer-container");
  try {
    const { pending, gameId, source, scripted } = scriptData("game-replay-config");

    const gameViewer = window.GameViewer;
    if (!gameViewer) throw new Error("game-viewer.js did not initialize window.GameViewer");

    const game = await readGame(source);
    if (game.id !== gameId) throw new Error("Replay data does not match " + gameId + ".");
    if (!game.snapshots?.length) throw new Error("No snapshots in game data.");

    const runningCostBySnapshot = scripted ? null : scriptData("running-costs");
    if (!scripted && (!Array.isArray(runningCostBySnapshot) || runningCostBySnapshot.length !== game.snapshots.length)) {
      throw new Error("Replay costs do not match the number of snapshots.");
    }

    const params = new URLSearchParams(window.location.search);
    const canReview = !scripted && game.decisions?.length > 0;
    const { initialSnapshot, linkedDecision } = replayStart(game, params.get("s"), canReview ? params.get("d") : null);

    const viewer = gameViewer.create(viewerContainer, game, {
      initialSnapshot,
      runningCostBySnapshot,
      onSnapshotChange: function (index) {
        const url = new URL(window.location);
        if (index === 0 && !url.searchParams.has("d")) {
          url.searchParams.delete("s");
        } else {
          url.searchParams.set("s", index);
        }
        history.replaceState(null, "", url);
      },
    });

    // Focus the board now. The user may be editing a control when the panel finishes loading.
    viewerContainer.focus({ preventScroll: true });

    if (canReview) {
      if (!Array.isArray(pending)) throw new Error("Missing review queue for " + gameId);
      const { attachReviewPanel } = await import("./audit-panel.ts");
      attachReviewPanel(visualizer, game, viewer, pending, gameViewer.chosenDisplayText, linkedDecision);
    }
  } catch (err) {
    errorEl.textContent = err.message;
    errorEl.classList.remove("hidden");
  }
}
