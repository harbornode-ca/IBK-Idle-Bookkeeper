document.addEventListener("htmx:afterSwap", (event) => {
  const target = event.detail.target;
  if (target && target.id === "dialog" && target.childElementCount > 0 && !target.open) {
    target.showModal();
  }
});

document.addEventListener("htmx:configRequest", (event) => {
  const token = document.querySelector('meta[name="csrf-token"]')?.content;
  if (token) event.detail.headers["X-CSRF-Token"] = token;
});

const THEME_STORAGE_KEY = "ibk-theme";
const themeMediaQuery = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

function systemTheme() {
  return themeMediaQuery?.matches ? "dark" : "light";
}

function savedTheme() {
  try {
    const value = localStorage.getItem(THEME_STORAGE_KEY);
    return value === "light" || value === "dark" ? value : null;
  } catch (error) {
    return null;
  }
}

function storeTheme(theme) {
  try {
    if (theme) localStorage.setItem(THEME_STORAGE_KEY, theme);
    else localStorage.removeItem(THEME_STORAGE_KEY);
  } catch (error) {
    // Storage can be unavailable in private or restricted contexts.
  }
}

function updateThemeToggle(theme) {
  const label = theme === "dark" ? "Switch to light theme" : "Switch to dark theme";
  document.querySelectorAll("[data-theme-toggle]").forEach((button) => {
    button.setAttribute("aria-label", label);
    button.setAttribute("title", label);
  });
}

function applyDocumentTheme(theme, preference) {
  const root = document.documentElement;
  root.dataset.theme = theme;
  root.dataset.themePreference = preference;
  updateThemeToggle(theme);
}

function syncThemeFromPreference() {
  const system = systemTheme();
  let saved = savedTheme();
  if (saved === system) {
    storeTheme(null);
    saved = null;
  }
  applyDocumentTheme(saved || system, saved || "system");
}

function toggleTheme() {
  const current = document.documentElement.dataset.theme === "dark" ? "dark" : "light";
  const next = current === "dark" ? "light" : "dark";
  const saved = next === systemTheme() ? null : next;
  storeTheme(saved);
  applyDocumentTheme(next, saved || "system");
}

document.addEventListener("click", (event) => {
  if (event.target.closest("[data-theme-toggle]")) toggleTheme();
});

if (themeMediaQuery) {
  const onSystemThemeChange = () => syncThemeFromPreference();
  if (themeMediaQuery.addEventListener) themeMediaQuery.addEventListener("change", onSystemThemeChange);
  else if (themeMediaQuery.addListener) themeMediaQuery.addListener(onSystemThemeChange);
}

window.addEventListener("storage", (event) => {
  if (event.key === THEME_STORAGE_KEY || event.key === null) syncThemeFromPreference();
});

syncThemeFromPreference();

document.addEventListener("click", (event) => {
  const closer = event.target.closest("[data-close-dialog]");
  if (closer) {
    closer.closest("dialog")?.close();
  }
});

function applyTypeVisibilityToForm(form) {
  const select = form.querySelector("[name=txn_type]");
  if (!select) return;
  const type = select.value;
  form.querySelectorAll("[data-types]").forEach((group) => {
    group.hidden = !group.dataset.types.split(" ").includes(type);
  });
}

function applyTypeVisibility(scope) {
  scope.querySelectorAll("fieldset.txn").forEach(applyTypeVisibilityToForm);
}

function markDirty(card) {
  card.dataset.dirty = "1";
  card.classList.add("is-dirty");
  card.dataset.confirmed = "false";
  const confirmation = card.querySelector("[data-confirm-toggle]");
  if (confirmation) confirmation.checked = false;
  const tag = card.querySelector("[data-dirty-tag]");
  if (tag) tag.hidden = false;
  updateUnsavedNotice();
}

function anyDirty() {
  return !!document.querySelector('fieldset.txn[data-dirty="1"]');
}

function updateUnsavedNotice() {
  const dirty = anyDirty();
  const notice = document.querySelector("[data-unsaved-notice]");
  if (notice) notice.hidden = !dirty;
  updateToolbarState();
}

