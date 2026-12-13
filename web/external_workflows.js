import { app } from "../../scripts/app.js";

const NODE_PREFIX = "ExternalWorkflow::";
const EDITOR_PARAM = "externalWorkflow";

function editorUrl(relativePath) {
  const url = new URL(window.location.href);
  url.search = "";
  url.hash = "";
  url.searchParams.set(EDITOR_PARAM, relativePath);
  url.searchParams.set("externalWorkflowEditor", "1");
  return url.toString();
}

async function openSourceEditor(relativePath) {
  const tab = window.open(editorUrl(relativePath), "_blank");
  if (!tab) {
    app.extensionManager?.toast?.warning?.("Popup blocked", {
      description: "Allow popups for ComfyUI to open the source workflow in a separate tab."
    });
  }
}

function installNodeDoubleClick(nodeType) {
  const previous = nodeType.prototype.onDblClick;
  nodeType.prototype.onDblClick = function (event, position) {
    const type = String(this.type || "");
    if (type.startsWith(NODE_PREFIX)) {
      const payload = type.slice(NODE_PREFIX.length);
      const splitAt = payload.lastIndexOf("::");
      if (splitAt > 0) {
        const relativePath = payload.slice(0, splitAt);
        openSourceEditor(relativePath);
        return true;
      }
    }
    return previous ? previous.call(this, event, position) : false;
  };
}

function addEditorToolbar(relativePath, sourceGraph, sourceWorkflow) {
  if (document.getElementById("external-workflow-toolbar")) return;
  const bar = document.createElement("div");
  bar.id = "external-workflow-toolbar";
  bar.style.cssText = [
    "position:fixed", "z-index:100000", "top:12px", "right:18px",
    "display:flex", "align-items:center", "gap:10px", "padding:9px 12px",
    "border:1px solid #555", "border-radius:8px", "background:#202020",
    "color:#eee", "font:13px sans-serif", "box-shadow:0 3px 14px #0008"
  ].join(";");

  const label = document.createElement("span");
  label.textContent = `External source: ${relativePath}`;
  label.style.cssText = "max-width:45vw;overflow:hidden;text-overflow:ellipsis;white-space:nowrap";

  const save = document.createElement("button");
  save.textContent = "Save source";
  save.style.cssText = "padding:7px 12px;border:0;border-radius:5px;background:#3578c8;color:white;cursor:pointer;font-weight:600";
  save.addEventListener("click", async () => {
    try {
      if (app.rootGraph !== sourceGraph || app.extensionManager.workflow.activeWorkflow !== sourceWorkflow) {
        throw new Error("Switch back to the external source workflow before saving.");
      }
      const workflow = sourceGraph.serialize();
      const response = await fetch("/external_workflows/source", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: relativePath, workflow })
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || `HTTP ${response.status}`);
      save.textContent = "Saved ✓";
      save.style.background = "#287a45";
      window.setTimeout(() => {
        save.textContent = "Save source";
        save.style.background = "#3578c8";
      }, 1800);
    } catch (error) {
      console.error("External workflow save failed", error);
      save.textContent = "Save failed";
      save.style.background = "#a33";
      app.extensionManager?.toast?.error?.("Could not save source workflow", {
        description: String(error)
      });
    }
  });

  const close = document.createElement("button");
  close.textContent = "Close editor";
  close.style.cssText = "padding:7px 10px;border:1px solid #777;border-radius:5px;background:#333;color:#eee;cursor:pointer";
  close.addEventListener("click", () => window.close());
  bar.append(label, save, close);
  document.body.appendChild(bar);
}

app.registerExtension({
  name: "Comfy.ExternalWorkflows",
  settings: [{
    id: "ExternalWorkflows.WorkflowSubfolder",
    name: "Workflow subfolder",
    category: ["External Workflows", "General", "Workflow subfolder"],
    type: "text",
    defaultValue: "",
    tooltip: "Subfolder of user/default/workflows to scan. Leave blank for all workflows. Set in the default profile and restart ComfyUI to apply."
  }],

  beforeRegisterNodeDef(nodeType) {
    // The type check happens on the clicked instance, so this also works with
    // frontend builds whose node definition object omits its registry key.
    installNodeDoubleClick(nodeType);
  },

  setup() {
    const params = new URLSearchParams(window.location.search);
    const relativePath = params.get(EDITOR_PARAM);
    if (!relativePath || params.get("externalWorkflowEditor") !== "1") return;

    const open = async () => {
      try {
        const response = await fetch(`/external_workflows/source?path=${encodeURIComponent(relativePath)}`);
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || `HTTP ${response.status}`);
        const loaded = await app.loadGraphData(result.workflow, true, true, null, { initiator: "user" });
        if (!loaded || !app.rootGraph || !app.extensionManager.workflow.activeWorkflow) {
          throw new Error("The source workflow could not be activated.");
        }
        addEditorToolbar(relativePath, app.rootGraph, app.extensionManager.workflow.activeWorkflow);
        document.title = `External workflow · ${relativePath} · ComfyUI`;
      } catch (error) {
        console.error("Could not open external workflow", error);
        app.extensionManager?.toast?.error?.("Could not open source workflow", {
          description: String(error)
        });
      }
    };

    if (!app.extensionManager.spinner) {
      void open();
      return;
    }
    const unsubscribe = app.extensionManager.$subscribe((_mutation, state) => {
      if (!state.spinner) {
        unsubscribe();
        void open();
      }
    }, { detached: true });
  }
});
