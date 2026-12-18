"""Standalone smoke test; run with python tests/smoke_test.py from package parent."""
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import types

base = pathlib.Path(tempfile.mkdtemp())
root = base / "user" / "default" / "workflows"
root.mkdir(parents=True)
workflow = {
    "nodes": [{"id": 1, "type": "subgraph-uuid", "inputs": [
        {"name": "image", "label": "instance image", "type": "IMAGE", "link": None},
        {"name": "optional_mask", "type": "MASK", "shape": 7, "link": None},
    ], "outputs": [{"name": "out", "label": "instance output", "type": "IMAGE"}], "widgets_values": []}],
    "definitions": {"subgraphs": [{
        "id": "subgraph-uuid", "name": "Test Subgraph",
        "inputs": [
            {"name": "image", "label": "source image", "type": "IMAGE", "linkIds": [1]},
            {"name": "optional_mask", "type": "MASK", "linkIds": [3]},
        ],
        "outputs": [{"name": "out", "label": "source output", "type": "IMAGE", "linkIds": [2]}],
        "nodes": [{"id": 1, "type": "TestIdentity", "order": 0, "inputs": [
            {"name": "image", "type": "IMAGE", "link": 1},
            {"name": "optional_mask", "type": "MASK", "link": 3},
        ], "outputs": [{"name": "image", "type": "IMAGE"}]}],
        "links": [
            {"id": 1, "origin_id": -10, "origin_slot": 0, "target_id": 1, "target_slot": 0, "type": "IMAGE"},
            {"id": 2, "origin_id": 1, "origin_slot": 0, "target_id": -20, "target_slot": 0, "type": "IMAGE"},
            {"id": 3, "origin_id": -10, "origin_slot": 1, "target_id": 1, "target_slot": 1, "type": "MASK"}
        ]
    }]}
}
(root / "Shared.json").write_text(json.dumps(workflow), encoding="utf-8")

folder_paths = types.ModuleType("folder_paths")
folder_paths.get_user_directory = lambda: str(base / "user")
sys.modules["folder_paths"] = folder_paths

nodes = types.ModuleType("nodes")
nodes.NODE_CLASS_MAPPINGS = {}
sys.modules["nodes"] = nodes

class Routes:
    def get(self, _path): return lambda fn: fn
    def post(self, _path): return lambda fn: fn
server = types.ModuleType("server")
server.PromptServer = types.SimpleNamespace(instance=types.SimpleNamespace(routes=Routes()))
sys.modules["server"] = server

package = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("external_workflows_smoke", package / "__init__.py")
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
assert len(module.NODE_CLASS_MAPPINGS) == 1
key, cls = next(iter(module.NODE_CLASS_MAPPINGS.items()))
assert key == "ExternalWorkflow::Shared.json::subgraph-uuid"
assert cls.INPUT_TYPES()["required"]["image"][0] == "IMAGE"
assert cls.INPUT_TYPES()["required"]["image"][1]["display_name"] == "source image"
assert cls.INPUT_TYPES()["optional"]["optional_mask"][0] == "MASK"
assert cls.RETURN_TYPES == ("IMAGE",)
assert cls.RETURN_NAMES == ("source output",)

graph_spec = importlib.util.spec_from_file_location(
    "comfy_execution.graph_utils", package.parent.parent / "comfy_execution" / "graph_utils.py"
)
graph_utils = importlib.util.module_from_spec(graph_spec)
graph_spec.loader.exec_module(graph_utils)
comfy_execution = types.ModuleType("comfy_execution")
comfy_execution.graph_utils = graph_utils
sys.modules["comfy_execution"] = comfy_execution
sys.modules["comfy_execution.graph_utils"] = graph_utils
result = cls().execute(image="tensor")
source_id, slot = result["result"][0]
assert slot == 0
assert result["expand"][source_id] == {"class_type": "TestIdentity", "inputs": {"image": "tensor"}}
result_with_mask = cls().execute(image="tensor", optional_mask="mask")
source_id, _ = result_with_mask["result"][0]
assert result_with_mask["expand"][source_id] == {
    "class_type": "TestIdentity",
    "inputs": {"image": "tensor", "optional_mask": "mask"},
}
try:
    cls().execute(optional_mask="mask")