function updateToolbarState() {
  const form = document.getElementById("review-actions");
  if (!form) return;
  const busy = form.dataset.busy === "true";
  const cards = [...document.querySelectorAll("fieldset.txn")];
  const selected = cards.filter((card) => card.querySelector("[data-select-txn]")?.checked);
  const dirty = anyDirty();
  const allConfirmed = cards.length > 0 && cards.every((card) => card.dataset.confirmed === "true");
  const recheck = form.querySelector('[data-action="recheck"]');
  if (recheck) {
    recheck.disabled = busy || dirty;
    recheck.title = dirty ? "Confirm or close to save your changes first" : "";
  }
  const confirmSelected = form.querySelector('[data-action="confirm_selected"]');
  if (confirmSelected) confirmSelected.disabled = busy || selected.length === 0;
  const complete = form.querySelector('[data-action="complete"]');
  if (complete) {
    complete.disabled = busy || dirty || !allConfirmed;
    complete.title = !allConfirmed ? "Confirm every transaction first" : "";
  }
  form.querySelectorAll('[data-action="close"]').forEach((button) => { button.disabled = busy; });
  form.querySelectorAll('[data-action="confirm_selected"]').forEach((button) => {
    button.disabled = busy || selected.length === 0;
  });
  form.querySelectorAll('button[data-action="complete"]').forEach((button) => {
    button.disabled = busy || dirty || !allConfirmed;
  });
}

function applyTransactionFilters() {
  const visibleTypes = new Set(
    [...document.querySelectorAll("[data-type-filter]:checked")].map((input) => input.dataset.typeFilter),
  );
  const showConfirmed = !!document.querySelector("[data-show-confirmed]")?.checked;
  document.querySelectorAll("fieldset.txn").forEach((card) => {
    const typeVisible = visibleTypes.has(card.dataset.txnType);
    const confirmationVisible = showConfirmed || card.dataset.confirmed !== "true";
    card.hidden = !typeVisible || !confirmationVisible;
  });
}

function sortTransactions() {
  const list = document.getElementById("txn-list");
  const button = document.getElementById("sort-transactions");
  if (!list || !button) return;
  const mode = button.dataset.sort || "date";
  const typeOrder = { expense: 0, customer_payment: 1, deposit: 2, transfer: 3 };
  const cards = [...list.querySelectorAll("fieldset.txn")];
  cards.sort((left, right) => {
    if (mode === "type") {
      const byType = (typeOrder[left.dataset.txnType] ?? 9) - (typeOrder[right.dataset.txnType] ?? 9);
      if (byType) return byType;
    } else {
      const byDate = (left.dataset.txnDate || "").localeCompare(right.dataset.txnDate || "");
      if (byDate) return byDate;
    }
    return Number(left.dataset.position) - Number(right.dataset.position);
  });
  cards.forEach((card) => list.append(card));
  button.textContent = mode === "date" ? "Sort by Date" : "Sort by Type";
  button.setAttribute("aria-pressed", "true");
  applyTransactionFilters();
}

const VENDOR_DEFAULT_FIELDS = {
  expense_account: "expense account",
  tax_code: "tax code",
};
let vendorDefaultsMap = null;
const declinedVendorDefaults = new Set();
let pendingVendorDefault = null;

function loadVendorDefaultsMap() {
  if (vendorDefaultsMap) return vendorDefaultsMap;
  vendorDefaultsMap = {};
  try {
    const data = document.getElementById("vendor-defaults-data")?.textContent;
    if (data) vendorDefaultsMap = JSON.parse(data);
  } catch (error) {
    vendorDefaultsMap = {};
  }
  return vendorDefaultsMap;
}

function maybePromptVendorDefault(card, select) {
  const label = VENDOR_DEFAULT_FIELDS[select.name];
  if (!label || !select.value || select.dataset.initialValue === undefined) return;
  if (select.value === select.dataset.initialValue) return;
  if (card.querySelector("[name=txn_type]")?.value !== "expense") return;
  const vendor = card.querySelector("[name=vendor]")?.value;
  if (!vendor) return;
  const defaults = loadVendorDefaultsMap()[vendor];
  if (!defaults || defaults[select.name]) return;
  if (declinedVendorDefaults.has(vendor + "|" + select.name)) return;
  const dialog = document.getElementById("vendor-default-dialog");
  if (!dialog || dialog.open) return;
  pendingVendorDefault = { vendor, field: select.name, label, value: select.value };
  const text = document.getElementById("vendor-default-text");
  if (text) text.textContent = `Save “${select.value}” as the default ${label} for “${vendor}”?`;
  dialog.showModal();
}

