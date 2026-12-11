"use strict";

const token = location.hash.slice(1);
const remote = document.getElementById("remote");
const form = document.getElementById("address");
const input = document.getElementById("text");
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
  if (activeApp === "browser" && app !== "browser") input.value = "";
  activeApp = app;
  form.hidden = app !== "browser";
  for (const card of cards) {
    if (card.dataset.app === app) card.setAttribute("aria-current", "true");
    else card.removeAttribute("aria-current");
  }
  home.disabled = app === "home";
  const message = labels.has(app) ? `${labels.get(app)} is open on TV.` : "TV Home is open.";
  if (status.textContent !== message) status.textContent = message;
}

function disconnected() {
  connected = false;
  remote.hidden = true;
  status.textContent = "Tribox is unreachable. Check your Wi-Fi or scan the current TV QR code.";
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
    if (!connected) return;
    try {
      const result = await fetch("/control", {
        method: "POST",
        headers: {...headers, "Content-Type": "application/json"},
        body: JSON.stringify({action, value}),
        signal: AbortSignal.timeout(4000)
      });
      if (!result.ok) throw new Error("Control unavailable");
    } catch (_) {
      disconnected();
    }
  });
}

if (/^[A-Za-z0-9_-]{24}$/.test(token)) {
  updateState();
} else {
  status.textContent = "Scan the Tribox Remote QR code on your TV.";
}

for (const card of cards) {
  card.addEventListener("click", () => send("app", card.dataset.app));
}
home.addEventListener("click", () => send("home"));
let editTimer;
input.addEventListener("input", () => {
  clearTimeout(editTimer);
  editTimer = setTimeout(() => send("edit", input.value), 160);
});
form.addEventListener("submit", event => {
  event.preventDefault();
  clearTimeout(editTimer);
  send("open", input.value);
});
