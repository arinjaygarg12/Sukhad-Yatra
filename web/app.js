// Sukhad Yatra Web App — client state, pan-India autocomplete, route cards, hubs & comparison.

import {
  fetchCaptchaChallenge,
  fetchMeta,
  fetchNearbyHubs,
  optimizeRoutes,
  searchStations,
  verifyCaptchaChallenge,
} from "/static/api.js?v=7";
import { IndiaAtlasMap } from "/static/map.js?v=5";

const POPULAR_CORRIDORS = [
  { from: "Rupnagar", fromCode: "RPAR", to: "Lucknow", toCode: "LKO", note: "Punjab → UP · Nearby hubs" },
  { from: "New Delhi", fromCode: "NDLS", to: "Varanasi Jn", toCode: "BSB", note: "Rail + Air corridor" },
  { from: "Mumbai CSMT", fromCode: "CSMT", to: "Pune Jn", toCode: "PUNE", note: "Intercity express rail" },
  { from: "Kanpur Central", fromCode: "CNB", to: "Kota Jn", toCode: "KOTA", note: "Direct + 2-leg hub test" },
  { from: "KSR Bengaluru", fromCode: "SBC", to: "Ernakulam Jn", toCode: "ERS", note: "South India rail + air" },
  { from: "Darbhanga Jn", fromCode: "DBG", to: "Ujjain Jn", toCode: "UJN", note: "Direct from railways.db" },
];

const CLASS_PRESETS = {
  budget: ["SL", "3A"],
  ac: ["3E", "3A", "2A", "1A"],
  chair: ["2S", "CC", "EC"],
  all: ["SL", "2S", "3E", "3A", "2A", "1A", "CC", "EC"],
};

const TIME_PRESETS = {
  any: { da: "", db: "", aa: "", ab: "", ov: false },
  morning: { da: "05:00", db: "12:00", aa: "", ab: "", ov: false },
  afternoon: { da: "12:00", db: "17:00", aa: "", ab: "", ov: false },
  evening: { da: "17:00", db: "21:00", aa: "", ab: "", ov: false },
  overnight: { da: "20:00", db: "06:00", aa: "", ab: "10:30", ov: true },
};

const STORAGE_KEYS = {
  theme: "sy_theme",
  token: "sy_api_token",
  mock: "sy_mock_mode",
  remoteGeo: "sy_remote_geo",
  stationsOnly: "sy_stations_only",
  recent: "sy_recent_searches",
  saved: "sy_saved_journeys",
};

const state = {
  meta: null,
  origin: "Rupnagar",
  originCode: "RPAR",
  dest: "Lucknow",
  destCode: "LKO",
  date: isoDaysAhead(10),
  mode: "rail",
  preference: "balanced",
  originRadiusKm: 80,
  destRadiusKm: 80,
  maxBudget: "",
  classes: new Set(["SL", "3A"]),
  strictClasses: false,
  departAfter: "",
  departBefore: "",
  arriveAfter: "",
  arriveBefore: "",
  preferOvernight: false,
  timeFilterStrict: false,
  useMock: false,
  remoteGeo: true,
  stationsOnly: false,
  captchaRequired: true,
  captchaToken: null,
  captchaUsesRemaining: 0,
  captchaId: null,
  captchaTimerHandle: null,
  captchaExpiresAt: 0,
  pendingSearchAfterCaptcha: false,
  result: null,
  preview: null,
  selectedRouteIdx: 0,
  expandedIdx: new Set(),
  resultFilter: "all",
  sortBy: "score",
  loading: false,
  searchAbort: null,
  previewTimer: null,
};

// ─── Utilities ───────────────────────────────────────────────────────────────

function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function highlightMatch(text, query) {
  const raw = String(text ?? "");
  const q = String(query ?? "").trim();
  if (!q) return esc(raw);
  const idx = raw.toLowerCase().indexOf(q.toLowerCase());
  if (idx < 0) return esc(raw);
  return (
    esc(raw.slice(0, idx)) +
    `<mark>${esc(raw.slice(idx, idx + q.length))}</mark>` +
    esc(raw.slice(idx + q.length))
  );
}

function escapeIcsText(val) {
  return String(val ?? "")
    .replace(/\\/g, "\\\\")
    .replace(/[\r\n]+/g, " ")
    .replace(/;/g, "\\;")
    .replace(/,/g, "\\,");
}

function syncCaptchaPassBadge() {
  const el = $("captchaPassBadge");
  if (!el) return;
  if (state.captchaToken && state.captchaUsesRemaining > 0) {
    el.textContent = `✓ Verified (${state.captchaUsesRemaining} left)`;
    el.classList.remove("hidden");
  } else {
    el.classList.add("hidden");
  }
}

function syncInputAffordances(side) {
  const input = $(side === "origin" ? "originInput" : "destInput");
  const badge = $(side === "origin" ? "originCodeBadge" : "destCodeBadge");
  const clearBtn = $(side === "origin" ? "originClear" : "destClear");
  const code = side === "origin" ? state.originCode : state.destCode;
  if (clearBtn) clearBtn.classList.toggle("hidden", !input.value.trim());
  if (code) {
    badge.textContent = code;
    badge.classList.remove("hidden");
  } else {
    badge.classList.add("hidden");
  }
}

function isoDaysAhead(days) {
  const d = new Date();
  d.setHours(0, 0, 0, 0);
  d.setDate(d.getDate() + days);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function daysAheadFromIso(iso) {
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const [y, m, d] = (iso || "").split("-").map(Number);
  if (!y || !m || !d) return 0;
  const target = new Date(y, m - 1, d);
  return Math.round((target - today) / 86400000);
}

function formatDuration(minutes) {
  const m = Math.max(0, Math.round(Number(minutes) || 0));
  const h = Math.floor(m / 60);
  const rem = m % 60;
  if (h === 0) return `${rem}m`;
  return `${h}h ${String(rem).padStart(2, "0")}m`;
}

function formatINR(amount) {
  return `₹${Math.round(Number(amount) || 0).toLocaleString("en-IN")}`;
}

function computeNextDayCount(depHHMM, durationMin) {
  const [dh, dm] = String(depHHMM || "00:00").split(":").map(Number);
  const start = (dh || 0) * 60 + (dm || 0);
  return Math.floor((start + (Number(durationMin) || 0)) / 1440);
}

function availabilityClass(statusType) {
  if (statusType === "AVL" || statusType === "CNF") return "avail-avl";
  if (statusType === "RAC") return "avail-rac";
  if (statusType === "REGRET") return "avail-regret";
  return "avail-wl";
}

function readJsonStore(key, fallback) {
  try {
    const raw = localStorage.getItem(key);
    return raw ? JSON.parse(raw) : fallback;
  } catch {
    return fallback;
  }
}

function writeJsonStore(key, val) {
  try {
    localStorage.setItem(key, JSON.stringify(val));
  } catch {
    // ignore quota/private-mode failures
  }
}

function showToast(msg) {
  const host = document.getElementById("toastHost");
  const el = document.createElement("div");
  el.className = "toast";
  el.textContent = msg;
  host.appendChild(el);
  setTimeout(() => el.remove(), 2600);
}

function $(id) {
  return document.getElementById(id);
}

// ─── DOM References ──────────────────────────────────────────────────────────

const map = new IndiaAtlasMap($("indiaMap"), $("mapTooltip"));

// ─── Theme & Preferences ─────────────────────────────────────────────────────

function setTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  try {
    localStorage.setItem(STORAGE_KEYS.theme, theme);
  } catch {}
  map.refreshTheme();
}

function syncDemoUI() {
  const badge = $("demoModeBadge");
  const label = $("demoModeLabel");
  badge.classList.toggle("is-demo", state.useMock);
  label.textContent = state.useMock ? "Demo" : "Live";
  $("settingMockMode").checked = state.useMock;
}

function syncCtaLabel() {
  const txt =
    state.mode === "rail" ? "Find Trains" : state.mode === "flight" ? "Find Flights" : "Find Routes";
  $("searchBtnText").textContent = txt;
}

function syncDateWindowBadge() {
  const days = daysAheadFromIso(state.date);
  const chip = $("dateWindowChip");
  const trainMax = state.meta?.defaults?.train_booking_window_days ?? 60;
  const flightMax = state.meta?.defaults?.flight_booking_window_days ?? 180;

  if (days < 0) {
    chip.textContent = "Past date";
    chip.classList.add("is-air-only");
  } else if (days > flightMax) {
    chip.textContent = `>${flightMax}d limit`;
    chip.classList.add("is-air-only");
  } else if (days > trainMax) {
    chip.textContent = `+${days}d · Flights only`;
    chip.classList.add("is-air-only");
  } else {
    chip.textContent = `+${days}d · Trains open`;
    chip.classList.remove("is-air-only");
  }

  document.querySelectorAll(".chip-btn[data-days]").forEach((btn) => {
    btn.classList.toggle("active", Number(btn.dataset.days) === days);
  });
}

function hasActiveTimeWindow() {
  return Boolean(
    state.departAfter || state.departBefore || state.arriveAfter || state.arriveBefore || state.preferOvernight
  );
}

function updateActiveFilterCount() {
  let count = 0;
  if (state.originRadiusKm !== 80) count++;
  if (state.destRadiusKm !== 80) count++;
  if (state.maxBudget !== "") count++;
  if (state.strictClasses) count++;
  if (hasActiveTimeWindow()) count++;
  if (state.timeFilterStrict) count++;
  const def = new Set(["SL", "3A"]);
  if (state.classes.size !== def.size || [...state.classes].some((c) => !def.has(c))) count++;

  const badge = $("filterCount");
  badge.textContent = String(count);
  badge.classList.toggle("hidden", count === 0);
}

