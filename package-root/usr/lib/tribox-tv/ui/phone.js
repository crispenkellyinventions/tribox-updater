"use strict";

const token = location.hash.slice(1);
const remote = document.getElementById("remote");
const form = document.getElementById("address");
const input = document.getElementById("text");
const storeForm = document.getElementById("store-tools");
const storeInput = document.getElementById("phone-store-search");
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

function showState(app) {
  remote.hidden = false;
  connection.hidden = true;
  storeForm.hidden = app !== "store";
  if (activeApp !== app) {
    if (app === "browser") document.getElementById("browser-tools").open = true;
    if (app === "jukebox") document.getElementById("jukebox-tools").open = true;
    activeApp = app;
  }
  for (const card of cards) {
    if (card.dataset.app === app) card.setAttribute("aria-current", "true");
    else card.removeAttribute("aria-current");
  }
  const message = labels.has(app) ? `${labels.get(app)} is open on TV.` : "TV Home is open.";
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
    const {app} = await response.json();
    connected = true;
    showState(app);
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
for (const button of remote.querySelectorAll("[data-nav]")) {
  button.addEventListener("click", () => send("navigate", button.dataset.nav));
}
storeForm.addEventListener("submit", async event => {
  event.preventDefault();
  if (await send("store-search", storeInput.value)) {
    linkStatus.textContent = "Search sent to Trit Store.";
  }
});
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