async function saveVendorDefault(prompt) {
  const form = document.getElementById("review-actions");
  if (!form) return false;
  const body = new FormData();
  body.set("payload", JSON.stringify({
    action: "save_vendor_default", vendor: prompt.vendor, field: prompt.field, value: prompt.value, rows: [],
  }));
  try {
    const csrfToken = document.querySelector('meta[name="csrf-token"]')?.content;
    const response = await fetch(form.action, {
      method: "POST",
      body,
      headers: csrfToken ? { "X-CSRF-Token": csrfToken } : {},
    });
    const payload = await response.json();
    const map = loadVendorDefaultsMap();
    if (payload.defaults && payload.vendor) {
      map[payload.vendor] = payload.defaults;
    } else if (payload.ok && map[prompt.vendor]) {
      map[prompt.vendor][prompt.field] = prompt.value;
    }
    return !!payload.ok;
  } catch (error) {
    return false;
  }
}

document.addEventListener("change", (event) => {
  if (event.target.matches("[data-type-filter], [data-show-confirmed]")) {
    applyTransactionFilters();
    return;
  }
  if (event.target.matches("[data-select-txn]")) {
    updateToolbarState();
    return;
  }
  if (event.target.matches("[data-confirm-toggle]")) {
    if (reviewActionInFlight) {
      event.target.checked = event.target.closest("fieldset.txn")?.dataset.confirmed === "true";
      return;
    }
    const card = event.target.closest("fieldset.txn");
    const selected = [...document.querySelectorAll("fieldset.txn")].filter(
      (item) => item.querySelector("[data-select-txn]")?.checked,
    );
    const targets = card?.querySelector("[data-select-txn]")?.checked && selected.length ? selected : [card];
    if (!card || !targets.length) return;
    const confirmed = event.target.checked;
    targets.forEach((item) => {
      const toggle = item.querySelector("[data-confirm-toggle]");
      if (toggle) toggle.checked = confirmed;
    });
    postReviewAction("confirm", collectRows(targets), {
      confirmed,
      ids: targets.map((item) => Number(item.dataset.txnId)),
    });
    return;
  }
  const card = event.target.closest("fieldset.txn");
  if (!card) return;
  mirrorChangedField(card, event.target);
  markDirty(card);
  if (event.target.name === "txn_type") {
    card.dataset.txnType = event.target.value;
    applyTypeVisibilityToForm(card);
    applyTransactionFilters();
  }
  maybePromptVendorDefault(card, event.target);
});

document.addEventListener("input", (event) => {
  const card = event.target.closest("fieldset.txn");
  if (!card || event.target.matches("[data-select-txn], [data-confirm-toggle]")) return;
  mirrorChangedField(card, event.target);
  markDirty(card);
});

function mirrorChangedField(sourceCard, source) {
  if (!source.name || source.matches("[data-select-txn], [data-confirm-toggle]")) return;
  if (source.type === "radio" && !source.checked) return;
  const field = source.dataset.field || source.name;
  if (!sourceCard.querySelector("[data-select-txn]")?.checked) return;
  const selected = [...document.querySelectorAll("fieldset.txn")].filter(
    (card) => card !== sourceCard && card.querySelector("[data-select-txn]")?.checked,
  );
  selected.forEach((card) => {
    const targets = [...card.querySelectorAll("[name]")].filter(
      (element) => (element.dataset.field || element.name) === field,
    );
    targets.forEach((target) => {
      if (source.type === "radio") target.checked = target.value === source.value;
      else target.value = source.value;
    });
    if (source.name === "txn_type") {
      card.dataset.txnType = source.value;
      applyTypeVisibilityToForm(card);
    }
    markDirty(card);
  });
}