function syncUrlParams() {
  const params = new URLSearchParams();
  if (state.origin) params.set("from", state.origin);
  if (state.originCode) params.set("oc", state.originCode);
  if (state.dest) params.set("to", state.dest);
  if (state.destCode) params.set("dc", state.destCode);
  if (state.date) params.set("date", state.date);
  params.set("mode", state.mode);
  params.set("pref", state.preference);
  if (state.originRadiusKm !== 80) params.set("or", String(state.originRadiusKm));
  if (state.destRadiusKm !== 80) params.set("dr", String(state.destRadiusKm));
  if (state.maxBudget) params.set("budget", String(state.maxBudget));
  if (state.departAfter) params.set("da", state.departAfter);
  if (state.departBefore) params.set("db", state.departBefore);
  if (state.arriveAfter) params.set("aa", state.arriveAfter);
  if (state.arriveBefore) params.set("ab", state.arriveBefore);
  if (state.preferOvernight) params.set("ov", "1");
  if (state.timeFilterStrict) params.set("tws", "1");
  if (state.useMock) params.set("mock", "1");
  const next = `${window.location.pathname}?${params.toString()}`;
  window.history.replaceState(null, "", next);
}

function loadFromUrlParams() {
  const params = new URLSearchParams(window.location.search);
  if (params.get("from")) {
    state.origin = params.get("from");
    state.originCode = (params.get("oc") || "").toUpperCase();
  }
  if (params.get("to")) {
    state.dest = params.get("to");
    state.destCode = (params.get("dc") || "").toUpperCase();
  }
  if (params.get("date")) state.date = params.get("date");
  if (["rail", "flight", "all"].includes(params.get("mode"))) state.mode = params.get("mode");
  if (["balanced", "cheapest", "fastest", "reliable"].includes(params.get("pref"))) {
    state.preference = params.get("pref");
  }
  if (params.get("or")) state.originRadiusKm = Math.max(10, Math.min(250, Number(params.get("or")) || 80));
  if (params.get("dr")) state.destRadiusKm = Math.max(10, Math.min(250, Number(params.get("dr")) || 80));
  if (params.get("budget")) state.maxBudget = params.get("budget");
  if (params.get("da")) state.departAfter = params.get("da");
  if (params.get("db")) state.departBefore = params.get("db");
  if (params.get("aa")) state.arriveAfter = params.get("aa");
  if (params.get("ab")) state.arriveBefore = params.get("ab");
  if (params.get("ov") === "1") state.preferOvernight = true;
  if (params.get("tws") === "1") state.timeFilterStrict = true;
  if (params.get("mock") === "1") state.useMock = true;
  return Boolean(params.get("from") && params.get("to") && params.get("autorun") === "1");
}

// ─── Station Autocomplete Combobox (Direct from railways.db) ─────────────────

function setupCombobox(inputId, menuId, badgeId, clearId, side) {
  const input = $(inputId);
  const menu = $(menuId);
  const clearBtn = $(clearId);
  let items = [];
  let activeIdx = -1;
  let debounce = null;
  let abortCtrl = null;
  let activeQuery = "";

  const closeMenu = () => {
    menu.classList.add("hidden");
    input.setAttribute("aria-expanded", "false");
    activeIdx = -1;
  };

  const renderMenu = (list, heading, emptyMsg) => {
    items = list;
    activeIdx = -1;
    if (!list.length) {
      menu.innerHTML = `<div class="combo-empty">${esc(emptyMsg || "No matching railway stations found.")}</div>`;
      menu.classList.remove("hidden");
      input.setAttribute("aria-expanded", "true");
      return;
    }
    const header = heading ? `<div class="combo-section-title">${esc(heading)}</div>` : "";
    const rows = list
      .map((item, idx) => {
        const srcLabel =
          item.source === "station" ? "DB Station" : item.source === "osm" ? "Live Map" : "City";
        const metaParts = [];
        if (item.state) metaParts.push(item.state);
        if (item.source === "station" && item.train_count) {
          metaParts.push(`${item.train_count} trains`);
        }
        if (item.aliases && item.aliases.length) {
          metaParts.push(`also ${item.aliases.slice(0, 2).join(", ")}`);
        }
        return `
          <button type="button" class="combo-item" data-idx="${idx}" role="option">
            <div class="combo-item-left">
              <span class="combo-item-name">${highlightMatch(item.name, activeQuery)}</span>
              <span class="combo-item-meta">${esc(metaParts.join(" · ") || "India")}</span>
            </div>
            <div class="combo-item-right">
              ${item.code ? `<span class="src-badge mono">${highlightMatch(item.code, activeQuery)}</span>` : ""}
              <span class="src-badge src-${esc(item.source || "station")}">${srcLabel}</span>
            </div>
          </button>`;
      })
      .join("");
    menu.innerHTML = header + rows;
    menu.classList.remove("hidden");
    input.setAttribute("aria-expanded", "true");

    menu.querySelectorAll(".combo-item").forEach((btn) => {
      btn.addEventListener("mousedown", (e) => {
        e.preventDefault();
        selectItem(items[Number(btn.dataset.idx)]);
      });
    });
  };

  const selectItem = (item) => {
    if (!item) return;
    input.value = item.name;
    const code = (item.code || "").toUpperCase();
    if (side === "origin") {
      state.origin = item.name;
      state.originCode = code;
    } else {
      state.dest = item.name;
      state.destCode = code;
    }
    syncInputAffordances(side);
    closeMenu();
    schedulePreview();
  };

  const fetchList = async (q) => {
    activeQuery = q.trim();
    if (abortCtrl) abortCtrl.abort();
    abortCtrl = new AbortController();
    try {
      const includePlaces = !state.stationsOnly;
      const remoteMode =
        includePlaces && state.remoteGeo ? (activeQuery.length >= 3 ? "auto" : "never") : "never";
      const data = await searchStations(q, {
        limit: 15,
        includePlaces,
        remote: remoteMode,
        signal: abortCtrl.signal,
      });
      const totalStations = Number(state.meta?.capabilities?.railway_stations || 0);
      const heading =
        activeQuery.length === 0
          ? `Top junctions from main database${totalStations ? ` (${totalStations.toLocaleString("en-IN")} stations)` : ""}`
          : state.stationsOnly
            ? `${data.count} station match${data.count === 1 ? "" : "es"} in railways.db`
            : `${data.count} match${data.count === 1 ? "" : "es"} (stations from railways.db first)`;
      renderMenu(data.results || [], heading);
    } catch (err) {
      if (err && err.name === "AbortError") return;
      renderMenu([], "", err.message || "Station search unavailable.");
    }
  };

  if (clearBtn) {
    clearBtn.addEventListener("mousedown", (e) => {
      e.preventDefault();
      input.value = "";
      if (side === "origin") {
        state.origin = "";
        state.originCode = "";
      } else {
        state.dest = "";
        state.destCode = "";
      }
      syncInputAffordances(side);
      input.focus();
      fetchList("");
    });
  }

  input.addEventListener("focus", () => fetchList(input.value));
  input.addEventListener("input", () => {
    if (side === "origin") {
      state.origin = input.value;
      state.originCode = "";
    } else {
      state.dest = input.value;
      state.destCode = "";
    }
    syncInputAffordances(side);
    clearTimeout(debounce);
    debounce = setTimeout(() => fetchList(input.value), 150);
    schedulePreview();
  });

  input.addEventListener("keydown", (e) => {
    if (menu.classList.contains("hidden")) {
      if (e.key === "ArrowDown") fetchList(input.value);
      return;
    }
    const nodes = menu.querySelectorAll(".combo-item");
    if (e.key === "ArrowDown") {
      e.preventDefault();
      activeIdx = Math.min(nodes.length - 1, activeIdx + 1);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      activeIdx = Math.max(0, activeIdx - 1);
    } else if (e.key === "Enter" && activeIdx >= 0 && items[activeIdx]) {
      e.preventDefault();
      selectItem(items[activeIdx]);
      return;
    } else if (e.key === "Escape") {
      closeMenu();
      return;
    } else {
      return;
    }
    nodes.forEach((n, i) => n.classList.toggle("active", i === activeIdx));
    nodes[activeIdx]?.scrollIntoView({ block: "nearest" });
  });

  input.addEventListener("blur", () => {
    setTimeout(closeMenu, 140);
  });
}

// ─── CAPTCHA Verification Modal ──────────────────────────────────────────────

function stopCaptchaTimer() {
  if (state.captchaTimerHandle) {
    clearInterval(state.captchaTimerHandle);
    state.captchaTimerHandle = null;
  }
}

function updateCaptchaTimerLabel() {
  const el = $("captchaTimer");
  if (!el) return;
  const leftSec = Math.max(0, Math.ceil((state.captchaExpiresAt - Date.now()) / 1000));
  const m = Math.floor(leftSec / 60);
  const s = String(leftSec % 60).padStart(2, "0");
  el.textContent = leftSec > 0 ? `Expires in ${m}:${s}` : "Expired — click ↻ to refresh";
}

async function loadNewCaptcha(initialError = "") {
  const img = $("captchaImg");
  const loading = $("captchaLoading");
  const errEl = $("captchaError");
  const input = $("captchaInput");
  loading.classList.remove("hidden");
  if (initialError) {
    errEl.textContent = initialError;
    errEl.classList.remove("hidden");
  } else {
    errEl.classList.add("hidden");
  }
  input.value = "";
  stopCaptchaTimer();

  try {
    const challenge = await fetchCaptchaChallenge();
    state.captchaId = challenge.captcha_id;
    state.captchaExpiresAt = Date.now() + (challenge.expires_in_seconds || 300) * 1000;
    img.src = `data:${challenge.content_type || "image/png"};base64,${challenge.image_base64}`;
    updateCaptchaTimerLabel();
    state.captchaTimerHandle = setInterval(updateCaptchaTimerLabel, 1000);
    setTimeout(() => input.focus(), 40);
  } catch (err) {
    errEl.textContent = err.message || "Unable to load CAPTCHA challenge.";
    errEl.classList.remove("hidden");
  } finally {
    loading.classList.add("hidden");
  }
}

