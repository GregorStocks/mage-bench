/**
 * game-viewer.js — reusable game viewer widget.
 *
 * Creates a full game viewer (transport controls, board with diffs,
 * action log with unified timeline) inside any container element.
 *
 * In the browser this attaches to window.GameViewer.
 * In Node/Vitest it is importable as a module.
 */
import { cpuLabel, harnessLabel } from "./agent-trace.js";
import { chosenDisplayText, plainDecisionText } from "./game-log-helpers.ts";
import { phaseBarLabel, replayTurns } from "../utils/game-turns.ts";
import { prerenderTimeline } from "../utils/prerender-timeline.ts";
import { formatKeyForDeckType } from "../utils/competitors.ts";

(function (root) {
  "use strict";

  var R = (typeof root !== "undefined" && root !== null) ? root.GameRenderer : null;
  if (!R && typeof require !== "undefined") {
    try { R = require("./game-renderer.js"); } catch { /* ok in test */ }
  }

  // ── DOM construction ──

  /** Hydrate an already-prerendered viewer skeleton (built at SSR time). */
  function hydrateDOM(container) {
    return {
      // Transport
      btnPrev: container.querySelector("#btn-prev"),
      btnNext: container.querySelector("#btn-next"),
      btnAuto: container.querySelector("#btn-auto"),
      slider: container.querySelector("#slider"),
      snapshotJump: container.querySelector("#snapshot-jump"),
      snapTotal: container.querySelector(".snap-total"),
      // Display
      playersGrid: container.querySelector("#players-grid"),
      stackSection: container.querySelector("#stack-section"),
      stackCards: container.querySelector("#stack-cards"),
      actionList: container.querySelector("#action-list"),
      gameLeft: container.querySelector("#game-left"),
      // Preview
      previewEls: {
        container: container.querySelector("#card-preview"),
        image: container.querySelector("#preview-image"),
        name: container.querySelector("#preview-name"),
        cost: container.querySelector("#preview-cost"),
        type: container.querySelector("#preview-type"),
        stats: container.querySelector("#preview-stats"),
        rules: container.querySelector("#preview-rules"),
      },
      // Filters
      filterLlmEl: container.querySelector("#filter-llm"),
      filterGameEl: container.querySelector("#filter-game"),
      filterChatEl: container.querySelector("#filter-chat"),
      filterAnnotationsEl: container.querySelector("#filter-annotations"),
      sliderContainer: container.querySelector("#slider-container"),
    };
  }

  function buildDOM(container) {
    container.innerHTML = "";

    var html = [
      '<div id="transport" class="surface-card">',
      '  <div class="transport-buttons">',
      '    <button id="btn-prev" title="Previous (Left arrow)">&lt;</button>',
      '    <button id="btn-auto" title="Auto-play">Play</button>',
      '    <button id="btn-next" title="Next (Right arrow)">&gt;</button>',
      '  </div>',
      '  <div id="slider-container">',
      '    <input type="range" id="slider" min="0" max="0" value="0" />',
      '  </div>',
      '  <div class="snapshot-position">',
      '    <input type="number" id="snapshot-jump" min="1" max="1" value="1" title="Jump to snapshot #" />',
      '    <span class="snap-divider">/</span>',
      '    <span class="snap-total">1</span>',
      '  </div>',
      '</div>',
      '<div id="game-content">',
      '  <div id="game-left">',
      '    <div id="stack-section">',
      '      <div class="section-title">Stack</div>',
      '      <div id="stack-cards" class="cards-row"></div>',
      '    </div>',
      '    <div id="players-grid"></div>',
      '  </div>',
      '  <div id="game-right">',
      '    <div id="action-log" class="surface-card">',
      '      <div class="action-log-header">',
      '        <span class="section-title">Game Log</span>',
      '        <div class="log-filters">',
      '          <label class="filter-checkbox hidden"><input type="checkbox" id="filter-llm" checked /> LLM</label>',
      '          <label class="filter-checkbox hidden"><input type="checkbox" id="filter-game" checked /> Game</label>',
      '          <label class="filter-checkbox hidden"><input type="checkbox" id="filter-chat" checked /> Chat</label>',
      '          <label class="filter-checkbox hidden"><input type="checkbox" id="filter-annotations" checked /> Blunders</label>',
      '        </div>',
      '      </div>',
      '      <div id="action-list"></div>',
      '    </div>',
      '  </div>',
      '</div>',
      '<div id="card-preview" class="hidden">',
      '  <img id="preview-image" alt="" />',
      '  <div class="card-meta">',
      '    <div class="card-name-row">',
      '      <div id="preview-name" class="card-name"></div>',
      '      <div id="preview-cost" class="card-cost"></div>',
      '    </div>',
      '    <div id="preview-type" class="card-type"></div>',
      '    <pre id="preview-rules" class="card-rules"></pre>',
      '    <div id="preview-stats" class="card-stats"></div>',
      '  </div>',
      '</div>',
    ].join("\n");

    container.innerHTML = html;

    return {
      // Transport
      btnPrev: container.querySelector("#btn-prev"),
      btnNext: container.querySelector("#btn-next"),
      btnAuto: container.querySelector("#btn-auto"),
      slider: container.querySelector("#slider"),
      snapshotJump: container.querySelector("#snapshot-jump"),
      snapTotal: container.querySelector(".snap-total"),
      // Display
      playersGrid: container.querySelector("#players-grid"),
      stackSection: container.querySelector("#stack-section"),
      stackCards: container.querySelector("#stack-cards"),
      actionList: container.querySelector("#action-list"),
      gameLeft: container.querySelector("#game-left"),
      // Preview
      previewEls: {
        container: container.querySelector("#card-preview"),
        image: container.querySelector("#preview-image"),
        name: container.querySelector("#preview-name"),
        cost: container.querySelector("#preview-cost"),
        type: container.querySelector("#preview-type"),
        stats: container.querySelector("#preview-stats"),
        rules: container.querySelector("#preview-rules"),
      },
      // Filters
      filterLlmEl: container.querySelector("#filter-llm"),
      filterGameEl: container.querySelector("#filter-game"),
      filterChatEl: container.querySelector("#filter-chat"),
      filterAnnotationsEl: container.querySelector("#filter-annotations"),
      sliderContainer: container.querySelector("#slider-container"),
    };
  }

  // ── Viewer creation ──

  function create(container, game, options) {
    options = options || {};
    var initialSnapshot = options.initialSnapshot || 0;
    var onSnapshotChange = options.onSnapshotChange || null;

    // Detect prerendered DOM (built at SSR time) vs fresh construction
    var prerendered = container.querySelector("#action-list[data-prerendered]") != null;
    var dom = prerendered ? hydrateDOM(container) : buildDOM(container);

    // State
    var currentIndex = 0;
    var autoPlayInterval = null;
    var logHeightTimer = null;
    var playerColorMap = {};
    var playerMeta = {};
    var isCommander = formatKeyForDeckType(game.deck_type) === "commander";
    var filterLlm = true;
    var filterGame = true;
    var filterChat = true;
    var filterAnnotations = true;

    // The static page ships the escaped rows. A data-only embed builds
    // the same rows once, before the first render.
    var prepared = prerendered ? null : prerenderTimeline(game);
    if (prepared) dom.actionList.innerHTML = prepared.entries.join("");
    var logEntries = Array.from(dom.actionList.children, function (el) {
      return { el, kind: el.dataset.kind, firstSnap: Number(el.dataset.firstSnap) };
    });

    function syncLogHeight() {
      var headerHeight = dom.actionList.parentElement.offsetHeight - dom.actionList.offsetHeight;
      var targetHeight = Math.max(400, dom.gameLeft.offsetHeight - headerHeight);
      dom.actionList.style.maxHeight = targetHeight + "px";
      dom.actionList.style.minHeight = targetHeight + "px";
    }

    function updateLogVisibility(index) {
      if (!prerendered) dom.actionList.replaceChildren();
      for (var { el, kind, firstSnap } of logEntries) {
        var visible = firstSnap <= index;
        if (kind === "llm" && !filterLlm) visible = false;
        if (kind === "chat" && !filterChat) visible = false;
        if (kind === "annotation" && !filterAnnotations) visible = false;
        if ((kind === "game" || kind === "turn-sep" || kind === "phase-sep") && !filterGame) visible = false;

        if (prerendered) el.classList.toggle("hidden", !visible);
        else if (visible) {
          el.classList.remove("hidden");
          dom.actionList.appendChild(el);
        }
        if (kind === "game") el.style.color = firstSnap === index ? "#e0e0f0" : "";
      }
    }

    function renderAnnotationMarkers(annotations, totalSnapshots) {
      var existing = dom.sliderContainer.querySelector(".annotation-markers");
      if (existing) existing.remove();

      if (!annotations || annotations.length === 0) return;

      var markers = document.createElement("div");
      markers.className = "annotation-markers";
      annotations.forEach(function (ann, annIdx) {
        var dot = document.createElement("div");
        dot.className = "annotation-marker severity-" + ann.severity;
        var decisionSnapIdx = annotationDecisionSnap[annIdx];
        var pct = totalSnapshots > 1 ? (decisionSnapIdx / (totalSnapshots - 1)) * 100 : 50;
        dot.style.left = pct + "%";
        dot.title = ann.player + " (" + ann.severity + "): " + ann.description.substring(0, 80);
        dot.addEventListener("click", function () { goTo(decisionSnapIdx); });
        markers.appendChild(dot);
      });
      dom.sliderContainer.appendChild(markers);
    }

    function renderTurnMarkers(turnStarts, totalSnapshots) {
      var existing = dom.sliderContainer.querySelector(".turn-markers");
      if (existing) existing.remove();

      if (!turnStarts || turnStarts.length <= 1 || totalSnapshots <= 1) return;

      var container = document.createElement("div");
      container.className = "turn-markers";
      // Skip the first turn (index 0) — no need for a marker at the very start
      for (var i = 1; i < turnStarts.length; i++) {
        var tick = document.createElement("div");
        tick.className = "turn-marker";
        var pct = (turnStarts[i] / (totalSnapshots - 1)) * 100;
        tick.style.left = pct + "%";
        container.appendChild(tick);
      }
      dom.sliderContainer.appendChild(container);
    }

    // ── Core rendering ──

    function renderSnapshot(index) {
      var snap = game.snapshots[index];
      if (!snap) return;

      // Compute diff against previous snapshot
      var prevSnap = index > 0 ? game.snapshots[index - 1] : null;
      var diffs = R.computeDiff(prevSnap, snap);

      if (costsBySnapshot) {
        Object.keys(playerMeta).forEach(function (name) {
          var meta = playerMeta[name];
          if (!meta.cpu && !meta.subscription) meta.totalCostUsd = costsBySnapshot[index][name];
        });
      }

      // Players
      R.renderPlayers(dom.playersGrid, snap.players, {
        cardImages: game.card_images,
        playerColorMap: playerColorMap,
        playerMeta: playerMeta,
        diffs: diffs,
        previewEls: dom.previewEls,
        priorityPlayerName: snap.priority_player,
        isCommander: isCommander,
      });

      // Phase bar between player battlefields
      if (dom.playersGrid.children.length >= 2) {
        var insertIdx = dom.playersGrid.children.length <= 2 ? 1 : 2;
        var phaseBar = document.createElement("div");
        phaseBar.id = "phase-bar";
        phaseBar.textContent = phaseBarLabel(snap, playerTurnNumbers[index]);
        dom.playersGrid.insertBefore(phaseBar, dom.playersGrid.children[insertIdx]);
      }

      // Stack
      R.renderStack(dom.stackSection, dom.stackCards, snap.stack, game.card_images, dom.previewEls);

      // Keep the decision formatters out of the live viewer's bundle.
      R.renderDecisions(
        dom.actionList.parentElement, snapshotDecisionMap[index] || [], playerColorMap,
        renderDecisionTrace, plainDecisionText,
      );

      // Target arrows from stack items to their targets
      R.drawTargetArrows(dom.gameLeft);

      updateLogVisibility(index);

      if (logHeightTimer === null) {
        logHeightTimer = setTimeout(function () {
          logHeightTimer = null;
          syncLogHeight();
          dom.actionList.scrollTop = dom.actionList.scrollHeight;
        }, 50);
      }

      // Update transport
      dom.slider.value = String(index);
      dom.snapshotJump.value = String(index + 1);
      dom.snapTotal.textContent = String(game.snapshots.length);
    }

    // ── Navigation ──

    function goTo(index) {
      currentIndex = Math.max(0, Math.min(index, game.snapshots.length - 1));
      renderSnapshot(currentIndex);
      if (onSnapshotChange) onSnapshotChange(currentIndex);
    }

    function toggleAutoPlay() {
      if (autoPlayInterval) {
        clearInterval(autoPlayInterval);
        autoPlayInterval = null;
        dom.btnAuto.textContent = "Play";
        dom.btnAuto.classList.remove("active");
      } else {
        dom.btnAuto.textContent = "Pause";
        dom.btnAuto.classList.add("active");
        autoPlayInterval = setInterval(function () {
          if (currentIndex >= game.snapshots.length - 1) {
            toggleAutoPlay();
            return;
          }
          goTo(currentIndex + 1);
        }, 500);
      }
    }

    // ── Initialise game data ──

    // Preload baked Scryfall card data (v3 exports) into renderer cache
    if (R.preloadCardData) R.preloadCardData(game.card_data);

    var costsBySnapshot = prepared && prepared.hasLlm
      ? prepared.runningCostBySnapshot
      : options.runningCostBySnapshot;

    // Build player color map and meta
    (game.players || []).forEach(function (p, i) {
      playerColorMap[p.name] = i % 4;
      if (p.type === "cpu") {
        playerMeta[p.name] = { cpu: cpuLabel(p.harness), version: p.harness.version };
      } else if (p.model || p.total_cost_usd != null) {
        playerMeta[p.name] = {
          model: p.model,
          harness: p.harness && harnessLabel(p.harness),
          effort: p.reasoning_effort,
          subscription: p.inference?.billing === "subscription",
        };
      }
    });

    if (prepared) {
      prepared.traceCoverage.forEach(function (line) {
        var coverage = document.createElement("div");
        coverage.className = "trace-coverage";
        coverage.textContent = line;
        dom.actionList.before(coverage);
      });
      if (prepared.hasLlm) dom.filterLlmEl.parentElement.classList.remove("hidden");
      if (prepared.hasChat) dom.filterChatEl.parentElement.classList.remove("hidden");
      if (prepared.hasAnnotations) dom.filterAnnotationsEl.parentElement.classList.remove("hidden");
    }
    dom.filterGameEl.parentElement.classList.remove("hidden");

    var turns = replayTurns(game.snapshots);
    var turnStartIndices = turns.starts;
    var playerTurnNumbers = turns.numbers;

    // Build snapshot -> decisions map
    var snapshotDecisionMap = {};
    (game.decisions || []).forEach(function (d) {
      var si = d.snapshot_index;
      if (!snapshotDecisionMap[si]) snapshotDecisionMap[si] = [];
      snapshotDecisionMap[si].push(d);
    });

    // Build sorted list of unique decision snapshot indices for {/} navigation
    var decisionSnapshotIndices = Object.keys(snapshotDecisionMap)
      .map(Number)
      .sort(function (a, b) { return a - b; });

    // Reuse the escaped fragments without embedding a second copy of
    // the trace or the raw tool results in static pages.
    var traceByIndex = new Map();
    dom.actionList.querySelectorAll("[data-agent-event]").forEach(function (el) {
      traceByIndex.set(Number(el.dataset.agentEvent), el);
    });

    function renderDecisionTrace(decision) {
      var details = document.createElement("details");
      details.className = "decision-trace";
      var summary = document.createElement("summary");
      summary.textContent = "Agent trace";
      details.appendChild(summary);
      decision.llm_event_indices.forEach(function (i) {
        var entry = traceByIndex.get(i);
        if (entry) details.appendChild(entry.cloneNode(true));
      });
      if (details.childElementCount > 1) {
        details.addEventListener("toggle", syncLogHeight, true);
        return details;
      }
      return null;
    }

    var annotationDecisionSnap = (game.annotations || []).map(function (ann) {
      return game.decisions[ann.decision_index].snapshot_index;
    });

    // Set up transport
    dom.slider.max = String(game.snapshots.length - 1);
    dom.snapshotJump.max = String(game.snapshots.length);

    // ── Event listeners ──

    dom.filterLlmEl.addEventListener("change", function () {
      filterLlm = dom.filterLlmEl.checked;
      renderSnapshot(currentIndex);
    });
    dom.filterGameEl.addEventListener("change", function () {
      filterGame = dom.filterGameEl.checked;
      renderSnapshot(currentIndex);
    });
    dom.filterChatEl.addEventListener("change", function () {
      filterChat = dom.filterChatEl.checked;
      renderSnapshot(currentIndex);
    });
    dom.filterAnnotationsEl.addEventListener("change", function () {
      filterAnnotations = dom.filterAnnotationsEl.checked;
      renderSnapshot(currentIndex);
    });

    dom.snapshotJump.addEventListener("change", function () {
      var val = Number(dom.snapshotJump.value);
      if (val >= 1 && val <= game.snapshots.length) {
        goTo(val - 1);
      }
    });
    dom.snapshotJump.addEventListener("keydown", function (e) {
      if (e.key === "Enter") {
        e.preventDefault();
        dom.snapshotJump.blur();
        var val = Number(dom.snapshotJump.value);
        if (val >= 1 && val <= game.snapshots.length) {
          goTo(val - 1);
        }
      }
    });

    dom.btnPrev.addEventListener("click", function () { goTo(currentIndex - 1); });
    dom.btnNext.addEventListener("click", function () { goTo(currentIndex + 1); });
    dom.btnAuto.addEventListener("click", toggleAutoPlay);
    dom.slider.addEventListener("input", function () { goTo(Number(dom.slider.value)); });

    // Keyboard shortcuts — bound on container so they don't conflict with other UI
    container.setAttribute("tabindex", "0");
    container.style.outline = "none";
    function handleShortcut(e) {
      if (e.key === "ArrowRight") { e.preventDefault(); goTo(currentIndex + 1); }
      if (e.key === "ArrowLeft") { e.preventDefault(); goTo(currentIndex - 1); }
      if (e.key === "Home") { e.preventDefault(); goTo(0); }
      if (e.key === "End") { e.preventDefault(); goTo(game.snapshots.length - 1); }
      if (e.key === " ") { e.preventDefault(); toggleAutoPlay(); }
      if (e.key === "Escape") { R.hidePreview(dom.previewEls); }
      if (e.key === "[") {
        e.preventDefault();
        for (let i = turnStartIndices.length - 1; i >= 0; i--) {
          if (turnStartIndices[i] < currentIndex) { goTo(turnStartIndices[i]); break; }
        }
      }
      if (e.key === "]") {
        e.preventDefault();
        for (let i = 0; i < turnStartIndices.length; i++) {
          if (turnStartIndices[i] > currentIndex) { goTo(turnStartIndices[i]); break; }
        }
      }
      if (e.key === "{") {
        e.preventDefault();
        for (let i = decisionSnapshotIndices.length - 1; i >= 0; i--) {
          if (decisionSnapshotIndices[i] < currentIndex) { goTo(decisionSnapshotIndices[i]); break; }
        }
      }
      if (e.key === "}") {
        e.preventDefault();
        for (let i = 0; i < decisionSnapshotIndices.length; i++) {
          if (decisionSnapshotIndices[i] > currentIndex) { goTo(decisionSnapshotIndices[i]); break; }
        }
      }
    }

    // Render turn boundary markers and annotation markers on slider
    renderTurnMarkers(turnStartIndices, game.snapshots.length);
    renderAnnotationMarkers(game.annotations, game.snapshots.length);

    // Render initial snapshot
    goTo(initialSnapshot);

    // Only bind listeners outside the viewer subtree after the first render
    // succeeds. They outlive the board elements unless destroy() removes them.
    var listeners = new AbortController();
    var listenerOptions = { signal: listeners.signal };

    container.addEventListener("keydown", handleShortcut, listenerOptions);
    R.setupMousePreview(dom.previewEls.container, listenerOptions);
    root.addEventListener("resize", syncLogHeight, listenerOptions);
    root.addEventListener("blur", function () { R.hidePreview(dom.previewEls); }, listenerOptions);

    // ── Cleanup ──

    function destroy() {
      if (autoPlayInterval) {
        clearInterval(autoPlayInterval);
        autoPlayInterval = null;
      }
      clearTimeout(logHeightTimer);
      listeners.abort();
      container.innerHTML = "";
    }

    // ── Public API ──

    return {
      goTo: goTo,
      getCurrentIndex: function () { return currentIndex; },
      getSnapshotCount: function () { return game.snapshots.length; },
      getPlayerColorMap: function () { return playerColorMap; },
      destroy: destroy,
    };
  }

  // ── Exports ──

  var GameViewer = {
    create: create,
    chosenDisplayText: chosenDisplayText,
  };

  if (typeof root !== "undefined" && root !== null) {
    root.GameViewer = GameViewer;
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = GameViewer;
  }

})(typeof window !== "undefined" ? window : typeof globalThis !== "undefined" ? globalThis : this);