function setStickyBusy(activeButton, busy) {
  const form = document.getElementById("review-actions");
  if (!form) return;
  form.dataset.busy = String(busy);
  document.querySelectorAll(".txn input, .txn select").forEach((input) => { input.disabled = busy; });
  form.querySelectorAll("button[data-action]").forEach((button) => {
    const idle = button.querySelector("[data-idle-label]");
    const busyLabel = button.querySelector("[data-busy-label]");
    const showBusy = busy && button === activeButton;
    if (idle) idle.hidden = showBusy;
    if (busyLabel) busyLabel.hidden = !showBusy;
  });
  form.setAttribute("aria-busy", String(busy));
  updateToolbarState();
}

function collectRows(cards) {
  return cards.map((card) => {
    const row = { id: Number(card.dataset.txnId) };
    card.querySelectorAll(".txn-head [name], .txn-fields [name]").forEach((el) => {
      if (el.type === "radio" && !el.checked) return;
      row[el.dataset.field || el.name] = el.value;
    });
    return row;
  });
}

function collectDirtyRows() {
  return collectRows([...document.querySelectorAll('fieldset.txn[data-dirty="1"]')]);
}

let reviewActionInFlight = false;

async function postReviewAction(action, rows, extra = {}) {
  const form = document.getElementById("review-actions");
  if (!form || reviewActionInFlight) return null;
  reviewActionInFlight = true;
  const button = form.querySelector('button[data-action="' + action + '"]');
  setStickyBusy(button, true);
  const body = new FormData();
  body.set("payload", JSON.stringify({ action, rows, ...extra }));
  try {
    const response = await fetch(form.action, { method: "POST", body });
    const payload = await response.json();
    if (payload.redirect) {
      window.location.href = payload.redirect;
      return payload;
    }
    if (payload.html) {
      const wrap = document.getElementById("review-list-wrap");
      if (wrap) wrap.innerHTML = payload.html;
      applyTypeVisibility(document);
      sortTransactions();
      updateUnsavedNotice();
    }
    return payload;
  } catch (error) {
    const wrap = document.getElementById("review-list-wrap");
    if (wrap) {
      wrap.insertAdjacentHTML("afterbegin", '<p class="error" role="alert">Could not save these changes. Please try again.</p>');
    }
    return null;
  } finally {
    reviewActionInFlight = false;
    setStickyBusy(button, false);
  }
}

document.getElementById("review-actions")?.addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  if (button.dataset.action === "recheck" && anyDirty()) return;
  if (button.dataset.action === "complete") {
    const cards = [...document.querySelectorAll("fieldset.txn")];
    if (anyDirty() || !cards.length || cards.some((card) => card.dataset.confirmed !== "true")) return;
    await postReviewAction("complete", []);
  } else if (button.dataset.action === "close") {
    await postReviewAction("close", collectDirtyRows());
  } else if (button.dataset.action === "confirm_selected") {
    const selected = [...document.querySelectorAll("fieldset.txn")].filter(
      (card) => card.querySelector("[data-select-txn]")?.checked,
    );
    if (selected.length) {
      await postReviewAction("confirm", collectRows(selected), {
        confirmed: true,
        ids: selected.map((card) => Number(card.dataset.txnId)),
      });
    }
  } else if (button.dataset.action === "recheck") {
    await postReviewAction("recheck", []);
  }
});

document.getElementById("sort-transactions")?.addEventListener("click", (event) => {
  const button = event.currentTarget;
  button.dataset.sort = button.dataset.sort === "date" ? "type" : "date";
  sortTransactions();
});

document.getElementById("vendor-default-no")?.addEventListener("click", () => {
  if (pendingVendorDefault) {
    declinedVendorDefaults.add(pendingVendorDefault.vendor + "|" + pendingVendorDefault.field);
  }
  pendingVendorDefault = null;
  document.getElementById("vendor-default-dialog")?.close();
});

document.getElementById("vendor-default-dialog")?.addEventListener("cancel", () => {
  if (pendingVendorDefault) {
    declinedVendorDefaults.add(pendingVendorDefault.vendor + "|" + pendingVendorDefault.field);
  }
  pendingVendorDefault = null;
});

