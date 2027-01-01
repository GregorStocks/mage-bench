import {
  buildPlayerColorMap,
  getGameRenderer,
  getPreviewElements,
  getRequiredElement,
  parseJsonAttribute,
  setupPreviewLifecycle,
} from "./spectator-runtime.js";
import { formatTurnLabel, phaseBarLabel } from "../utils/game-turns.ts";
import { renderTimeline } from "../utils/prerender-timeline.ts";
import { formatKeyForDeckType } from "../utils/competitors.ts";

export function initGoldenViewerPage(options) {
  var visualizer = options && options.root ? options.root : document.getElementById("visualizer");
  if (!visualizer) {
    return;
  }

  var renderer = getGameRenderer();
  var game = parseJsonAttribute(visualizer, "data-game", "Missing data-game");
  var fixture = parseJsonAttribute(visualizer, "data-fixture", "Missing data-fixture");

  if (!game.snapshots || game.snapshots.length === 0) {
    visualizer.innerHTML = '<div style="text-align:center;padding:4rem;color:#e94560">No snapshots in export.</div>';
    return;
  }

  var btnStart = getRequiredElement(visualizer, "#btn-start");
  var btnPrev = getRequiredElement(visualizer, "#btn-prev");
  var btnNext = getRequiredElement(visualizer, "#btn-next");
  var btnEnd = getRequiredElement(visualizer, "#btn-end");
  var btnAuto = getRequiredElement(visualizer, "#btn-auto");
  var slider = getRequiredElement(visualizer, "#slider");
  var counterEl = getRequiredElement(visualizer, "#snapshot-counter");
  var snapshotJump = getRequiredElement(visualizer, "#snapshot-jump");
  var playersGrid = getRequiredElement(visualizer, "#players-grid");
  var stackSection = getRequiredElement(visualizer, "#stack-section");
  var stackCards = getRequiredElement(visualizer, "#stack-cards");
  var actionList = getRequiredElement(visualizer, "#action-list");
  var turnSelect = getRequiredElement(visualizer, "#turn-select");
  var btnPrevTurn = getRequiredElement(visualizer, "#btn-prev-turn");
  var btnNextTurn = getRequiredElement(visualizer, "#btn-next-turn");
  var previewEls = getPreviewElements(visualizer);
  var mcpJsonBlock = getRequiredElement(visualizer, "#mcp-json-block");

  if (fixture.mcp_game_state) {
    mcpJsonBlock.textContent = JSON.stringify(fixture.mcp_game_state, null, 2);
  } else {
    mcpJsonBlock.textContent = "(no prompt fixture found)";
  }

  var currentIndex = 0;
  var autoPlayInterval = null;
  var playerColorMap = buildPlayerColorMap(game.players);
  var playerMeta = {};
  var timeline = renderTimeline(game, "diagnostic");
  var turnStartIndices = timeline.turns.starts;
  var playerTurnNumbers = timeline.turns.numbers;
  var showLlm = true;
  var isCommander = formatKeyForDeckType(game.deck_type) === "commander";
  var filterPlayer = "";
  var filterEventType = "";

  (game.players || []).forEach(function (player) {
    if (player.model || player.total_cost_usd != null) {
      playerMeta[player.name] = { model: player.model, total_cost_usd: 0 };
    }
  });

  var hasLlm = game.llm_events && game.llm_events.length > 0;
  var hasChat = timeline.hasChat;

  var llmToggleLabel = getRequiredElement(visualizer, "#llm-toggle-label");
  var llmToggle = getRequiredElement(visualizer, "#llm-toggle");
  if (hasLlm) {
    llmToggleLabel.classList.remove("hidden");
  }

  var eventTypeFilter = getRequiredElement(visualizer, "#event-type-filter");
  if (hasLlm || hasChat) {
    eventTypeFilter.classList.remove("hidden");
  }

  llmToggle.addEventListener("change", function () {
    showLlm = llmToggle.checked;
    renderSnapshot(currentIndex);
  });

  var playerFilter = getRequiredElement(visualizer, "#player-filter");
  playerFilter.addEventListener("change", function () {
    filterPlayer = playerFilter.value;
    renderSnapshot(currentIndex);
  });

  eventTypeFilter.addEventListener("change", function () {
    filterEventType = eventTypeFilter.value;
    renderSnapshot(currentIndex);
  });

  if (game.players && game.players.length > 1) {
    game.players.forEach(function (player) {
      var option = document.createElement("option");
      option.value = player.name;
      option.textContent = player.name;
      playerFilter.appendChild(option);
    });
    playerFilter.classList.remove("hidden");
  }

  turnStartIndices.forEach(function (index) {
    var option = document.createElement("option");
    option.value = String(index);
    option.textContent = formatTurnLabel(playerTurnNumbers[index], game.snapshots[index].active_player);
    turnSelect.appendChild(option);
  });

  function formatTimestamp(ts) {
    if (!ts) {
      return null;
    }
    var match = ts.match(/T(\d{2}:\d{2}:\d{2})(\.\d+)?/);
    if (!match) {
      return null;
    }
    return { display: match[1], full: match[1] + (match[2] || "") };
  }

  function makeTimestampEl(ts) {
    var parsed = formatTimestamp(ts);
    if (!parsed) {
      return null;
    }
    var span = document.createElement("span");
    span.className = "entry-ts";
    span.textContent = parsed.display;
    span.title = parsed.full;
    return span;
  }

  var template = document.createElement("template");
  template.innerHTML = timeline.rows.map(row => row.html).join("");
  var logRows = timeline.rows.map(function ({ entry }, index) {
    var el = template.content.children[index];
    var timestamp = makeTimestampEl(entry.ts);
    if (timestamp) el.prepend(timestamp);
    return { entry, el };
  });

  function matchesPlayer(entry) {
    if (!filterPlayer) return true;
    switch (entry.kind) {
      case "game": return entry.data.message.includes(filterPlayer);
      case "chat": return entry.data.from === filterPlayer;
      case "annotation":
      case "llm": return entry.data.player === filterPlayer;
      case "result": return entry.player === filterPlayer;
      case "after-board":
      case "turn-sep":
      case "phase-sep": return true;
    }
  }

  function renderSnapshot(index) {
    var snapshot = game.snapshots[index];
    if (!snapshot) {
      return;
    }

    var previousSnapshot = index > 0 ? game.snapshots[index - 1] : null;
    var diffs = renderer.computeDiff(previousSnapshot, snapshot);

    renderer.renderPlayers(playersGrid, snapshot.players, {
      cardImages: game.card_images,
      playerColorMap: playerColorMap,
      playerMeta: playerMeta,
      diffs: diffs,
      previewEls: previewEls,
      priorityPlayerName: snapshot.priority_player,
      isCommander: isCommander,
    });

    if (playersGrid.children.length >= 2) {
      var insertIdx = playersGrid.children.length <= 2 ? 1 : 2;
      var phaseBar = document.createElement("div");
      phaseBar.id = "phase-bar";
      phaseBar.textContent = phaseBarLabel(snapshot, playerTurnNumbers[index]);
      playersGrid.insertBefore(phaseBar, playersGrid.children[insertIdx]);
    }

    renderer.renderStack(stackSection, stackCards, snapshot.stack, game.card_images, previewEls);

    actionList.replaceChildren();
    for (var { entry, el } of logRows) {
      if (entry.firstSnap > index || !matchesPlayer(entry)) continue;
      var type = entry.kind === "llm" || entry.kind === "chat" ? entry.kind : "game";
      if (filterEventType && filterEventType !== type) continue;
      if (type === "llm" && !showLlm) continue;
      if (entry.kind === "game") el.style.color = entry.firstSnap === index ? "#e0e0f0" : "";
      actionList.appendChild(el);
    }

    setTimeout(function () {
      var leftHeight = getRequiredElement(visualizer, "#game-left").offsetHeight;
      var headerHeight = actionList.parentElement.offsetHeight - actionList.offsetHeight;
      var targetHeight = Math.max(400, leftHeight - headerHeight);
      actionList.style.maxHeight = targetHeight + "px";
      actionList.style.minHeight = targetHeight + "px";
      actionList.scrollTop = actionList.scrollHeight;
    }, 50);

    slider.value = String(index);
    snapshotJump.value = String(index + 1);
    counterEl.textContent = index + 1 + " / " + game.snapshots.length;

    if (turnStartIndices.length > 0) {
      for (var turnIndex = turnStartIndices.length - 1; turnIndex >= 0; turnIndex--) {
        if (turnStartIndices[turnIndex] <= index) {
          turnSelect.selectedIndex = turnIndex;
          break;
        }
      }
    }
  }

  function goTo(index) {
    currentIndex = Math.max(0, Math.min(index, game.snapshots.length - 1));
    renderSnapshot(currentIndex);
    var url = new URL(window.location.href);
    if (currentIndex === game.snapshots.length - 1) {
      url.searchParams.delete("s");
    } else {
      url.searchParams.set("s", String(currentIndex));
    }
    history.replaceState(null, "", url.toString());
  }

  function toggleAutoPlay() {
    if (autoPlayInterval) {
      clearInterval(autoPlayInterval);
      autoPlayInterval = null;
      btnAuto.textContent = "Play";
      btnAuto.classList.remove("active");
      return;
    }

    btnAuto.textContent = "Pause";
    btnAuto.classList.add("active");
    autoPlayInterval = setInterval(function () {
      if (currentIndex >= game.snapshots.length - 1) {
        toggleAutoPlay();
        return;
      }
      goTo(currentIndex + 1);
    }, 500);
  }

  slider.max = String(game.snapshots.length - 1);
  snapshotJump.max = String(game.snapshots.length);

  snapshotJump.addEventListener("change", function () {
    var value = Number(snapshotJump.value);
    if (value >= 1 && value <= game.snapshots.length) {
      goTo(value - 1);
    }
  });
  snapshotJump.addEventListener("keydown", function (event) {
    if (event.key === "Enter") {
      event.preventDefault();
      snapshotJump.blur();
      var value = Number(snapshotJump.value);
      if (value >= 1 && value <= game.snapshots.length) {
        goTo(value - 1);
      }
    }
  });

  btnStart.addEventListener("click", function () {
    goTo(0);
  });
  btnPrev.addEventListener("click", function () {
    goTo(currentIndex - 1);
  });
  btnNext.addEventListener("click", function () {
    goTo(currentIndex + 1);
  });
  btnEnd.addEventListener("click", function () {
    goTo(game.snapshots.length - 1);
  });
  btnAuto.addEventListener("click", toggleAutoPlay);
  slider.addEventListener("input", function () {
    goTo(Number(slider.value));
  });

  turnSelect.addEventListener("change", function () {
    goTo(Number(turnSelect.value));
  });
  btnPrevTurn.addEventListener("click", function () {
    var index = Math.max(0, turnSelect.selectedIndex - 1);
    turnSelect.selectedIndex = index;
    goTo(Number(turnSelect.value));
  });
  btnNextTurn.addEventListener("click", function () {
    var index = Math.min(turnStartIndices.length - 1, turnSelect.selectedIndex + 1);
    turnSelect.selectedIndex = index;
    goTo(Number(turnSelect.value));
  });

  document.addEventListener("keydown", function (event) {
    if (event.key === "ArrowRight") {
      event.preventDefault();
      goTo(currentIndex + 1);
    }
    if (event.key === "ArrowLeft") {
      event.preventDefault();
      goTo(currentIndex - 1);
    }
    if (event.key === "Home") {
      event.preventDefault();
      goTo(0);
    }
    if (event.key === "End") {
      event.preventDefault();
      goTo(game.snapshots.length - 1);
    }
    if (event.key === " ") {
      event.preventDefault();
      toggleAutoPlay();
    }
    if (event.key === "Escape") {
      renderer.hidePreview(previewEls);
    }
    if (event.key === "[") {
      event.preventDefault();
      btnPrevTurn.click();
    }
    if (event.key === "]") {
      event.preventDefault();
      btnNextTurn.click();
    }
  });

  setupPreviewLifecycle(renderer, previewEls, { hideOnEscape: false });

  var params = new URLSearchParams(window.location.search);
  var startSnap = params.get("s");
  if (startSnap !== null) {
    var snapNum = parseInt(startSnap, 10);
    if (!isNaN(snapNum) && snapNum >= 0 && snapNum < game.snapshots.length) {
      goTo(snapNum);
    } else {
      goTo(game.snapshots.length - 1);
    }
  } else {
    goTo(game.snapshots.length - 1);
  }
}
