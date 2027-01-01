import "./game-renderer.js";
import "./game-viewer.js";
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
    const startSnap = params.get("s");
    let initialSnapshot = 0;
    if (startSnap !== null) {
      const snapNum = parseInt(startSnap, 10);
      if (!isNaN(snapNum) && snapNum >= 0 && snapNum < game.snapshots.length) {
        initialSnapshot = snapNum;
      }
    }

    const viewer = gameViewer.create(viewerContainer, game, {
      initialSnapshot: initialSnapshot,
      runningCostBySnapshot,
      onSnapshotChange: function (index) {
        const url = new URL(window.location);
        if (index === 0) {
          url.searchParams.delete("s");
        } else {
          url.searchParams.set("s", index);
        }
        history.replaceState(null, "", url);
      },
    });

    if (!scripted && game.decisions?.length) {
      if (!Array.isArray(pending)) throw new Error("Missing review queue for " + gameId);
      const { attachReviewPanel } = await import("./audit-panel.ts");
      attachReviewPanel(visualizer, game, viewer, pending, gameViewer.chosenDisplayText);
    }

    viewerContainer.focus({ preventScroll: true });
  } catch (err) {
    errorEl.textContent = err.message;
    errorEl.classList.remove("hidden");
  }
}
