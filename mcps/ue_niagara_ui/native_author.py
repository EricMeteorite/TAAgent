"""Author the reusable UMG and only the material instances that need adapting."""

import unreal as ue

LIB = ue.MaterialEditingLibrary
KINDS = ("scalar", "vector", "texture", "static_switch")


def simple(kind, value):
    if kind == "vector":
        return [getattr(value, channel) for channel in ("r", "g", "b", "a")]
    if kind == "texture":
        return value.get_path_name() if value else None
    return value


def parameters(mat):
    values = {}
    for kind in KINDS:
        getter = getattr(LIB, "get_material_instance_" + kind + "_parameter_value")
        for name in getattr(LIB, "get_" + kind + "_parameter_names")(mat):
            key = (kind, str(name))
            if key in values:
                raise ValueError(f"Ambiguous material layer parameter {key}")
            values[key] = getter(mat, name)
    return values


def parameter_snapshot(mat):
    return {kind + "/" + name: simple(kind, value) for (kind, name), value in parameters(mat).items()}


def translation(source, example, sample, is_ui, reject):
    if not all(isinstance(m, ue.MaterialInstanceConstant) for m in (source, example, sample)) or not is_ui(sample):
        raise reject("The reference requires a world/UI material instance pair")
    if source.get_editor_property("parent") != example.get_editor_property("parent"):
        raise reject("The source and exemplar no longer have the same parent")
    if source.get_editor_property("base_property_overrides").export_text() != example.get_editor_property("base_property_overrides").export_text():
        raise reject("Source material base-property overrides differ from the exemplar")
    for key in ("font_parameter_values", "runtime_virtual_texture_parameter_values",
                "sparse_volume_texture_parameter_values", "double_vector_parameter_values"):
        if source.get_editor_property(key):
            raise reject(f"Unmapped source material override: {key}")
    original = parameters(example)
    desired = parameters(source)
    ui_values = parameters(sample)
    if set(desired) != set(original):
        raise reject("The source material parameter layout differs from the reference")
    changes = []
    for (kind, name), value in desired.items():
        source_value = simple(kind, original[kind, name])
        if simple(kind, value) == source_value:
            continue
        if (kind, name) not in ui_values or simple(kind, ui_values[kind, name]) != source_value:
            raise reject(f"No evidenced UI translation for the changed {kind} parameter {name}")
        changes.append((kind, name, value))
    return ui_values, changes


def adapt(source, rule, is_ui, reject):
    example = ue.load_asset(rule["source_example"])
    sample = ue.load_asset(rule["ui_example"])
    ui_values, changes = translation(source, example, sample, is_ui, reject)
    target = rule["new_package"]
    if ue.EditorAssetLibrary.does_asset_exist(target):
        raise reject(f"Material output already exists: {target}")
    result = ue.EditorAssetLibrary.duplicate_asset(rule["ui_example"], target)
    if not result:
        raise RuntimeError(f"Could not duplicate the project UI instance at {target}")
    for kind, name, value in changes:
        setter = getattr(LIB, "set_material_instance_" + kind + "_parameter_value")
        # Some UE builds return false even after applying a setter. Verify effective values below.
        setter(result, name, value)
    if changes:
        LIB.update_material_instance(result)
    actual = parameters(result)
    expected = dict(ui_values)
    expected.update({(k, n): v for k, n, v in changes})
    if set(actual) != set(expected) or any(simple(k, v) != simple(k, actual[k, n]) for (k, n), v in expected.items()):
        raise reject("Material parameter read-back differs from the planned conversion")
    if not ue.EditorAssetLibrary.save_loaded_asset(result, False):
        raise RuntimeError(f"Failed to save {target}")
    return result, [{"kind": k, "name": n, "value": simple(k, v)} for k, n, v in changes]


def author(request, is_ui, path, reject):
    sys = ue.load_asset(request["system"])
    if not isinstance(sys, ue.NiagaraSystem):
        raise reject("The staged system could not load")
    mapped = {}
    edits = {}
    snapshots = {}
    generated = []
    for source, rule in request["mapping"].items():
        original = ue.load_asset(source)
        if original is None:
            raise reject(f"The staged renderer material could not load: {source}")
        if rule["rule"] == "adapt_template":
            ui, edits[source] = adapt(original, rule, is_ui, reject)
            generated.append(path(ui))
            snapshots[path(ui)] = parameter_snapshot(ui)
        else:
            ui = ue.load_asset(rule["ui"])
        if not ui or not is_ui(ui):
            raise reject(f"Invalid UI domain after staging: {source}")
        mapped[original] = ui
    package = request["output_package"]
    folder, name = package.rsplit("/", 1)
    if ue.EditorAssetLibrary.does_asset_exist(package):
        raise reject(f"Widget already exists: {package}")
    bp = ue.AssetToolsHelpers.get_asset_tools().create_asset(name, folder, ue.WidgetBlueprint, ue.WidgetBlueprintFactory())
    if not bp:
        raise RuntimeError(f"Could not create {package}")
    tree = ue.find_object(bp, "WidgetTree")
    fx = ue.new_object(ue.NiagaraSystemWidget, outer=tree, name="Effect")
    fx.set_editor_property("niagara_system_reference", sys)
    fx.set_editor_property("material_remap_list", mapped)
    fx.set_editor_property("auto_activate", True)
    fx.set_desired_widget_size(ue.Vector2D(*request["size"]))
    fx.set_visibility(ue.SlateVisibility.HIT_TEST_INVISIBLE)
    ue.get_default_object(ue.SystemLibrary).call_method("SetObjectPropertyByName", (tree, "RootWidget", fx))
    ue.BlueprintEditorLibrary.compile_blueprint(bp)
    if not bp.generated_class() or not ue.EditorAssetLibrary.save_loaded_asset(bp, False):
        raise RuntimeError(f"Widget compile/save failed: {package}")
    return {"status": "ok", "widget": package, "generated": [*generated, package],
            "mapping": {path(a): path(b) for a, b in mapped.items()}, "parameter_edits": edits,
            "material_snapshots": snapshots}
