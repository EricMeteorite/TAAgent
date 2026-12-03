"""Locate authored input paths in a complete persistent-level EventGraph export."""

import math
import re

from .layout import _exec_chain, parse_graph
from .selection import _BP, _attributes, _identity, _metadata, _owner, _value
from .verify import graph_index, object_records


_ENGINE = "/Script/Engine."
_SUN = _ENGINE + "DirectionalLight"
_SCENE = _ENGINE + "SceneComponent"
_CLASS = "/Script/CoreUObject.Class"
_ROTATOR = "/Script/CoreUObject.ScriptStruct'/Script/CoreUObject.Rotator'"
_OTHER_LIGHTS = {_ENGINE + cls for cls in ("PointLight", "SpotLight", "RectLight", "SkyLight")}


def _scalar_properties(records):
    """Read only top-level scalar fields in the verified copied-node record."""
    props = {}
    depth = 0
    for record in records:
        line = record.strip()
        if line.startswith("Begin Object "):
            depth += 1
        elif line == "End Object":
            depth -= 1
        elif depth == 1:
            key, eq, raw = line.partition("=")
            if eq and key in {"ObjectRef", "InputKey", "EventReference", "EnabledState", "bAlt", "bControl", "bShift", "bCommand"}:
                if key in props:
                    raise ValueError(f"Duplicate node property {key}")
                props[key] = _value(raw)
    return props


class _Graph:
    def __init__(self, text, path):
        self.nodes = parse_graph(text)
        _, self.edges = graph_index(self.nodes)
        records = object_records(text)
        if self.nodes.keys() != records.keys() or any(n.kind == "EdGraph" for n in self.nodes.values()):
            raise ValueError("A complete flattened graph snapshot is required")
        self.meta = {n: _metadata(r) for n, r in records.items()}
        self.props = {n: _scalar_properties(r) for n, r in records.items()}
        self.pins = {(n.name, p.id): p for n in self.nodes.values() for p in n.pins}
        self.world = path.split(":", 1)[0]
        if any(len(p.links) != len(set(p.links)) for p in self.pins.values()):
            raise ValueError("Repeated native wire endpoint")
        for name, r in records.items():
            if not re.search(r'''ExportPath="[^']+'%s'"(?:\s|$)''' % re.escape(path + "." + name), r[0]):
                raise ValueError(f"Node {name} does not belong to the requested graph")

    def attrs(self, node, pin):
        return self.meta[node.name]["pins"][pin.id]

    def check(self, node, pin):
        if self.attrs(node, pin).get("bOrphanedPin", "false").lower() == "true":
            raise ValueError(f"Orphaned pin {node.name}.{pin.name}")
        return pin

    def pin(self, node, name, direction, category):
        matches = [p for p in node.pins if (p.name, p.direction, p.category) == (name, direction, category)]
        if len(matches) != 1:
            raise ValueError(f"Expected one {category} {direction} {node.name}.{name}")
        return self.check(node, matches[0])

    def upstream(self, node, pin):
        if len(pin.links) != 1:
            raise ValueError(f"{node.name}.{pin.name} has no unique upstream wire")
        name, pid = pin.links[0]
        src, out = self.nodes[name], self.pins[name, pid]
        if out.direction != "output" or out.category != pin.category:
            raise ValueError(f"Unexpected upstream pin type on {node.name}.{pin.name}")
        if out.category == "exec" and len(out.links) != 1:
            raise ValueError(f"Execution output {name}.{out.name} has multiple wires")
        return src, self.check(src, out)

    def endpoint(self, node, pin):
        return {"node": node.name, "node_guid": node.guid, "pin": pin.name, "pin_id": pin.id,
                "direction": pin.direction, "category": pin.category}

    def edge(self, src, out, dst, inp):
        return {"from": self.endpoint(src, out), "to": self.endpoint(dst, inp)}

    def wires(self, selected):
        inside, boundary = [], []
        for a, b in sorted(self.edges):
            if a[0] not in selected and b[0] not in selected:
                continue
            if self.pins[a].direction == "input":
                a, b = b, a
            src, dst = self.nodes[a[0]], self.nodes[b[0]]
            out, inp = self.check(src, self.pins[a]), self.check(dst, self.pins[b])
            if out.direction != "output" or inp.direction != "input":
                raise ValueError("Connection does not join an output and an input")
            edge = self.edge(src, out, dst, inp)
            (inside if {a[0], b[0]} <= selected else boundary).append(edge)
        return inside, boundary


