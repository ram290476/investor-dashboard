// Account menu, the Settings pop-up, and the separate Data refresh pop-up.
// Settings holds Watchlist, Theme & display, Profile & time zone, and (admins only) Admin.
// Data refresh is its own larger pop-up. Changes autosave through PUT /prefs.

import { PERIODS, isNumericValue, sessionReturn, validBars } from "./chart-period.js";
import { paintFundFlagOutcome, renderFundFlagAdmin, resetConfirmText, selectFundFlagRow, syncFundFlagTable } from "./fund-flag-admin.js";
import { sparkline } from "./sparkline.js";
import { DEFAULT_THEME, THEMES, themeProperties } from "./theme.js";
import {
  MAX_PINNED,
  MAX_TICKERS,
  PALETTES,
  PIN_LIMIT_MESSAGE,
  ADMIN_TAB,
  SETTINGS_TABS,
  accountMenuModel,
  settingsTabs,
  TIME_ZONE_PICKS,
  addTicker,
  canRemove,
  historyState,
  moveTicker,
  parseSettingsHash,
  lastRunLabel,
  nextRunLabel,
  refreshSummary,
  removeTicker,
  restoreTicker,
  settingsHash,
  tabAfterKey,
  timeZoneLabel,
  togglePin,
  tickerLimitMessage,
  validateNewTicker,
} from "./settings-model.js";

const REORDER_DEBOUNCE_MS = 400;
const UNDO_MS = 5000;
const FOCUSABLE = 'button:not([disabled]), input:not([disabled]), select:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])';

function el(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined && text !== null) element.textContent = String(text);
  return element;
}

function button(label, className, onClick, key) {
  const element = el("button", className, label);
  element.type = "button";
  if (key) element.dataset.key = key;
  element.addEventListener("click", onClick);
  return element;
}

function copyPrefs(prefs) {
  return {
    ...prefs,
    tickers: [...prefs.tickers],
    pinned: [...(prefs.pinned || [])],
    display: { ...prefs.display },
    chart_settings: Object.fromEntries(
      Object.entries(prefs.chart_settings || {}).map(([ticker, settings]) => [
        ticker,
        { overlays: [...(settings.overlays || [])], lanes: [...(settings.lanes || [])] },
      ]),
    ),
  };
}

/**
 * ctx: { session, putPrefs(body), getPrefs(), onPrefsChange(), onTickerAdded(ticker), onUnauthorized(),
 *        onSaveError(message, reopen),
 *        signOut(), formatPrice(n), formatPercent(n, digits), displayPrice(row), formatTime(value, timeZone),
 *        browserTimeZone() }
 */
