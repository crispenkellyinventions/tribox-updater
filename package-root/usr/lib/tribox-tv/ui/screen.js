"use strict";

const startup = document.getElementById("startup");
const splash = document.getElementById("splash");
const gears = document.getElementById("gears");
const home = document.getElementById("home");
const launcher = home.querySelector(".home-content");
const homeApps = home.querySelector(".apps");
const installedTiles = new Map();
const jukebox = document.getElementById("jukebox");
const store = document.getElementById("store");
const storeSearch = document.getElementById("store-search");
const storeRefresh = document.getElementById("store-refresh");
const installed = {"video-jukebox": "jukebox", "trit-browser": "browser", "trit-store": "store"};
const meter = document.getElementById("boot-progress");
const bootLabel = document.getElementById("boot-label");
const player = document.getElementById("video-player");
const playToggle = document.getElementById("play-toggle");
const seek = document.getElementById("seek");
const mute = document.getElementById("mute");
const volume = document.getElementById("volume");
const fullScreen = document.getElementById("full-screen");
const transport = jukebox.querySelector(".transport");
const directions = {up: [0, -1], down: [0, 1], left: [-1, 0], right: [1, 0]};
const input = document.getElementById("video-url");
const queueList = document.getElementById("queue");
const status = document.getElementById("queue-status");
const nowPlaying = document.getElementById("now-playing");
const messageHandler = window.webkit?.messageHandlers?.tribox;

let idleTimer;
let bootTimer;
let startupReady = false;
let splashDone = false;
let activeCard = homeApps.querySelector("[data-app]");
let idleSeconds = 45;
let appOrder = [];
let reorderMode = false;
let movingTile = null;
let queue = [];
let catalog = [];
let storeLoading = false;
let storeInstalling = null;
let storeUpdating = false;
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
  home.classList.add("running");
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
  if (focus || wasIdle) {
    const tile = homeApps.contains(activeCard) ? activeCard : homeApps.querySelector("[data-app]");
    tile?.focus();
  }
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
  clearTimeout(theaterTimer);
  setTheater(false);
  if (attempt) clearPlayer();
  startup.hidden = true;
  jukebox.hidden = true;
  store.hidden = true;
  home.hidden = false;
  startMotion();
  restoreLauncher(true);
  requestAnimationFrame(() => requestAnimationFrame(() => {
    if (!home.hidden && homeApps.querySelector(".app").getClientRects().length) send("home-visible");
  }));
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
  appOrder = settings.appOrder || [];
  drawHomeApps();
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
    ? "Scan to pair"
    : "Waiting for network";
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
  navigate,
  addVideo,
  videoResolved,
  initialize,
  bootStatus,
  showHome,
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
    document.getElementById("go-home").focus();
    if (opening && queue.length) playAt(0);
  },
  showStore() {
    if (!jukebox.hidden) clearPlayer();
    clearTimeout(idleTimer);
    stopMotion();
    home.hidden = true;
    jukebox.hidden = true;
    store.hidden = false;
    document.getElementById("store-home").focus();
  },
  searchStore(term) {
    storeSearch.value = term;
    drawStore();
  },
  updateStore(state) {
    catalog = state.entries;
    storeLoading = state.busy;
    storeInstalling = state.installing;
    storeUpdating = state.updating;
    document.getElementById("store-status").textContent = state.status;
    storeRefresh.disabled = storeLoading || Boolean(storeInstalling);
    drawHomeApps();
    drawStore();
  }
};

function drawHomeApps() {
  const apps = catalog.filter(app => app.installedVersion);
  const ids = new Set(apps.map(app => app.id));
  for (const [id, tile] of installedTiles) {
    if (!ids.has(id)) {
      tile.button.remove();
      installedTiles.delete(id);
    }
  }
  for (const app of apps) {
    let tile = installedTiles.get(app.id);
    if (!tile) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "app";
      button.dataset.storeApp = app.id;
      const icon = document.createElement("img");
      icon.className = "home-app-icon";
      icon.alt = "";
      icon.hidden = true;
      icon.addEventListener("error", () => { icon.hidden = true; });
      const name = document.createElement("span");
      button.append(icon, name);
      homeApps.append(button);
      tile = {button, icon, name};
      installedTiles.set(app.id, tile);
    }
    tile.name.textContent = app.name;
    if (tile.icon.getAttribute("src") !== (app.icon || null)) {
      tile.icon.hidden = !app.icon;
      if (app.icon) tile.icon.src = app.icon;
      else tile.icon.removeAttribute("src");
    }
  }
  if (appOrder.length) {
    const tiles = Array.from(homeApps.children);
    tiles.sort((a,b) => {
      const x = appOrder.indexOf(a.dataset.storeApp || a.dataset.app);
      const y = appOrder.indexOf(b.dataset.storeApp || b.dataset.app);
      return (x < 0 ? 999 : x) - (y < 0 ? 999 : y);
    });
    for (const tile of tiles) homeApps.append(tile);
  }
}