function openCaptchaModal(initialError = "", resumeSearch = true) {
  state.pendingSearchAfterCaptcha = resumeSearch;
  openModal("captchaModal");
  loadNewCaptcha(initialError);
}

async function handleCaptchaSubmit(e) {
  e.preventDefault();
  const ans = $("captchaInput").value.trim().toUpperCase();
  const errEl = $("captchaError");
  const btn = $("btnCaptchaVerify");
  if (!state.captchaId || !ans) {
    errEl.textContent = "Please enter the characters shown in the image.";
    errEl.classList.remove("hidden");
    return;
  }
  btn.disabled = true;
  errEl.classList.add("hidden");
  try {
    const res = await verifyCaptchaChallenge(state.captchaId, ans);
    state.captchaToken = res.captcha_token;
    state.captchaUsesRemaining = res.uses_remaining || 1;
    state.captchaId = null;
    stopCaptchaTimer();
    syncCaptchaPassBadge();
    closeModal("captchaModal");
    showToast(`Verified · ${state.captchaUsesRemaining} searches unlocked`);
    if (state.pendingSearchAfterCaptcha) {
      state.pendingSearchAfterCaptcha = false;
      runSearch();
    }
  } catch (err) {
    errEl.textContent = err.message || "Incorrect CAPTCHA. Please try again.";
    errEl.classList.remove("hidden");
    if (String(err.message || "").toLowerCase().includes("new challenge") || String(err.message || "").toLowerCase().includes("expired") || String(err.message || "").toLowerCase().includes("not found")) {
      await loadNewCaptcha(err.message);
    } else {
      $("captchaInput").select();
    }
  } finally {
    btn.disabled = false;
  }
}

// ─── Live Map Hub Preview ────────────────────────────────────────────────────

function schedulePreview() {
  clearTimeout(state.previewTimer);
  state.previewTimer = setTimeout(loadNearbyPreview, 240);
}

async function loadNearbyPreview() {
  const o = state.origin.trim();
  const d = state.dest.trim();
  if (!o && !d) return;
  try {
    const preview = await fetchNearbyHubs({
      origin: o,
      dest: d,
      originCode: state.originCode,
      destCode: state.destCode,
      originRadiusKm: state.originRadiusKm,
      destRadiusKm: state.destRadiusKm,
    });
    state.preview = preview;
    map.setPreviewData({
      ...preview,
      originRadiusKm: state.originRadiusKm,
      destRadiusKm: state.destRadiusKm,
    });

    const totalInc =
      (preview.included_origin_hubs?.length || 0) + (preview.included_dest_hubs?.length || 0);
    if (!state.result) {
      $("hubsTabCount").textContent = String(totalInc);
      renderHubsPanel(preview);
    }
    if (preview.corridor_km) {
      $("corridorText").textContent = `${preview.origin?.name || o} → ${preview.dest?.name || d} · ${preview.corridor_km} km direct · ${totalInc} nearby hubs`;
    } else if (preview.origin) {
      $("corridorText").textContent = `${preview.origin.name} · ${preview.included_origin_hubs?.length || 0} hubs within ${state.originRadiusKm} km`;
    }
  } catch {
    // quiet on partial typing
  }
}

// ─── Route Rendering ─────────────────────────────────────────────────────────

function renderBanners(items) {
  const host = $("statusBannerHost");
  host.innerHTML = (items || [])
    .map(
      (b) =>
        `<div class="notice-banner is-${esc(b.kind || "info")}">
          <span>${b.kind === "warn" ? "⚠" : b.kind === "error" ? "✕" : "ℹ"}</span>
          <div>${esc(b.text)}</div>
        </div>`
    )
    .join("");
}

function renderEmptyState() {
  $("kpiStrip").classList.add("hidden");
  $("resultsToolbar").classList.add("hidden");
  $("btnSaveSearch").classList.add("hidden");
  $("cacheBadge").classList.add("hidden");
  $("bookingReminderHost").innerHTML = "";
  $("routesTabCount").textContent = "0";

  const recent = readJsonStore(STORAGE_KEYS.recent, []);
  const recentHtml = recent.length
    ? `
      <div class="section-label">Recent Searches</div>
      <div class="popular-grid">
        ${recent
          .slice(0, 4)
          .map(
            (r, i) => `
          <button type="button" class="pop-card" data-recent="${i}">
            <div>
              <strong>${esc(r.origin)} → ${esc(r.dest)}</strong>
              <span>${esc(r.date)} · ${esc(r.mode)} · ${esc(r.preference)}</span>
            </div>
            <span class="pop-arrow">→</span>
          </button>`
          )
          .join("")}
      </div>`
    : "";

  $("routesList").innerHTML = `
    <div class="empty-atlas">
      <h2>Search anywhere across India</h2>
      <p>
        Enter any of our <strong>${Number(state.meta?.capabilities?.railway_stations || 8111).toLocaleString("en-IN")} Indian Railways stations directly from the main database</strong>, plus city aliases or live OpenStreetMap places.
        Sukhad Yatra scans nearby junctions &amp; airports within your radius and compares door-to-door time, total cost (incl. ₹${state.meta?.defaults?.transfer_rate_per_km ?? 4}/km local transfer), and live waitlist odds.
      </p>
      <div class="section-label">Popular Corridors</div>
      <div class="popular-grid">
        ${POPULAR_CORRIDORS.map(
          (c, i) => `
          <button type="button" class="pop-card" data-popular="${i}">
            <div>
              <strong>${esc(c.from)} → ${esc(c.to)}</strong>
              <span>${esc(c.note)}</span>
            </div>
            <span class="pop-arrow">→</span>
          </button>`
        ).join("")}
      </div>
      ${recentHtml}
    </div>`;

  document.querySelectorAll("[data-popular]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const c = POPULAR_CORRIDORS[Number(btn.dataset.popular)];
      applyQuickJourney(c.from, c.to, state.date, "all", state.preference, c.fromCode || "", c.toCode || "");
    });
  });

  document.querySelectorAll("[data-recent]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const r = recent[Number(btn.dataset.recent)];
      applyQuickJourney(r.origin, r.dest, r.date, r.mode, r.preference, r.originCode || "", r.destCode || "");
    });
  });
}

function renderLoadingSkeletons() {
  $("kpiStrip").classList.add("hidden");
  $("resultsToolbar").classList.add("hidden");
  $("routesList").innerHTML = [1, 2, 3]
    .map(
      () => `
      <div class="skeleton-card">
        <div class="skel w40"></div>
        <div class="skel w100"></div>
        <div class="skel thin"></div>
        <div class="skel w65"></div>
      </div>`
    )
    .join("");
}

function formatIcsUtc(dateStr, hhmmIST) {
  // Convert IST (UTC+05:30) date + HH:MM to UTC YYYYMMDDTHHMMSSZ for .ics calendar import
  const [y, m, d] = String(dateStr).split("-").map(Number);
  const [hh, mm] = String(hhmmIST).split(":").map(Number);
  const utcMs = Date.UTC(y, (m || 1) - 1, d || 1, hh || 0, mm || 0) - 330 * 60000;
  const dt = new Date(utcMs);
  return `${dt.getUTCFullYear()}${String(dt.getUTCMonth() + 1).padStart(2, "0")}${String(dt.getUTCDate()).padStart(2, "0")}T${String(dt.getUTCHours()).padStart(2, "0")}${String(dt.getUTCMinutes()).padStart(2, "0")}00Z`;
}