def _literal(g, node, pin):
    if g.meta[node.name]["class"] != _BP + "K2Node_Literal":
        raise ValueError("Receiver is not a verified level actor literal")
    ref = re.fullmatch(r"([^']+)'([^']+)'", g.props[node.name].get("ObjectRef", ""))
    if not ref:
        raise ValueError("Actor literal has no typed ObjectRef")
    kind, path = ref.groups()
    if g.attrs(node, pin).get("PinType.PinSubCategoryObject") != f"{_CLASS}'{kind}'":
        raise ValueError("Actor literal type differs from its object output")
    outer, sep, actor = path.partition(":PersistentLevel.")
    if not sep or outer not in (g.world, g.world.rsplit(".", 1)[-1]) or not re.fullmatch(r"\w+", actor):
        raise ValueError("Actor literal belongs to an unresolved world or subobject")
    return {"actor_class": kind, "actor_path": g.world + ":PersistentLevel." + actor,
            "actor": actor, "component_member": None, "literal": _identity(node)}


def _target(g, call):
    receiver = g.pin(call, "self", "input", "object")
    src, out = g.upstream(call, receiver)
    wire = g.edge(src, out, call, receiver)
    if g.meta[src.name]["class"] == _BP + "K2Node_Literal":
        return {**_literal(g, src, out), "receiver_edges": [wire]}
    if g.meta[src.name]["class"] != _BP + "K2Node_VariableGet":
        raise ValueError("Component receiver is not a class-qualified property of a level literal")
    prop = g.meta[src.name].get("VariableReference", {})
    if not prop.get("MemberName") or prop["MemberName"] != out.name or not _owner(prop):
        raise ValueError("Getter output and reflected member differ")
    owner_pin = g.pin(src, "self", "input", "object")
    obj, obj_pin = g.upstream(src, owner_pin)
    target = _literal(g, obj, obj_pin)
    if target["actor_class"] == _SUN and (_owner(prop), out.name) != (_ENGINE+"Light", "LightComponent"):
        raise ValueError("Cannot prove the declared component getter on the directional light")
    if target["actor_class"] == _SUN and g.attrs(src, out).get("PinType.PinSubCategoryObject") != f"{_CLASS}'{_ENGINE}LightComponent'":
        raise ValueError("Unexpected LightComponent getter output class")
    target.update(component_member=out.name, member_owner=_owner(prop), getter=_identity(src),
                  receiver_edges=[g.edge(obj, obj_pin, src, owner_pin), wire])
    return target


def _gate_bool(g, gate, name):
    pin = g.pin(gate, name, "input", "bool")
    if pin.links:
        return None
    raw = g.attrs(gate, pin).get("DefaultValue", "").lower()
    if raw in ("", "false", "true"):
        return raw == "true"
    raise ValueError(f"Invalid boolean literal on {gate.name}.{name}")


def _source(g, node, out):
    meta, props = g.meta[node.name], g.props[node.name]
    if meta["class"] == _BP+"K2Node_InputKey" and out.name in ("Pressed", "Released"):
        key = props.get("InputKey")
        if not key or not re.fullmatch(r"\w+", key):
            raise ValueError("Input event has no verified FKey name")
        modifiers = [k[1:] for k in ("bAlt", "bControl", "bShift", "bCommand") if props.get(k, "false").lower() == "true"]
        return {"kind": "key_event", "key": key, "event": out.name, "modifiers": modifiers}
    if meta["class"] == _BP+"K2Node_Event" and out.name == "then" and "EventReference" in props:
        ref = _attributes(props["EventReference"])
        if _owner(ref) == _ENGINE+"Actor" and ref.get("MemberName") in ("ReceiveBeginPlay", "ReceiveTick", "ReceiveEndPlay"):
            return {"kind": "engine_event", "event": ref["MemberName"], "event_owner": _owner(ref)}
    return {"kind": "upstream_pin", "source": g.endpoint(node, out)}


def _origin(g, node, out):
    """Describe an upstream event through ordinary calls/branches without assuming it runs the effect."""
    chain = [node]
    seen = {node.name}
    trigger = _source(g, node, out)
    while trigger["kind"] == "upstream_pin" and g.meta[node.name]["class"] in (
        _BP+"K2Node_CallFunction", _BP+"K2Node_IfThenElse", _BP+"K2Node_ExecutionSequence"
    ):
        inputs = [p for p in node.pins if p.direction == "input" and p.category == "exec" and p.links]
        if len(inputs) != 1 or len(inputs[0].links) != 1:
            break
        node, out = g.upstream(node, g.check(node, inputs[0]))
        if node.name in seen:
            break
        seen.add(node.name)
        chain.insert(0, node)
        trigger = _source(g, node, out)
    if len(chain) > 1:
        trigger["via"] = [_identity(n) for n in chain[1:]]
    return chain, trigger


