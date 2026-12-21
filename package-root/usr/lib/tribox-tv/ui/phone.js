"use strict";

const token = location.hash.slice(1);
const remote = document.getElementById("remote");
const form = document.getElementById("address");
const input = document.getElementById("text");
const storeForm = document.getElementById("store-tools");
const storeInput = document.getElementById("phone-store-search");
const storePanel = document.getElementById("phone-store");
const storeApps = document.getElementById("phone-store-apps");
const storeStatus = document.getElementById("phone-store-status");
const updatePanel = document.getElementById("phone-update");
const updateButton = document.getElementById("phone-update-button");
const updateStatus = document.getElementById("phone-update-status");
const videoForm = document.getElementById("add-video");
const videoInput = document.getElementById("video-link");
const linkStatus = document.getElementById("link-status");
const connection = document.getElementById("connection");
const status = document.getElementById("status");
const cards = Array.from(remote.querySelectorAll("[data-app]"));
const home = document.getElementById("tv-home");
const headers = {"X-Tribox-Token": token};
const labels = new Map(cards.map(card => [card.dataset.app, card.textContent.trim()]));
let commands = Promise.resolve();
let connected = false;
let activeApp;
let storeState;
let shownStore;

function storeAction(app, label, action, disabled = false) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = label;
  button.setAttribute("aria-label", label + " " + app.name);
  button.disabled = disabled;
  button.addEventListener("click", () => send(action, app.id));
  return button;
}

function showStore() {
  if (!storeState) return;
  const term = storeInput.value.trim().toLowerCase();
  const key = JSON.stringify([storeState, term]);
  if (shownStore === key) return;
  shownStore = key;
  storeStatus.textContent = storeState.status;
  storeApps.replaceChildren();
  for (const app of storeState.entries) {
    if (!app.canInstall || !(app.name + " " + app.description).toLowerCase().includes(term)) continue;
    const row = document.createElement("div");
    row.className = "phone-store-app";
    const title = document.createElement("strong");
    title.textContent = app.name;
    const buttons = document.createElement("div");
    buttons.className = "phone-store-buttons";
    if (app.installedVersion) buttons.append(storeAction(app, "Open", "store-open"));
    if (!app.installedVersion || app.hasUpdate) {
      const label = storeState.installing === app.id ? "Installing…" : app.hasUpdate ? "Update" : "Install";
      buttons.append(storeAction(app, label, "store-install", Boolean(storeState.installing) || storeState.updating));
    }
    row.append(title, buttons);
    storeApps.append(row);
  }
}

function showState({app, store, update, inputReady}) {
  if (inputReady === false) document.getElementById('input-status').textContent = 'TV mouse and keyboard are unavailable. Check Tribox setup.';
  remote.hidden = false;
  connection.hidden = true;
  storePanel.hidden = app !== "store";
  storeState = store;
  showStore();
  updatePanel.hidden = !update;
  if (update) {
    updateButton.disabled = update.busy;
    updateStatus.textContent = update.status;
  }
  if (activeApp !== app) {
    for (const id of ["browser", "jukebox"]) {
      const tools = document.getElementById(id + "-tools");
      tools.open = app === id;
      if (tools.open) status.after(tools);
    }
    if (app === "store") status.after(storePanel);
    activeApp = app;
  }
  for (const card of cards) {
    if (card.dataset.app === app) card.setAttribute("aria-current", "true");
    else card.removeAttribute("aria-current");
  }
  const message = app === "store-player" ? "An app is open on TV."
    : labels.has(app) ? `${labels.get(app)} is open on TV.` : "TV Home is open.";
  if (status.textContent !== message) status.textContent = message;
}

function disconnected() {
  connected = false;
  remote.hidden = true;
  connection.hidden = false;
  connection.textContent = "Tribox is unreachable. Check your Wi-Fi or scan the current TV QR code.";
}

async function updateState() {
  try {
    const response = await fetch("/state", {headers, signal: AbortSignal.timeout(4000)});
    if (!response.ok) throw new Error("Pairing unavailable");
    const state = await response.json();
    connected = true;
    showState(state);
  } catch (_) {
    disconnected();
  } finally {
    setTimeout(updateState, 900);
  }
}

function send(action, value = "") {
  commands = commands.then(async () => {
    if (!connected) return false;
    try {
      const result = await fetch("/control", {
        referrerPolicy: "same-origin",
        method: "POST",
        headers: {...headers, "Content-Type": "application/json"},
        body: JSON.stringify({action, value}),
        signal: AbortSignal.timeout(4000)
      });
      if (!result.ok) throw new Error("Control unavailable");
      return true;
    } catch (_) {
      disconnected();
      return false;
    }
  });
  return commands;
}

