const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const ui = path.join(__dirname, "../package-root/usr/lib/tribox-tv/ui");
const script = fs.readFileSync(path.join(ui, "screen.js"), "utf8");
const installed = script.match(/^const installed = .*;$/m)[0];
const start = script.indexOf("function drawHomeApps(");
const end = script.indexOf('\nstoreSearch.addEventListener', start);
const catalog = JSON.parse(fs.readFileSync(path.join(ui, "../catalog.json"), "utf8")).apps;
for (const app of catalog) {
  if (app.package) app.canInstall = true;
  if (fs.existsSync(path.join(ui, "store-icons", app.id + ".png"))) {
    app.icon = `store-icons/${app.id}.png`;
  }
}

function element(tag) {
  return {
    tag, children: [], dataset: {}, handlers: {},
    append(...children) {
      for (const child of children) {
        if (child.parent) child.remove();
        child.parent = this;
        this.children.push(child);
      }
    },
    replaceChildren() { this.children.length = 0; },
    remove() { if (this.parent) this.parent.children = this.parent.children.filter(child => child !== this); },
    contains() { return false; },
    addEventListener(kind, callback) { this.handlers[kind] = callback; },
    setAttribute(key, value) { this[key] = value; },
    getAttribute(key) { return this[key] ?? null; },
    removeAttribute(key) { delete this[key]; }
  };
}

const results = element("ul");
const homeApps = element("nav");
const jukeboxTile = element("button");
jukeboxTile.dataset.app = "jukebox";
homeApps.append(jukeboxTile);
const storeSearch = {value: ""};
const actions = [];
const document = {
  createElement: element,
  getElementById(id) {
    assert.equal(id, "store-results");
    return results;
  }
};
const context = vm.createContext({
  document, catalog, storeSearch, storeLoading: false, storeInstalling: null, storeUpdating: false,
  homeApps, installedTiles: new Map(), messageHandler: {}, appOrder: [], reorderMode: false, movingTile: null,
  send: (...args) => actions.push(args)
});
vm.runInContext(installed + "\n" + script.slice(start, end), context);
const draw = () => vm.runInContext("drawStore()", context);
const row = name => results.children.find(item => item.children.some(child =>
  child.textContent === name || child.children.some(nested => nested.textContent === name)
));
const buttons = name => row(name).children.filter(child => child.tag === "button");
const pandora = catalog.find(app => app.id === "pandora");
const drawHome = () => vm.runInContext("drawHomeApps()", context);

draw();
drawHome();
assert.deepEqual(homeApps.children, [jukeboxTile]);
for (const [name, icon] of [["Video Jukebox", "video-jukebox"], ["Trit Browser", "trit-browser"]]) {
  assert.equal(row(name).children[0].children[0].src, `store-icons/${icon}.png`);
  assert.equal(buttons(name)[0].textContent, "Open");
}
assert.equal(row("Trit Store").children[0].children[0].src, "store-icons/trit-store.png");
assert.deepEqual(buttons("Trit Store"), []);
for (const name of ["Pandora", "YouTube Music", "YouTube"]) {
  assert.equal(row(name).children[0].children[0].tag, "img");
  assert.equal(buttons(name)[0].textContent, "Install");
  assert.equal(buttons(name)[0].disabled, false);
}
buttons("Pandora")[0].handlers.click();
buttons("Trit Browser")[0].handlers.click();
assert.deepEqual(actions, [["store-install", "pandora"], ["open", "browser"]]);

context.storeLoading = true;
draw();
assert.equal(buttons("Pandora")[0].disabled, false);
context.storeLoading = false;
context.storeUpdating = true;
draw();
assert.equal(buttons("Pandora")[0].disabled, true);
context.storeUpdating = false;

context.storeInstalling = "pandora";
draw();
assert.equal(buttons("Pandora")[0].textContent, "Installing…");
assert.equal(buttons("Pandora")[0].disabled, true);
assert.equal(buttons("YouTube Music")[0].disabled, true);

context.storeInstalling = null;
pandora.installedVersion = pandora.version;
draw();
drawHome();
assert.equal(buttons("Pandora")[0].textContent, "Open");
buttons("Pandora")[0].handlers.click();
assert.deepEqual(actions.at(-1), ["store-open", "pandora"]);
const homeTile = homeApps.children[1];
assert.equal(homeTile.children[0].src, "store-icons/pandora.png");
assert.equal(homeTile.children[1].textContent, "Pandora");
context.homeTile = homeTile;
vm.runInContext("openHomeTile(homeTile)", context);
assert.deepEqual(actions.at(-1), ["store-open", "pandora"]);
drawHome();
assert.equal(homeApps.children.length, 2);
assert.equal(homeApps.children[1], homeTile);

pandora.installedVersion = "1.0.0";
pandora.hasUpdate = true;
draw();
assert.deepEqual(buttons("Pandora").map(button => button.textContent), ["Open", "Update"]);
storeSearch.value = "youtube";
draw();
assert.equal(results.children.length, 2);
assert.equal(buttons("YouTube Music")[0].textContent, "Install");
const youtube = catalog.find(app => app.id === "youtube-music");
youtube.installedVersion = youtube.version;
drawHome();
assert.equal(homeApps.children[2].children[0].src, "store-icons/youtube-music.png");
delete pandora.installedVersion;
drawHome();
assert.deepEqual(homeApps.children.map(tile => tile.dataset.storeApp ?? tile.dataset.app), ["jukebox", "youtube-music"]);
context.appOrder = ["youtube-music", "jukebox"];
drawHome();
assert.deepEqual(homeApps.children.map(tile => tile.dataset.storeApp ?? tile.dataset.app), ["youtube-music", "jukebox"]);
console.log("Store controls, installed launcher tiles and persistent app order passed.");
