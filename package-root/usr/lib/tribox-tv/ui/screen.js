"use strict";

const startup = document.getElementById("startup");
const splash = document.getElementById("splash");
const gears = document.getElementById("gears");
const home = document.getElementById("home");
const launcher = home.querySelector(".home-content");
const cards = Array.from(home.querySelectorAll("[data-app]"));
const jukebox = document.getElementById("jukebox");
const store = document.getElementById("store");
const storeSearch = document.getElementById("store-search");
const storeRefresh = document.getElementById("store-refresh");
const installed = {"video-jukebox": "jukebox", "trit-browser": "browser", "trit-store": "store"};
const meter = document.getElementById("boot-progress");
const bootLabel = document.getElementById("boot-label");
const player = document.getElementById("video-player");
const input = document.getElementById("video-url");
const queueList = document.getElementById("queue");
const status = document.getElementById("queue-status");
const nowPlaying = document.getElementById("now-playing");
const messageHandler = window.webkit?.messageHandlers?.tribox;

let idleTimer;
let bootTimer;
let startupReady = false;
let splashDone = false;
let activeCard = 0;
let idleSeconds = 45;
let queue = [];
let catalog = [];
let playingIndex = null;
let playbackId = 0;
let attempt = null;

function send(action, data = null) {
  messageHandler?.postMessage(JSON.stringify({action, data}));
}

function bootStatus(progress, text) {
  meter.value = Math.max(meter.value, progress);
  bootLabel.textContent = text;
}

function startMotion() {
  if (gears.getAttribute("src") !== "gears.webp") gears.src = "gears.webp";
}

function stopMotion() {
  if (gears.getAttribute("src") !== "gears.jpg") gears.src = "gears.jpg";
}

function restoreLauncher(focus = false) {
  clearTimeout(idleTimer);
  const wasIdle = home.classList.contains("idle");
  home.classList.remove("idle");
  launcher.inert = false;
  launcher.removeAttribute("aria-hidden");
  if (focus || wasIdle) cards[activeCard].focus();
  idleTimer = setTimeout(() => {
    home.classList.add("idle");
    if (launcher.contains(document.activeElement)) document.activeElement.blur();
    launcher.setAttribute("aria-hidden", "true");
    launcher.inert = true;
  }, idleSeconds * 1000);
}

function showHome() {
  clearTimeout(bootTimer);
  splash.src = "gears.jpg";
  if (attempt) clearPlayer();
  startup.hidden = true;
  jukebox.hidden = true;
  store.hidden = true;
  home.hidden = false;
  startMotion();
  restoreLauncher(true);
}

function finishStartup() {
  if (!startupReady || !splashDone || startup.hidden) return;
  bootStatus(100, "Ready");
  clearTimeout(bootTimer);
  bootTimer = setTimeout(showHome, 180);
}

function initialize(settings) {
  idleSeconds = settings.idleSeconds;
  document.getElementById("phone-pairing").hidden = !settings.phoneEnabled;
  showPhoneQR(settings.phoneQr);
  queue = settings.queue;
  catalog = settings.catalog;
  drawQueue();
  drawStore();
  startupReady = true;
  bootStatus(82, "Opening the launcher");
  finishStartup();
}

function showPhoneQR(source) {
  const image = document.getElementById("phone-qr");
  if (source) image.src = source;
  else image.removeAttribute("src");
  image.hidden = !source;
  document.getElementById("phone-help").textContent = source
    ? "Scan on the same Wi-Fi or network"
    : "Waiting for Tribox to join the network";
  const jukeboxQR = document.getElementById("jukebox-qr");
  jukeboxQR.parentElement.hidden = !source;
  if (source) jukeboxQR.src = source;
  else jukeboxQR.removeAttribute("src");
}

function requestHome() {
  if (messageHandler) send("home");
  else showHome();
}

