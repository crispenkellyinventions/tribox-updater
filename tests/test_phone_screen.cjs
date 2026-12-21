const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const ui = path.join(__dirname, "../package-root/usr/lib/tribox-tv/ui");
const html = fs.readFileSync(path.join(ui, "phone.html"), "utf8");
const source = fs.readFileSync(path.join(ui, "phone.js"), "utf8");
const posted = [];

function element(tag) {
  return {
    tag, children: [], dataset: {}, handlers: {}, value: "",
    append(...items) { this.children.push(...items); },
    replaceChildren() { this.children.length = 0; },
    addEventListener(event, action) { this.handlers[event] = action; },
    setAttribute(name, value) { this[name] = value; },
    querySelectorAll() { return []; }
  };
}

const nodes = new Map([...html.matchAll(/<([a-z]+)[^>]*\bid="([^"]+)"/g)]
  .map(([, tag, id]) => [id, element(tag)]));
const document = {
  getElementById(id) {
    assert.ok(nodes.has(id), "Missing element: " + id);
    return nodes.get(id);
  },
  createElement: element
};
const context = vm.createContext({
  document, location: {hash: ""},
  AbortSignal: {timeout: () => undefined},
  fetch: async (url, options) => {
    assert.equal(url, "/control");
    posted.push(JSON.parse(options.body));
    return {ok: true};
  }
});
vm.runInContext(source + "\nconnected = true;", context);
const apps = [
  {id: "pandora", name: "Pandora", description: "Listen to Pandora on TV.", canInstall: true},
  {id: "youtube-music", name: "YouTube Music", description: "Listen to music on TV.", canInstall: true}
];
const state = {
  app: "store",
  update: {status: "Tribox 0.4.9", busy: false},
  store: {entries: apps, status: "Ready"}
};
context.state = state;
const render = () => vm.runInContext("showState(state)", context);
const actions = name => {
  const row = nodes.get("phone-store-apps").children.find(child => child.children[0].textContent === name);
  return row.children[1].children;
};

(async () => {
  render();
  for (const app of apps) {
    const button = actions(app.name)[0];
    assert.equal(button.tag, "button");
    assert.equal(button.textContent, "Install");
    assert.equal(button.disabled, false);
    await button.handlers.click();
  }
  const update = nodes.get("phone-update-button");
  assert.equal(update.tag, "button");
  assert.equal(update.disabled, false);
  await update.handlers.click();
  assert.deepEqual(posted, [
    {action: "store-install", value: "pandora"},
    {action: "store-install", value: "youtube-music"},
    {action: "check-update", value: ""}
  ]);

  state.update.busy = true;
  state.store.updating = true;
  render();
  assert.equal(update.disabled, true);
  assert.equal(actions("Pandora")[0].disabled, true);

  state.update.busy = false;
  state.store.updating = false;
  apps[0].installedVersion = "1.0.1";
  render();
  assert.equal(actions("Pandora")[0].textContent, "Open");
  await actions("Pandora")[0].handlers.click();
  assert.deepEqual(posted.at(-1), {action: "store-open", value: "pandora"});
  state.app = "home";
  render();
  assert.equal(nodes.get("phone-store").hidden, true);
  assert.equal(nodes.get("phone-update").hidden, false);
  console.log("The paired phone renders actual Install, Open, and system update buttons and sends the right commands.");
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