function openHomeTile(card) {
  if (reorderMode) {
    if (movingTile && movingTile !== card) {
      const tiles = Array.from(homeApps.children);
      const i = tiles.indexOf(movingTile), j = tiles.indexOf(card);
      if (i >= 0 && j >= 0) {
        [tiles[i], tiles[j]] = [tiles[j], tiles[i]];
        for (const tile of tiles) homeApps.append(tile);
        appOrder = tiles.map(tile => tile.dataset.storeApp || tile.dataset.app);
        send("app-order", appOrder);
      }
    }
    if (movingTile) movingTile.classList.remove("moving-tile");
    movingTile = movingTile === card || movingTile ? null : card;
    if (movingTile) movingTile.classList.add("moving-tile");
    return;
  }
  if (card.dataset.storeApp) send("store-open", card.dataset.storeApp);
  else if (card.dataset.app === "jukebox" && !messageHandler) window.tribox.showJukebox();
  else send("open", card.dataset.app);
}

function storeButton(app, text, action, value, disabled = false) {
  const button = document.createElement("button");
  button.type = "button";
  button.dataset.storeApp = app.id;
  button.textContent = text;
  button.setAttribute("aria-label", text + " " + app.name);
  button.disabled = disabled;
  button.addEventListener("click", () => send(action, value));
  return button;
}

function drawStore() {
  const results = document.getElementById("store-results");
  const term = storeSearch.value.trim().toLowerCase();
  const focusedApp = results.contains(document.activeElement) ? document.activeElement.dataset.storeApp : null;
  results.replaceChildren();
  catalog.filter(app => (app.name + " " + app.description).toLowerCase().includes(term)).forEach(app => {
    const item = document.createElement("li");
    const name = document.createElement("h2");
    name.textContent = app.name;
    if (app.icon) {
      const image = document.createElement("img");
      image.className = "store-app-icon";
      image.alt = "";
      image.addEventListener("error", () => image.remove(), {once: true});
      image.src = app.icon;
      const heading = document.createElement("div");
      heading.className = "store-app-heading";
      heading.append(image, name);
      item.append(heading);
    } else {
      item.append(name);
    }
    const description = document.createElement("p");
    description.textContent = app.description;
    const detail = document.createElement("span");
    detail.className = "store-detail";
    const builtIn = Object.hasOwn(installed, app.id);
    detail.textContent = (app.installedVersion ?? app.version)
      + (builtIn || app.installedVersion ? " · Installed" : " · Available");
    item.append(description, detail);
    if (builtIn && app.id !== "trit-store") {
      item.append(storeButton(app, "Open", "open", installed[app.id]));
    }
    if (app.installedVersion) {
      item.append(storeButton(app, "Open", "store-open", app.id));
    }
    if (app.canInstall && (!app.installedVersion || app.hasUpdate)) {
      const text = storeInstalling === app.id ? "Installing…" : app.hasUpdate ? "Update" : "Install";
      item.append(storeButton(app, text, "store-install", app.id, storeUpdating || Boolean(storeInstalling)));
    }
    results.append(item);
  });
  if (!results.children.length) {
    const empty = document.createElement("li");
    empty.textContent = "No matching apps. Try a shorter search.";
    results.append(empty);
  }
  if (focusedApp) {
    const replacement = Array.from(results.querySelectorAll("button:enabled"))
      .find(button => button.dataset.storeApp === focusedApp);
    (replacement ?? storeSearch).focus();
  }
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
  if (splash.getAttribute("src") !== "splash.png") return;
  if (meter.value < 50) bootStatus(50, "Preparing apps");
  clearTimeout(bootTimer);
  bootTimer = setTimeout(finishSplash, 950);
});
splash.addEventListener("error", () => {
  if (splash.getAttribute("src") !== "splash.png") return;
  splash.src = "gears.jpg";
  finishSplash();
});
gears.addEventListener("error", stopMotion);
bootTimer = setTimeout(finishSplash, 1800);
splash.src = "splash.png";
send("ready");

const reorderButton = document.getElementById("reorder-apps");
reorderButton.addEventListener("click", () => {
  reorderMode = !reorderMode;
  if (movingTile) movingTile.classList.remove("moving-tile");
  movingTile = null;
  reorderButton.setAttribute("aria-pressed", String(reorderMode));
  reorderButton.textContent = reorderMode ? "Done reordering" : "Reorder apps";
  document.getElementById("reorder-help").hidden = !reorderMode;
  if (reorderMode) homeApps.querySelector(".app")?.focus();
});