function downloadReminderIcs(info, kind) {
  if (!info) return;
  const isArp = kind === "arp";
  const targetDate = isArp ? info.arp_open_date : info.tatkal_date;
  const targetTime = isArp ? "07:55" : "09:55";
  const endTime = isArp ? "08:15" : "11:15";
  const originName = state.result?.origin_city?.name || state.origin;
  const destName = state.result?.destination_city?.name || state.dest;
  const summary = isArp
    ? `IRCTC 60-day Booking Opens: ${originName} to ${destName}`
    : `Tatkal Booking (AC 10:00 / SL 11:00 IST): ${originName} to ${destName}`;
  const desc = isArp
    ? `General ARP opens at 08:00 IST for journey on ${info.travel_date}.`
    : `AC Tatkal opens at 10:00 IST and Non-AC (SL/2S) opens at 11:00 IST for journey on ${info.travel_date}.`;

  const ics = [
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "PRODID:-//Sukhad Yatra//Booking Reminder//EN",
    "BEGIN:VEVENT",
    `UID:${kind}-${targetDate}-${Date.now()}@sukhadyatra`,
    `DTSTART:${formatIcsUtc(targetDate, targetTime)}`,
    `DTEND:${formatIcsUtc(targetDate, endTime)}`,
    `SUMMARY:${escapeIcsText(summary)}`,
    `DESCRIPTION:${escapeIcsText(desc)}`,
    "BEGIN:VALARM",
    "ACTION:DISPLAY",
    `DESCRIPTION:${escapeIcsText(summary)}`,
    "TRIGGER:-PT5M",
    "END:VALARM",
    "END:VEVENT",
    "END:VCALENDAR",
  ].join("\r\n");

  const blob = new Blob([ics], { type: "text/calendar;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `sukhad-yatra-${kind}-${targetDate}.ics`;
  document.body.appendChild(a);
  a.click();
  setTimeout(() => {
    URL.revokeObjectURL(a.href);
    a.remove();
  }, 500);
  showToast("Calendar reminder downloaded (.ics)");
}

function renderBookingReminders(info) {
  const host = $("bookingReminderHost");
  if (!info || state.mode === "flight") {
    host.innerHTML = "";
    return;
  }
  const arpHtml = info.arp_is_open
    ? `<span class="reminder-chip">ARP Open</span>`
    : `<span class="reminder-chip is-wait">ARP opens ${esc(info.arp_open_date)} · 08:00 IST (${info.arp_days_until_open}d)</span>`;
  const leg2Html = info.leg2_tatkal_date
    ? `<span>· Leg 2 Tatkal: <strong>${esc(info.leg2_tatkal_date)}</strong></span>`
    : "";
  const remindKind = info.arp_is_open ? "tatkal" : "arp";
  const remindLabel = info.arp_is_open ? "Tatkal .ics" : "ARP .ics";

  host.innerHTML = `
    <div class="reminder-strip">
      <div class="reminder-items">
        ${arpHtml}
        <span>Tatkal AC: <strong>${esc(info.tatkal_date)} · 10:00 IST</strong></span>
        <span>Non-AC: <strong>11:00 IST</strong></span>
        ${leg2Html}
      </div>
      <button type="button" class="link-mini" id="btnDownloadIcs">+ ${remindLabel} reminder</button>
    </div>`;
  const btn = $("btnDownloadIcs");
  if (btn) btn.addEventListener("click", () => downloadReminderIcs(info, remindKind));
}

function getFilteredSortedRoutes() {
  const routes = state.result?.routes || [];
  let list = routes.map((route, originalIdx) => ({ route, originalIdx }));

  if (state.resultFilter === "direct") list = list.filter((x) => !x.route.transfer_hub);
  else if (state.resultFilter === "transfer") list = list.filter((x) => Boolean(x.route.transfer_hub));
  else if (state.resultFilter === "confirmed") {
    list = list.filter((x) => ["AVL", "CNF"].includes(x.route.transit_leg.availability.status_type));
  } else if (state.resultFilter === "window") {
    list = list.filter((x) => x.route.time_window_match !== false);
  } else if (state.resultFilter === "rail") list = list.filter((x) => x.route.transit_leg.mode === "rail");
  else if (state.resultFilter === "flight") list = list.filter((x) => x.route.transit_leg.mode === "flight");

  if (state.sortBy === "cost") list.sort((a, b) => a.route.total_cost_inr - b.route.total_cost_inr);
  else if (state.sortBy === "time") {
    list.sort((a, b) => a.route.total_duration_minutes - b.route.total_duration_minutes);
  } else if (state.sortBy === "dep") {
    list.sort((a, b) =>
      a.route.transit_leg.departure_time.localeCompare(b.route.transit_leg.departure_time)
    );
  } else if (state.sortBy === "arr") {
    list.sort((a, b) => {
      const aArr = a.route.connecting_leg ? a.route.connecting_leg.arrival_time : a.route.transit_leg.arrival_time;
      const bArr = b.route.connecting_leg ? b.route.connecting_leg.arrival_time : b.route.transit_leg.arrival_time;
      return aArr.localeCompare(bArr);
    });
  } else {
    list.sort((a, b) => a.route.rank - b.route.rank);
  }
  return list;
}

function renderKpis(routes) {
  const host = $("kpiStrip");
  if (!routes.length) {
    host.classList.add("hidden");
    return;
  }
  const cheapest = routes.reduce((m, r) => (r.total_cost_inr < m.total_cost_inr ? r : m), routes[0]);
  const fastest = routes.reduce(
    (m, r) => (r.total_duration_minutes < m.total_duration_minutes ? r : m),
    routes[0]
  );
  const confirmedCount = routes.filter((r) =>
    ["AVL", "CNF"].includes(r.transit_leg.availability.status_type)
  ).length;
  const avgLocal =
    routes.reduce((s, r) => s + r.first_mile_leg.cost_inr + r.last_mile_leg.cost_inr, 0) /
    routes.length;

  host.innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">Cheapest</div>
      <div class="kpi-value">${formatINR(cheapest.total_cost_inr)}</div>
      <div class="kpi-sub">${esc(cheapest.origin_hub.code)} → ${esc(cheapest.dest_hub.code)}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Fastest</div>
      <div class="kpi-value">${formatDuration(fastest.total_duration_minutes)}</div>
      <div class="kpi-sub">${esc(fastest.transit_leg.service_id)} · ${fastest.transit_leg.mode === "flight" ? "Air" : "Rail"}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Confirmed</div>
      <div class="kpi-value">${confirmedCount}/${routes.length}</div>
      <div class="kpi-sub">${routes.filter((r) => r.transfer_hub).length} connecting 2-leg</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Avg Local</div>
      <div class="kpi-value">${formatINR(avgLocal)}</div>
      <div class="kpi-sub">1st + last mile ₹${state.meta?.defaults?.transfer_rate_per_km ?? 4}/km</div>
    </div>`;
  host.classList.remove("hidden");
}

function buildRouteItineraryText(route) {
  const res = state.result;
  const lines = [
    `Sukhad Yatra — #${route.rank}: ${res?.origin_city?.name || ""} → ${res?.destination_city?.name || ""}`,
    `Total: ${formatINR(route.total_cost_inr)} · Door-to-Door: ${formatDuration(route.total_duration_minutes)}`,
    `1. First mile (${route.first_mile_leg.road_distance_km} km): ${formatDuration(route.first_mile_leg.duration_minutes)} · ${formatINR(route.first_mile_leg.cost_inr)}`,
    `2. ${route.transit_leg.service_id} ${route.transit_leg.service_name} (${route.transit_leg.cabin_or_class}): ${route.origin_hub.code} ${route.transit_leg.departure_time} → ${route.transfer_hub ? route.transfer_hub.code : route.dest_hub.code} ${route.transit_leg.arrival_time} (${route.transit_leg.availability.raw_label}) · ${formatINR(route.transit_leg.cost_inr)}`,
  ];
  if (route.transfer_hub && route.connecting_leg) {
    lines.push(
      `   Transfer at ${route.transfer_hub.code}: ${formatDuration(route.transfer_buffer_minutes)} layover`
    );
    lines.push(
      `3. ${route.connecting_leg.service_id} ${route.connecting_leg.service_name} (${route.connecting_leg.cabin_or_class}): ${route.transfer_hub.code} ${route.connecting_leg.departure_time} → ${route.dest_hub.code} ${route.connecting_leg.arrival_time} (${route.connecting_leg.availability.raw_label}) · ${formatINR(route.connecting_leg.cost_inr)}`
    );
  }
  lines.push(
    `Last mile (${route.last_mile_leg.road_distance_km} km): ${formatDuration(route.last_mile_leg.duration_minutes)} · ${formatINR(route.last_mile_leg.cost_inr)}`
  );
  return lines.join("\n");
}

function renderResults() {
  if (!state.result) {
    renderEmptyState();
    return;
  }

  const allRoutes = state.result.routes || [];
  $("routesTabCount").textContent = String(allRoutes.length);
  $("hubsTabCount").textContent = String(
    (state.result.included_origin_hubs?.length || 0) +
      (state.result.included_dest_hubs?.length || 0)
  );
  $("btnSaveSearch").classList.remove("hidden");

  renderBookingReminders(state.result.booking_info);
  renderKpis(allRoutes);
  renderHubsPanel(state.result);
  renderComparePanel(allRoutes);

  if (!allRoutes.length) {
    $("resultsToolbar").classList.add("hidden");
    $("routesList").innerHTML = `
      <div class="empty-atlas">
        <h2>No viable routes found</h2>
        <p>Try widening the origin or destination hub radius in <strong>Filters</strong>, switching mode to <strong>All</strong>, removing the budget cap, or picking a nearby date.</p>
      </div>`;
    return;
  }

  $("resultsToolbar").classList.remove("hidden");
  const filtered = getFilteredSortedRoutes();

  const cheapestCost = Math.min(...allRoutes.map((r) => r.total_cost_inr));
  const fastestDur = Math.min(...allRoutes.map((r) => r.total_duration_minutes));

  if (!filtered.length) {
    $("routesList").innerHTML = `
      <div class="empty-atlas">
        <h2>No routes match this filter</h2>
        <p>Switch back to <strong>All</strong> to view all ${allRoutes.length} ranked routes.</p>
      </div>`;
    return;
  }

  $("routesList").innerHTML = filtered
    .map(({ route, originalIdx }) => {
      const t1 = route.transit_leg;
      const t2 = route.connecting_leg;
      const isFlight = t1.mode === "flight";
      const isTransfer = Boolean(route.transfer_hub && t2);
      const selected = originalIdx === state.selectedRouteIdx;
      const expanded = state.expandedIdx.has(originalIdx);

      const finalArr = isTransfer ? t2.arrival_time : t1.arrival_time;
      const totalTransitMin =
        t1.duration_minutes + (isTransfer ? route.transfer_buffer_minutes + t2.duration_minutes : 0);
      const nextDays = computeNextDayCount(t1.departure_time, totalTransitMin);

      const tags = [];
      if (route.rank === 1) tags.push(`<span class="tag-pill tag-best">Best Overall</span>`);
      else if (route.total_cost_inr === cheapestCost) {
        tags.push(`<span class="tag-pill tag-best">Cheapest</span>`);
      } else if (route.total_duration_minutes === fastestDur) {
        tags.push(`<span class="tag-pill tag-best">Fastest</span>`);
      }
      tags.push(
        `<span class="tag-pill ${isFlight ? "tag-flight" : "tag-rail"}">${isFlight ? "Flight" : "Rail"}</span>`
      );
      if (isTransfer) {
        tags.push(
          `<span class="tag-pill tag-transfer">1 Stop · ${esc(route.transfer_hub.code)}</span>`
        );
      }
      tags.push(`<span class="tag-pill tag-cls">${esc(t1.cabin_or_class)}</span>`);
      if (hasActiveTimeWindow() && route.time_window_match === false) {
        tags.push(`<span class="tag-pill tag-win-miss">Off-window</span>`);
      }
      if (route.delay_risk_level === "high") {
        tags.push(`<span class="tag-pill tag-risk-high">High delay risk</span>`);
      } else if (route.delay_risk_level === "moderate") {
        tags.push(`<span class="tag-pill tag-risk-mod">Buffer advised</span>`);
      }

      const avail = t1.availability;
      const availHtml = `<span class="avail-pill ${availabilityClass(avail.status_type)}">${esc(avail.raw_label)}</span>`;

      const totDur = Math.max(1, route.total_duration_minutes);
      const pct = (m) => Math.max(2, ((Number(m) || 0) / totDur) * 100).toFixed(1);
      const barHtml = `
        <div class="journey-bar" title="Door-to-door breakdown: local transfer · buffer · transit · last mile">
          <div class="jb-seg jb-local" style="flex:${pct(route.first_mile_leg.duration_minutes)}"></div>
          <div class="jb-seg jb-buffer" style="flex:${pct(route.buffer_minutes)}"></div>
          <div class="jb-seg ${isFlight ? "jb-flight" : "jb-rail"}" style="flex:${pct(t1.duration_minutes)}"></div>
          ${
            isTransfer
              ? `<div class="jb-seg jb-wait" style="flex:${pct(route.transfer_buffer_minutes)}"></div>
                 <div class="jb-seg jb-rail" style="flex:${pct(t2.duration_minutes)}"></div>`
              : ""
          }
          <div class="jb-seg jb-local" style="flex:${pct(route.last_mile_leg.duration_minutes)}"></div>
        </div>`;

      const localCost = route.first_mile_leg.cost_inr + route.last_mile_leg.cost_inr;
      const transitCost = t1.cost_inr + (isTransfer ? t2.cost_inr : 0);

      const advList = Array.isArray(route.delay_warnings) ? route.delay_warnings : [];
      const recBuf = route.recommended_buffer_minutes || route.buffer_minutes;
      const advisoryHtml = advList.length
        ? `<div class="advisory-box is-${esc(route.delay_risk_level || "low")}">
             <div class="advisory-title">Platform buffer &amp; delay notes (recommended ${recBuf}m at ${esc(route.origin_hub.code)})</div>
             <ul>${advList.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>
           </div>`
        : "";

      const flightSearchUrl = `https://www.google.com/travel/flights?q=${encodeURIComponent(
        `Flights to ${route.dest_hub.code} from ${route.origin_hub.code} on ${state.date}`
      )}`;
      const extLinksHtml = isFlight
        ? `<a class="ext-link" href="${flightSearchUrl}" target="_blank" rel="noopener noreferrer">Check flight fares ↗</a>`
        : `<a class="ext-link" href="https://www.irctc.co.in/nget/train-search" target="_blank" rel="noopener noreferrer">Book on IRCTC ↗</a>
           <a class="ext-link" href="https://enquiry.indianrail.gov.in/mntes/" target="_blank" rel="noopener noreferrer">Live status (NTES) ↗</a>`;

      const breakdownHtml = expanded
        ? `
          <div class="breakdown-drawer">
            <div class="step-row">
              <div class="step-icon si-local">↗</div>
              <div>
                <div class="step-title">First Mile → ${esc(route.origin_hub.name)} (${esc(route.origin_hub.code)})</div>
                <div class="step-desc">${esc(route.first_mile_leg.label)} · ${route.first_mile_leg.road_distance_km} km · ${formatDuration(route.first_mile_leg.duration_minutes)} + ${route.buffer_minutes}m station buffer${route.leave_home_time ? ` · leave ~${esc(route.leave_home_time)}, reach hub by ${esc(route.reach_hub_by_time)}` : ""}</div>
              </div>
              <div class="step-cost">${formatINR(route.first_mile_leg.cost_inr)}</div>
            </div>
            <div class="step-row">
              <div class="step-icon ${isFlight ? "si-flight" : "si-rail"}">${isFlight ? "✈" : "●"}</div>
              <div>
                <div class="step-title">${esc(t1.service_id)} · ${esc(t1.service_name)}</div>
                <div class="step-desc">${esc(route.origin_hub.code)} ${esc(t1.departure_time)} → ${esc(isTransfer ? route.transfer_hub.code : route.dest_hub.code)} ${esc(t1.arrival_time)} · ${formatDuration(t1.duration_minutes)} · ${esc(t1.cabin_or_class)} · <strong>${esc(t1.availability.raw_label)}</strong></div>
              </div>
              <div class="step-cost">${formatINR(t1.cost_inr)}</div>
            </div>
            ${
              isTransfer
                ? `
                <div class="step-row">
                  <div class="step-icon si-wait">⇄</div>
                  <div>
                    <div class="step-title">Transfer at ${esc(route.transfer_hub.name)} (${esc(route.transfer_hub.code)})</div>
                    <div class="step-desc">${formatDuration(route.transfer_buffer_minutes)} layover ${route.transfer_buffer_minutes < 120 ? "· Tight connection — watch delays" : "· Comfortable buffer"}</div>
                  </div>
                  <div class="step-cost muted-sm">—</div>
                </div>
                <div class="step-row">
                  <div class="step-icon si-rail">●</div>
                  <div>
                    <div class="step-title">${esc(t2.service_id)} · ${esc(t2.service_name)}</div>
                    <div class="step-desc">${esc(route.transfer_hub.code)} ${esc(t2.departure_time)} → ${esc(route.dest_hub.code)} ${esc(t2.arrival_time)} · ${formatDuration(t2.duration_minutes)} · ${esc(t2.cabin_or_class)} · <strong>${esc(t2.availability.raw_label)}</strong></div>
                  </div>
                  <div class="step-cost">${formatINR(t2.cost_inr)}</div>
                </div>`
                : ""
            }
            <div class="step-row">
              <div class="step-icon si-local">↘</div>
              <div>
                <div class="step-title">Last Mile from ${esc(route.dest_hub.name)} (${esc(route.dest_hub.code)})</div>
                <div class="step-desc">${esc(route.last_mile_leg.label)} · ${route.last_mile_leg.road_distance_km} km · ${formatDuration(route.last_mile_leg.duration_minutes)}${route.final_arrival_time ? ` · reach dest ~${esc(route.final_arrival_time)}` : ""}</div>
              </div>
              <div class="step-cost">${formatINR(route.last_mile_leg.cost_inr)}</div>
            </div>
            ${advisoryHtml}
            <div class="breakdown-foot-row">
              <div class="ext-links">${extLinksHtml}</div>
              <div class="breakdown-actions">
                <button type="button" class="btn-secondary" data-copy-idx="${originalIdx}">Copy itinerary</button>
              </div>
            </div>
          </div>`
        : "";

      return `
        <article class="route-card ${selected ? "selected" : ""}" data-route-idx="${originalIdx}">
          <div class="route-card-top">
            <div class="route-badges">
              <span class="rank-pill ${route.rank === 1 ? "rank-1" : ""}">#${route.rank}</span>
              ${tags.join("")}
              ${availHtml}
            </div>
            <div class="route-price-col">
              <span class="price-sub">total door-to-door</span>
              <span class="total-price">${formatINR(route.total_cost_inr)}</span>
            </div>
          </div>

          <div class="route-timeline-row">
            <div class="stop-block">
              <span class="stop-time">${esc(t1.departure_time)}</span>
              <span class="stop-code">${esc(route.origin_hub.code)} · ${esc(route.origin_hub.city)}</span>
              <span class="stop-dist">${route.origin_hub.distance_from_origin_km?.toFixed(1) ?? "0"} km away</span>
            </div>
            <div class="track-middle">
              <span class="track-dur">${formatDuration(route.total_duration_minutes)} door-to-door</span>
              <div class="track-line ${isFlight ? "is-flight" : "is-rail"}">
                ${isTransfer ? `<span class="track-mid-node" title="Transfer at ${esc(route.transfer_hub.code)}"></span>` : ""}
              </div>
              <span class="track-service">${esc(t1.service_id)} · ${esc(t1.service_name)}${isTransfer ? ` + ${esc(t2.service_id)}` : ""}</span>
            </div>
            <div class="stop-block end">
              <span class="stop-time">${esc(finalArr)}${nextDays > 0 ? `<span class="day-plus">+${nextDays}</span>` : ""}</span>
              <span class="stop-code">${esc(route.dest_hub.code)} · ${esc(route.dest_hub.city)}</span>
              <span class="stop-dist">${route.dest_hub.distance_from_destination_km?.toFixed(1) ?? "0"} km away</span>
            </div>
          </div>

          ${barHtml}

          <div class="route-card-foot">
            <div class="cost-mini">
              <span>Ticket: <strong>${formatINR(transitCost)}</strong></span>
              <span>Local: <strong>${formatINR(localCost)}</strong></span>
              ${route.reach_hub_by_time ? `<span class="timing-hint">Reach hub: <strong>${esc(route.reach_hub_by_time)}</strong></span>` : `<span>Transit: <strong>${formatDuration(totalTransitMin)}</strong></span>`}
            </div>
            <button type="button" class="expand-hint" data-toggle-idx="${originalIdx}">
              ${expanded ? "Hide breakdown ▲" : "Step-by-step ▼"}
            </button>
          </div>
          ${breakdownHtml}
        </article>`;
    })
    .join("");

  document.querySelectorAll(".route-card").forEach((card) => {
    card.addEventListener("click", (e) => {
      if (e.target.closest("[data-copy-idx]") || e.target.closest("a.ext-link")) return;
      const idx = Number(card.dataset.routeIdx);
      state.selectedRouteIdx = idx;
      map.setSelectedRoute(idx);
      if (state.expandedIdx.has(idx)) state.expandedIdx.delete(idx);
      else state.expandedIdx.add(idx);
      renderResults();
    });
  });

  document.querySelectorAll("[data-copy-idx]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const route = state.result.routes[Number(btn.dataset.copyIdx)];
      try {
        await navigator.clipboard.writeText(buildRouteItineraryText(route));
        showToast("Itinerary copied to clipboard");
      } catch {
        showToast("Could not copy automatically");
      }
    });
  });
}

