/* Progressive enhancement for server-rendered game archive pages. */
window.GameList = {
  init: function (config) {
    var showSeasonFilter = !!(config && config.showSeasonFilter);
    var list = document.getElementById("games-list");
    if (!list) {
      throw new Error("Missing #games-list");
    }

    var seasonFilterEl = document.getElementById("season-filter");
    var formatTabsEl = document.getElementById("format-tabs");
    var modelTabsEl = document.getElementById("model-tabs");
    var filterBarEl = document.getElementById("filter-bar");
    var emptyMessageEl = document.getElementById("games-empty-message");

    var FORMAT_DISPLAY = {
      "standard": "Standard",
      "modern": "Modern",
      "legacy": "Legacy",
      "commander": "Commander (Exhibition)",
      "jumpstart": "Jumpstart",
    };

    function clear(el) {
      el.textContent = "";
    }

    function setCountedLabel(el, labelText, count) {
      clear(el);
      el.appendChild(document.createTextNode(labelText + " "));
      var countSpan = document.createElement("span");
      countSpan.className = "tab-count";
      countSpan.textContent = "(" + count + ")";
      el.appendChild(countSpan);
    }

    function getFilters() {
      var params = new URLSearchParams(window.location.search);
      return {
        standings: params.get("standings") === "1",
        competitor: params.get("competitor") || "",
        model: params.get("model") || "",
        format: params.get("format") || "",
        effort: params.get("effort") || "",
        season: params.get("season") || "",
      };
    }

    function setFilters(filters) {
      var params = new URLSearchParams();
      if (filters.standings) params.set("standings", "1");
      if (filters.competitor) params.set("competitor", filters.competitor);
      if (filters.model) params.set("model", filters.model);
      if (filters.format) params.set("format", filters.format);
      if (filters.effort) params.set("effort", filters.effort);
      if (filters.season) params.set("season", filters.season);
      var qs = params.toString();
      var url = window.location.pathname + (qs ? "?" + qs : "");
      history.replaceState(null, "", url);
    }

    function readModelEntries(card) {
      var raw = card.dataset.modelEntries || "[]";
      var parsed = JSON.parse(raw);
      if (!Array.isArray(parsed)) {
        throw new Error("data-model-entries must be a JSON array");
      }
      for (var entry of parsed) {
        if (!entry || typeof entry.key !== "string" || typeof entry.label !== "string") {
          throw new Error("Invalid competitor on game card");
        }
      }
      return parsed;
    }

    var cards = Array.from(list.querySelectorAll(".game-card")).map(function (card) {
      var gameId = card.dataset.gameId;
      var format = card.dataset.format;
      if (!gameId) {
        throw new Error("Game card missing data-game-id");
      }
      if (!format) {
        throw new Error("Game card missing data-format");
      }
      return {
        el: card,
        gameId: gameId,
        season: card.dataset.season || "0",
        format: format,
        scored: card.dataset.scored === "1",
        modelEntries: readModelEntries(card),
      };
    });

    var labels = new Map();
    cards.forEach(function (card) {
      card.modelEntries.forEach(function (entry) { labels.set(entry.key, entry.label); });
    });

    function seasonLabel(season) {
      return season === "exhibition" ? "Exhibitions" : "Season " + season;
    }

    function renderFilterBar(filters, totalCount, filteredCount, appearances) {
      if (!filterBarEl) return;
      var hasFilters = filters.standings || filters.competitor || filters.model || filters.format || filters.effort || filters.season;
      filterBarEl.hidden = !hasFilters;
      clear(filterBarEl);
      if (!hasFilters) {
        return;
      }

      var label = document.createElement("span");
      label.className = "filter-label";
      label.textContent = "Filtered:";
      filterBarEl.appendChild(label);

      function chip(text, remove) {
        var el = document.createElement("span");
        el.className = "filter-chip";
        el.textContent = text;
        var btn = document.createElement("button");
        btn.className = "filter-chip-remove";
        btn.textContent = "×";
        btn.setAttribute("aria-label", "Remove " + text);
        btn.onclick = function () {
          remove(filters);
          setFilters(filters);
          renderAll();
        };
        el.appendChild(btn);
        filterBarEl.appendChild(el);
      }

      if (filters.standings) chip(filters.format === "commander" ? "Decided games" : "Rated duels", function (f) { f.standings = false; });
      if (filters.season) chip(seasonLabel(filters.season), function (f) { f.season = ""; });
      if (filters.format) chip(FORMAT_DISPLAY[filters.format] || filters.format, function (f) { f.format = ""; });
      if (filters.competitor) {
        chip(labels.get(filters.competitor) ?? filters.competitor, function (f) { f.competitor = ""; });
      } else if (filters.model) {
        var displayName = filters.model.slice(filters.model.indexOf("/") + 1);
        if (filters.effort) displayName += " (" + filters.effort + ")";
        chip(displayName, function (f) { f.model = ""; f.effort = ""; });
      }

      if (filterBarEl.querySelectorAll(".filter-chip").length > 1) {
        var clearBtn = document.createElement("button");
        clearBtn.className = "filter-clear";
        clearBtn.textContent = "Clear all";
        clearBtn.onclick = function () {
          setFilters({});
          renderAll();
        };
        filterBarEl.appendChild(clearBtn);
      }

      var count = document.createElement("span");
      count.className = "filter-count";
      count.textContent = appearances > filteredCount
        ? appearances + " appearances in " + filteredCount + (filteredCount === 1 ? " game" : " games")
        : filteredCount + " of " + totalCount + " games";
      filterBarEl.appendChild(count);
    }

    function renderSeasonFilter() {
      if (!showSeasonFilter || !seasonFilterEl) {
        return;
      }

      var counts = {};
      cards.forEach(function (card) {
        counts[card.season] = (counts[card.season] || 0) + 1;
      });
      var seasons = Object.keys(counts).sort(function (a, b) {
        if (a === "exhibition") return 1;
        if (b === "exhibition") return -1;
        return Number(b) - Number(a);
      });
      seasonFilterEl.hidden = seasons.length <= 1;
      clear(seasonFilterEl);
      if (seasons.length <= 1) {
        return;
      }

      var filters = getFilters();

      var label = document.createElement("span");
      label.className = "season-filter-label";
      label.textContent = "Season:";
      seasonFilterEl.appendChild(label);

      var allBtn = document.createElement("button");
      allBtn.className = "season-filter-btn" + (!filters.season ? " active" : "");
      allBtn.textContent = "All";
      allBtn.onclick = function () {
        var next = getFilters();
        next.season = "";
        setFilters(next);
        renderAll();
      };
      seasonFilterEl.appendChild(allBtn);

      seasons.forEach(function (season) {
        var btn = document.createElement("button");
        btn.className = "season-filter-btn" + (filters.season === String(season) ? " active" : "");
        btn.dataset.season = String(season);
        setCountedLabel(btn, seasonLabel(season), counts[season]);
        btn.onclick = function () {
          var next = getFilters();
          next.season = String(season);
          setFilters(next);
          renderAll();
        };
        seasonFilterEl.appendChild(btn);
      });
    }

    function renderFormatTabs() {
      if (!formatTabsEl) return;

      var filters = getFilters();
      var counts = {};
      cards.forEach(function (card) {
        if (filters.standings && !card.scored) return;
        if (filters.season && card.season !== filters.season) return;
        counts[card.format] = (counts[card.format] || 0) + 1;
      });

      var formats = ["standard", "modern", "legacy", "commander", "jumpstart"];
      var activeFormats = formats.filter(function (format) { return counts[format] > 0; });
      formatTabsEl.hidden = activeFormats.length <= 1;
      clear(formatTabsEl);
      if (activeFormats.length <= 1) {
        return;
      }

      var allBtn = document.createElement("button");
      allBtn.className = "format-tab" + (!filters.format ? " active" : "");
      allBtn.textContent = "All";
      allBtn.onclick = function () {
        var next = getFilters();
        next.format = "";
        setFilters(next);
        renderAll();
      };
      formatTabsEl.appendChild(allBtn);

      activeFormats.forEach(function (format) {
        var btn = document.createElement("button");
        btn.className = "format-tab" + (filters.format === format ? " active" : "");
        btn.dataset.format = format;
        setCountedLabel(btn, FORMAT_DISPLAY[format] || format, counts[format]);
        btn.onclick = function () {
          var next = getFilters();
          next.format = format;
          setFilters(next);
          renderAll();
        };
        formatTabsEl.appendChild(btn);
      });
    }

    function renderModelTabs() {
      if (!modelTabsEl) return;

      var filters = getFilters();
      var counts = {};

      cards.forEach(function (card) {
        if (!inPool(card, filters)) return;
        var seen = {};
        card.modelEntries.forEach(function (entry) {
          var key = entry.key;
          if (seen[key]) return;
          seen[key] = true;
          counts[key] = (counts[key] || 0) + 1;
        });
      });

      var keys = Object.keys(counts).sort(function (a, b) {
        return counts[b] - counts[a] || a.localeCompare(b);
      });

      clear(modelTabsEl);
      modelTabsEl.hidden = keys.length === 0;
      if (keys.length === 0) {
        return;
      }

      var label = document.createElement("span");
      label.className = "model-tabs-label";
      label.textContent = "Competitor";
      modelTabsEl.appendChild(label);

      keys.forEach(function (key) {
        var isActive = filters.competitor === key;
        var btn = document.createElement("button");
        btn.className = "model-tab" + (isActive ? " active" : "");
        btn.title = key;
        setCountedLabel(btn, labels.get(key), counts[key]);
        btn.onclick = function () {
          var next = getFilters();
          next.competitor = isActive ? "" : key;
          next.model = "";
          next.effort = "";
          setFilters(next);
          renderAll();
        };
        modelTabsEl.appendChild(btn);
      });
    }

    function inPool(card, filters) {
      if (filters.season && card.season !== filters.season) return false;
      if (filters.format && card.format !== filters.format) return false;
      if (filters.standings && (!card.scored || (!filters.format && card.format === "commander"))) return false;
      return true;
    }

    function matchesFilters(card, filters) {
      if (!inPool(card, filters)) return false;
      if (filters.competitor) {
        return card.modelEntries.some(function (entry) { return entry.key === filters.competitor; });
      }
      if (filters.model) {
        return card.modelEntries.some(function (entry) {
          return entry.model === filters.model && (!filters.effort || entry.effort === filters.effort);
        });
      }
      return true;
    }

    function renderAll() {
      renderSeasonFilter();
      renderFormatTabs();
      renderModelTabs();

      var filters = getFilters();
      var filteredCount = 0;
      var appearances = 0;
      cards.forEach(function (card) {
        var visible = matchesFilters(card, filters);
        card.el.hidden = !visible;
        if (!visible) return;
        filteredCount++;
        if (filters.competitor) {
          appearances += card.modelEntries.filter(function (entry) { return entry.key === filters.competitor; }).length;
        }
      });

      if (emptyMessageEl) {
        emptyMessageEl.hidden = filteredCount !== 0;
      }
      renderFilterBar(filters, cards.length, filteredCount, appearances);
    }

    renderAll();
  },
};