def _trigger(g, call):
    gate, branch = g.upstream(call, g.pin(call, "execute", "input", "exec"))
    if g.meta[gate.name]["class"] != _BP + "K2Node_MultiGate":
        chain, source = _origin(g, gate, branch)
        return chain+[call], source
    outputs = [p for p in gate.pins if p.direction == "output"]
    if not 0 < len(outputs) < 32 or any(p.category != "exec" or p.name != f"Out {i}" for i, p in enumerate(outputs)):
        raise ValueError("The native MultiGate output ordering could not be established")
    index = outputs.index(branch)
    event, event_pin = g.upstream(gate, g.pin(gate, "execute", "input", "exec"))
    chain, source = _origin(g, event, event_pin)
    start_pin = g.pin(gate, "StartIndex", "input", "int")
    literal = g.attrs(gate, start_pin).get("DefaultValue")
    start = None if start_pin.links or literal is None else int(literal)
    random, loop = _gate_bool(g, gate, "IsRandom"), _gate_bool(g, gate, "Loop")
    reset = bool(g.pin(gate, "Reset", "input", "exec").links)
    ordinal = None
    if not reset and len(chain)==1 and start is not None and -1 <= start < len(outputs):
        if random is False:
            ordinal = (index-max(start, 0)) % len(outputs) + 1
        elif start == index:
            ordinal = 1  # A supplied first index precedes random selection in UE.
    return [*chain, gate, call], {**source, "output_index": index, "output_pin": branch.name,
                                "press_number": ordinal, "output_count": len(outputs), "start_index": start,
                                "random": random, "loop": loop, "reset_wired": reset}


def _float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Non-finite rotation literal")
    return number


def _rotation(g, node):
    parent = g.pin(node, "NewRotation", "input", "struct")
    raw = g.attrs(node, parent)
    if raw.get("PinType.PinSubCategoryObject") != _ROTATOR:
        raise ValueError("NewRotation is not an FRotator input")
    angles = ["Pitch", "Yaw", "Roll"]
    split = [p for p in node.pins if p.name.startswith("NewRotation_")]
    if split:
        parts = [g.pin(node, "NewRotation_"+axis, "input", "real") for axis in angles]
        subs = raw.get("SubPins", "").strip("()").split(",")
        if (parent.links or len(split) != 3 or {s.strip() for s in subs if s.strip()} != {node.name+" "+p.id for p in parts}
                or any(g.attrs(node, p).get("ParentPin") != node.name+" "+parent.id for p in parts)):
            raise ValueError("Inconsistent split FRotator pin relationships")
        values = [None if p.links else _float(g.attrs(node, p).get("DefaultValue", "0")) for p in parts]
    elif parent.links:
        values = [None]*3
    else:
        value = raw.get("DefaultValue", "").strip()
        if not value:
            raise ValueError("Missing authored rotator value")
        values = [_float(v) for v in value.split(",")]
        if len(values) != 3:
            raise ValueError("Expected three native FRotator components")
    result = {"source": "dynamic" if None in values else "literal", "pitch_yaw_roll": values}
    if None in values:
        result["dynamic_inputs"] = []
        for inp in (parts if split else [parent]):
            if inp.links:
                src, out = g.upstream(node, inp)
                result["dynamic_inputs"].append(g.edge(src, out, node, inp))
    return result