function renderHubsPanel(data) {
  if (!data) {
    $("hubsContent").innerHTML = `<div class="empty-atlas"><p>Pick an origin and destination to inspect nearby stations &amp; airports.</p></div>`;
    return;
  }
  const rate = state.meta?.defaults?.transfer_rate_per_km ?? 4;
  const renderList = (inc, exc, side, radiusKm, cityName) => {
    const distKey = side === "origin" ? "distance_from_origin_km" : "distance_from_destination_km";
    const row = (h, isExc) => {
      const d = Number(h[distKey] ?? 0);
      const est = Math.round(d * 1.25 * rate);
      return `
        <div class="hub-item ${isExc ? "excluded" : ""}">
          <div class="hub-item-left">
            <div class="hub-item-title">
              <span class="hub-code ${h.mode}">${esc(h.code)}</span>
              <span>${esc(h.name)}</span>
            </div>
            <div class="hub-sub">${esc(h.city)}${h.state ? `, ${esc(h.state)}` : ""} · ${esc(h.tier)} · ~₹${est} local</div>
          </div>
          <div class="hub-dist">${d.toFixed(1)} km</div>
        </div>`;
    };
    return `
      <div class="hubs-col">
        <h3>
          <span>${esc(cityName || (side === "origin" ? "Origin" : "Destination"))}</span>
          <span class="src-badge">≤${radiusKm} km</span>
        </h3>
        ${inc.length ? inc.map((h) => row(h, false)).join("") : `<div class="muted-sm">No hubs within ${radiusKm} km. Try widening the radius slider.</div>`}
        ${
          exc.length
            ? `<div class="section-label">Outside radius (${exc.slice(0, 6).length})</div>
               ${exc.slice(0, 6).map((h) => row(h, true)).join("")}`
            : ""
        }
      </div>`;
  };

  $("hubsContent").innerHTML = `
    <div class="hubs-grid">
      ${renderList(data.included_origin_hubs || [], data.excluded_origin_hubs || [], "origin", state.originRadiusKm, data.origin_city?.name || data.origin?.name)}
      ${renderList(data.included_dest_hubs || [], data.excluded_dest_hubs || [], "dest", state.destRadiusKm, data.destination_city?.name || data.dest?.name)}
    </div>`;
}

