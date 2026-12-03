"""Stock Unreal Python entry points. Executed by a private Unreal Editor process."""

import json
from pathlib import Path
import sys
import traceback

import unreal as ue


class Unsupported(ValueError):
    pass


def dump_result(value):
    Path(result_file).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def path(obj):
    return obj.get_outermost().get_name() if obj else None


def asset_at(registry, package):
    return next((d for d in registry.get_assets_by_package_name(package, True)
                 if str(d.asset_name) == package.rsplit("/", 1)[-1]), None)


def renderer_tags(data):
    keys = ["ActiveEmitters", "ActiveRenderers", "ActiveStatelessEmitters", "HasGPUEmitter",
            "SpriteRenderer", "RibbonRenderer", "MeshRenderer", "LightRenderer", "ComponentRenderer"]
    return {k: value for k in keys if (value := data.get_tag_value(k)) is not None}


def material_root(mat):
    while isinstance(mat, ue.MaterialInstance):
        mat = mat.get_editor_property("parent")
    if not isinstance(mat, ue.Material):
        raise Unsupported("Unresolved material parent")
    return mat


def is_ui(mat):
    return material_root(mat).get_editor_property("material_domain") == ue.MaterialDomain.MD_UI


def source_materials(data):
    tags = renderer_tags(data)
    if tags.get("HasGPUEmitter", "").lower() != "false" or tags.get("ActiveStatelessEmitters", "0") != "0":
        raise Unsupported("GPU, lightweight, or unknown simulation. Niagara UI needs supported CPU emitters.")
    total = int(tags.get("ActiveRenderers", "0"))
    if not total or total != sum(int(tags.get(k, "0")) for k in ("SpriteRenderer", "RibbonRenderer")):
        raise Unsupported("The active renderers are not all sprites or ribbons")
    system = data.get_asset()
    if not isinstance(system, ue.NiagaraSystem):
        raise Unsupported("Could not load the saved Niagara system")
    classes = [ue.load_class(None, "/Script/Niagara.Niagara" + kind + "Properties")
               for kind in ("SpriteRenderer", "RibbonRenderer") if int(tags.get(kind, 0))]
    objects = [r for cls in classes for r in ue.ObjectIterator(cls)
               if r.get_outermost() == system.get_outermost()]
    if len(objects) != total:
        raise Unsupported("Renderer versions or inherited emitters cannot be resolved unambiguously")
    sources = set()
    for renderer in objects:
        binding = renderer.get_editor_property("material_user_param_binding").export_text()
        if "User." in binding:
            raise Unsupported("A renderer selects its material at runtime")
        params = renderer.get_editor_property("material_parameters")
        if any(params.get_editor_property(k) for k in ("attribute_bindings", "scalar_parameters", "vector_parameters", "texture_parameters")):
            raise Unsupported("A renderer supplies material parameters not reproduced by the UI renderer")
        mat = renderer.get_editor_property("material")
        if not mat:
            raise Unsupported("A renderer has no resolvable saved material")
        sources.add(path(mat))
    return sorted(sources), tags


def plan():
    reg = ue.AssetRegistryHelpers.get_asset_registry()
    reg.search_all_assets(True)
    package = request["system"]
    data = asset_at(reg, package)
    if not data or str(data.asset_class_path.asset_name) != "NiagaraSystem":
        return {"status": "no_match", "reason": f"No saved Niagara system at {package}"}
    sources, tags = source_materials(data)
    bindings = request["bindings"]
    examples = request["examples"]
    explicit = request["material_remap"]
    if set(explicit) - set(sources):
        raise Unsupported("An explicit material key does not belong to this system")
    mapping = {}
    for source in sources:
        mat = ue.load_asset(source)
        evidence = [r for r in bindings + examples if r["source"] == source]
        if not evidence:
            evidence = [r for r in request.get("inherited", []) if r["source"] == source]
        observed = {r["ui"] for r in evidence}
        if source in explicit:
            ui, rule = explicit[source], "explicit"
        elif is_ui(mat):
            ui, rule = source, "already_ui"
        elif len(observed) == 1:
            ui, rule = observed.pop(), "widget_remap"
        elif observed:
            return {"status": "ambiguous", "reason": f"Conflicting project widget remaps for {source}: {sorted(observed)}"}
        elif asset_at(reg, source + "_UI"):
            ui, rule = source + "_UI", "same_folder_UI_peer"
        else:
            if not isinstance(mat, ue.MaterialInstanceConstant):
                raise Unsupported(f"No UI counterpart or instance template for {source}")
            parent = mat.get_editor_property("parent")
            templates = {tuple(pair) for pair in request.get("templates", {}).get(source, [])}
            for row in examples:
                original = ue.load_asset(row["source"])
                if (isinstance(original, ue.MaterialInstanceConstant) and
                        original.get_editor_property("parent") == parent):
                    templates.add((row["source"], row["ui"]))
            if not templates:
                raise Unsupported(f"No matching project UI template for {source}. Supply a reference widget or material remap.")
            from native_author import translation
            compatible = []
            rejected = {}
            for original, ui in sorted(templates):
                try:
                    translation(mat, ue.load_asset(original), ue.load_asset(ui), is_ui, Unsupported)
                    compatible.append((original, ui))
                except Unsupported as exc:
                    rejected[original + " -> " + ui] = str(exc)
            if len(compatible) > 1:
                return {"status": "ambiguous", "reason": f"Multiple compatible project material looks for {source}: {compatible}"}
            if not compatible:
                raise Unsupported(f"No compatible project template for {source}: {rejected}")
            original, ui = compatible[0]
            mapping[source] = {"rule": "adapt_template", "source_example": original, "ui_example": ui,
                               "rejected_templates": rejected}
            continue
        if not ue.load_asset(ui) or not is_ui(ue.load_asset(ui)):
            raise Unsupported(f"The mapped material is outside the User Interface domain: {ui}")
        mapping[source] = {"ui": ui, "rule": rule, "evidence": evidence}
    return {"status": "ok", "system": package, "tags": tags, "mapping": mapping}



if __name__ != "__main__" and "request_file" in globals():
    request = json.loads(Path(request_file).read_text(encoding="utf-8"))
    sys.path.insert(0, str(Path(__file__).parent))
    try:
        if phase == "play":
            from native_play import start
            start(request, dump_result)
        elif phase == "author":
            from native_author import author
            dump_result(author(request, is_ui, path, Unsupported))
        else:
            dump_result(plan())
    except Unsupported as exc:
        dump_result({"status": "unsupported", "reason": str(exc)})
    except Exception:
        dump_result({"status": "error", "reason": traceback.format_exc()})