except RuntimeError as exc:
    assert "Missing external input 'image'" in str(exc)
else:
    raise AssertionError("Accepted a missing required external input")

instance_outputs = workflow["nodes"][0]["outputs"]
interface_outputs = workflow["definitions"]["subgraphs"][0]["outputs"]
instance_outputs.extend([
    {"name": "a", "label": "instance label", "type": "STRING"},
    {"name": "b", "type": "INT"},
    {"type": "FLOAT"},
])
interface_outputs.extend([{"name": "a"}, {"name": "b"}])
(root / "Shared.json").write_text(json.dumps(workflow), encoding="utf-8")
assert cls.RETURN_NAMES == ("source output", "instance label", "b", "output_3")
assert cls.RETURN_TYPES == ("IMAGE", "STRING", "INT", "FLOAT")
del instance_outputs[1:]
del interface_outputs[1:]
(root / "Shared.json").write_text(json.dumps(workflow), encoding="utf-8")

unordered = {
    "id": "unordered",
    "inputs": [{"name": "image"}],
    "outputs": [{"name": "out", "linkIds": [3]}],
    "nodes": [
        {"id": 3, "type": "Consumer", "order": 0, "inputs": [{"name": "image", "link": 2}]},
        {"id": 298, "type": "Producer", "order": 10, "inputs": [{"name": "image", "link": 1}]},
    ],
    "links": [
        {"id": 1, "origin_id": -10, "origin_slot": 0},
        {"id": 2, "origin_id": 298, "origin_slot": 1},
        {"id": 3, "origin_id": 3, "origin_slot": 0, "target_id": -20},
    ],
}
expanded = module._expand_native_subgraph({}, unordered, {"image": "input"})
consumer_id = expanded["result"][0][0]
consumer = expanded["expand"][consumer_id]
producer_id, producer_slot = consumer["inputs"]["image"]
assert consumer["class_type"] == "Consumer"
assert producer_slot == 1
assert expanded["expand"][producer_id] == {"class_type": "Producer", "inputs": {"image": "input"}}
unordered["links"][1]["origin_id"] = 999
try:
    module._expand_native_subgraph({}, unordered, {"image": "input"})
except RuntimeError as exc:
    assert "missing source node 999" in str(exc)
else:
    raise AssertionError("Accepted a missing source node")

unordered["links"][1]["origin_id"] = 10
unordered["nodes"].extend([
    {"id": 10, "type": "Reroute", "inputs": [{"name": "", "link": 4}]},
    {"id": 11, "type": "Reroute", "inputs": [{"name": "", "link": 5}]},
    {"id": 12, "type": "MarkdownNote"},
    {"id": 13, "type": "Note"},
    {"id": 14, "type": "Disabled", "mode": 4},
])
unordered["links"].extend([
    {"id": 4, "origin_id": 11, "origin_slot": 0},
    {"id": 5, "origin_id": 298, "origin_slot": 1},
])
expanded = module._expand_native_subgraph({}, unordered, {"image": "input"})
assert len(expanded["expand"]) == 2
consumer = expanded["expand"][expanded["result"][0][0]]
producer_id, producer_slot = consumer["inputs"]["image"]
assert producer_slot == 1
assert expanded["expand"][producer_id]["class_type"] == "Producer"
unordered["links"][-1]["origin_id"] = 10
try:
    module._expand_native_subgraph({}, unordered, {"image": "input"})
except RuntimeError as exc:
    assert "Circular reroute" in str(exc)
else:
    raise AssertionError("Accepted a circular reroute")
unordered["links"][-1].update({"origin_id": -10, "origin_slot": 0})
expanded = module._expand_native_subgraph({}, unordered, {"image": "input"})
consumer = expanded["expand"][expanded["result"][0][0]]
assert consumer["inputs"]["image"] == "input"
unordered["links"][-1]["origin_id"] = 14
try:
    module._expand_native_subgraph({}, unordered, {"image": "input"})
except RuntimeError as exc:
    assert "muted or bypassed node 14" in str(exc)
else:
    raise AssertionError("Accepted a connection from a bypassed node")

class SingleLine:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"value": ("STRING", {})}}

class MultiLine:
    @classmethod
    def INPUT_TYPES(cls):
        return {"optional": {"text": ("STRING", {"multiline": True})}}