def match_level_selection(graph_text, *, graph_path, operation="set_world_rotation", target_class=None,
                          key=None, event=None, ordinal=None, branch_index=None):
    """Match evidence inside one saved graph. An ordinal counts activations from a fresh gate."""
    result = {"status": "unverified", "selection": [], "candidates": [], "reasons": [],
              "scope": "Direct reflected calls and property writes on level actor literals in the inspected graph"}
    try:
        if operation not in ("adjust_light", "set_world_rotation") or target_class not in (None, _SUN):
            raise ValueError("Unsupported target operation or class")
        if event not in (None, "Pressed", "Released") or any(v is not None and (type(v) is not int or v < limit)
                                                            for v, limit in ((ordinal, 1), (branch_index, 0))):
            raise ValueError("Invalid event, ordinal or output index")
        g = _Graph(graph_text, graph_path)
        for node in g.nodes.values():
            meta = g.meta[node.name]
            ref = meta.get("FunctionReference") or meta.get("VariableReference", {})
            member, owner = ref.get("MemberName"), _owner(ref)
            rotation = member == "K2_SetWorldRotation" and owner == _SCENE
            unknown_owner = member == "K2_SetWorldRotation" and not owner
            if not rotation and not unknown_owner:
                if operation != "adjust_light" or meta["class"] not in (_BP+"K2Node_VariableSet", _BP+"K2Node_CallFunction"):
                    continue
                if not any(p.name == "execute" and p.category == "exec" and p.links for p in node.pins):
                    continue
            c = {"function": member, "function_owner": owner, "consumer": _identity(node), "nodes": [], "trigger": {},
                 "rotation": None, "target": {}, "selection": [], "boundary_edges": [], "exec_edges": [],
                 "supported": False, "reasons": []}
            try:
                c["target"] = _target(g, node)
                actual_class = c["target"]["actor_class"]
                if target_class and actual_class != target_class:
                    if actual_class in _OTHER_LIGHTS:
                        continue
                    raise ValueError("Actor class hierarchy is outside the proven literal target types")
            except ValueError as exc:
                if (not rotation and not unknown_owner and owner not in (_SUN, _SCENE, _ENGINE+"Actor", _ENGINE+"Light",
                        _ENGINE+"LightComponent", _ENGINE+"LightComponentBase", _ENGINE+"DirectionalLightComponent")):
                    continue
                c["target"] = {"unverified": str(exc)}
                if target_class or not rotation:
                    c["reasons"].append(str(exc))
            try:
                chain, t = _trigger(g, node)
                c.update(trigger=t, nodes=[_identity(n) for n in chain])
                interior, c["boundary_edges"] = g.wires({n.name for n in chain})
                c["exec_edges"] = [e for e in interior if e["from"]["category"] == "exec"]
                if (key or event) and t["kind"] == "engine_event":
                    continue
                if t["kind"] == "key_event" and ((key and (key.casefold() != t["key"].casefold() or t["modifiers"]))
                                                or (event and event != t["event"])):
                    continue
                if branch_index is not None and "output_index" in t and branch_index != t["output_index"]:
                    continue
                if t["kind"] == "upstream_pin" or "output_index" not in t or len(chain) != 3:
                    raise ValueError("This upstream wire does not establish a three-node event / MultiGate / call selection")
                if ordinal is not None:
                    count = t["output_count"]
                    if ordinal > count and t["loop"] is False and not t["reset_wired"]:
                        continue
                    cycle_ordinal = (ordinal-1) % count + 1
                    if not t["reset_wired"] and t["start_index"] in range(count) and cycle_ordinal == 1 and t["start_index"] != t["output_index"]:
                        continue
                    if t["press_number"] is None:
                        raise ValueError("Random, reset or dynamic gate state prevents proving the requested activation")
                    if cycle_ordinal != t["press_number"]:
                        continue
                    if ordinal > count and t["loop"] is None:
                        raise ValueError("Subsequent gate cycle is not statically determined")
                selected = {n.name for n in chain}
                if _exec_chain(g.nodes, selected) != tuple(n.name for n in chain):
                    raise ValueError("The three-node execution chain is not unique")
                if any(not n.guid or not int(n.guid, 16) or g.props[n.name].get("EnabledState", "Enabled") != "Enabled" for n in chain):
                    raise ValueError("The chain contains a disabled node or missing NodeGuid")
            except ValueError as exc:
                c["reasons"].append(str(exc))
            if rotation and meta["class"] == _BP+"K2Node_CallFunction":
                try:
                    receiver = g.pin(node, "self", "input", "object")
                    if g.attrs(node, receiver).get("PinType.PinSubCategoryObject") != f"{_CLASS}'{_SCENE}'":
                        raise ValueError("World rotation call has an inconsistent reflected receiver type")
                    c["rotation"] = _rotation(g, node)
                except ValueError as exc:
                    c["reasons"].append(str(exc))
            else:
                c["reasons"].append(f"Additional or unresolved light operation: {member or node.kind}")
            if not c["reasons"]:
                c.update(supported=True, selection=[n["guid"] for n in c["nodes"]])
            result["candidates"].append(c)
    except (KeyError, ValueError) as exc:
        result.update(candidates=[], reasons=[str(exc)])
        return result
    candidates = result["candidates"]
    candidates.sort(key=lambda c: (c["trigger"].get("key", ""), c["trigger"].get("event", ""),
                                   c["trigger"].get("output_index", -1), c["consumer"]["name"]))
    verified = [c for c in candidates if c["supported"]]
    if not candidates:
        result.update(status="not_found", reasons=["No matching authored operation in the inspected graph"])
    elif len(verified) > 1:
        result.update(status="ambiguous", reasons=["Multiple authored paths match; choose a trigger or output"])
    elif len(candidates) == len(verified) == 1:
        result.update(status="matched", selection=verified[0]["selection"])
    else:
        result["reasons"] = list(dict.fromkeys(r for c in candidates for r in c["reasons"]))
    return result