function renderComparePanel(routes) {
  if (!routes.length) {
    $("compareContent").innerHTML = `<div class="empty-atlas"><p>Run a search to compare door-to-door costs, times, and scores side by side.</p></div>`;
    return;
  }
  const maxScore = Math.max(0.1, ...routes.map((r) => r.score || 0));
  $("compareContent").innerHTML = `
    <div class="compare-wrap">
      <table class="compare-table">
        <thead>
          <tr>
            <th>#</th>
            <th>Corridor</th>
            <th>Service</th>
            <th>Status</th>
            <th>Ticket</th>
            <th>Local</th>
            <th>Total</th>
            <th>Time</th>
            <th>Fit</th>
          </tr>
        </thead>
        <tbody>
          ${routes
            .map((r, i) => {
              const t1 = r.transit_leg;
              const isTx = Boolean(r.transfer_hub && r.connecting_leg);
              const ticket = t1.cost_inr + (isTx ? r.connecting_leg.cost_inr : 0);
              const local = r.first_mile_leg.cost_inr + r.last_mile_leg.cost_inr;
              const fit = Math.max(12, Math.round((1 - (r.score || 0) / (maxScore * 1.15)) * 100));
              return `
                <tr data-cmp-idx="${i}" class="${i === state.selectedRouteIdx ? "selected" : ""}">
                  <td class="strong">#${r.rank}</td>
                  <td class="mono">${esc(r.origin_hub.code)}→${isTx ? `${esc(r.transfer_hub.code)}→` : ""}${esc(r.dest_hub.code)}</td>
                  <td>${esc(t1.service_id)} (${esc(t1.cabin_or_class)})</td>
                  <td><span class="avail-pill ${availabilityClass(t1.availability.status_type)}">${esc(t1.availability.raw_label)}</span></td>
                  <td class="mono">${formatINR(ticket)}</td>
                  <td class="mono">${formatINR(local)}</td>
                  <td class="mono strong">${formatINR(r.total_cost_inr)}</td>
                  <td class="mono">${formatDuration(r.total_duration_minutes)}</td>
                  <td><span class="score-bar"><i style="width:${fit}%"></i></span></td>
                </tr>`;
            })
            .join("")}
        </tbody>
      </table>
    </div>`;

  document.querySelectorAll("[data-cmp-idx]").forEach((tr) => {
    tr.addEventListener("click", () => {
      const idx = Number(tr.dataset.cmpIdx);
      state.selectedRouteIdx = idx;
      map.setSelectedRoute(idx);
      switchViewTab("routes");
      state.expandedIdx.add(idx);
      renderResults();
    });
  });
}

// ─── Search Execution ────────────────────────────────────────────────────────

async function runSearch() {
  const origin = $("originInput").value.trim();
  const dest = $("destInput").value.trim();
  const travelDate = $("dateInput").value.trim();
  if (!origin || !dest || !travelDate) {
    showToast("Please select origin, destination, and travel date.");
    return;
  }

  state.origin = origin;
  state.dest = dest;
  state.date = travelDate;
  syncUrlParams();

  if (state.captchaRequired && !state.captchaToken) {
    openCaptchaModal("", true);
    return;
  }

  if (state.searchAbort) state.searchAbort.abort();
  state.searchAbort = new AbortController();

  state.loading = true;
  $("btnSearch").disabled = true;
  $("searchSpinner").classList.remove("hidden");
  $("searchBtnText").textContent = "Searching…";
  renderBanners([]);
  renderLoadingSkeletons();

  const payload = {
    origin_city: origin,
    destination_city: dest,
    origin_station_code: state.originCode || null,
    destination_station_code: state.destCode || null,
    travel_date: travelDate,
    origin_radius_km: state.originRadiusKm,
    dest_radius_km: state.destRadiusKm,
    preference: state.preference,
    mode_filter: state.mode === "all" ? null : state.mode,
    max_budget_inr: state.maxBudget !== "" ? Number(state.maxBudget) : null,
    preferred_classes: state.classes.size ? [...state.classes] : null,
    strict_classes: state.strictClasses,
    depart_after: state.departAfter || null,
    depart_before: state.departBefore || null,
    arrive_after: state.arriveAfter || null,
    arrive_before: state.arriveBefore || null,
    prefer_overnight: state.preferOvernight,
    time_filter_strict: state.timeFilterStrict,
    use_mock: state.useMock,
  };

  try {
    const { data, cacheStatus, captchaUsesRemaining } = await optimizeRoutes(payload, {
      captchaToken: state.captchaToken,
      signal: state.searchAbort.signal,
      onRetry: (attempt, total) => {
        renderBanners([
          { kind: "info", text: `Waking up backend server… retrying (${attempt}/${total})` },
        ]);
      },
    });
    if (captchaUsesRemaining !== null) {
      state.captchaUsesRemaining = captchaUsesRemaining;
      if (captchaUsesRemaining <= 0) state.captchaToken = null;
      syncCaptchaPassBadge();
    }

    state.result = data;
    state.selectedRouteIdx = 0;
    state.expandedIdx = new Set([0]);
    state.resultFilter = "all";

    document.querySelectorAll("#resultFilterPills .fpill").forEach((p) => {
      p.classList.toggle("active", p.dataset.rf === "all");
    });

    $("cacheBadge").classList.toggle("hidden", cacheStatus !== "HIT");

    map.setPreviewData({
      origin: data.origin_city,
      dest: data.destination_city,
      originRadiusKm: state.originRadiusKm,
      destRadiusKm: state.destRadiusKm,
      included_origin_hubs: data.included_origin_hubs,
      excluded_origin_hubs: data.excluded_origin_hubs,
      included_dest_hubs: data.included_dest_hubs,
      excluded_dest_hubs: data.excluded_dest_hubs,
    });
    map.setRoutes(data.routes || [], 0);
    $("corridorText").textContent = `${data.origin_city.name} → ${data.destination_city.name} · ${data.routes.length} routes`;

    const banners = (data.warnings || []).map((text) => ({ kind: "warn", text }));
    renderBanners(banners);
    renderResults();
    saveRecentSearch({
      origin: data.origin_city.name,
      originCode: state.originCode,
      dest: data.destination_city.name,
      destCode: state.destCode,
      date: travelDate,
      mode: state.mode,
      preference: state.preference,
    });
  } catch (err) {
    if (err && err.name === "AbortError") return;
    if (err && err.captchaRequired) {
      state.captchaToken = null;
      state.captchaUsesRemaining = 0;
      syncCaptchaPassBadge();
      openCaptchaModal(err.message || "Please verify CAPTCHA to continue.", true);
      return;
    }
    if (err && err.status === 401) {
      renderBanners([
        { kind: "error", text: "Unauthorized: enter your APP_CLIENT_TOKEN in Settings to search." },
      ]);
      openModal("settingsModal");
    } else {
      renderBanners([{ kind: "error", text: err.message || "Search failed." }]);
    }
    state.result = null;
    map.clearRoutes();
    renderEmptyState();
  } finally {
    state.loading = false;
    $("btnSearch").disabled = false;
    $("searchSpinner").classList.add("hidden");
    syncCtaLabel();
  }
}