document.getElementById("vendor-default-yes")?.addEventListener("click", async (event) => {
  const prompt = pendingVendorDefault;
  const dialog = document.getElementById("vendor-default-dialog");
  if (!prompt || !dialog) return;
  const buttons = dialog.querySelectorAll("button");
  buttons.forEach((button) => { button.disabled = true; });
  await saveVendorDefault(prompt);
  buttons.forEach((button) => { button.disabled = false; });
  pendingVendorDefault = null;
  dialog.close();
});

window.addEventListener("beforeunload", (event) => {
  if (anyDirty()) {
    event.preventDefault();
    event.returnValue = "";
  }
});

sortTransactions();
updateUnsavedNotice();

document.addEventListener("htmx:afterSettle", (event) => {
  const target = event.detail.target;
  if (target && target.querySelectorAll) applyTypeVisibility(target);
});

// Statements page watcher: while any statement is pending/processing, re-fetch
// the tables fragment every 3s and swap it in, so a finished item moves from
// Processing to Analyzed (with its Review button) without a manual reload. The
// timer lives on document, not on the swapped element, and a failed fetch just
// retries on the next tick. Polling stops when the fresh fragment has no
// data-statements-poll marker (analyzed/reviewed/completed, or failed only).
let statementsPollTimer = null;
let statementsPollInFlight = false;

function stopStatementsPolling() {
  if (statementsPollTimer !== null) {
    clearInterval(statementsPollTimer);
    statementsPollTimer = null;
  }
}

async function pollStatementsTables() {
  const current = document.getElementById("statement-tables");
  const url = current?.dataset.statementsPoll;
  if (!current || !url) {
    stopStatementsPolling();
    return;
  }
  if (statementsPollInFlight) return;
  statementsPollInFlight = true;
  try {
    const response = await fetch(url, { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const html = await response.text();
    const fresh = new DOMParser().parseFromString(html, "text/html").querySelector("#statement-tables");
    if (!fresh) throw new Error("Tables fragment missing");
    const live = document.getElementById("statement-tables");
    if (!live) {
      stopStatementsPolling();
      return;
    }
    // Skip the swap when nothing changed so focus on Cancel/Retry etc. is kept.
    if (fresh.innerHTML !== live.innerHTML) live.replaceWith(fresh);
    if (!fresh.dataset.statementsPoll) stopStatementsPolling();
  } catch (error) {
    // Keep polling: the next tick retries.
    console.warn("Statements refresh failed, will retry", error);
  } finally {
    statementsPollInFlight = false;
  }
}

function startStatementsPolling() {
  const el = document.getElementById("statement-tables");
  if (!el?.dataset.statementsPoll || statementsPollTimer !== null) return;
  statementsPollTimer = setInterval(pollStatementsTables, 3000);
}

document.addEventListener("visibilitychange", () => {
  // Browsers throttle timers in hidden tabs; refresh promptly on return.
  if (document.visibilityState === "visible") pollStatementsTables();
});

window.addEventListener("pagehide", stopStatementsPolling);

document.addEventListener("DOMContentLoaded", () => {
  applyTypeVisibility(document);
  updateUnsavedNotice();
  startStatementsPolling();
});

document.querySelectorAll("form[data-vendor-defaults]").forEach((form) => {
  const selects = [...form.querySelectorAll("select")];
  const save = form.querySelector("button[type=submit]");
  if (!save) return;
  const initial = selects.map((select) => select.value);
  const update = () => {
    save.disabled = selects.every((select, index) => select.value === initial[index]);
  };
  selects.forEach((select) => select.addEventListener("change", update));
  update();
});

document.querySelectorAll("[data-dropzone]").forEach((zone) => {
  const input = zone.querySelector("input[type=file]");
  const label = zone.querySelector("[data-dropzone-name]");
  const show = () => {
    if (label && input.files.length) label.textContent = input.files[0].name;
  };
  input.addEventListener("change", show);
  ["dragenter", "dragover"].forEach((name) =>
    zone.addEventListener(name, (event) => {
      event.preventDefault();
      zone.classList.add("is-dragover");
    })
  );
  ["dragleave", "drop"].forEach((name) =>
    zone.addEventListener(name, () => zone.classList.remove("is-dragover"))
  );
  zone.addEventListener("drop", (event) => {
    event.preventDefault();
    if (event.dataTransfer.files.length) {
      input.files = event.dataTransfer.files;
      show();
    }
  });
});