if (/^[A-Za-z0-9_-]{24}$/.test(token)) {
  updateState();
} else {
  connection.textContent = "Scan the Tribox Remote QR code on your TV.";
}

for (const card of cards) {
  card.addEventListener("click", () => send("app", card.dataset.app));
}
home.addEventListener("click", () => send("home"));
updateButton.addEventListener("click", () => send("check-update"));
for (const button of remote.querySelectorAll("[data-nav]")) {
  button.addEventListener("click", () => send("navigate", button.dataset.nav));
}
storeForm.addEventListener("submit", async event => {
  event.preventDefault();
  if (await send("store-search", storeInput.value)) {
    linkStatus.textContent = "Search sent to Trit Store.";
  }
});
storeInput.addEventListener("input", showStore);
let editTimer;
input.addEventListener("input", () => {
  clearTimeout(editTimer);
  if (activeApp === "browser") {
    editTimer = setTimeout(() => {
      if (activeApp === "browser") send("edit", input.value);
    }, 160);
  }
});
form.addEventListener("submit", async event => {
  event.preventDefault();
  clearTimeout(editTimer);
  if (await send("open", input.value)) {
    linkStatus.textContent = "Address sent to Trit Browser.";
  }
});
videoForm.addEventListener("submit", async event => {
  event.preventDefault();
  const entered = videoInput.value;
  let link;
  try {
    link = new URL(entered.trim());
  } catch (_) {
    linkStatus.textContent = "Enter a link starting with http:// or https://.";
    return;
  }
  if (!["http:", "https:"].includes(link.protocol) || link.username || link.password
      || link.href.length > 2048) {
    linkStatus.textContent = "Enter an HTTP or HTTPS video link up to 2,048 characters.";
    return;
  }
  if (await send("queue-video", link.href)) {
    if (videoInput.value === entered) videoInput.value = "";
    linkStatus.textContent = "Video link sent. Check the queue on your TV.";
  }
});

const touchpad = document.getElementById("touchpad");
let touch = null, deltaX = 0, deltaY = 0, pendingPointer = false, lastPointer = 0;
function flushPointer() {
  if (pendingPointer || (!deltaX && !deltaY)) return;
  const x = Math.max(-120, Math.min(120, Math.round(deltaX)));
  const y = Math.max(-120, Math.min(120, Math.round(deltaY)));
  deltaX -= x; deltaY -= y;
  if (!x && !y) { deltaX = deltaY = 0; return; }
  pendingPointer = true;
  send("pointer", x + "," + y).finally(() => {
    pendingPointer = false;
    if (touch && (Math.abs(deltaX) > .5 || Math.abs(deltaY) > .5)) flushPointer();
  });
}
touchpad.addEventListener("pointerdown", event => {
  touch = {id: event.pointerId, x: event.clientX, y: event.clientY, moved: false};
  deltaX = deltaY = 0;
  touchpad.setPointerCapture(event.pointerId);
});
touchpad.addEventListener("pointermove", event => {
  if (!touch || event.pointerId !== touch.id) return;
  const x = event.clientX - touch.x, y = event.clientY - touch.y;
  if (Math.abs(x) + Math.abs(y) > 1) touch.moved = true;
  deltaX += x * 2; deltaY += y * 2;
  touch.x = event.clientX; touch.y = event.clientY;
  if (event.timeStamp - lastPointer > 32) { lastPointer = event.timeStamp; flushPointer(); }
});
touchpad.addEventListener("pointerup", event => {
  if (!touch || touch.id !== event.pointerId) return;
  if (!touch.moved) send("pointer", "click");
  else flushPointer();
  touch = null;
});
touchpad.addEventListener("pointercancel", () => { touch = null; deltaX = deltaY = 0; });
for (const [id, value] of [["mouse-click", "click"], ["scroll-up", "scroll-up"], ["scroll-down", "scroll-down"]]) {
  document.getElementById(id).addEventListener("click", () => send("pointer", value));
}
for (const [id, value] of [["key-tab", "tab"], ["key-backspace", "backspace"], ["key-enter", "select"],
  ["key-escape", "escape"], ["key-rewind", "rewind"], ["key-play", "play-pause"], ["key-forward", "fast-forward"]]) {
  document.getElementById(id).addEventListener("click", () => send("key", value));
}
document.getElementById("type-form").addEventListener("submit", async event => {
  event.preventDefault();
  const input = document.getElementById("type-text");
  const status = document.getElementById("input-status");
  const value = input.value;
  if (!value || !/^[ -~]+$/.test(value)) { status.textContent = "Enter ordinary English keyboard characters."; return; }
  if (await send("type", value)) { input.value = ""; status.textContent = "Text sent to TV."; }
});
