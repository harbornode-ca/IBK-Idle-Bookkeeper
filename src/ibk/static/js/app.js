document.addEventListener("htmx:afterSwap", (event) => {
  const target = event.detail.target;
  if (target && target.id === "dialog" && target.childElementCount > 0 && !target.open) {
    target.showModal();
  }
});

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
  // Refresh Matches is greyed out while edits are unsaved: Save first, then refresh.
  const recheck = document.querySelector('button[data-action="recheck"]');
  if (recheck) {
    recheck.disabled = dirty;
    recheck.title = dirty ? "Save your changes first" : "";
  }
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
    const response = await fetch(form.action, { method: "POST", body });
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
  const card = event.target.closest("fieldset.txn");
  if (!card) return;
  markDirty(card);
  if (event.target.name === "txn_type") applyTypeVisibilityToForm(card);
  maybePromptVendorDefault(card, event.target);
});

document.addEventListener("input", (event) => {
  const card = event.target.closest("fieldset.txn");
  if (card) markDirty(card);
});

function setStickyBusy(activeButton, busy) {
  const form = document.getElementById("review-actions");
  if (!form) return;
  form.querySelectorAll("button[data-action]").forEach((button) => {
    button.disabled = busy;
    const idle = button.querySelector("[data-idle-label]");
    const busyLabel = button.querySelector("[data-busy-label]");
    const showBusy = busy && button === activeButton;
    if (idle) idle.hidden = showBusy;
    if (busyLabel) busyLabel.hidden = !showBusy;
  });
  form.setAttribute("aria-busy", String(busy));
  const finalized = form.querySelector("#finalized");
  if (finalized) finalized.disabled = busy;
  // Re-apply the unsaved-changes state so Refresh Matches stays greyed out after a
  // failed save (edits still dirty) instead of being re-enabled with the others.
  if (!busy) updateUnsavedNotice();
}

function collectDirtyRows() {
  return [...document.querySelectorAll('fieldset.txn[data-dirty="1"]')].map((card) => {
    const row = { id: Number(card.dataset.txnId) };
    card.querySelectorAll("[name]").forEach((el) => {
      if (el.type === "radio" && !el.checked) return;
      row[el.name] = el.value;
    });
    return row;
  });
}

let reviewActionInFlight = false;

async function postReviewAction(action, rows, { confirm = false, finalized = false } = {}) {
  const form = document.getElementById("review-actions");
  if (!form || reviewActionInFlight) return null;
  reviewActionInFlight = true;
  const button = form.querySelector('button[data-action="' + action + '"]');
  setStickyBusy(button, true);
  const body = new FormData();
  body.set("payload", JSON.stringify({ action, rows, confirm, finalized }));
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
      updateUnsavedNotice();
    }
    if (action === "save_close" && finalized && !confirm && payload.ready_to_finalize) {
      document.getElementById("finalize-dialog")?.showModal();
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
  // Defence in depth: the button is disabled while dirty, but never send a refresh
  // with unsaved rows even if a click somehow reaches this handler.
  if (button.dataset.action === "recheck" && anyDirty()) return;
  const finalized = button.dataset.action === "save_close" && !!document.getElementById("finalized")?.checked;
  await postReviewAction(button.dataset.action, collectDirtyRows(), { finalized });
});

document.getElementById("finalize-no")?.addEventListener("click", () => {
  document.getElementById("finalize-dialog")?.close();
});

document.getElementById("finalize-yes")?.addEventListener("click", async () => {
  document.getElementById("finalize-dialog")?.close();
  await postReviewAction("save_close", [], { confirm: true, finalized: true });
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
