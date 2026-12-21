const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const ui = path.join(__dirname, "../package-root/usr/lib/tribox-tv/ui");
const script = fs.readFileSync(path.join(ui, "screen.js"), "utf8");
const installed = script.match(/^const installed = .*;$/m)[0];
const start = script.indexOf("function storeButton(");
const end = script.indexOf('\nstoreSearch.addEventListener', start);
const catalog = JSON.parse(fs.readFileSync(path.join(ui, "../catalog.json"), "utf8")).apps;
for (const app of catalog.filter(entry => entry.package)) {
  app.canInstall = true;
  app.icon = `store-icons/${app.id}.png`;
}

function element(tag) {
  return {
    tag, children: [], dataset: {}, handlers: {},
    append(...children) { this.children.push(...children); },
    replaceChildren() { this.children.length = 0; },
    contains() { return false; },
    addEventListener(kind, callback) { this.handlers[kind] = callback; },
    setAttribute(key, value) { this[key] = value; }
  };
}

const results = element("ul");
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
  document, catalog, storeSearch, storeLoading: false, storeInstalling: null,
  send: (...args) => actions.push(args)
});
vm.runInContext(installed + "\n" + script.slice(start, end), context);
const draw = () => vm.runInContext("drawStore()", context);
const row = name => results.children.find(item => item.children.some(child =>
  child.textContent === name || child.children.some(nested => nested.textContent === name)
));
const buttons = name => row(name).children.filter(child => child.tag === "button");
const pandora = catalog.find(app => app.id === "pandora");

draw();
for (const name of ["Pandora", "YouTube Music"]) {
  assert.equal(row(name).children[0].children[0].tag, "img");
  assert.equal(buttons(name)[0].textContent, "Install");
  assert.equal(buttons(name)[0].disabled, false);
}
buttons("Pandora")[0].handlers.click();
buttons("Trit Browser")[0].handlers.click();
assert.deepEqual(actions, [["store-install", "pandora"], ["open", "browser"]]);

context.storeInstalling = "pandora";
draw();
assert.equal(buttons("Pandora")[0].textContent, "Installing…");
assert.equal(buttons("Pandora")[0].disabled, true);
assert.equal(buttons("YouTube Music")[0].disabled, true);

context.storeInstalling = null;
pandora.installedVersion = pandora.version;
draw();
assert.equal(buttons("Pandora")[0].textContent, "Open");
buttons("Pandora")[0].handlers.click();
assert.deepEqual(actions.at(-1), ["store-open", "pandora"]);

pandora.installedVersion = "1.0.0";
pandora.hasUpdate = true;
draw();
assert.deepEqual(buttons("Pandora").map(button => button.textContent), ["Open", "Update"]);
storeSearch.value = "youtube";
draw();
assert.equal(results.children.length, 1);
assert.equal(buttons("YouTube Music")[0].textContent, "Install");
console.log("Store install, icons, loading, open, update, search, and built-in controls passed.");
