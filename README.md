# ComfyUI External Workflows

A local file-reference system for **native ComfyUI subgraphs**. A workflow containing a native subgraph is the single source of truth. Parent workflows contain a reference node; they do not embed a copy of the referenced subgraph graph.

## What it does

- Scans `ComfyUI/user/default/workflows/` recursively at startup, or a configured subfolder.
- Registers each native subgraph found in a workflow JSON as an **External Workflow** node.
- Displays the subgraph's input and output labels while retaining the original input names for execution.
- Preserves optional subgraph inputs so unconnected optional sockets remain optional.
- The node's type stores the relative source path and native subgraph UUID.
- Re-reads the source workflow immediately before every execution. Internal edits therefore take effect on the next run without reloading the parent workflow.
- Double-clicking the reference node opens the source workflow in a **separate browser tab**.
- The source tab has a **Save source** button. It writes the edited workflow JSON back to the original file atomically.
- Save source works only while the opened source workflow is active.
- The editor endpoints reject absolute paths, `..` traversal, and symlinks escaping the configured workflow root.

## Important: source workflow format

The source must be a regular ComfyUI workflow JSON containing at least one **native subgraph definition** in `definitions.subgraphs` and a corresponding instance node in the workflow's `nodes` array. This is the standard format ComfyUI itself uses when a workflow contains a native subgraph. Ordinary flat workflows without a declared subgraph interface cannot automatically become callable nodes because ComfyUI has no way to infer which nodes should be inputs and outputs.

No extraction script or intermediate module JSON is needed.

## Install

1. Copy `ComfyUI-ExternalWorkflows` into `ComfyUI/custom_nodes/`.
2. Put the source workflow JSON in `ComfyUI/user/default/workflows/` (or the matching profile's `workflows` directory). Subfolders are supported.
3. Restart ComfyUI.
4. Add the node from **External Workflows**. Its label includes the subgraph name and relative file path.
5. Save your parent workflow normally. The reference node type contains the source path and subgraph ID.

Example layout:

```text
ComfyUI/
├── custom_nodes/
│   └── ComfyUI-ExternalWorkflows/
└── user/
    └── default/
        └── workflows/
            ├── Character/
            │   └── Character_Base.json
            └── Shared/
                ├── Model_Image_Base.json
                └── Upscaling.json
```

## Use

- **Double-click** an External Workflow node to open its source in another tab.
- Edit the source workflow there and click **Save source**.
- Return to the parent workflow and queue it. The source is re-read immediately before execution.
- If you change the source subgraph's input/output interface (not just its internal graph), restart ComfyUI so the Python node schema is regenerated. Internal node, link, and widget changes do not require a restart.
- In **Settings → External Workflows**, set **Workflow subfolder** to scan only a subfolder of `user/default/workflows`. The selected folder may be a symlink; its target becomes the workflow root. Leave it blank to scan all workflows. Restart ComfyUI after changing it; existing reference nodes may need to be recreated because their paths are relative to the selected folder. This setting uses the default profile and applies server-wide.

## Current limitations

- Native subgraphs nested inside other native subgraphs are not expanded yet.
- Connections from muted or bypassed nodes are not supported.
- The source editor uses a separate ComfyUI browser tab. The ComfyUI Desktop embedded webview may block `window.open`; if so, allow popups or open ComfyUI in a regular browser.
- The node schema is registered at ComfyUI startup. Changing the source interface requires a restart; editing the subgraph internals does not.
- Combo widgets use choices from connected internal node inputs, including through reroutes. When connected to multiple combo inputs, only their shared choices are offered. If choices cannot be determined, the widget falls back to an editable string and logs a warning.
- String widgets use the connected internal inputs' single-line or multiline setting. If an input connects to both, it is multiline.
- This implementation targets the legacy custom-node extension API used by ComfyUI custom nodes and should be tested against the exact ComfyUI Desktop build before relying on it in production.

## Troubleshooting

Check the ComfyUI console for `external_workflows` messages. The source file must be valid standard ComfyUI workflow JSON and contain a corresponding native subgraph instance node. If double-click does nothing, check whether the browser blocked the new tab.