nodes.NODE_CLASS_MAPPINGS.update({"SingleLine": SingleLine, "MultiLine": MultiLine})
instance = workflow["nodes"][0]
definition = workflow["definitions"]["subgraphs"][0]
instance["inputs"] = [
    {"name": "single", "type": "STRING", "widget": {"name": "single"}},
    {"name": "multi", "label": "Multiline text", "type": "STRING", "widget": {"name": "multi"}},
    {"name": "mixed", "type": "STRING", "widget": {"name": "mixed"}},
]
instance["widgets_values"] = ["one line", "two\nlines", "mixed"]
definition["inputs"] = [
    {"name": "single"},
    {"name": "multi"},
    {"name": "mixed", "label": "Mixed text"},
]
definition["nodes"] = [
    {"id": 10, "type": "SingleLine", "inputs": [{"name": "value"}]},
    {"id": 11, "type": "MultiLine", "inputs": [{"name": "text"}]},
]
definition["links"] = [
    {"id": 10, "origin_id": -10, "origin_slot": 0, "target_id": 10, "target_slot": 0, "type": "STRING"},
    {"id": 11, "origin_id": -10, "origin_slot": 1, "target_id": 11, "target_slot": 0, "type": "STRING"},
    {"id": 12, "origin_id": -10, "origin_slot": 2, "target_id": 10, "target_slot": 0, "type": "STRING"},
    {"id": 13, "origin_id": -10, "origin_slot": 2, "target_id": 11, "target_slot": 0, "type": "STRING"},
]
(root / "Shared.json").write_text(json.dumps(workflow), encoding="utf-8")
inputs = cls.INPUT_TYPES()["required"]
assert inputs["single"] == ("STRING", {"default": "one line", "multiline": False})
assert inputs["multi"] == ("STRING", {"default": "two\nlines", "multiline": True, "display_name": "Multiline text"})
assert inputs["mixed"] == ("STRING", {"default": "mixed", "multiline": True, "display_name": "Mixed text"})

saved_instance = json.loads(json.dumps(instance))
saved_definition = json.loads(json.dumps(definition))

class ModelLoader:
    choices = ["model-a", "model-b"]

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "clip": (["clip-a", "clip-b"],),
            "vae": ("COMBO", {"options": ["vae-a", "vae-b"]}),
            "model": (cls.choices,),
            "multiple": ("COMBO", {"options": ["a", "b"], "multiselect": True}),
        }}

class OtherModelLoader:
    @classmethod
    def INPUT_TYPES(cls):
        return {"optional": {"model": (["model-b", "model-c"],)}}

nodes.NODE_CLASS_MAPPINGS.update({"ModelLoader": ModelLoader, "OtherModelLoader": OtherModelLoader})
instance["inputs"] = [
    {"name": "clip", "type": "COMBO", "widget": {"name": "clip"}},
    {"name": "vae", "label": "VAE", "type": "COMBO", "widget": {"name": "vae"}, "shape": 7},
    {"name": "model", "type": "COMBO", "widget": {"name": "model"}},
    {"name": "unknown", "type": "COMBO", "widget": {"name": "unknown"}},
    {"name": "multiple", "type": "COMBO", "widget": {"name": "multiple"}},
]
instance["widgets_values"] = ["clip-b", "vae-a", "model-b", "saved", ["a", "b"]]
definition["inputs"] = [{"name": name} for name in ("clip", "vae", "model", "unknown", "multiple")]
definition["nodes"] = [
    {"id": 20, "type": "ModelLoader", "inputs": [
        {"name": "clip", "link": 20}, {"name": "vae", "link": 21}, {"name": "model", "link": 23},
        {"name": "multiple", "link": 25},
    ]},
    {"id": 21, "type": "Reroute", "inputs": [{"name": "", "link": 22}]},
    {"id": 22, "type": "OtherModelLoader", "inputs": [{"name": "model", "link": 24}]},
]
definition["links"] = [
    {"id": 20, "origin_id": -10, "origin_slot": 0, "target_id": 20, "target_slot": 0},
    {"id": 21, "origin_id": -10, "origin_slot": 1, "target_id": 20, "target_slot": 1},
    {"id": 22, "origin_id": -10, "origin_slot": 2, "target_id": 21, "target_slot": 0},
    {"id": 23, "origin_id": 21, "origin_slot": 0, "target_id": 20, "target_slot": 2},
    {"id": 24, "origin_id": 21, "origin_slot": 0, "target_id": 22, "target_slot": 0},
    {"id": 25, "origin_id": -10, "origin_slot": 4, "target_id": 20, "target_slot": 3},
]
(root / "Shared.json").write_text(json.dumps(workflow), encoding="utf-8")
schema = cls.INPUT_TYPES()
assert schema["required"]["clip"] == (["clip-a", "clip-b"], {"default": "clip-b"})
assert schema["optional"]["vae"] == (["vae-a", "vae-b"], {"default": "vae-a", "display_name": "VAE"})
assert schema["required"]["model"] == (["model-b"], {"default": "model-b"})
assert schema["required"]["unknown"] == ("STRING", {"default": "saved"})
assert schema["required"]["multiple"] == (["a", "b"], {"default": ["a", "b"], "multiselect": True})
ModelLoader.choices = ["model-a", "model-c"]
assert cls.INPUT_TYPES()["required"]["model"] == (["model-c"], {})