window.tribox = {
  showPhoneQR,
  addVideo,
  videoResolved,
  initialize,
  bootStatus,
  showHome,
  reloadIfIdle() {
    if (!home.hidden && home.classList.contains("idle")) send("reload-after-update");
  },
  suspendHome() {
    clearTimeout(idleTimer);
    stopMotion();
  },
  showJukebox() {
    const opening = jukebox.hidden;
    clearTimeout(idleTimer);
    stopMotion();
    home.hidden = true;
    store.hidden = true;
    jukebox.hidden = false;
    input.focus();
    if (opening && queue.length) playAt(0);
  },
  showStore() {
    if (!jukebox.hidden) clearPlayer();
    clearTimeout(idleTimer);
    stopMotion();
    home.hidden = true;
    jukebox.hidden = true;
    store.hidden = false;
    storeSearch.focus();
  },
  updateStore(entries, text, busy) {
    if (entries) {
      catalog = entries;
      drawStore();
    }
    document.getElementById("store-status").textContent = text;
    storeRefresh.disabled = busy;
  }
};

function drawStore() {
  const results = document.getElementById("store-results");
  const term = storeSearch.value.trim().toLowerCase();
  results.replaceChildren();
  catalog.filter(app => (app.name + " " + app.description).toLowerCase().includes(term)).forEach(app => {
    const item = document.createElement("li");
    const name = document.createElement("h2");
    name.textContent = app.name;
    const description = document.createElement("p");
    description.textContent = app.description;
    const detail = document.createElement("span");
    detail.className = "store-detail";
    const installedHere = Object.hasOwn(installed, app.id);
    detail.textContent = app.version + (installedHere ? " · Installed" : " · Available");
    item.append(name, description, detail);
    if (installedHere && app.id !== "trit-store") {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = "Open";
      button.setAttribute("aria-label", "Open " + app.name);
      button.addEventListener("click", () => send("open", installed[app.id]));
      item.append(button);
    }
    results.append(item);
  });
  if (!results.children.length) {
    const empty = document.createElement("li");
    empty.textContent = term ? "No matching apps." : "No apps are listed yet.";
    results.append(empty);
  }
}

storeSearch.addEventListener("input", drawStore);
storeRefresh.addEventListener("click", () => send("store-refresh"));
document.getElementById("store-home").addEventListener("click", requestHome);

function finishSplash() {
  splashDone = true;
  finishStartup();
}

splash.addEventListener("load", () => {
  if (splash.getAttribute("src") !== "splash.webp") return;
  if (meter.value < 50) bootStatus(50, "Preparing apps");
  clearTimeout(bootTimer);
  bootTimer = setTimeout(finishSplash, 5000);
});
splash.addEventListener("error", () => {
  if (splash.getAttribute("src") !== "splash.webp") return;
  splash.src = "gears.jpg";
  finishSplash();
});
gears.addEventListener("error", stopMotion);
bootTimer = setTimeout(finishSplash, 6200);
splash.src = "splash.webp";
send("ready");

cards.forEach((card, index) => {
  card.addEventListener("focus", () => { activeCard = index; });
  card.addEventListener("click", () => {
    if (card.dataset.app === "jukebox" && !messageHandler) window.tribox.showJukebox();
    else send("open", card.dataset.app);
  });
});

for (const eventName of ["pointermove", "pointerdown", "wheel"]) {
  home.addEventListener(eventName, () => restoreLauncher());
}

document.addEventListener("keydown", event => {
  if ((!store.hidden || !jukebox.hidden) && event.key === "Escape") {
    event.preventDefault();
    requestHome();
  }
  if (!startup.hidden && startupReady && event.key === "Enter") {
    event.preventDefault();
    showHome();
    return;
  }
  if (home.hidden) return;
  const wasIdle = home.classList.contains("idle");
  restoreLauncher();
  if (wasIdle) {
    event.preventDefault();
    event.stopPropagation();
    return;
  }
  if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
    event.preventDefault();
    const direction = event.key === "ArrowLeft" ? -1 : 1;
    cards[(activeCard + direction + cards.length) % cards.length].focus();
  }
});

function videoTitle(address) {
  const parsed = new URL(address);
  const part = parsed.pathname.split("/").filter(Boolean).at(-1);
  try { return part ? decodeURIComponent(part) : parsed.hostname; }
  catch (_) { return part; }
}

