"""Resolve a three-node Blueprint selection from native member references and wires."""

import re

from .layout import _fields, _roles, parse_graph
from .verify import graph_index, object_records


_BP = "/Script/BlueprintGraph."


def _terms(value, field):
    if value is None:
        return ()
    terms = (value,) if isinstance(value, str) else value
    if not isinstance(terms, (list, tuple)) or not terms or any(
        not isinstance(term, str) or not term.strip() for term in terms
    ):
        raise ValueError(f"{field} must be a nonempty member name or list of aliases")
    return tuple(term.strip() for term in terms)


def _words(name):
    # Keep complete words, including acronym prefixes in names such as SM_SkySphere.
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", name)
    return [word.casefold() for word in re.findall(r"[^\W_]+", spaced)]


def _member_matches(name, terms, exact):
    if any(name.casefold() == term.casefold() for term in terms):
        return True
    if exact:
        return False
    words = _words(name)
    for term in terms:
        wanted = _words(term)
        if wanted and any(
            words[i:i + len(wanted)] == wanted for i in range(len(words) - len(wanted) + 1)
        ):
            return True
    return False


def _value(value):
    return value[1:-1] if len(value) >= 2 and value[0] == value[-1] == '"' else value


def _attributes(value):
    if not value.startswith("(") or not value.endswith(")"):
        raise ValueError("Invalid serialized member reference or pin")
    attributes = {}
    for key, raw in _fields(value[1:-1]):
        if key in attributes:
            raise ValueError(f"Duplicate native attribute {key}")
        attributes[key] = _value(raw)
    return attributes


def _metadata(lines):
    root_class = re.search(r'(?:^|\s)Class=(?:"([^"]+)"|([^\s]+))', lines[0])
    metadata = {"class": (root_class[1] or root_class[2]) if root_class else "", "pins": {}}
    depth = 0
    for raw in lines:
        line = raw.strip()
        if line.startswith("Begin Object "):
            depth += 1
        elif line == "End Object":
            depth -= 1
        elif depth == 1 and line.startswith("CustomProperties Pin "):
            pin = _attributes(line.removeprefix("CustomProperties Pin "))
            metadata["pins"][pin["PinId"].replace("-", "").upper()] = pin
        elif depth == 1:
            key, equal, value = line.partition("=")
            if equal and key in ("FunctionReference", "VariableReference"):
                if key in metadata:
                    raise ValueError(f"Conflicting {key} in a native node")
                metadata[key] = _attributes(value)
    return metadata


def _identity(node):
    return {"name": node.name, "guid": node.guid, "class": node.kind, "position": [node.x, node.y]}


def _pin_identity(pin):
    return {"name": pin.name, "id": pin.id, "category": pin.category}


def _owner(reference):
    owner = reference.get("MemberParent")
    if not owner or owner == "None":
        return None
    match = re.fullmatch(r"[^']+'([^']+)'", owner)
    return match[1] if match else owner


def _receiver(nodes, metadata, pins, receivers):
    """Trace an object wire through simple knots to a getter of a self member."""
    path = []
    if len(receivers) != 1:
        return None, path, "Expected one object receiver pin"
    receiver = receivers[0]
    if receiver.category not in {"object", "interface"} or len(receiver.links) != 1:
        return None, path, "Receiver has no unique object source"
    target = receiver.links[0]
    visited = set()
    while target not in visited:
        visited.add(target)
        name, _ = target
        node, pin, meta = nodes[name], pins[target], metadata[name]
        path.append({**_identity(node), "output_pin": _pin_identity(pin)})
        if pin.direction != "output" or pin.category not in {"object", "interface"}:
            return None, path, "Receiver wire does not come from an object output"
        if meta["class"] == _BP + "K2Node_VariableGet":
            ref = meta.get("VariableReference", {})
            member = ref.get("MemberName")
            foreign_self = any(p.direction == "input" and p.name.casefold() == "self" and p.links for p in node.pins)
            if (member and ref.get("bSelfContext", "").casefold() == "true"
                    and ref.get("MemberScope", "None") in ("", "None") and not foreign_self
                    and pin.name.casefold() == member.casefold()):
                return member, path, None
            return None, path, "Getter does not prove that the object is a member of self"
        if meta["class"] != _BP + "K2Node_Knot":
            return None, path, "Receiver comes from an expression with no proven self member"
        inputs = [p for p in node.pins if p.direction == "input"]
        outputs = [p for p in node.pins if p.direction == "output"]
        if len(inputs) != 1 or len(outputs) != 1 or len(inputs[0].links) != 1:
            return None, path, "Receiver reroute has no unique upstream source"
        target = inputs[0].links[0]
    return None, path, "Cycle in receiver reroute chain"