function applyQuickJourney(from, to, dateStr, mode, pref, fromCode = "", toCode = "") {
  state.origin = from;
  state.originCode = fromCode;
  state.dest = to;
  state.destCode = toCode;
  state.date = dateStr || state.date;
  state.mode = mode || state.mode;
  state.preference = pref || state.preference;

  $("originInput").value = state.origin;
  $("destInput").value = state.dest;
  syncInputAffordances("origin");
  syncInputAffordances("dest");
  $("dateInput").value = state.date;
  document.querySelectorAll(".seg-btn").forEach((b) => {
    const active = b.dataset.mode === state.mode;
    b.classList.toggle("active", active);
    b.setAttribute("aria-pressed", String(active));
  });
  document.querySelectorAll(".pref-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.pref === state.preference);
  });
  syncCtaLabel();
  syncDateWindowBadge();
  runSearch();
}

// ─── Saved & History ─────────────────────────────────────────────────────────

function saveRecentSearch(entry) {
  const list = readJsonStore(STORAGE_KEYS.recent, []).filter(
    (x) => !(x.origin === entry.origin && x.dest === entry.dest && x.date === entry.date)
  );
  list.unshift({ ...entry, ts: Date.now() });
  writeJsonStore(STORAGE_KEYS.recent, list.slice(0, 8));
  refreshSavedDot();
}

function saveCurrentRouteFavorite() {
  if (!state.result) return;
  const favs = readJsonStore(STORAGE_KEYS.saved, []);
  const entry = {
    origin: state.result.origin_city.name,
    originCode: state.originCode,
    dest: state.result.destination_city.name,
    destCode: state.destCode,
    date: state.date,
    mode: state.mode,
    preference: state.preference,
    bestPrice: state.result.routes?.[0]?.total_cost_inr || null,
  };
  const deduped = favs.filter((f) => !(f.origin === entry.origin && f.dest === entry.dest));
  deduped.unshift(entry);
  writeJsonStore(STORAGE_KEYS.saved, deduped.slice(0, 12));
  refreshSavedDot();
  showToast(`Saved ${entry.origin} → ${entry.dest}`);
}

function refreshSavedDot() {
  const favs = readJsonStore(STORAGE_KEYS.saved, []);
  $("savedCountDot").classList.toggle("hidden", favs.length === 0);
}

function openSavedModal() {
  const favs = readJsonStore(STORAGE_KEYS.saved, []);
  const recent = readJsonStore(STORAGE_KEYS.recent, []);
  const body = $("savedModalBody");
  const row = (item, kind, idx) => `
    <div class="saved-item">
      <div>
        <strong>${esc(item.origin)} → ${esc(item.dest)}</strong>
        <div class="muted-sm">${esc(item.date)} · ${esc(item.mode)} · ${esc(item.preference)}${item.bestPrice ? ` · from ${formatINR(item.bestPrice)}` : ""}</div>
      </div>
      <button type="button" class="btn-secondary" data-load-${kind}="${idx}">Open</button>
    </div>`;
  body.innerHTML = `
    <div class="section-label">Saved Corridors (${favs.length})</div>
    ${favs.length ? favs.map((f, i) => row(f, "fav", i)).join("") : `<div class="muted-sm">No saved corridors yet.</div>`}
    <div class="section-label">Recent Searches (${recent.length})</div>
    ${recent.length ? recent.map((r, i) => row(r, "rec", i)).join("") : `<div class="muted-sm">No recent searches yet.</div>`}`;

  body.querySelectorAll("[data-load-fav]").forEach((btn) =>
    btn.addEventListener("click", () => {
      const f = favs[Number(btn.dataset.loadFav)];
      closeModal("savedModal");
      applyQuickJourney(f.origin, f.dest, f.date, f.mode, f.preference, f.originCode || "", f.destCode || "");
    })
  );
  body.querySelectorAll("[data-load-rec]").forEach((btn) =>
    btn.addEventListener("click", () => {
      const r = recent[Number(btn.dataset.loadRec)];
      closeModal("savedModal");
      applyQuickJourney(r.origin, r.dest, r.date, r.mode, r.preference, r.originCode || "", r.destCode || "");
    })
  );
  openModal("savedModal");
}

// ─── Tabs & Modals ───────────────────────────────────────────────────────────

function switchViewTab(tab) {
  document.querySelectorAll(".vtab").forEach((btn) => {
    const active = btn.dataset.vtab === tab;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", String(active));
  });
  $("panelRoutes").classList.toggle("hidden", tab !== "routes");
  $("panelHubs").classList.toggle("hidden", tab !== "hubs");
  $("panelCompare").classList.toggle("hidden", tab !== "compare");
}

function openModal(id) {
  $(id).classList.remove("hidden");
}

function closeModal(id) {
  $(id).classList.add("hidden");
  if (id === "captchaModal") stopCaptchaTimer();
}

// ─── Wire Events & Init ──────────────────────────────────────────────────────