homeApps.addEventListener("focusin", event => {
  const card = event.target.closest(".app");
  if (card) {
    activeCard = card;
    const tips = {jukebox:'Play a video or build a queue',browser:'Browse the web using your phone',store:'Find and install apps',settings:'Network, updates and power'};
    document.getElementById('hint').textContent = reorderMode ? 'Select an app and move it with the arrows' : tips[card.dataset.app] || 'Open ' + card.textContent.trim();
  }
});
homeApps.addEventListener("click", event => {
  const card = event.target.closest(".app");
  if (card && !card.disabled) openHomeTile(card);
});

for (const eventName of ["pointermove", "pointerdown", "wheel"]) {
  home.addEventListener(eventName, () => restoreLauncher());
}

function visibleControls(stage) {
  const area = stage === jukebox && jukebox.classList.contains("theater") ? transport : stage;
  return Array.from(area.querySelectorAll("button:enabled, input:enabled")).filter(control =>
    !control.closest("[hidden], [inert]") && control.getClientRects().length
  );
}

function directionalTarget(current, controls, direction) {
  const origin = current.getBoundingClientRect();
  const [x, y] = directions[direction];
  let best = current;
  let bestScore = Infinity;
  for (const control of controls) {
    const rect = control.getBoundingClientRect();
    const dx = (rect.left + rect.right - origin.left - origin.right) / 2;
    const dy = (rect.top + rect.bottom - origin.top - origin.bottom) / 2;
    const forward = dx * x + dy * y;
    if (forward <= 1) continue;
    const across = Math.abs(dx * y + dy * x);
    const aligned = x ? rect.top < origin.bottom && rect.bottom > origin.top
      : rect.left < origin.right && rect.right > origin.left;
    const score = forward + across * (aligned ? 1 : 3);
    if (score < bestScore) {
      best = control;
      bestScore = score;
    }
  }
  return best;
}

function navigate(command) {
  if (!startup.hidden) {
    if (!startupReady) return;
    showHome();
  }
  const stage = !home.hidden ? home : !jukebox.hidden ? jukebox : !store.hidden ? store : null;
  if (!stage) return;
  const wasIdle = stage === home && home.classList.contains("idle");
  const theaterIdle = stage === jukebox && jukebox.classList.contains("theater-idle");
  if (stage === home) restoreLauncher();
  if (stage === jukebox) wakeTheater();
  if (command === "back") {
    if (stage === home && reorderMode) { reorderButton.click(); return; }
    if (jukebox.classList.contains("theater")) setTheater(false);
    else if (stage !== home) requestHome();
    return;
  }

  const controls = visibleControls(stage);
  const current = document.activeElement;
  if (!controls.includes(current)) {
    controls[0]?.focus();
    return;
  }
  if (command === "select") {
    if (wasIdle || theaterIdle) return;
    if (current.matches('input[type="range"]')) current.classList.toggle("adjusting");
    else if (current.matches('input[type="url"]')) current.form.requestSubmit();
    else if (current.matches("button")) current.click();
    return;
  }
  if (!Object.hasOwn(directions, command)) return;
  if (current.classList.contains("adjusting") && (command === "left" || command === "right")) {
    if (command === "left") current.stepDown();
    else current.stepUp();
    current.dispatchEvent(new Event("input"));
    return;
  }
  if (stage === home && movingTile && current === movingTile) {
    const tiles = Array.from(homeApps.children);
    const other = directionalTarget(current, tiles, command);
    if (other !== current) {
      const i = tiles.indexOf(current), j = tiles.indexOf(other);
      [tiles[i], tiles[j]] = [tiles[j], tiles[i]];
      for (const tile of tiles) homeApps.append(tile);
      appOrder = tiles.map(tile => tile.dataset.storeApp || tile.dataset.app);
      send("app-order", appOrder);
      current.focus();
    }
    return;
  }
  const target = directionalTarget(current, controls, command);
  target.focus({preventScroll: true});
  target.scrollIntoView({block: "nearest", inline: "nearest"});
}

document.addEventListener("keydown", event => {
  if (event.key === "Escape" && (!store.hidden || !jukebox.hidden)) {
    event.preventDefault();
    navigate("back");
  } else if (event.key.startsWith("Arrow") && Object.hasOwn(directions, event.key.slice(5).toLowerCase())) {
    if (!home.classList.contains("idle") && event.target instanceof HTMLInputElement &&
        (event.key === "ArrowLeft" || event.key === "ArrowRight") && event.target.type !== "range") return;
    event.preventDefault();
    navigate(event.key.slice(5).toLowerCase());
  } else if (event.key === "Enter" && (!startup.hidden || (!home.hidden && home.classList.contains("idle"))
      || (!jukebox.hidden && jukebox.classList.contains("theater-idle")))) {
    event.preventDefault();
    navigate("select");
  } else if (!home.hidden) {
    restoreLauncher();
  }
});