instance.clear()
instance.update(saved_instance)
definition.clear()
definition.update(saved_definition)
(root / "Shared.json").write_text(json.dumps(workflow), encoding="utf-8")

settings_path = base / "user" / "default" / "comfy.settings.json"
subfolder = root / "presets" / "shared"
subfolder.mkdir(parents=True)
(subfolder / "Preset.json").write_text(json.dumps(workflow), encoding="utf-8")
settings_path.write_text(json.dumps({"ExternalWorkflows.WorkflowSubfolder": "presets/shared"}), encoding="utf-8")
assert module._workflow_root() == root.resolve()
module._workflow_root.cache_clear()
assert module._workflow_root() == subfolder.resolve()
classes, _ = module._scan_workflows()
assert list(classes) == ["ExternalWorkflow::Preset.json::subgraph-uuid"]
assert module._safe_workflow_path("Preset.json") == (subfolder / "Preset.json").resolve()
settings_path.write_text(json.dumps({"ExternalWorkflows.WorkflowSubfolder": ""}), encoding="utf-8")
module._workflow_root.cache_clear()
assert module._workflow_root() == root.resolve()
for invalid in ("../outside", str(base)):
    settings_path.write_text(json.dumps({"ExternalWorkflows.WorkflowSubfolder": invalid}), encoding="utf-8")
    module._workflow_root.cache_clear()
    try:
        module._workflow_root()
    except ValueError:
        pass
    else:
        raise AssertionError(f"Accepted invalid workflow subfolder: {invalid}")

external_root = base / "external_presets"
external_root.mkdir()
(external_root / "Preset.json").write_text(json.dumps(workflow), encoding="utf-8")
linked_root = root / "linked-presets"
escaped = external_root / "outside"
outside = base / "outside"
outside.mkdir()
if os.name == "nt":
    subprocess.run(["cmd", "/c", "mklink", "/J", str(linked_root), str(external_root)], check=True, capture_output=True)
    subprocess.run(["cmd", "/c", "mklink", "/J", str(escaped), str(outside)], check=True, capture_output=True)
else:
    linked_root.symlink_to(external_root, target_is_directory=True)
    escaped.symlink_to(outside, target_is_directory=True)
try:
    settings_path.write_text(json.dumps({"ExternalWorkflows.WorkflowSubfolder": "linked-presets"}), encoding="utf-8")
    module._workflow_root.cache_clear()
    assert module._workflow_root() == external_root.resolve()
    classes, _ = module._scan_workflows()
    assert list(classes) == ["ExternalWorkflow::Preset.json::subgraph-uuid"]
    assert next(iter(classes.values())).INPUT_TYPES()["required"]["multi"][1]["multiline"]
    try:
        module._safe_workflow_path("outside/Shared.json")
    except ValueError:
        pass
    else:
        raise AssertionError("Accepted a workflow symlink escaping the configured root")
finally:
    if os.name == "nt":
        escaped.rmdir()
        linked_root.rmdir()
    else:
        escaped.unlink()
        linked_root.unlink()
print("PASS: discovery, dynamic schema, live source read, graph expansion, linked workflow root")