function bindEvents() {
  $("brandHome").addEventListener("click", () => {
    state.result = null;
    map.clearRoutes();
    map.resetView();
    renderBanners([]);
    renderEmptyState();
    switchViewTab("routes");
  });

  $("btnTheme").addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme") || "light";
    setTheme(cur === "dark" ? "light" : "dark");
  });

  $("demoModeBadge").addEventListener("click", () => {
    state.useMock = !state.useMock;
    writeJsonStore(STORAGE_KEYS.mock, state.useMock);
    syncDemoUI();
    showToast(state.useMock ? "Demo mode enabled (mock data)" : "Live API mode enabled");
  });

  $("btnSwap").addEventListener("click", () => {
    $("btnSwap").classList.toggle("is-rotated");
    const tmp = $("originInput").value;
    $("originInput").value = $("destInput").value;
    $("destInput").value = tmp;
    state.origin = $("originInput").value;
    state.dest = $("destInput").value;
    const tmpCode = state.originCode;
    state.originCode = state.destCode;
    state.destCode = tmpCode;
    syncInputAffordances("origin");
    syncInputAffordances("dest");
    schedulePreview();
  });

  $("dateInput").addEventListener("change", () => {
    state.date = $("dateInput").value;
    syncDateWindowBadge();
  });

  document.querySelectorAll(".chip-btn[data-days]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const days = Number(btn.dataset.days);
      state.date = isoDaysAhead(days);
      $("dateInput").value = state.date;
      if (days > 60 && state.mode === "rail") {
        state.mode = "all";
        document.querySelectorAll(".seg-btn").forEach((b) => {
          const active = b.dataset.mode === "all";
          b.classList.toggle("active", active);
          b.setAttribute("aria-pressed", String(active));
        });
        syncCtaLabel();
      }
      syncDateWindowBadge();
    });
  });

  document.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.mode = btn.dataset.mode;
      document.querySelectorAll(".seg-btn").forEach((b) => {
        const active = b === btn;
        b.classList.toggle("active", active);
        b.setAttribute("aria-pressed", String(active));
      });
      syncCtaLabel();
    });
  });

  document.querySelectorAll(".pref-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.preference = btn.dataset.pref;
      document.querySelectorAll(".pref-btn").forEach((b) => b.classList.toggle("active", b === btn));
    });
  });

  $("btnFilters").addEventListener("click", () => {
    const panel = $("advancedPanel");
    const willOpen = panel.classList.contains("hidden");
    panel.classList.toggle("hidden", !willOpen);
    $("btnFilters").classList.toggle("active", willOpen);
    $("btnFilters").setAttribute("aria-expanded", String(willOpen));
  });

  $("originRadius").addEventListener("input", (e) => {
    state.originRadiusKm = Number(e.target.value);
    $("originRadiusVal").textContent = `${state.originRadiusKm} km`;
    updateActiveFilterCount();
    schedulePreview();
  });

  $("destRadius").addEventListener("input", (e) => {
    state.destRadiusKm = Number(e.target.value);
    $("destRadiusVal").textContent = `${state.destRadiusKm} km`;
    updateActiveFilterCount();
    schedulePreview();
  });

  $("budgetInput").addEventListener("input", (e) => {
    state.maxBudget = e.target.value.trim();
    updateActiveFilterCount();
  });

  $("btnClearBudget").addEventListener("click", () => {
    state.maxBudget = "";
    $("budgetInput").value = "";
    updateActiveFilterCount();
  });

  document.querySelectorAll(".cls-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const cls = chip.dataset.cls;
      if (state.classes.has(cls)) state.classes.delete(cls);
      else state.classes.add(cls);
      chip.classList.toggle("active", state.classes.has(cls));
      updateActiveFilterCount();
    });
  });

  document.querySelectorAll("[data-preset]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.classes = new Set(CLASS_PRESETS[btn.dataset.preset] || []);
      document.querySelectorAll(".cls-chip").forEach((c) => {
        c.classList.toggle("active", state.classes.has(c.dataset.cls));
      });
      updateActiveFilterCount();
    });
  });

  $("strictClasses").addEventListener("change", (e) => {
    state.strictClasses = e.target.checked;
    updateActiveFilterCount();
  });

  const syncTimeInputs = () => {
    $("departAfter").value = state.departAfter;
    $("departBefore").value = state.departBefore;
    $("arriveAfter").value = state.arriveAfter;
    $("arriveBefore").value = state.arriveBefore;
    $("preferOvernight").checked = state.preferOvernight;
    $("timeFilterStrict").checked = state.timeFilterStrict;
  };
  document.querySelectorAll("#timePresets [data-tw]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = TIME_PRESETS[btn.dataset.tw] || TIME_PRESETS.any;
      state.departAfter = p.da;
      state.departBefore = p.db;
      state.arriveAfter = p.aa;
      state.arriveBefore = p.ab;
      state.preferOvernight = p.ov;
      syncTimeInputs();
      document.querySelectorAll("#timePresets [data-tw]").forEach((b) => {
        b.classList.toggle("active", b === btn);
      });
      updateActiveFilterCount();
    });
  });
  [
    ["departAfter", "departAfter"],
    ["departBefore", "departBefore"],
    ["arriveAfter", "arriveAfter"],
    ["arriveBefore", "arriveBefore"],
  ].forEach(([id, key]) => {
    $(id).addEventListener("input", (e) => {
      state[key] = e.target.value;
      document.querySelectorAll("#timePresets [data-tw]").forEach((b) => b.classList.remove("active"));
      updateActiveFilterCount();
    });
  });
  $("preferOvernight").addEventListener("change", (e) => {
    state.preferOvernight = e.target.checked;
    updateActiveFilterCount();
  });
  $("timeFilterStrict").addEventListener("change", (e) => {
    state.timeFilterStrict = e.target.checked;
    updateActiveFilterCount();
  });

  $("searchForm").addEventListener("submit", (e) => {
    e.preventDefault();
    runSearch();
  });

  document.querySelectorAll(".vtab").forEach((btn) => {
    btn.addEventListener("click", () => switchViewTab(btn.dataset.vtab));
  });

  document.querySelectorAll(".mobile-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      const pane = btn.dataset.pane;
      document.querySelector(".workspace").setAttribute("data-active-pane", pane);
      document.querySelectorAll(".mobile-tab").forEach((b) => {
        const active = b === btn;
        b.classList.toggle("active", active);
        b.setAttribute("aria-selected", String(active));
      });
      if (pane === "hubs") switchViewTab("hubs");
      else if (pane === "results") switchViewTab("routes");
      else map._resize();
    });
  });

  document.querySelectorAll("#resultFilterPills .fpill").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.resultFilter = btn.dataset.rf;
      document.querySelectorAll("#resultFilterPills .fpill").forEach((b) => {
        b.classList.toggle("active", b === btn);
      });
      renderResults();
    });
  });

  $("sortSelect").addEventListener("change", (e) => {
    state.sortBy = e.target.value;
    renderResults();
  });

  $("mapZoomIn").addEventListener("click", () => map.zoomBy(1.35));
  $("mapZoomOut").addEventListener("click", () => map.zoomBy(1 / 1.35));
  $("mapFitRoute").addEventListener("click", () => map.fitCorridor());
  $("mapReset").addEventListener("click", () => map.resetView());

  $("btnSaveSearch").addEventListener("click", saveCurrentRouteFavorite);
  $("btnSaved").addEventListener("click", openSavedModal);
  $("btnSettings").addEventListener("click", () => openModal("settingsModal"));
  $("btnShortcuts").addEventListener("click", () => openModal("shortcutsModal"));

  $("btnShare").addEventListener("click", async () => {
    syncUrlParams();
    const shareUrl = new URL(window.location.href);
    shareUrl.searchParams.set("autorun", "1");
    try {
      await navigator.clipboard.writeText(shareUrl.toString());
      showToast("Shareable search link copied!");
    } catch {
      showToast("URL updated in address bar.");
    }
  });

  $("captchaForm").addEventListener("submit", handleCaptchaSubmit);
  $("btnCaptchaRefresh").addEventListener("click", () => loadNewCaptcha());

  $("settingMockMode").addEventListener("change", (e) => {
    state.useMock = e.target.checked;
    writeJsonStore(STORAGE_KEYS.mock, state.useMock);
    syncDemoUI();
  });

  $("settingStationsOnly").addEventListener("change", (e) => {
    state.stationsOnly = e.target.checked;
    writeJsonStore(STORAGE_KEYS.stationsOnly, state.stationsOnly);
  });

  $("settingRemoteGeo").addEventListener("change", (e) => {
    state.remoteGeo = e.target.checked;
    writeJsonStore(STORAGE_KEYS.remoteGeo, state.remoteGeo);
  });

  $("settingApiToken").addEventListener("input", (e) => {
    try {
      localStorage.setItem(STORAGE_KEYS.token, e.target.value.trim());
    } catch {}
    schedulePreview();
  });

  $("btnClearLocalData").addEventListener("click", () => {
    localStorage.removeItem(STORAGE_KEYS.recent);
    localStorage.removeItem(STORAGE_KEYS.saved);
    refreshSavedDot();
    if (!state.result) renderEmptyState();
    showToast("Cleared saved journeys and history");
  });

  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
  });

  document.querySelectorAll(".modal-backdrop").forEach((backdrop) => {
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) closeModal(backdrop.id);
    });
  });

  document.addEventListener("keydown", (e) => {
    const tag = (document.activeElement?.tagName || "").toLowerCase();
    const inInput = tag === "input" || tag === "textarea" || tag === "select";

    if (e.key === "Escape") {
      document.querySelectorAll(".modal-backdrop").forEach((m) => m.classList.add("hidden"));
      stopCaptchaTimer();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      runSearch();
      return;
    }
    if (inInput) return;
    if (e.key === "/") {
      e.preventDefault();
      $("originInput").focus();
      $("originInput").select();
    } else if (e.key.toLowerCase() === "s") {
      $("btnSwap").click();
    } else if (e.key.toLowerCase() === "t") {
      $("btnTheme").click();
    } else if (e.key.toLowerCase() === "f") {
      map.fitCorridor();
    } else if (e.key === "?") {
      openModal("shortcutsModal");
    }
  });
}

async function init() {
  // Restore local preferences
  const savedMock = readJsonStore(STORAGE_KEYS.mock, null);
  const savedRemoteGeo = readJsonStore(STORAGE_KEYS.remoteGeo, true);
  const savedStationsOnly = readJsonStore(STORAGE_KEYS.stationsOnly, false);
  if (savedMock !== null) state.useMock = Boolean(savedMock);
  state.remoteGeo = Boolean(savedRemoteGeo);
  state.stationsOnly = Boolean(savedStationsOnly);
  $("settingRemoteGeo").checked = state.remoteGeo;
  $("settingStationsOnly").checked = state.stationsOnly;
  try {
    $("settingApiToken").value = localStorage.getItem(STORAGE_KEYS.token) || "";
  } catch {}

  const autoRun = loadFromUrlParams();

  // Populate inputs
  $("originInput").value = state.origin;
  $("destInput").value = state.dest;
  $("dateInput").value = state.date;
  $("originRadius").value = String(state.originRadiusKm);
  $("destRadius").value = String(state.destRadiusKm);
  $("originRadiusVal").textContent = `${state.originRadiusKm} km`;
  $("destRadiusVal").textContent = `${state.destRadiusKm} km`;
  $("budgetInput").value = state.maxBudget;
  $("departAfter").value = state.departAfter;
  $("departBefore").value = state.departBefore;
  $("arriveAfter").value = state.arriveAfter;
  $("arriveBefore").value = state.arriveBefore;
  $("preferOvernight").checked = state.preferOvernight;
  $("timeFilterStrict").checked = state.timeFilterStrict;

  document.querySelectorAll(".seg-btn").forEach((b) => {
    const active = b.dataset.mode === state.mode;
    b.classList.toggle("active", active);
    b.setAttribute("aria-pressed", String(active));
  });
  document.querySelectorAll(".pref-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.pref === state.preference);
  });

  setupCombobox("originInput", "originMenu", "originCodeBadge", "originClear", "origin");
  setupCombobox("destInput", "destMenu", "destCodeBadge", "destClear", "dest");
  syncInputAffordances("origin");
  syncInputAffordances("dest");
  bindEvents();
  syncDemoUI();
  syncCtaLabel();
  syncDateWindowBadge();
  syncCaptchaPassBadge();
  updateActiveFilterCount();
  refreshSavedDot();
  renderEmptyState();

  // Load server meta (defaults, station counts, API key readiness)
  try {
    const meta = await fetchMeta();
    state.meta = meta;
    const cap = meta.capabilities || {};
    state.captchaRequired = cap.captcha_required !== false;
    $("transferRateLabel").textContent = String(meta.defaults?.transfer_rate_per_km ?? 4);
    $("coverageMeta").textContent = `${Number(cap.railway_stations || 0).toLocaleString("en-IN")} rail stations (main DB) · ${cap.curated_cities} cities${cap.remote_geocoding ? " · live map search" : ""}`;
    $("corridorText").textContent = `${Number(cap.railway_stations || 0).toLocaleString("en-IN")} stations indexed across India`;

    // Prompt clearly if server requires APP_CLIENT_TOKEN and browser hasn't saved one yet
    let storedToken = "";
    try {
      storedToken = (localStorage.getItem(STORAGE_KEYS.token) || "").trim();
    } catch {}
    if (cap.auth_required && !storedToken) {
      renderBanners([
        {
          kind: "info",
          text: "This deployment requires an App Token — click Settings (⚙) and enter your APP_CLIENT_TOKEN to enable live search.",
        },
      ]);
    } else if (savedMock === null && !cap.live_rail_ready && !cap.live_flight_ready) {
      // Auto-enable demo mode when no live API keys are configured on this server
      state.useMock = true;
      syncDemoUI();
      renderBanners([
        {
          kind: "info",
          text: "No live API keys detected on server — Demo Mode is enabled so you can explore real pan-India stations and sample routes right away. Add IRCTC_DEV_API_KEY / IGNAV_API_KEY in .env for live seat availability.",
        },
      ]);
    }
    syncDateWindowBadge();
  } catch {
    $("coverageMeta").textContent = "Pan-India multi-modal journey optimizer";
  }

  await loadNearbyPreview();
  if (autoRun) runSearch();

  // Register lightweight service worker for offline shell
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
}

init();