function videoTitle(address) {
  const parsed = new URL(address);
  const part = parsed.pathname.split("/").filter(Boolean).at(-1);
  try { return part ? decodeURIComponent(part) : parsed.hostname; }
  catch (_) { return part; }
}

function drawQueue() {
  const focused = queueList.contains(document.activeElement) ? document.activeElement.dataset.queueControl : null;
  queueList.replaceChildren();
  queue.forEach((address, index) => {
    const item = document.createElement("li");
    const play = document.createElement("button");
    play.type = "button";
    play.textContent = videoTitle(address);
    play.dataset.queueControl = "play:" + address;
    if (index === playingIndex) play.setAttribute("aria-current", "true");
    play.addEventListener("click", () => playAt(index));

    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "×";
    remove.dataset.queueControl = "remove:" + address;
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
  if (focused) {
    Array.from(queueList.querySelectorAll("button"))
      .find(button => button.dataset.queueControl === focused)?.focus({preventScroll: true});
  }
}

function clearPlayer() {
  attempt = null;
  playingIndex = null;
  status.textContent = "";
  player.pause();
  player.removeAttribute("src");
  player.load();
  nowPlaying.textContent = "Choose a video from the queue.";
  updateTransport();
}

function playAt(index) {
  playingIndex = index;
  const address = queue[index];
  attempt = {id: ++playbackId, address, stage: "direct"};
  nowPlaying.textContent = videoTitle(address);
  status.textContent = "";
  startPlayer(address);
  drawQueue();
  updateTransport();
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

let theaterTimer;

function wakeTheater() {
  clearTimeout(theaterTimer);
  jukebox.classList.remove("theater-idle");
  if (jukebox.classList.contains("theater") && !player.paused) {
    theaterTimer = setTimeout(() => {
      if (document.activeElement.classList.contains("adjusting")) return;
      jukebox.classList.add("theater-idle");
    }, 4500);
  }
}

function setTheater(enabled) {
  if (jukebox.classList.contains("theater") === enabled) return;
  jukebox.classList.toggle("theater", enabled);
  fullScreen.textContent = enabled ? "Exit full screen" : "Full screen";
  fullScreen.focus();
  wakeTheater();
}

function updateTransport() {
  const loaded = attempt !== null;
  playToggle.disabled = mute.disabled = volume.disabled = fullScreen.disabled = !loaded;
  playToggle.textContent = player.paused ? "Play" : "Pause";
  mute.textContent = player.muted ? "Unmute" : "Mute";
  volume.value = String(player.volume);
  seek.disabled = !loaded || !Number.isFinite(player.duration) || player.duration <= 0;
  seek.max = seek.disabled ? 0 : player.duration;
  seek.value = seek.disabled ? 0 : player.currentTime;
  if (seek.disabled) seek.classList.remove("adjusting");
}

playToggle.addEventListener("click", () => {
  if (player.paused) player.play().catch(() => {});
  else player.pause();
});
mute.addEventListener("click", () => { player.muted = !player.muted; });
seek.addEventListener("input", () => { if (!seek.disabled) player.currentTime = Number(seek.value); });
volume.addEventListener("input", () => { player.volume = Number(volume.value); });
for (const slider of [seek, volume]) {
  slider.addEventListener("blur", () => slider.classList.remove("adjusting"));
}
fullScreen.addEventListener("click", () => setTheater(!jukebox.classList.contains("theater")));
for (const type of ["pointermove", "pointerdown", "keydown", "focusin"]) jukebox.addEventListener(type, wakeTheater);
for (const type of ["loadedmetadata", "durationchange", "timeupdate", "volumechange", "play", "pause", "emptied"]) {
  player.addEventListener(type, updateTransport);
}
for (const type of ["play", "pause", "ended"]) player.addEventListener(type, wakeTheater);

player.addEventListener("ended", () => {
  if (playingIndex !== null && playingIndex + 1 < queue.length) playAt(playingIndex + 1);
});
player.addEventListener("error", () => {
  if (player.error) playbackFailed();
});
document.getElementById("go-home").addEventListener("click", requestHome);

if (!messageHandler) initialize({idleSeconds: 45, queue: [], catalog: []});

function readClock(){document.getElementById('clock').textContent = new Date().toLocaleTimeString([], {hour:'numeric', minute:'2-digit'});}
readClock();
setInterval(readClock,15000);