export function createAccountSettings(ctx) {
  const { session } = ctx;
  let backdrop = null;
  let dialog = null;
  let panel = null;
  let tabButtons = [];
  let saveNote = null;
  let live = null;
  let toast = null;
  let activeTab = "tickers";
  let opener = null;
  let confirmed = null;
  let saving = false;
  let dirty = false;
  let timer = null;
  let undoTimer = null;
  let tabError = null;
  let addedSinceSave = [];
  let addDraft = "";
  let addError = "";
  let dragTicker = null;
  let refreshBackdrop = null;
  let refreshDialog = null;
  let refreshPanel = null;
  let refreshLive = null;
  let openKind = null;

  const isOpen = () => openKind !== null;
  // Admin tab: visible only when ctx.isAdmin() (metric-approval admin check; never the demo account).
  const isAdmin = () => Boolean(ctx.isAdmin?.());
  const visibleTabs = () => settingsTabs(isAdmin());
  const fundFlag = { selected: null, outcomes: {} };
  let watchSelection = null;

  function announce(message) {
    if (!live) return;
    live.textContent = "";
    window.setTimeout(() => (live.textContent = message), 30);
  }

  function setSaveNote(text, tone = "") {
    if (!saveNote) return;
    saveNote.textContent = text;
    saveNote.className = `settings-save ${tone}`.trim();
  }

  // ---------------------------------------------------------------- persistence
  function commit(next, { debounce = false, message = "", added = null } = {}) {
    session.prefs = next;
    tabError = null;
    if (added) addedSinceSave.push(added);
    dirty = true;
    setSaveNote("Saving…");
    if (message) announce(message);
    ctx.onPrefsChange();
    // Patch the open tab. Rebuilding it on each click dropped scroll, focus
    // and the visible selection (issue 303).
    syncActivePanel();
    window.clearTimeout(timer);
    if (debounce) timer = window.setTimeout(flush, REORDER_DEBOUNCE_MS);
    else flush();
  }

  async function flush() {
    window.clearTimeout(timer);
    timer = null;
    if (saving || !dirty) return;
    saving = true;
    dirty = false;
    const sent = copyPrefs(session.prefs);
    const added = addedSinceSave;
    addedSinceSave = [];
    try {
      const saved = await ctx.putPrefs({
        tickers: sent.tickers,
        pinned: sent.pinned,
        display: sent.display,
        chart_settings: sent.chart_settings,
        version: confirmed.version,
      });
      confirmed = copyPrefs(saved);
      // Keep edits made while this request was in flight; they go out next with the new version.
      session.prefs = dirty ? { ...session.prefs, version: saved.version } : copyPrefs(saved);
      setSaveNote(dirty ? "Saving…" : "Saved", dirty ? "" : "ok");
      added.forEach((ticker) => ctx.onTickerAdded(ticker));
    } catch (error) {
      window.clearTimeout(timer);
      dirty = false;
      addedSinceSave = [];
      if (error.sessionExpired) {
        ctx.onUnauthorized();
        return;
      }
      if (error.status === 409) {
        try {
          const fresh = await ctx.getPrefs();
          confirmed = copyPrefs(fresh);
          session.prefs = copyPrefs(fresh);
          tabError = { message: "Settings changed in another tab. Reloaded.", tone: "notice" };
        } catch (reloadError) {
          session.prefs = copyPrefs(confirmed);
          tabError = { message: reloadError.message, retry: () => commit(sent) };
        }
      } else {
        session.prefs = copyPrefs(confirmed);
        tabError = { message: error.message, retry: () => commit({ ...sent, version: confirmed.version }) };
      }
      setSaveNote(error.status === 409 ? "Reloaded" : "Not saved", "error");
      ctx.onPrefsChange();
      if (isOpen()) {
        announce(tabError.message);
        syncActivePanel();
      } else {
        // The dialog closed before the save finished; say so on the page, with a way back.
        ctx.onSaveError(`Settings not saved: ${tabError.message}`, () => open(activeTab, "account"));
      }
    } finally {
      saving = false;
      if (dirty && !timer) flush();
    }
  }

  // ---------------------------------------------------------------- dialog shell
  function build() {
    backdrop = el("div", "settings-backdrop");
    backdrop.hidden = true;
    backdrop.addEventListener("mousedown", (event) => {
      if (event.target !== backdrop) return;
      // Keep the browser from moving focus to the backdrop so close() can restore it to the opener.
      event.preventDefault();
      close();
    });
    dialog = el("div", "settings-dialog");
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("aria-modal", "true");
    dialog.setAttribute("aria-labelledby", "settings-title");
    dialog.addEventListener("keydown", onDialogKeydown);

    const head = el("div", "settings-head");
    head.append(el("h2", "", "Account settings"));
    head.querySelector("h2").id = "settings-title";
    saveNote = el("span", "settings-save");
    saveNote.setAttribute("aria-hidden", "true");
    const closeButton = button("✕", "settings-close", close);
    closeButton.setAttribute("aria-label", "Close account settings");
    head.append(saveNote, closeButton);

    const tablist = el("div", "settings-tabs");
    tablist.setAttribute("role", "tablist");
    tablist.setAttribute("aria-label", "Settings sections");
    tabButtons = [...SETTINGS_TABS, ADMIN_TAB].map((tab) => {
      const tabButton = button(tab.label, "settings-tab", () => selectTab(tab.id));
      tabButton.id = `settings-tab-${tab.id}`;
      tabButton.dataset.tab = tab.id;
      tabButton.setAttribute("role", "tab");
      tabButton.setAttribute("aria-controls", "settings-panel");
      tabButton.addEventListener("keydown", (event) => {
        const next = tabAfterKey(tab.id, event.key, visibleTabs());
        if (!next) return;
        event.preventDefault();
        selectTab(next);
        tabButtons.find((item) => item.dataset.tab === next)?.focus();
      });
      return tabButton;
    });
    tablist.append(...tabButtons);

    panel = el("div", "settings-panel");
    panel.id = "settings-panel";
    panel.setAttribute("role", "tabpanel");
    panel.tabIndex = 0;

    toast = el("div", "settings-toast");
    toast.hidden = true;
    live = el("p", "visually-hidden");
    live.setAttribute("aria-live", "polite");

    dialog.append(head, tablist, panel, toast, live);
    backdrop.append(dialog);
    document.body.append(backdrop);
  }

  function onDialogKeydown(event) {
    if (event.key === "Escape") {
      event.preventDefault();
      close();
      return;
    }
    if (event.key !== "Tab") return;
    const host = event.currentTarget;
    const items = [...host.querySelectorAll(FOCUSABLE)].filter((item) => !item.closest("[hidden]"));
    if (!items.length) return;
    const first = items[0];
    const last = items.at(-1);
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  function selectTab(tabId) {
    const activeTabBefore = activeTab;
    activeTab = visibleTabs().some((tab) => tab.id === tabId) ? tabId : "tickers";
    tabButtons.forEach((tabButton) => {
      tabButton.hidden = !visibleTabs().some((tab) => tab.id === tabButton.dataset.tab);
      const selected = tabButton.dataset.tab === activeTab;
      tabButton.setAttribute("aria-selected", String(selected));
      tabButton.tabIndex = selected ? 0 : -1;
    });
    panel.setAttribute("aria-labelledby", `settings-tab-${activeTab}`);
    if (tabId !== activeTabBefore) tabError = null;
    history.replaceState(history.state, "", settingsHash(activeTab));
    // A new tab starts at the top. Re-rendering the same tab keeps its scroll.
    renderPanel({ keepPlace: activeTab === activeTabBefore });
    revealActiveTab();
  }

  function revealActiveTab() {
    const activeButton = tabButtons.find((tabButton) => tabButton.dataset.tab === activeTab);
    const tablist = activeButton?.closest(".settings-tabs");
    if (!activeButton || !tablist || tablist.clientWidth === 0) return;
    const left = activeButton.offsetLeft;
    const right = left + activeButton.offsetWidth;
    const viewRight = tablist.scrollLeft + tablist.clientWidth;
    if (left < tablist.scrollLeft) tablist.scrollLeft = left;
    else if (right > viewRight) tablist.scrollLeft = right - tablist.clientWidth;
  }

  function holdModal() {
    document.body.classList.add("modal-open");
    document.querySelector("#app")?.setAttribute("inert", "");
  }

  function releaseModal(restore) {
    document.body.classList.remove("modal-open");
    document.querySelector("#app")?.removeAttribute("inert");
    if (parseSettingsHash(location.hash)) history.replaceState(history.state, "", location.pathname + location.search);
    if (restore) document.querySelector(`[data-opener="${opener}"]`)?.focus();
  }

  function suspend() {
    if (openKind === "settings" && backdrop) {
      flush();
      hideToast();
      backdrop.hidden = true;
    }
    if (openKind === "refresh" && refreshBackdrop) refreshBackdrop.hidden = true;
    openKind = null;
  }

  function buildRefresh() {
    refreshBackdrop = el("div", "settings-backdrop");
    refreshBackdrop.hidden = true;
    refreshBackdrop.addEventListener("mousedown", (event) => {
      if (event.target !== refreshBackdrop) return;
      event.preventDefault();
      close();
    });
    refreshDialog = el("div", "settings-dialog refresh-dialog");
    refreshDialog.setAttribute("role", "dialog");
    refreshDialog.setAttribute("aria-modal", "true");
    refreshDialog.setAttribute("aria-labelledby", "refresh-title");
    refreshDialog.addEventListener("keydown", onDialogKeydown);

    const head = el("div", "settings-head");
    const title = el("h2", "", "Data refresh");
    title.id = "refresh-title";
    const closeButton = button("✕", "settings-close", close);
    closeButton.setAttribute("aria-label", "Close data refresh");
    head.append(title, closeButton);

    refreshPanel = el("div", "settings-panel");
    refreshPanel.id = "refresh-panel";
    refreshLive = el("p", "visually-hidden");
    refreshLive.setAttribute("aria-live", "polite");
    refreshDialog.append(head, refreshPanel, refreshLive);
    refreshBackdrop.append(refreshDialog);
    document.body.append(refreshBackdrop);
  }

  function renderRefreshPanel() {
    if (!refreshPanel) return;
    const place = capturePlace(refreshPanel);
    refreshPanel.replaceChildren(...renderRefreshTab());
    restorePlace(refreshPanel, place);
  }

  function openSettings(tabId, from) {
    if (!session.prefs) return;
    if (openKind === "refresh") suspend();
    if (!backdrop) build();
    opener = from || "account";
    confirmed = copyPrefs(session.prefs);
    if (session.settingsError) {
      session.settingsError = null;
      ctx.onPrefsChange();
    }
    setSaveNote("");
    backdrop.hidden = false;
    holdModal();
    openKind = "settings";
    selectTab(tabId);
    tabButtons.find((tabButton) => tabButton.dataset.tab === activeTab)?.focus();
  }

  function openRefresh(from) {
    if (!session.prefs) return;
    if (openKind === "settings") suspend();
    if (!refreshBackdrop) buildRefresh();
    opener = from || "account";
    refreshBackdrop.hidden = false;
    holdModal();
    openKind = "refresh";
    history.replaceState(history.state, "", settingsHash("refresh"));
    renderRefreshPanel();
    refreshDialog.querySelector(".settings-close")?.focus();
  }

  function open(tabId = "tickers", from = null) {
    if (tabId === "refresh") openRefresh(from);
    else openSettings(tabId, from);
  }

  function close() {
    if (!isOpen()) return;
    const kind = openKind;
    suspend();
    if (kind === "settings" || kind === "refresh") releaseModal(true);
  }

  function byKey(root, key) {
    if (!root || !key) return null;
    return [...root.querySelectorAll("[data-key]")].find((node) => node.dataset.key === key) || null;
  }

  function focusWithoutScroll(node) {
    if (!node || typeof node.focus !== "function") return;
    try {
      node.focus({ preventScroll: true });
    } catch {
      node.focus();
    }
  }

  // Scroll positions are keyed by class so a rebuilt tree can be put back.
  // The panel itself and inner boxes (the fund-flag list, the refresh table) both count.
  function capturePlace(root) {
    const boxes = [];
    const walk = (node) => {
      const top = Number(node.scrollTop) || 0;
      const left = Number(node.scrollLeft) || 0;
      if (top || left) {
        boxes.push({
          className: node === root ? "settings-panel" : String(node.className || ""),
          id: node.id || "",
          top,
          left,
        });
      }
      for (const child of node.children || []) walk(child);
    };
    walk(root);
    const active = root.contains(document.activeElement) ? document.activeElement : null;
    return {
      boxes,
      focusKey: active?.dataset?.key || "",
      selectionStart: active && typeof active.selectionStart === "number" ? active.selectionStart : null,
      selectionEnd: active && typeof active.selectionEnd === "number" ? active.selectionEnd : null,
    };
  }

  function applyScroll(root, place) {
    const buckets = new Map();
    for (const box of place.boxes || []) {
      const key = box.className || (box.id ? `#${box.id}` : "");
      if (!key) continue;
      if (!buckets.has(key)) buckets.set(key, []);
      buckets.get(key).push(box);
    }
    const seen = new Map();
    const walk = (node) => {
      const key = node === root ? "settings-panel" : (String(node.className || "") || (node.id ? `#${node.id}` : ""));
      const bucket = key ? buckets.get(key) : null;
      if (bucket) {
        const used = seen.get(key) || 0;
        const box = bucket[used];
        if (box) {
          node.scrollTop = box.top;
          node.scrollLeft = box.left;
          seen.set(key, used + 1);
        }
      }
      for (const child of node.children || []) walk(child);
    };
    walk(root);
  }

  function restorePlace(root, place) {
    if (!root || !place) return;
    applyScroll(root, place);
    if (place.focusKey) {
      const target = byKey(root, place.focusKey);
      focusWithoutScroll(target && !target.disabled ? target : root);
      if (target && place.selectionStart != null && typeof target.setSelectionRange === "function") {
        try {
          target.setSelectionRange(place.selectionStart, place.selectionEnd ?? place.selectionStart);
        } catch {
          // Number inputs and buttons have no selection range.
        }
      }
    }
    applyScroll(root, place);
  }

  // Full rebuild. Tab changes start at the top; every other rebuild puts scroll and focus back.
  function renderPanel({ keepPlace = true } = {}) {
    if (!panel) return;
    const place = keepPlace ? capturePlace(panel) : null;
    panel.replaceChildren();
    if (tabError) panel.append(renderTabError());
    if (activeTab === "tickers") panel.append(...renderTickersTab());
    if (activeTab === "theme") panel.append(...renderThemeTab());
    if (activeTab === "profile") panel.append(...renderProfileTab());
    if (activeTab === ADMIN_TAB.id && isAdmin()) panel.append(renderAdminTab());
    panel.dataset.activeTab = activeTab;
    if (activeTab === "tickers") markWatchRow(watchSelection);
    if (place) restorePlace(panel, place);
  }

  function pressGroup(group, key) {
    if (!group) return;
    for (const item of group.querySelectorAll("[data-key]")) {
      const on = item.dataset.key === key;
      item.setAttribute("aria-pressed", String(on));
      item.classList.toggle("is-selected", on);
    }
  }

  function markWatchRow(ticker) {
    const list = panel?.querySelector(".my-tickers");
    if (!list) return;
    for (const row of list.querySelectorAll(".my-ticker")) {
      const on = Boolean(ticker) && row.dataset.ticker === ticker;
      row.classList.toggle("is-selected", on);
      if (on) row.setAttribute("aria-selected", "true");
      else row.removeAttribute("aria-selected");
    }
  }

  function paintTabError() {
    if (!panel) return;
    const existing = [...panel.children].find((child) => child.classList?.contains("settings-alert"));
    if (!tabError) {
      existing?.remove();
      return;
    }
    existing?.remove();
    panel.prepend(renderTabError());
  }

  // Keep the open tab's nodes. Dashboard redraws call this too, so a click that
  // also re-renders the page cannot throw away scroll or the selected control.
  function syncActivePanel() {
    if (!panel) return;
    if (panel.dataset.activeTab !== activeTab || panel.children.length === 0) {
      renderPanel({ keepPlace: true });
      return;
    }
    paintTabError();
    if (activeTab === "tickers") syncTickers();
    else if (activeTab === "theme") syncTheme();
    else if (activeTab === "profile") syncProfile();
    else if (activeTab === ADMIN_TAB.id && isAdmin()) syncAdmin();
  }

  function syncTheme() {
    const display = session.prefs.display || {};
    pressGroup(panel.querySelector(".theme-choices"), `theme-${display.theme ?? DEFAULT_THEME}`);
    pressGroup(panel.querySelector('[aria-labelledby="palette-label"]'), `palette-${display.updown_palette}`);
    const preview = panel.querySelector(".settings-preview");
    if (preview) preview.dataset.palette = display.updown_palette || "";
    pressGroup(panel.querySelector('[aria-labelledby="period-label"]'), `period-${display.chart_period || "1M"}`);
  }

  function syncProfile() {
    const display = session.prefs.display || {};
    const quickIds = TIME_ZONE_PICKS.map((pick) => pick.id);
    const selected = quickIds.includes(display.time_zone) ? display.time_zone : "other";
    const group = panel.querySelector('[aria-labelledby="zone-label"]');
    pressGroup(group, `zone-${selected}`);
    const other = byKey(group || panel, "zone-other");
    if (other) other.textContent = quickIds.includes(display.time_zone) ? "Other…" : timeZoneLabel(display.time_zone);
  }

  function syncAdmin() {
    const rows = ctx.fundFlagRows?.() || [];
    if (!syncFundFlagTable(fundFlagSection(), rows, fundFlag.outcomes)) renderPanel({ keepPlace: true });
  }

  function syncAddForm() {
    const full = session.prefs.tickers.length >= MAX_TICKERS;
    const input = byKey(panel, "add-input");
    const submit = byKey(panel, "add-submit");
    const help = panel.querySelector("#settings-add-help");
    if (input) {
      if (input.value !== addDraft) input.value = addDraft;
      input.disabled = full;
      if (addError) input.setAttribute("aria-invalid", "true");
      else input.removeAttribute("aria-invalid");
    }
    if (submit) submit.disabled = full;
    if (help) {
      const text = addError || helpText(full);
      if (help.textContent !== text) help.textContent = text;
      help.classList.toggle("error", Boolean(addError));
    }
  }

  function refreshTickerRow(row, ticker, index) {
    const prefs = session.prefs;
    const pinned = prefs.pinned.includes(ticker);
    const atLimit = !pinned && prefs.pinned.length >= MAX_PINNED;
    row.classList.toggle("pinned", pinned);
    const pin = byKey(row, `pin-${ticker}`);
    if (pin) {
      pin.textContent = pinned ? "★" : "☆";
      pin.setAttribute("aria-pressed", String(pinned));
      if (atLimit) {
        pin.setAttribute("aria-disabled", "true");
        pin.title = PIN_LIMIT_MESSAGE;
        pin.setAttribute("aria-label", `Pin ${ticker}. ${PIN_LIMIT_MESSAGE}`);
      } else {
        pin.removeAttribute("aria-disabled");
        pin.title = "";
        pin.setAttribute("aria-label", pinned ? `Unpin ${ticker}` : `Pin ${ticker} to the front of the ticker bar`);
      }
    }
    const name = row.querySelector(".row-name");
    if (name) {
      const tags = [...name.querySelectorAll(".row-tag")];
      const pinnedTag = tags.find((tag) => !tag.classList.contains("loading"));
      if (pinned && !pinnedTag) {
        const tag = el("span", "row-tag", "Pinned");
        const loadingTag = tags.find((tag) => tag.classList.contains("loading"));
        if (loadingTag) name.insertBefore(tag, loadingTag);
        else name.append(tag);
      }
      if (!pinned && pinnedTag) pinnedTag.remove();
      const record = session.dashboard?.tickers?.[ticker];
      const state = historyState(record, session.dashboardState === "ready");
      const loading = tags.find((tag) => tag.classList.contains("loading"));
      if (state === "loading" && !loading) name.append(el("span", "row-tag loading", "Loading history…"));
      if (state !== "loading" && loading) loading.remove();
    }
    const record = session.dashboard?.tickers?.[ticker];
    const history = record?.price_history || [];
    const latest = validBars(history).at(-1);
    const change = sessionReturn(validBars(history), 1);
    const price = row.querySelector(".row-price");
    if (price) price.textContent = latest ? ctx.formatPrice(ctx.displayPrice(latest)) : "—";
    const day = row.querySelector(".row-change");
    if (day) {
      const tone = !isNumericValue(change) || Number(change) === 0 ? "neutral" : Number(change) > 0 ? "positive" : "negative";
      day.className = `row-change mono ${tone}`;
      day.textContent = latest ? `${ctx.formatPercent(change)} 1D` : "—";
    }
    const spark = row.querySelector(".spark") || row.querySelector(".spark-empty");
    if (spark) spark.replaceWith(sparkline(history));
    const up = byKey(row, `up-${ticker}`);
    if (up) up.disabled = index === 0;
    const down = byKey(row, `down-${ticker}`);
    if (down) down.disabled = index === prefs.tickers.length - 1;
    const handle = byKey(row, `handle-${ticker}`);
    if (handle) {
      handle.setAttribute("aria-label", `Reorder ${ticker}, position ${index + 1} of ${prefs.tickers.length}. Alt plus arrow keys move it.`);
    }
    const remove = byKey(row, `remove-${ticker}`);
    if (remove) {
      const allowed = canRemove(prefs);
      remove.disabled = !allowed;
      if (allowed) {
        remove.title = "";
        remove.setAttribute("aria-label", `Remove ${ticker} from the watchlist`);
      } else {
        remove.title = "Keep at least one ticker.";
        remove.setAttribute("aria-label", `Remove ${ticker}. Keep at least one ticker.`);
      }
    }
  }

  function syncTickers() {
    const list = panel.querySelector(".my-tickers");
    const intro = panel.querySelector(".settings-intro h3");
    if (!list || !intro) {
      renderPanel({ keepPlace: true });
      return;
    }
    const prefs = session.prefs;
    const count = `${prefs.tickers.length} ticker${prefs.tickers.length === 1 ? "" : "s"}`;
    intro.textContent = `Watchlist · ${count} · ${prefs.pinned.length} of ${MAX_PINNED} pinned`;
    const existing = new Map([...list.querySelectorAll(".my-ticker")].map((row) => [row.dataset.ticker, row]));
    prefs.tickers.forEach((ticker, index) => {
      let row = existing.get(ticker);
      if (row) {
        refreshTickerRow(row, ticker, index);
        existing.delete(ticker);
      } else row = renderTickerRow(ticker, index);
      list.append(row);
    });
    for (const row of existing.values()) row.remove();
    markWatchRow(watchSelection);
    syncAddForm();
  }

  function fundFlagSection() {
    return panel?.querySelector(".fund-flag-admin") || null;
  }

  function renderAdminTab() {
    return renderFundFlagAdmin({ rows: ctx.fundFlagRows?.() || [], ...fundFlag }, document, {
      onSelect: (ticker) => {
        fundFlag.selected = ticker;
      },
      onReset: resetFundFlag,
    });
  }

  // Selection and reset patch the live rows. Replacing the settings panel would
  // rebuild the table and drop both scroll positions.
  async function resetFundFlag(ticker) {
    if (fundFlag.outcomes[ticker]?.state === "saving") return;
    fundFlag.selected = ticker;
    const section = fundFlagSection();
    selectFundFlagRow(section, ticker, fundFlag.outcomes[ticker]);
    if (!isAdmin()) {
      fundFlag.outcomes[ticker] = { state: "forbidden" };
      paintFundFlagOutcome(section, ticker, fundFlag.outcomes[ticker]);
      return;
    }
    const ask = ctx.confirm || ((message) => globalThis.confirm?.(message));
    if (!ask(resetConfirmText(ticker))) return;
    fundFlag.outcomes[ticker] = { state: "saving" };
    paintFundFlagOutcome(section, ticker, fundFlag.outcomes[ticker]);
    fundFlag.outcomes[ticker] = await ctx.resetFundFlag(ticker);
    if (fundFlag.outcomes[ticker].state === "forbidden") announce("Only an admin can reset the fund flag.");
    paintFundFlagOutcome(section, ticker, fundFlag.outcomes[ticker]);
  }

  function renderTabError() {
    const box = el("p", `settings-alert ${tabError.tone || "error"}`);
    box.setAttribute("role", tabError.tone === "notice" ? "status" : "alert");
    box.append(document.createTextNode(`${tabError.message} `));
    if (tabError.retry) box.append(button("Retry", "button-link", tabError.retry, "retry"));
    return box;
  }

  // ---------------------------------------------------------------- Watchlist
  function renderTickersTab() {
    const prefs = session.prefs;
    const intro = el("div", "settings-intro");
    const count = `${prefs.tickers.length} ticker${prefs.tickers.length === 1 ? "" : "s"}`;
    intro.append(el("h3", "", `Watchlist · ${count} · ${prefs.pinned.length} of ${MAX_PINNED} pinned`));
    intro.append(el("p", "settings-hint", "Pinned tickers come first in the ticker bar. The order here is the bar order."));

    const list = el("ol", "my-tickers");
    list.setAttribute("aria-label", "Watchlist");
    prefs.tickers.forEach((ticker, index) => list.append(renderTickerRow(ticker, index)));
    return [intro, list, renderAddSection()];
  }

  function renderTickerRow(ticker, index) {
    const prefs = session.prefs;
    const pinned = prefs.pinned.includes(ticker);
    const atLimit = !pinned && prefs.pinned.length >= MAX_PINNED;
    const record = session.dashboard?.tickers?.[ticker];
    const history = record?.price_history || [];
    const latest = validBars(history).at(-1);
    const change = sessionReturn(validBars(history), 1);
    const row = el("li", `my-ticker${pinned ? " pinned" : ""}`);
    row.dataset.ticker = ticker;
    row.draggable = true;
    row.addEventListener("dragstart", (event) => {
      dragTicker = ticker;
      row.classList.add("dragging");
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", ticker);
    });
    row.addEventListener("dragend", () => {
      dragTicker = null;
      row.classList.remove("dragging");
      panel.querySelectorAll(".drop-before, .drop-after").forEach((item) => item.classList.remove("drop-before", "drop-after"));
    });
    row.addEventListener("dragover", (event) => {
      if (!dragTicker || dragTicker === ticker) return;
      event.preventDefault();
      const after = event.offsetY > row.offsetHeight / 2;
      row.classList.toggle("drop-after", after);
      row.classList.toggle("drop-before", !after);
    });
    row.addEventListener("dragleave", () => row.classList.remove("drop-before", "drop-after"));
    row.addEventListener("drop", (event) => {
      event.preventDefault();
      const after = row.classList.contains("drop-after");
      row.classList.remove("drop-before", "drop-after");
      if (dragTicker) dropTicker(dragTicker, ticker, after);
    });

    const handle = button("⋮⋮", "row-handle", () => {}, `handle-${ticker}`);
    handle.setAttribute("aria-label", `Reorder ${ticker}, position ${index + 1} of ${prefs.tickers.length}. Alt plus arrow keys move it.`);
    handle.addEventListener("keydown", (event) => {
      if (!event.altKey || (event.key !== "ArrowUp" && event.key !== "ArrowDown")) return;
      event.preventDefault();
      move(ticker, event.key === "ArrowUp" ? -1 : 1, `handle-${ticker}`);
    });

    const pin = button(pinned ? "★" : "☆", "row-pin", () => pinToggle(ticker), `pin-${ticker}`);
    pin.setAttribute("aria-pressed", String(pinned));
    pin.setAttribute("aria-label", pinned ? `Unpin ${ticker}` : `Pin ${ticker} to the front of the ticker bar`);
    if (atLimit) {
      pin.setAttribute("aria-disabled", "true");
      pin.title = PIN_LIMIT_MESSAGE;
      pin.setAttribute("aria-label", `Pin ${ticker}. ${PIN_LIMIT_MESSAGE}`);
    }

    const name = el("div", "row-name");
    name.append(el("strong", "", ticker));
    if (pinned) name.append(el("span", "row-tag", "Pinned"));
    const state = historyState(record, session.dashboardState === "ready");
    if (state === "loading") name.append(el("span", "row-tag loading", "Loading history…"));

    const price = el("span", "row-price mono", latest ? ctx.formatPrice(ctx.displayPrice(latest)) : "—");
    const tone = !isNumericValue(change) || Number(change) === 0 ? "neutral" : Number(change) > 0 ? "positive" : "negative";
    const day = el("span", `row-change mono ${tone}`, latest ? `${ctx.formatPercent(change)} 1D` : "—");

    const up = button("▲", "row-move", () => move(ticker, -1, `up-${ticker}`), `up-${ticker}`);
    up.setAttribute("aria-label", `Move ${ticker} up`);
    up.disabled = index === 0;
    const down = button("▼", "row-move", () => move(ticker, 1, `down-${ticker}`), `down-${ticker}`);
    down.setAttribute("aria-label", `Move ${ticker} down`);
    down.disabled = index === prefs.tickers.length - 1;
    const remove = button("✕", "row-remove", () => removeWithUndo(ticker), `remove-${ticker}`);
    remove.setAttribute("aria-label", `Remove ${ticker} from the watchlist`);
    if (!canRemove(prefs)) {
      remove.disabled = true;
      remove.title = "Keep at least one ticker.";
      remove.setAttribute("aria-label", `Remove ${ticker}. Keep at least one ticker.`);
    }

    row.append(handle, pin, name, sparkline(history), price, day, up, down, remove);
    return row;
  }

  function pinToggle(ticker) {
    const result = togglePin(session.prefs, ticker);
    watchSelection = ticker;
    if (result.error) {
      announce(result.error);
      tabError = { message: result.error, tone: "notice" };
      paintTabError();
      markWatchRow(ticker);
      return;
    }
    tabError = null;
    commit(result.prefs, { message: result.pinned ? `${ticker} pinned.` : `${ticker} unpinned.` });
  }

  function move(ticker, delta, focusKey) {
    const result = moveTicker(session.prefs, ticker, delta);
    if (!result) return;
    watchSelection = ticker;
    commit(result.prefs, { debounce: true, message: `${ticker} moved to position ${result.position} of ${result.total}.` });
    // The ▲ / ▼ that was pressed may now be disabled at the end of the list; keep focus on the row.
    const target = byKey(panel, focusKey);
    if (!target || target.disabled) focusWithoutScroll(byKey(panel, `handle-${ticker}`));
  }

  function dropTicker(ticker, target, after) {
    const order = session.prefs.tickers.filter((item) => item !== ticker);
    const index = order.indexOf(target) + (after ? 1 : 0);
    order.splice(index, 0, ticker);
    if (order.join() === session.prefs.tickers.join()) return;
    watchSelection = ticker;
    commit({ ...copyPrefs(session.prefs), tickers: order }, {
      debounce: true,
      message: `${ticker} moved to position ${order.indexOf(ticker) + 1} of ${order.length}.`,
    });
  }

  function removeWithUndo(ticker) {
    const result = removeTicker(session.prefs, ticker);
    if (result.error) return;
    if (watchSelection === ticker) watchSelection = null;
    commit(result.prefs, { message: `${ticker} removed.` });
    showToast(`${ticker} removed from the watchlist.`, () => {
      watchSelection = ticker;
      commit(restoreTicker(session.prefs, result.undo), { message: `${ticker} restored.` });
    });
    byKey(panel, "add-input")?.focus();
  }

  function showToast(message, onUndo) {
    hideToast();
    toast.hidden = false;
    toast.append(el("span", "", message));
    toast.append(
      button("Undo", "button-link", () => {
        hideToast();
        onUndo();
      }, "undo"),
    );
    undoTimer = window.setTimeout(hideToast, UNDO_MS);
  }

  function hideToast() {
    window.clearTimeout(undoTimer);
    if (!toast) return;
    toast.hidden = true;
    toast.replaceChildren();
  }

  function renderAddSection() {
    const section = el("form", "add-ticker");
    section.setAttribute("aria-label", "Add a ticker");
    const label = el("label", "settings-label", "Add tickers");
    label.htmlFor = "settings-add-ticker";
    const row = el("div", "add-row");
    const input = el("input");
    input.id = "settings-add-ticker";
    input.dataset.key = "add-input";
    input.placeholder = "Ticker symbol · Enter adds it";
    input.autocomplete = "off";
    input.spellcheck = false;
    input.maxLength = 10;
    input.value = addDraft;
    input.setAttribute("aria-describedby", "settings-add-help");
    const full = session.prefs.tickers.length >= MAX_TICKERS;
    input.disabled = full;
    const submit = el("button", "button-primary", "Add");
    submit.type = "submit";
    submit.dataset.key = "add-submit";
    submit.disabled = full;
    input.addEventListener("input", () => {
      addDraft = input.value;
      if (addError) {
        addError = "";
        help.textContent = helpText(session.prefs.tickers.length >= MAX_TICKERS);
        help.classList.remove("error");
        input.removeAttribute("aria-invalid");
      }
    });
    row.append(input, submit);
    const help = el("p", `settings-hint${addError ? " error" : ""}`, addError || helpText(full));
    help.id = "settings-add-help";
    if (addError) input.setAttribute("aria-invalid", "true");
    section.addEventListener("submit", (event) => {
      event.preventDefault();
      const result = validateNewTicker(input.value, session.prefs);
      if (result.error) {
        addError = result.error;
        help.textContent = result.error;
        help.classList.add("error");
        input.setAttribute("aria-invalid", "true");
        input.focus();
        announce(result.error);
        return;
      }
      addDraft = "";
      addError = "";
      watchSelection = result.ticker;
      commit(addTicker(session.prefs, result.ticker), {
        message: `${result.ticker} added. Price history starts on the next backfill, within about 15 minutes.`,
        added: result.ticker,
      });
      byKey(panel, "add-input")?.focus();
    });
    section.append(label, row, help);
    section.append(el("p", "settings-foot", "Adding a ticker does not start a collector immediately. Price history starts within about 15 minutes. News, filings, and the other jobs pick the ticker up on their next scheduled run."));
    return section;
  }

  function helpText(full) {
    return full ? tickerLimitMessage(session.prefs.tickers.length) : "New tickers go to the end of the list, unpinned. Price history starts on the next backfill, within about 15 minutes.";
  }

  // ---------------------------------------------------------------- Theme & display
  function segmented(labelText, options, current, onPick, keyPrefix) {
    const wrap = el("div", "settings-field");
    const label = el("p", "settings-label", labelText);
    label.id = `${keyPrefix}-label`;
    const group = el("div", "segmented");
    group.setAttribute("role", "group");
    group.setAttribute("aria-labelledby", label.id);
    options.forEach((option) => {
      const on = option.id === current;
      const item = button(option.label, on ? "segment is-selected" : "segment", () => onPick(option.id), `${keyPrefix}-${option.id}`);
      item.setAttribute("aria-pressed", String(on));
      group.append(item);
    });
    wrap.append(label, group);
    return wrap;
  }

  function setDisplay(update, message) {
    const next = copyPrefs(session.prefs);
    next.display = { ...next.display, ...update };
    commit(next, { message });
  }

  function renderThemeTab() {
    const display = session.prefs.display;
    const themes = el("div", "settings-field");
    themes.append(el("p", "settings-label", "Application theme"));
    const choices = el("div", "theme-choices");
    choices.setAttribute("role", "group");
    choices.setAttribute("aria-label", "Application theme");
    THEMES.forEach((theme) => {
      const on = theme.id === (display.theme ?? DEFAULT_THEME);
      const choice = button(theme.label, on ? "theme-choice is-selected" : "theme-choice", () => {
        const current = session.prefs.display.theme ?? DEFAULT_THEME;
        if (theme.id !== current) setDisplay({ theme: theme.id }, `${theme.label} saved.`);
      }, `theme-${theme.id}`);
      choice.dataset.themeChoice = theme.id;
      choice.setAttribute("aria-pressed", String(on));
      const colors = themeProperties(theme.id, "theme");
      choice.style.setProperty("--preview-bg", colors["--surface"]);
      choice.style.setProperty("--preview-text", colors["--text"]);
      choice.style.setProperty("--preview-accent", colors["--price"]);
      choices.append(choice);
    });
    themes.append(choices, el("p", "settings-hint", "Applies to all panels and charts. Cognito sign-in uses the default application branding."));
    const palette = segmented(
      "Up / down colors",
      PALETTES,
      display.updown_palette,
      (id) => id !== session.prefs.display.updown_palette && setDisplay({ updown_palette: id }, "Up and down colors saved."),
      "palette",
    );
    palette.append(el("p", "settings-hint", "Theme default uses the selected theme's direction colors. Other palettes override direction colors only. Blue / orange is easier to tell apart for red-green color blindness."));

    const preview = el("div", "settings-preview");
    preview.dataset.palette = display.updown_palette;
    preview.setAttribute("aria-label", "Preview of up and down colors");
    preview.setAttribute("role", "img");
    preview.append(el("span", "preview-chip positive", "▲ +1.24%"), el("span", "preview-chip negative", "▼ −0.86%"));

    const period = segmented(
      "Default chart period",
      PERIODS.map((item) => ({ id: item.id, label: item.id })),
      display.chart_period || "1M",
      (id) => id !== session.prefs.display.chart_period && setDisplay({ chart_period: id }, `Default chart period ${id} saved.`),
      "period",
    );
    period.append(el("p", "settings-hint", "The chart opens on this period. Periods without enough history fall back to the longest one available."));
    return [themes, palette, preview, period];
  }

  // ---------------------------------------------------------------- Profile & time zone
  function renderProfileTab() {
    const display = session.prefs.display;
    const profile = el("div", "settings-field profile-card");
    profile.append(el("p", "settings-label", "Signed in as"));
    profile.append(el("p", "profile-email", session.email || "Email unavailable for this session"));
    profile.append(el("p", "settings-hint", "Cognito session active"));

    const quickIds = TIME_ZONE_PICKS.map((pick) => pick.id);
    const zone = segmented(
      "Time zone",
      [...TIME_ZONE_PICKS, { id: "other", label: quickIds.includes(display.time_zone) ? "Other…" : timeZoneLabel(display.time_zone) }],
      quickIds.includes(display.time_zone) ? display.time_zone : "other",
      (id) => {
        if (id === "other") {
          byKey(panel, "zone-input")?.focus();
          return;
        }
        if (id !== session.prefs.display.time_zone) setDisplay({ time_zone: id }, `Time zone set to ${timeZoneLabel(id)}.`);
      },
      "zone",
    );
    zone.append(el("p", "settings-hint", "Used for job times, the calendar and intraday axis labels."));

    const zones = typeof Intl.supportedValuesOf === "function" ? Intl.supportedValuesOf("timeZone") : [];
    const other = el("form", "zone-search");
    other.setAttribute("aria-label", "Choose another time zone");
    const label = el("label", "settings-label", "Other time zone");
    label.htmlFor = "settings-zone";
    const input = el("input");
    input.id = "settings-zone";
    input.dataset.key = "zone-input";
    input.setAttribute("list", "settings-zone-list");
    input.placeholder = "Search, e.g. Europe/London";
    input.autocomplete = "off";
    const datalist = el("datalist");
    datalist.id = "settings-zone-list";
    zones.forEach((name) => {
      const option = el("option");
      option.value = name;
      datalist.append(option);
    });
    const help = el("p", "settings-hint");
    help.id = "settings-zone-help";
    input.setAttribute("aria-describedby", help.id);
    const apply = el("button", "button-primary", "Use");
    apply.type = "submit";
    apply.dataset.key = "zone-apply";
    other.addEventListener("submit", (event) => {
      event.preventDefault();
      const value = input.value.trim();
      const match = zones.find((name) => name.toLowerCase() === value.toLowerCase()) || (zones.length ? null : value);
      if (!match) {
        help.textContent = `${value || "That"} is not a known time zone.`;
        help.classList.add("error");
        input.setAttribute("aria-invalid", "true");
        return;
      }
      input.value = "";
      setDisplay({ time_zone: match }, `Time zone set to ${match}.`);
    });
    const browserZone = ctx.browserTimeZone();
    const useBrowser = button(`Use my browser's time zone (${browserZone})`, "button-link", () => {
      if (browserZone !== session.prefs.display.time_zone) setDisplay({ time_zone: browserZone }, `Time zone set to ${browserZone}.`);
    }, "zone-browser");
    const row = el("div", "add-row");
    row.append(input, apply);
    other.append(label, row, datalist, help, useBrowser);

    const signOutField = el("div", "settings-field");
    signOutField.append(button("Sign out", "", ctx.signOut, "sign-out"));
    return [profile, zone, other, signOutField];
  }

  // ---------------------------------------------------------------- Data refresh
  function renderRefreshTab() {
    const status = session.status || session.dashboard?.status;
    const intro = el("div", "settings-intro");
    intro.append(el("h3", "", "Data refresh jobs"));
    intro.append(el(
      "p",
      "settings-hint",
      status?.generated_at
        ? `Updated ${ctx.formatTime(status.generated_at, session.prefs.display.time_zone)}`
        : "Collector status",
    ));

    const jobs = status?.jobs || [];
    if (!jobs.length) {
      return [
        intro,
        el("p", "data-state", "Refresh status is not available yet. It appears after the first collector run."),
      ];
    }

    const table = el("table", "refresh-table");
    table.setAttribute("aria-label", "Data refresh job status");
    const head = el("thead");
    const headerRow = el("tr");
    ["Job", "Name", "Last run", "Next run", "Status"].forEach((label) => {
      headerRow.append(el("th", "", label));
    });
    head.append(headerRow);
    table.append(head);

    const body = el("tbody");
    jobs
      .slice()
      .sort((a, b) => String(a.job).localeCompare(String(b.job)))
      .forEach((job) => {
        const row = el("tr");
        const zone = session.prefs.display.time_zone;
        const jobCell = el("td", "mono", job.job || "—");
        jobCell.dataset.label = "Job";
        const nameCell = el("td", "", job.name || job.job || "—");
        nameCell.dataset.label = "Name";
        const waiting = lastRunLabel(job);
        const lastCell = el("td", "mono", waiting ?? ctx.formatTime(job.last_run, zone));
        lastCell.dataset.label = "Last";
        const next = nextRunLabel(job);
        const nextCell = el("td", next.kind === "time" ? "mono" : "refresh-next");
        nextCell.dataset.label = "Next";
        if (next.kind === "time") nextCell.textContent = ctx.formatTime(job.next_run, zone);
        else if (next.kind === "event") {
          const badge = el("span", "refresh-event", "event");
          nextCell.append(badge, document.createTextNode(` ${next.text}`));
        } else nextCell.textContent = next.text;
        row.append(jobCell, nameCell, lastCell, nextCell);

        const state = ["ok", "partial", "failed", "skipped"].includes(job.status) ? job.status : "never_run";
        const statusCell = el("td");
        const statusLabel = state === "never_run" ? "never run" : state;
        const indicator = el("span", `dot ${state === "never_run" ? "" : state}`.trim());
        indicator.setAttribute("aria-hidden", "true");
        const statusLine = el("span", "refresh-status-line");
        statusLine.append(indicator, document.createTextNode(` ${statusLabel}`));
        statusCell.append(statusLine);
        statusCell.className = `refresh-status ${state}`;
        statusCell.dataset.label = "Status";
        statusCell.title = job.last_outcome
          ? `Last outcome: ${job.last_outcome}; failed sources: ${job.failed_sources || 0}`
          : "No successful run has been recorded.";
        if (job.failed_source_ids?.length) {
          statusCell.append(el("div", "settings-hint error refresh-detail", `Failed: ${job.failed_source_ids.join(", ")}`));
        }
        if (state === "skipped" && job.reason) statusCell.append(el("div", "settings-hint refresh-detail", job.reason));
        if (job.summary && Number.isFinite(job.summary.tickers_processed)) {
          const noFiler = job.summary.no_sec_filer ? ` · ${job.summary.no_sec_filer} not SEC filers` : "";
          statusCell.append(el(
            "div",
            "settings-hint refresh-detail",
            `${job.summary.tickers_processed} tickers · ${job.summary.new_filings || 0} new filings · ${job.summary.failures || 0} failed${noFiler}`,
          ));
        }
        row.append(statusCell);
        body.append(row);
      });
    table.append(body);

    const wrap = el("div", "refresh-table-wrap");
    wrap.append(table);
    return [intro, wrap];
  }

  // ---------------------------------------------------------------- account menu
  function renderAccountButton() {
    const wrap = el("div", "account");
    const summary = refreshSummary(session.status || session.dashboard?.status);
    const trigger = el("button", "account-button");
    trigger.type = "button";
    trigger.dataset.opener = "account";
    trigger.setAttribute("aria-haspopup", "menu");
    trigger.setAttribute("aria-expanded", "false");
    trigger.setAttribute("aria-label", `Signed In · open account menu · data refresh: ${summary.text}`);
    const icon = el("span", "account-icon");
    icon.setAttribute("aria-hidden", "true");
    icon.append(el("span", `dot ${summary.tone}`.trim()));
    const copy = el("span", "account-text");
    copy.append(el("span", "account-name", "Signed In"));
    const jobs = el("span", `account-jobs${summary.tone ? ` ${summary.tone}` : ""}`, summary.text);
    jobs.dataset.cue = summary.issues ? "attention" : summary.ok ? "ok" : "none";
    copy.append(jobs);
    trigger.append(icon, copy);

    const menu = el("div", "account-menu");
    menu.setAttribute("role", "menu");
    menu.setAttribute("aria-label", "Account");
    menu.hidden = true;
    const head = el("div", "menu-head");
    head.setAttribute("role", "presentation");
    head.append(
      el("strong", "", "Signed in"),
      el("span", "", `${session.email || "Cognito account"} · Cognito session active`),
      el("span", "menu-note", "Private workspace"),
    );
    const refresh = el("button", "menu-refresh");
    refresh.type = "button";
    refresh.setAttribute("role", "menuitem");
    refresh.tabIndex = -1;
    refresh.setAttribute("aria-label", `Data refresh: ${summary.text}`);
    refresh.append(el("span", `dot ${summary.tone}`.trim()), document.createTextNode(` Data refresh: ${summary.text}`));
    refresh.addEventListener("click", () => {
      hideMenu(false);
      open("refresh", "account");
    });

    const menuAction = {
      tickers: () => open("tickers", "account"),
      theme: () => open("theme", "account"),
      profile: () => open("profile", "account"),
      admin: () => open(ADMIN_TAB.id, "account"),
      "sign-out": ctx.signOut,
    };
    const items = [refresh, ...accountMenuModel(isAdmin()).map((entry) => {
      const hint = entry.id === "profile"
        ? `email · ${timeZoneLabel(session.prefs.display.time_zone)}`
        : entry.hint;
      const item = el("button", "menu-item");
      item.type = "button";
      item.setAttribute("role", "menuitem");
      item.tabIndex = -1;
      item.dataset.menu = entry.id;
      item.append(el("span", "", entry.label));
      if (hint) item.append(el("span", "menu-hint", hint));
      item.addEventListener("click", () => {
        hideMenu(false);
        menuAction[entry.id]?.();
      });
      return item;
    })];
    menu.append(head, ...items);

    function showMenu(focusIndex = 0) {
      menu.hidden = false;
      trigger.setAttribute("aria-expanded", "true");
      items.at(focusIndex)?.focus();
      document.addEventListener("mousedown", outside, true);
    }
    function hideMenu(returnFocus = true) {
      menu.hidden = true;
      trigger.setAttribute("aria-expanded", "false");
      document.removeEventListener("mousedown", outside, true);
      if (returnFocus) trigger.focus();
    }
    function outside(event) {
      if (!wrap.contains(event.target)) hideMenu(false);
    }
    trigger.addEventListener("click", () => (menu.hidden ? showMenu() : hideMenu()));
    trigger.addEventListener("keydown", (event) => {
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        showMenu(event.key === "ArrowUp" ? -1 : 0);
      }
    });
    menu.addEventListener("keydown", (event) => {
      const index = items.indexOf(document.activeElement);
      let next = null;
      if (event.key === "ArrowDown") next = (index + 1) % items.length;
      else if (event.key === "ArrowUp") next = (index - 1 + items.length) % items.length;
      else if (event.key === "Home") next = 0;
      else if (event.key === "End") next = items.length - 1;
      else if (event.key === "Escape") {
        event.preventDefault();
        hideMenu();
        return;
      } else if (event.key === "Tab") {
        hideMenu(false);
        return;
      } else if (event.key.length === 1 && /\S/.test(event.key)) {
        const letter = event.key.toLowerCase();
        const order = [...items.slice(index + 1), ...items.slice(0, index + 1)];
        const found = order.find((item) => item.textContent.trim().toLowerCase().startsWith(letter));
        if (found) next = items.indexOf(found);
      }
      if (next !== null) {
        event.preventDefault();
        items[next].focus();
      }
    });
    wrap.append(trigger, menu);
    return wrap;
  }

  return {
    open,
    close,
    isOpen,
    renderAccountButton,
    // The dashboard re-rendered (new data); refresh prices and history chips in the open tab.
    refresh() {
      if (openKind === "settings") syncActivePanel();
      if (openKind === "refresh") renderRefreshPanel();
    },
    openFromHash() {
      const tab = parseSettingsHash(location.hash);
      if (!tab) {
        if (isOpen()) close();
        return;
      }
      if (tab === "refresh") {
        if (openKind !== "refresh") open("refresh", "account");
        return;
      }
      if (openKind === "refresh") suspend();
      if (openKind !== "settings") open(tab, "account");
      else if (tab !== activeTab) selectTab(tab);
    },
  };
}
