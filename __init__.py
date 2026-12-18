"""ComfyUI External Workflows.

Each native ComfyUI subgraph found in user/default/workflows (recursively) is
registered as a node. The node stores its source reference in its node type;
its source workflow is re-read immediately before every execution.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Any

from aiohttp import web
import nodes

log = logging.getLogger("external_workflows")
PACKAGE_ROOT = Path(__file__).resolve().parent
log.info("hi")

@lru_cache(maxsize=1)
def _workflow_root() -> Path:
    try:
        import folder_paths
        user_dir = Path(folder_paths.get_user_directory()).resolve()
    except Exception:
        # Fallback for non-standard ComfyUI builds. Can be overridden explicitly.
        override = os.environ.get("COMFYUI_USER_WORKFLOWS")
        if not override:
            raise RuntimeError("Cannot determine ComfyUI user directory; set COMFYUI_USER_WORKFLOWS")
        return Path(override).expanduser().resolve()
    root = (user_dir / "default" / "workflows").resolve()
    settings_path = user_dir / "default" / "comfy.settings.json"
    if not settings_path.is_file():
        return root
    with settings_path.open(encoding="utf-8-sig") as file:
        settings = json.load(file)
    subfolder = settings.get("ExternalWorkflows.WorkflowSubfolder", "")
    if not isinstance(subfolder, str):
        raise ValueError("External Workflows subfolder setting must be a string")
    candidate = Path(subfolder.strip())
    if candidate.is_absolute() or candidate.drive or ".." in candidate.parts:
        raise ValueError("External Workflows subfolder must be relative to the workflows directory")
    return (root / candidate).resolve()


def _safe_workflow_path(relative: str) -> Path:
    if not isinstance(relative, str) or not relative.strip():
        raise ValueError("A relative workflow path is required")
    candidate = Path(relative)
    if candidate.is_absolute() or candidate.drive or any(part in ("..", "") for part in candidate.parts):
        raise ValueError("Path must be relative to the ComfyUI workflows directory")
    root = _workflow_root()
    resolved = (root / candidate).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError("Workflow path escapes the ComfyUI workflows directory") from exc

    if resolved.suffix.lower() != ".json":
        raise ValueError("Only .json workflow files are supported")
    return resolved


def _read_workflow(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or not isinstance(data.get("nodes"), list):
        raise ValueError(f"Not a standard ComfyUI workflow JSON: {path.name}")
    return data


def _is_optional_input(inp: dict[str, Any]) -> bool:
    return inp.get("shape") in (2, 7) or inp.get("optional", False)


def _widget_defaults(wrapper: dict[str, Any]) -> dict[str, Any]:
    named = wrapper.get("widgets_values_named") or {}
    if named:
        return dict(named)
    values = wrapper.get("widgets_values") or []
    result: dict[str, Any] = {}
    idx = 0
    for inp in wrapper.get("inputs", []):
        widget = inp.get("widget")
        if widget and idx < len(values):
            result[widget.get("name", inp.get("name"))] = values[idx]
            idx += 1
    return result


def _input_spec(
    inp: dict[str, Any], defaults: dict[str, Any], multiline: bool = False,
    combo: tuple[list, bool] | None = None,
):
    name = inp["name"]
    typ = str(inp.get("type", "*"))
    widget = inp.get("widget")
    if widget:
        value = defaults.get(widget.get("name", name))
        if typ == "BOOLEAN":
            return ("BOOLEAN", {"default": bool(value) if value is not None else False})
        if typ == "INT":
            return ("INT", {"default": int(value) if value is not None else 0})
        if typ == "FLOAT":
            return ("FLOAT", {"default": float(value) if value is not None else 1.0})
        if typ == "COMBO":
            if combo is not None:
                choices, multiselect = combo
                options = {"multiselect": True} if multiselect else {}
                if value is not None and (
                    all(item in choices for item in value) if multiselect and isinstance(value, list)
                    else not multiselect and value in choices
                ):
                    options["default"] = value
                elif value is not None:
                    log.warning("Saved value for combo input %s is not among its available choices", name)
                return (choices, options)
            return ("STRING", {"default": str(value if value is not None else "")})
        if typ == "STRING":
            return ("STRING", {"default": str(value if value is not None else ""), "multiline": multiline})
    return (typ, {})


def _combo_inputs(definition: dict[str, Any], combo_slots: set[int]) -> dict[int, tuple[list, bool]]:
    if not combo_slots:
        return {}
    internal_nodes = {node["id"]: node for node in definition.get("nodes", [])}
    outgoing: dict[tuple[int, int], list] = {}
    for link in definition.get("links", []):
        outgoing.setdefault((link.get("origin_id"), link.get("origin_slot")), []).append(link)

    combos = {}
    for slot in combo_slots:
        pending = [(-10, slot)]
        visited = set()
        found = []
        while pending:
            origin = pending.pop()
            if origin in visited:
                continue
            visited.add(origin)
            for link in outgoing.get(origin, []):
                node = internal_nodes.get(link.get("target_id"))
                if node is None:
                    continue
                if node.get("type") == "Reroute":
                    pending.append((node["id"], 0))
                    continue
                inputs = node.get("inputs", [])
                target_slot = link.get("target_slot", -1)
                if not 0 <= target_slot < len(inputs):
                    continue
                node_class = nodes.NODE_CLASS_MAPPINGS.get(node.get("type"))
                if node_class is None:
                    log.warning("Cannot determine combo choices: node type %s is unavailable", node.get("type"))
                    continue
                schema = node_class.INPUT_TYPES()
                name = inputs[target_slot]["name"]
                spec = schema.get("required", {}).get(name) or schema.get("optional", {}).get(name)
                if not spec:
                    continue
                settings = spec[1] if len(spec) > 1 else {}
                choices = spec[0] if isinstance(spec[0], list) else (
                    settings.get("options") if spec[0] == "COMBO" else None
                )
                if isinstance(choices, list):
                    found.append((choices, bool(settings.get("multiselect", False))))
        if found and all(multiselect == found[0][1] for _, multiselect in found):
            choices = list(found[0][0])
            for other, _ in found[1:]:
                choices = [choice for choice in choices if choice in other]
            if not choices:
                log.warning("No shared combo choices are available for subgraph input slot %s", slot)
            combos[slot] = (choices, found[0][1])
        else:
            log.warning("Cannot determine compatible combo choices for subgraph input slot %s; using a string", slot)
    return combos


def _multiline_inputs(definition: dict[str, Any]) -> set[int]:
    internal_nodes = {node["id"]: node for node in definition.get("nodes", [])}
    multiline = set()
    for link in definition.get("links", []):
        if link.get("origin_id") != -10 or link.get("type") != "STRING":
            continue
        node = internal_nodes.get(link.get("target_id"))
        if node is None:
            continue
        inputs = node.get("inputs", [])
        slot = link["target_slot"]
        if not 0 <= slot < len(inputs):
            continue
        node_class = nodes.NODE_CLASS_MAPPINGS.get(node.get("type"))
        if node_class is None:
            log.warning("Cannot determine text widget settings: node type %s is unavailable", node.get("type"))
            continue
        name = inputs[slot]["name"]
        schema = node_class.INPUT_TYPES()
        spec = schema.get("required", {}).get(name) or schema.get("optional", {}).get(name)
        if spec and len(spec) > 1 and spec[1].get("multiline", False):
            multiline.add(link["origin_slot"])
    return multiline


def _find_definition(workflow: dict[str, Any], subgraph_id: str) -> dict[str, Any]:
    definitions = workflow.get("definitions", {}).get("subgraphs", [])
    for definition in definitions:
        if str(definition.get("id")) == str(subgraph_id):
            return definition
    raise ValueError(f"Subgraph {subgraph_id} no longer exists in its source workflow")


def _find_instance(workflow: dict[str, Any], subgraph_id: str) -> dict[str, Any]:
    for node in workflow.get("nodes", []):
        if str(node.get("type")) == str(subgraph_id):
            return node
    raise ValueError(f"No instance of subgraph {subgraph_id} exists in the source workflow")


def _build_node(relative_path: str, subgraph_id: str, display_name: str):
    # The custom node type itself is the durable reference stored in the parent
    # workflow: ExternalWorkflow::<relative path>::<native subgraph UUID>.
    custom_type = f"ExternalWorkflow::{relative_path}::{subgraph_id}"
    py_name = "ExternalWorkflow_" + hashlib.sha1(custom_type.encode()).hexdigest()[:14]

    def _current_schema():
        source = _safe_workflow_path(relative_path)
        wf = _read_workflow(source)
        definition = _find_definition(wf, subgraph_id)
        instance = _find_instance(wf, subgraph_id)
        defaults = _widget_defaults(instance)
        inputs = instance.get("inputs", [])
        interface_inputs = definition.get("inputs", [])
        outputs = instance.get("outputs", [])
        interface_outputs = definition.get("outputs", [])
        multiline_inputs = _multiline_inputs(definition)
        combo_inputs = _combo_inputs(definition, {
            index for index, inp in enumerate(inputs) if inp.get("type") == "COMBO" and inp.get("widget")
        })
        required, optional = {}, {}
        for index, inp in enumerate(inputs):
            target = optional if _is_optional_input(inp) else required
            input_type, options = _input_spec(inp, defaults, index in multiline_inputs, combo_inputs.get(index))
            interface = interface_inputs[index] if index < len(interface_inputs) else {}
            label = interface.get("label") or inp.get("label")
            if label:
                options["display_name"] = label
            target[inp["name"]] = (input_type, options)
        return required, optional, tuple(str(o.get("type", "*")) for o in outputs), tuple(
            str((interface_outputs[i].get("label") if i < len(interface_outputs) else None)
                or o.get("label") or o.get("name", f"output_{i}"))
            for i, o in enumerate(outputs)
        )

    class _Meta(type):
        @property
        def RETURN_TYPES(cls):
            return _current_schema()[2]

        @property
        def RETURN_NAMES(cls):
            return _current_schema()[3]

    class ExternalWorkflowNode(metaclass=_Meta):
        @classmethod
        def INPUT_TYPES(cls):
            required, optional, _, _ = _current_schema()
            result = {"required": required}
            if optional:
                result["optional"] = optional
            return result

        FUNCTION = "execute"
        CATEGORY = "External Workflows"
        DESCRIPTION = f"Live reference: {relative_path}"
        SOURCE_PATH = relative_path
        SUBGRAPH_ID = subgraph_id
        OUTPUT_NODE = False

        def execute(self, **kwargs):
            # Re-read on every run: edits made in the separate source editor are
            # picked up without reloading the parent workflow.
            source = _safe_workflow_path(relative_path)
            workflow = _read_workflow(source)
            definition = _find_definition(workflow, subgraph_id)
            instance = _find_instance(workflow, subgraph_id)
            optional_input_slots = {
                index for index, inp in enumerate(instance.get("inputs", []))
                if _is_optional_input(inp)
            }
            return _expand_native_subgraph(workflow, definition, kwargs, optional_input_slots)

    ExternalWorkflowNode.__name__ = py_name
    ExternalWorkflowNode.__qualname__ = py_name
    ExternalWorkflowNode.__doc__ = f"External workflow reference: {relative_path} / {display_name}"
    return custom_type, ExternalWorkflowNode


def _expand_native_subgraph(
    workflow: dict[str, Any],
    definition: dict[str, Any],
    values: dict[str, Any],
    optional_input_slots: set[int] | frozenset[int] = frozenset(),
):
    """Expand a native ComfyUI subgraph using GraphBuilder."""
    try:
        from comfy_execution.graph_utils import GraphBuilder
    except Exception as exc:
        raise RuntimeError("This ComfyUI build does not expose GraphBuilder") from exc

    nodes = definition.get("nodes", [])
    links = definition.get("links", [])
    interface_inputs = definition.get("inputs", [])
    interface_outputs = definition.get("outputs", [])
    by_link = {int(link["id"]): link for link in links}
    input_names = {index: item["name"] for index, item in enumerate(interface_inputs)}
    graph = GraphBuilder()
    built: dict[int, Any] = {}
    nodes_by_id = {int(node["id"]): node for node in nodes}
    missing_input = object()

    def node_widget_values(node: dict[str, Any]) -> dict[str, Any]:
        named = node.get("widgets_values_named") or {}
        if named:
            return named
        vals = node.get("widgets_values") or []
        result, pos = {}, 0
        for ni in node.get("inputs", []):
            if ni.get("widget") and pos < len(vals):
                result[ni["widget"].get("name", ni.get("name"))] = vals[pos]
                pos += 1
        return result

    ordered_nodes = sorted(nodes, key=lambda n: (n.get("order", 0), n.get("id", 0)))
    for node in ordered_nodes:
        old_id = int(node["id"])
        class_type = node.get("type")
        if not class_type:
            raise RuntimeError(f"Internal node {old_id} has no type")
        if class_type in ("Note", "MarkdownNote", "Reroute") or node.get("mode") in (2, 4):
            continue
        if class_type == definition.get("id") or class_type in {d.get("id") for d in workflow.get("definitions", {}).get("subgraphs", [])}:
            raise RuntimeError(f"Nested subgraph node {old_id} is not supported yet")
        built[old_id] = graph.node(class_type)

    def link_value(link_id: int):
        visited = set()
        while True:
            if link_id in visited:
                raise RuntimeError(f"Circular reroute at link {link_id}")
            visited.add(link_id)
            link = by_link.get(link_id)
            if link is None:
                raise RuntimeError(f"Missing link {link_id}")
            origin_id = int(link["origin_id"])
            origin_slot = int(link["origin_slot"])
            if origin_id == -10:
                external_name = input_names.get(origin_slot)
                if external_name is None:
                    raise RuntimeError(f"Unknown external input slot {origin_slot}")
                if external_name not in values:
                    if origin_slot in optional_input_slots:
                        return missing_input
                    raise RuntimeError(f"Missing external input '{external_name}'")
                return values[external_name]
            source = nodes_by_id.get(origin_id)
            if source is None:
                raise RuntimeError(f"Link {link_id} refers to missing source node {origin_id}")
            if source.get("mode") in (2, 4):
                raise RuntimeError(f"Link {link_id} refers to muted or bypassed node {origin_id}")
            if source.get("type") == "Reroute":
                inputs = source.get("inputs", [])
                if not inputs or inputs[0].get("link") is None:
                    raise RuntimeError(f"Reroute node {origin_id} has no input link")
                link_id = int(inputs[0]["link"])
                continue
            if origin_id not in built:
                raise RuntimeError(f"Link {link_id} refers to non-executable node {origin_id}")
            return built[origin_id].out(origin_slot)

    for node in ordered_nodes:
        old_id = int(node["id"])
        if old_id not in built:
            continue
        kwargs_for_node: dict[str, Any] = {}
        wvalues = node_widget_values(node)
        for ni in node.get("inputs", []):
            name = ni.get("name")
            link_id = ni.get("link")
            if link_id is not None:
                value = link_value(int(link_id))
                if value is not missing_input:
                    kwargs_for_node[name] = value
            elif ni.get("widget"):
                widget_name = ni["widget"].get("name", name)
                if widget_name in wvalues:
                    kwargs_for_node[name] = wvalues[widget_name]
        built[old_id].inputs.update(kwargs_for_node)

    result = []
    for out_index, out in enumerate(interface_outputs):
        found = None
        for link_id in out.get("linkIds", []):
            link = by_link.get(int(link_id))
            if link and int(link.get("target_id", 0)) == -20:
                found = link
                break
        if found is None:
            raise RuntimeError(f"Output '{out.get('name', out_index)}' is not connected")
        value = link_value(int(found["id"]))
        result.append(None if value is missing_input else value)

    return {"result": tuple(result), "expand": graph.finalize()}


def _scan_workflows():
    root = _workflow_root()
    log.info("Root is %s:", root)
    if not root.exists():
        log.warning("Workflow directory does not exist yet: %s", root)
        return {}, {}
    classes, names = {}, {}
    for path in sorted(root.rglob("*.json")):
        try:
            rel = path.relative_to(root).as_posix()
            workflow = _read_workflow(_safe_workflow_path(rel))
            for definition in workflow.get("definitions", {}).get("subgraphs", []):
                subgraph_id = str(definition.get("id", ""))
                if not subgraph_id:
                    continue
                # The wrapper instance provides the exact socket/widget interface.
                _find_instance(workflow, subgraph_id)
                key, cls = _build_node(rel, subgraph_id, definition.get("name", path.stem))
                classes[key] = cls
                names[key] = f"{definition.get('name') or path.stem} · {rel}"
        except Exception as exc:
            # Most workflow JSON files don't contain native subgraphs; skip them.
            log.debug("Skipping workflow %s: %s", path, exc)
    log.info("Registered %d external workflow references from %s", len(classes), root)
    return classes, names


# HTTP routes used by the source editor tab. Paths are constrained to the
# ComfyUI workflows directory; arbitrary filesystem access is not exposed.
def _register_routes():
    try:
        from server import PromptServer
        routes = PromptServer.instance.routes
    except Exception:
        log.exception("Could not register External Workflows HTTP routes")
        return

    @routes.get("/external_workflows/source")
    async def get_source(request):
        try:
            relative = request.query.get("path", "")
            path = _safe_workflow_path(relative)
            if not path.is_file():
                raise FileNotFoundError(relative)
            data = _read_workflow(path)
            return web.json_response({"path": relative, "workflow": data})
        except FileNotFoundError:
            return web.json_response({"error": "Workflow file not found"}, status=404)
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=400)

    @routes.post("/external_workflows/source")
    async def save_source(request):
        try:
            body = await request.json()
            relative = body.get("path", "")
            workflow = body.get("workflow")
            if not isinstance(workflow, dict) or not isinstance(workflow.get("nodes"), list):
                raise ValueError("Payload is not a standard ComfyUI workflow")
            path = _safe_workflow_path(relative)
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(workflow, ensure_ascii=False, indent=2, allow_nan=False)
            fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    handle.write(payload)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp_name, path)
            finally:
                if os.path.exists(temp_name):
                    os.unlink(temp_name)
            return web.json_response({"saved": True, "path": relative})
        except Exception as exc:
            return web.json_response({"error": str(exc)}, status=400)


NODE_CLASS_MAPPINGS, NODE_DISPLAY_NAME_MAPPINGS = _scan_workflows()
_register_routes()
WEB_DIRECTORY = "./web"
__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS", "WEB_DIRECTORY"]
