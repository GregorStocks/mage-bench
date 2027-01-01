import { formatPhaseStep } from "../utils/game-turns.ts";
import {
  buildPlayerColorMap,
  colorizePlayerNames,
  escapeHtml,
  getGameRenderer,
  getPreviewElements,
  getRequiredElement,
  parseJsonAttribute,
  setupPreviewLifecycle,
} from "./spectator-runtime.js";

export function initLiveGamePage(options) {
  var visualizer = options && options.root ? options.root : document.getElementById("live-visualizer");
  if (!visualizer) {
    return;
  }

  var renderer = getGameRenderer();
  var params = new URLSearchParams(window.location.search);
  var apiBase = params.get("api") || window.location.origin;
  var pollMs = Math.max(250, Number(params.get("pollMs") || 700));
  var usePositioned = params.get("positions") === "1";
  var useMock = params.get("mock") === "1";
  var obsMode = params.get("obs") === "1";

  if (obsMode) {
    var nav = document.querySelector("nav");
    if (nav) {
      nav.style.display = "none";
    }
    var footer = document.querySelector("footer");
    if (footer) {
      footer.style.display = "none";
    }
    document.body.style.background = "transparent";
    var mainEl = document.querySelector("main");
    if (mainEl) {
      mainEl.style.padding = "0";
      mainEl.style.margin = "0";
    }
  }

  var statusEl = getRequiredElement(visualizer, "#connection-status");
  var gameUI = getRequiredElement(visualizer, "#game-ui");
  var turnInfoEl = getRequiredElement(visualizer, "#turn-info");
  var playersGrid = getRequiredElement(visualizer, "#players-grid");
  var stackSection = getRequiredElement(visualizer, "#stack-section");
  var stackCards = getRequiredElement(visualizer, "#stack-cards");
  var positionLayer = getRequiredElement(visualizer, "#position-layer");
  var logList = getRequiredElement(visualizer, "#log-list");
  var previewEls = getPreviewElements(visualizer);

  var requestInFlight = false;
  var playerColorMap = {};
  var playersInitialized = false;
  var prevState = null;
  var lastEventSeq = 0;

  function initPlayerColors(players) {
    if (playersInitialized) {
      return;
    }
    playerColorMap = buildPlayerColorMap(players);
    playersInitialized = true;
  }

  var SPAM_RE = / skip attack$|^Attacker: .+ unblocked$/;

  function appendEvent(event) {
    if (event.type !== "player_chat" && SPAM_RE.test(event.message || "")) {
      return;
    }
    if (event.type === "player_chat") {
      var chatLine = document.createElement("div");
      chatLine.className = "chat-line";
      var fromIdx = playerColorMap[event.from];
      var fromCls = fromIdx != null ? "action-" + renderer.PLAYER_COLORS[fromIdx] : "";
      chatLine.innerHTML =
        '<span class="chat-from ' + fromCls + '">' + escapeHtml(event.from || "") + ":</span> " +
        escapeHtml(event.message || "");
      logList.appendChild(chatLine);
      return;
    }

    var actionLine = document.createElement("div");
    actionLine.className = "action-line";
    actionLine.innerHTML = colorizePlayerNames(event.message || "", playerColorMap, renderer);
    logList.appendChild(actionLine);
  }

  function processEvents(events) {
    if (!events || events.length === 0) {
      return;
    }
    var newEvents = events.filter(function (event) {
      return event.seq > lastEventSeq;
    });
    if (newEvents.length === 0) {
      return;
    }
    newEvents.sort(function (left, right) {
      return left.seq - right.seq;
    });
    newEvents.forEach(appendEvent);
    lastEventSeq = newEvents[newEvents.length - 1].seq;
  }

  function appendSeparator(className, label) {
    var line = document.createElement("div");
    line.className = className;
    line.textContent = "\u2014 " + label + " \u2014";
    logList.appendChild(line);
  }

  function renderState(raw) {
    var state = renderer.normalizeLiveState(raw);

    if (!statusEl.classList.contains("hidden")) {
      statusEl.classList.add("hidden");
      gameUI.classList.remove("hidden");
    }

    initPlayerColors(state.players);
    var lastEntry = logList.lastElementChild;
    processEvents(raw.events);

    // The first poll can include events from earlier turns. Mark the
    // board we have now after any history delivered with this snapshot.
    if (!prevState || state.turn !== prevState.turn || state.active_player !== prevState.active_player) {
      appendSeparator("turn-separator", renderer.formatLiveTurnLabel(state));
    }
    if (prevState && (state.phase !== prevState.phase || state.step !== prevState.step)) {
      var label = formatPhaseStep(state.phase, state.step);
      if (label) appendSeparator("phase-separator", label);
    }

    if (logList.lastElementChild !== lastEntry) {
      logList.scrollTop = logList.scrollHeight;
    }

    var diffs = prevState ? renderer.computeDiff(prevState, state) : null;
    prevState = state;

    renderer.renderLiveStatusLine(turnInfoEl, state);

    var isCommander = (state.players || []).some(function (player) {
      return player.commanders && player.commanders.length > 0;
    });

    var positioned = usePositioned && renderer.renderPositionLayer(positionLayer, state, visualizer, previewEls);
    playersGrid.classList.toggle("hidden", positioned);
    if (!positioned) {
      positionLayer.classList.add("hidden");
      visualizer.classList.remove("positioned-mode");
      renderer.renderPlayers(playersGrid, state.players, {
        cardImages: {},
        playerColorMap: playerColorMap,
        diffs: diffs,
        previewEls: previewEls,
        showTimer: true,
        priorityPlayerName: state.priority_player,
        isCommander: isCommander,
      });
    }
    renderer.renderStack(stackSection, stackCards, state.stack, {}, previewEls);
  }

  async function tick() {
    if (requestInFlight) {
      return;
    }
    requestInFlight = true;
    var raw;
    try {
      var response = await fetch(apiBase + "/api/state", { cache: "no-store" });
      if (!response.ok) {
        throw new Error("HTTP " + response.status);
      }
      raw = await response.json();
    } catch {
      statusEl.textContent = "Cannot reach game server at " + apiBase + " — retrying...";
      statusEl.classList.add("error");
      statusEl.classList.remove("hidden");
      return;
    } finally {
      requestInFlight = false;
    }

    if (raw && raw.status === "waiting") {
      statusEl.textContent = "Waiting for game to start...";
      statusEl.classList.remove("error");
      return;
    }
    renderState(raw);
  }

  setupPreviewLifecycle(renderer, previewEls);

  if (useMock) {
    getRequiredElement(visualizer, "#live-title").classList.add("hidden");
    getRequiredElement(visualizer, "#sample-title").classList.remove("hidden");
    renderState(parseJsonAttribute(visualizer, "data-sample"));
    return;
  }

  if (usePositioned) {
    window.addEventListener("resize", function () {
      void tick();
    });
  }

  void tick();
  window.setInterval(function () {
    void tick();
  }, pollMs);
}