def _candidate(node, nodes, metadata, pins, receiver_name):
    meta = metadata[node.name]
    ref = meta["FunctionReference"]
    inputs = [pin for pin in node.pins if pin.direction == "input" and pin.category.casefold() != "exec"]
    receivers = [pin for pin in inputs if pin.name.casefold() == receiver_name]
    member, path, receiver_error = _receiver(nodes, metadata, pins, receivers)
    sources = []
    parameters = []
    for pin in inputs:
        attrs = meta["pins"][pin.id]
        if pin not in receivers and not pin.hidden:
            parameters.append({"name": pin.name, "id": pin.id, "category": pin.category, "linked": bool(pin.links),
                               "default": None if pin.links else attrs.get("DefaultValue")})
        for name, pin_id in pin.links:
            sources.append({**_identity(nodes[name]), "output_pin": _pin_identity(pins[name, pin_id]),
                            "input_pin": _pin_identity(pin)})
    candidate = {"function": ref["MemberName"], "function_owner": _owner(ref),
                 "component": member, "consumer": _identity(node), "sources": sources,
                 "receiver_pin": _pin_identity(receivers[0]) if len(receivers) == 1 else None,
                 "receiver_path": path, "receiver_evidence": receiver_error,
                 "parameters": parameters, "supported": False, "reason": None, "selection": []}
    try:
        if meta["class"] != _BP + "K2Node_CallFunction":
            raise ValueError("Unsupported function call node class")
        if len(sources) != 2:
            raise ValueError(f"Three-node layout requires two incoming data wires, found {len(sources)}")
        for source in sources:
            endpoints = (meta["pins"][source["input_pin"]["id"]],
                         metadata[source["name"]]["pins"][source["output_pin"]["id"]])
            if any(data.get("bOrphanedPin", "").casefold() == "true" for data in endpoints):
                raise ValueError("A data connection uses an orphaned pin")
        selected = {s["name"] for s in sources} | {node.name}
        ordered, consumer = _roles(nodes, selected)
        if consumer != node.name:
            raise ValueError("Function node is not the unique consumer")
        selection = [nodes[name].guid for name in [*ordered, consumer]]
        if any(not guid or int(guid, 16) == 0 for guid in selection):
            raise ValueError("Selected nodes need nonzero authoritative NodeGuids")
        candidate.update(supported=True, selection=selection)
    except ValueError as exc:
        candidate["reason"] = str(exc)
    return candidate


def match_selection(graph_text, *, function=None, component=None, receiver_pin="self",
                    function_owner=None, parameter=None, component_exact=False):
    """Inspect a complete flattened native snapshot from BlueprintEditorSession.snapshot().

    Return every candidate. Only a unique, supported candidate yields a selection.

    Functions, owners and ParameterName literals use case-insensitive equality.
    Component aliases also match whole words in a reflected self-member name.
    Set component_exact for a literal member name supplied by the user.
    An unknown receiver or parameter stays a candidate when it could satisfy the
    requested constraint. Its topology cannot break a semantic tie.
    """
    result = {"status": "unsupported", "selection": [], "candidates": [], "reasons": []}
    try:
        functions = {term.casefold() for term in _terms(function, "function")}
        components = _terms(component, "component")
        if type(component_exact) is not bool or (component_exact and not components):
            raise ValueError("component_exact must be a boolean and requires a component name when enabled")
        owners = {term.casefold() for term in _terms(function_owner, "function_owner")}
        parameters = {term.casefold() for term in _terms(parameter, "parameter")}
        if not functions and not components:
            raise ValueError("Specify a function or a component to resolve a graph selection")
        if not isinstance(receiver_pin, str) or not receiver_pin.strip():
            raise ValueError("receiver_pin must be a native pin name")
        receiver_name = receiver_pin.strip().casefold()
        if receiver_name != "self":
            raise ValueError("Supported K2 function calls use their native self pin as receiver")
        nodes = parse_graph(graph_text)
        if len(nodes) == 1 and next(iter(nodes.values())).kind == "EdGraph":
            raise ValueError("Convert the EdGraph container to a validated node snapshot before matching")
        graph_index(nodes)
        records = object_records(graph_text)
        metadata = {name: _metadata(rows) for name, rows in records.items()}
        pins = {(node.name, pin.id): pin for node in nodes.values() for pin in node.pins}
        for node in nodes.values():
            ref = metadata[node.name].get("FunctionReference", {})
            member = ref.get("MemberName")
            if not member or (functions and member.casefold() not in functions):
                continue
            # Function declarations also carry a FunctionReference. Other node
            # classes can be invocation subclasses (e.g. K2Node_Message). Keep
            # those as unsupported candidates instead of assuming uniqueness.
            if metadata[node.name]["class"] in {_BP + "K2Node_FunctionEntry", _BP + "K2Node_FunctionResult"}:
                continue
            owner = _owner(ref)
            if owners and owner and owner.casefold() not in owners:
                continue
            candidate = _candidate(node, nodes, metadata, pins, receiver_name)
            unknown = []
            if owners and not owner:
                unknown.append("FunctionReference has no explicit owner class")
            if components:
                if candidate["component"]:
                    if not _member_matches(candidate["component"], components, component_exact):
                        continue
                    if len(candidate["receiver_path"]) > 1:
                        unknown.append("Component getter is separated from the consumer by a reroute")
                elif not candidate["receiver_path"] and not any(
                    p.name.casefold() == receiver_name and p.direction == "input" and p.links for p in node.pins
                ):
                    continue  # No receiver wire can lead to the requested component.
                else:
                    unknown.append(candidate["receiver_evidence"])
            if parameters:
                matching = [p for p in candidate["parameters"] if p["name"].casefold() == "parametername"
                            and p["category"].casefold() == "name"]
                if not matching:
                    continue
                if len(matching) != 1 or matching[0]["linked"] or matching[0]["default"] is None:
                    unknown.append("ParameterName does not have a unique unconnected literal")
                elif matching[0]["default"].casefold() not in parameters:
                    continue
            if unknown:
                candidate.update(supported=False, selection=[], reason=". ".join(unknown))
            result["candidates"].append(candidate)
    except (KeyError, ValueError) as exc:
        result.update(candidates=[], reasons=[str(exc)])
        return result

    candidates = result["candidates"]
    if not candidates:
        result.update(status="not_found", reasons=["No function call matched the supplied native member constraints"])
    elif len(candidates) > 1:
        result.update(status="ambiguous", reasons=[f"{len(candidates)} function calls match. A qualifier is required"])
    elif candidates[0]["supported"]:
        result.update(status="matched", selection=candidates[0]["selection"])
    else:
        result["reasons"] = [candidates[0]["reason"]]
    return result