function drawQueue() {
  queueList.replaceChildren();
  queue.forEach((address, index) => {
    const item = document.createElement("li");
    const play = document.createElement("button");
    play.type = "button";
    play.textContent = videoTitle(address);
    if (index === playingIndex) play.setAttribute("aria-current", "true");
    play.addEventListener("click", () => playAt(index));

    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "×";
    remove.setAttribute("aria-label", "Remove " + videoTitle(address));
    remove.addEventListener("click", () => {
      if (playingIndex === index) clearPlayer();
      else if (playingIndex !== null && playingIndex > index) playingIndex--;
      queue.splice(index, 1);
      saveQueue();
      (queueList.children[Math.min(index, queue.length - 1)]?.firstElementChild ?? input).focus();
    });
    item.append(play, remove);
    queueList.append(item);
  });
}

function clearPlayer() {
  attempt = null;
  playingIndex = null;
  status.textContent = "";
  player.pause();
  player.removeAttribute("src");
  player.load();
  nowPlaying.textContent = "Choose a video from the queue.";
}

function playAt(index) {
  playingIndex = index;
  const address = queue[index];
  attempt = {id: ++playbackId, address, stage: "direct"};
  nowPlaying.textContent = videoTitle(address);
  status.textContent = "";
  startPlayer(address);
  drawQueue();
  queueList.children[index]?.firstElementChild.focus();
}

function startPlayer(source) {
  const current = attempt;
  const stage = current.stage;
  player.src = source;
  player.play().catch(error => {
    if (jukebox.hidden || attempt !== current || current.stage !== stage || error.name === "AbortError") return;
    if (error.name === "NotAllowedError") {
      status.textContent = "Press Play to start this video.";
    } else {
      playbackFailed();
    }
  });
}

function playbackFailed() {
  if (!attempt || jukebox.hidden) return;
  if (attempt.stage === "direct" && messageHandler) {
    attempt.stage = "resolving";
    status.textContent = "Finding the video on this page…";
    send("resolve-video", {id: attempt.id, address: attempt.address});
  } else if (attempt.stage === "direct" || attempt.stage === "stream") {
    attempt.stage = "failed";
    status.textContent = "Tribox couldn’t play this video. Try another link.";
  }
}

function videoResolved(id, stream) {
  if (!attempt || jukebox.hidden || attempt.id !== id || attempt.stage !== "resolving") return;
  attempt.stage = "stream";
  if (stream && stream !== attempt.address) {
    status.textContent = "";
    startPlayer(stream);
  } else {
    playbackFailed();
  }
}

function saveQueue() {
  send("queue", queue);
  drawQueue();
}

function addVideo(value) {
  let address;
  try { address = new URL(value.trim()); } catch (_) {}
  if (!address || !["https:", "http:"].includes(address.protocol) || address.username || address.password) {
    status.textContent = "Enter an HTTP or HTTPS video URL.";
    return;
  }
  if (address.href.length > 2048 || queue.length >= 40) {
    status.textContent = "The queue holds up to 40 videos with URLs under 2,049 characters.";
    return;
  }
  if (queue.includes(address.href)) {
    status.textContent = "That video is already in the queue.";
    return;
  }
  queue.push(address.href);
  saveQueue();
  if (!jukebox.hidden && (!attempt || attempt.stage === "failed" || player.ended)) {
    playAt(queue.length - 1);
  } else if (attempt?.stage !== "resolving") {
    status.textContent = "Added to the queue.";
  }
  return true;
}

document.getElementById("add-form").addEventListener("submit", event => {
  event.preventDefault();
  if (addVideo(input.value)) input.value = "";
});

player.addEventListener("ended", () => {
  if (playingIndex !== null && playingIndex + 1 < queue.length) playAt(playingIndex + 1);
});
player.addEventListener("error", () => {
  if (player.error) playbackFailed();
});
document.getElementById("go-home").addEventListener("click", requestHome);

if (!messageHandler) initialize({idleSeconds: 45, queue: [], catalog: []});
