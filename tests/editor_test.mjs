import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const source = (await readFile(new URL("../web/external_workflows.js", import.meta.url), "utf8"))
  .replace('import { app } from "../../scripts/app.js";', "const app = globalThis.testApp;");

class Element {
  constructor() {
    this.style = {};
    this.children = [];
    this.handlers = {};
  }
  addEventListener(name, handler) { this.handlers[name] = handler; }
  append(...children) { this.children.push(...children); }
}

let toolbar;
globalThis.document = {
  body: { appendChild(element) { toolbar = element; } },
  createElement() { return new Element(); },
  getElementById() { return toolbar; }
};

const workflow = { nodes: [{ id: 1, type: "source" }] };
const sourceGraph = { serialize: () => workflow };
const sourceWorkflow = {};
const requests = [];
const errors = [];
let extension;
let subscription;
let unsubscribed = false;
let openedUrl;
let loaded = false;
globalThis.window = {
  location: { href: "http://localhost:8188/?old=1#parent", search: "?externalWorkflow=preset.json&externalWorkflowEditor=1" },
  open(url) { openedUrl = url; return {}; },
  setTimeout() {},
  close() {}
};
globalThis.fetch = async (url, options) => {
  requests.push({ url, options });
  return { ok: true, json: async () => options ? { saved: true } : { workflow } };
};
globalThis.testApp = {
  extensionManager: {
    spinner: true,
    workflow: { activeWorkflow: null },
    toast: { error(_title, details) { errors.push(details.description); } },
    $subscribe(callback) { subscription = callback; return () => { unsubscribed = true; }; }
  },
  registerExtension(value) { extension = value; },
  async loadGraphData(data) {
    assert.equal(data, workflow);
    loaded = true;
    this.rootGraph = sourceGraph;
    this.graph = sourceGraph;
    this.extensionManager.workflow.activeWorkflow = sourceWorkflow;
    return sourceWorkflow;
  }
};

await import(`data:text/javascript;base64,${Buffer.from(source).toString("base64")}`);
extension.setup();
assert.equal(loaded, false);
assert.equal(toolbar, undefined);
subscription(null, { spinner: false });
await new Promise(resolve => setImmediate(resolve));
assert.equal(unsubscribed, true);
assert.equal(loaded, true);
assert.ok(toolbar);

class Node {}
extension.beforeRegisterNodeDef(Node);
new Node().onDblClick.call({ type: "ExternalWorkflow::preset.json::uuid" });
const editorUrl = new URL(openedUrl);
assert.equal(editorUrl.hash, "");
assert.equal(editorUrl.searchParams.has("old"), false);
assert.equal(editorUrl.searchParams.get("externalWorkflow"), "preset.json");

const save = toolbar.children[1];
testApp.graph = { serialize: () => ({ nodes: ["inner subgraph"] }) };
await save.handlers.click();
assert.deepEqual(JSON.parse(requests.at(-1).options.body), { path: "preset.json", workflow });

testApp.extensionManager.workflow.activeWorkflow = {};
const requestCount = requests.length;
const logError = console.error;
console.error = () => {};
try {
  await save.handlers.click();
} finally {
  console.error = logError;
}
assert.equal(requests.length, requestCount);
assert.match(errors.at(-1), /Switch back to the external source workflow/);

toolbar = undefined;
loaded = false;
testApp.extensionManager.spinner = false;
extension.setup();
await new Promise(resolve => setImmediate(resolve));
assert.equal(loaded, true);
assert.ok(toolbar);
console.log("PASS: editor startup, source URL, and safe saving");
