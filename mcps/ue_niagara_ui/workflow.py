"""Find, adapt and validate saved Niagara effects outside the artist's project."""

import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess

from mcps.ue_pie_regression.log_patterns import BP_ERROR

from .catalog import search_catalog
from .packages import catalog, dependencies, imported_materials
from .workspace import Inventory, Workspace, dump, package_parts, read


def _save(area, result):
    result["report"] = str(area.run_dir / "report.json")
    dump(area.run_dir / "report.json", result)
    return result


def _index(area, thumbnails=False):
    result = catalog(area.mounts, area.run_dir / "thumbnails" if thumbnails else None,
                     directory_errors=area.directory_errors)
    result["project"] = str(area.project)
    dump(area.run_dir / "catalog.json", result)
    return result


def _search_index(index, query, aliases, limit):
    result = search_catalog(index["systems"], query, aliases, limit)
    unreadable_packages = len(index["errors"])
    unreadable_directories = len(index["directory_errors"]) if "directory_errors" in index else None
    if result["status"] == "no_match" and (unreadable_packages or unreadable_directories != 0):
        result["status"] = "incomplete"
    return dict(result, unreadable_packages=unreadable_packages, unreadable_directories=unreadable_directories)


def search_niagara_catalog(catalog_path: str, query: str, limit: int = 12,
                           aliases: dict[str, list[str]] | None = None) -> dict:
    """Search a previous inventory immediately, without rescanning or launching the editor."""
    file = Path(catalog_path).resolve(strict=True)
    index = read(file)
    result = _search_index(index, query, aliases, limit)
    return dict(result, project=index["project"], catalog=str(file))


def find_niagara_effects(project: str, query: str, output_dir: str, limit: int = 12,
                        aliases: dict[str, list[str]] | None = None) -> dict:
    """Index saved project/plugin assets, search names, folders, UMG references or project aliases."""
    area = Inventory(project, output_dir)
    index = _index(area, thumbnails=True)
    result = _search_index(index, query, aliases, limit)
    return _save(area, dict(result, systems_indexed=len(index["systems"]), files_scanned=index["files_scanned"],
                            catalog=str(area.run_dir / "catalog.json")))


def _collect(area, roots):
    todo = list(roots)
    packages, external, missing = set(), set(), set()
    while todo:
        package = todo.pop()
        if package in packages or package in missing or package in external:
            continue
        if not package.startswith("/") or package.split("/")[1] not in area.mounts:
            external.add(package)
            continue
        file = area.source_file(package)
        if file is None:
            missing.add(package)
            continue
        packages.add(package)
        todo.extend(dependencies(file))
    return packages, external, missing


def _engine_plugins(area, external):
    # Only activate plugins actually named by an imported package or module.
    scripts = {p[8:] for p in external if p.startswith("/Script/")}
    mounts = {p.split("/")[1] for p in external if p.startswith("/") and not p.startswith("/Script/")}
    engine = area.editor.parents[2]
    enabled = set()
    for here, dirs, entries in os.walk(engine / "Plugins"):
        dirs[:] = [d for d in dirs if d not in {"Content", "Binaries", "Intermediate", "Resources", "Source", "Shaders", "ThirdParty"}]
        for name in entries:
            if not name.endswith(".uplugin"):
                continue
            descriptor = Path(here) / name
            try:
                modules = {m["Name"] for m in read(descriptor).get("Modules", [])}
            except ValueError:
                continue
            if descriptor.stem in mounts or scripts & modules:
                enabled.add(descriptor.stem)
    for name, descriptor in area.plugins.items():
        if scripts & {m["Name"] for m in read(descriptor).get("Modules", [])}:
            enabled.add(name)
    return sorted(enabled)


def _signature(file):
    digest = hashlib.sha256()
    with file.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _log_evidence(run_dir, profile):
    diagnostics = set()
    blueprint_errors = set()
    evidence = set()
    for phase in ("author", "play"):
        with (run_dir / (phase + ".log")).open(encoding="utf-8-sig", errors="replace") as stream:
            for line in stream:
                if match := BP_ERROR.search(line):
                    blueprint_errors.add(f"{phase}: {line[match.start():].strip()}")
                if re.search(r"Log(?:Blueprint(?:Compiler)?|Niagara(?:Shader)?|Material):\s*(?:Error|Fatal):"
                             r"|Failed to compile Material|Default Material will be used", line, flags=re.I):
                    diagnostics.add(line.strip())
                if phase == "play" and ("Changing Feature Level" in line or "Previewing/Stomping CVars" in line):
                    evidence.add(line[line.find("Log"):].strip())
    confirmed = True
    if profile and " " in profile:
        device = profile.rsplit(" ", 1)[1]
        confirmed = any("DeviceProfile '" + device + "'" in line for line in evidence)
        if "ES3_1" in profile:
            confirmed = confirmed and any("to ES3_1" in line for line in evidence)
    return {"preview_confirmed": confirmed, "preview_log": sorted(evidence),
            "compile_errors": sorted(diagnostics), "blueprint_errors": sorted(blueprint_errors)}


def convert_niagara_to_ui(project: str, editor: str, system: str, output_package: str, output_dir: str,
                          reference_widget: str | None = None, reference_control: str | None = None,
                          material_remap: dict[str, str] | None = None,
                          preview_platform: str = "VULKAN_ES3_1_ANDROID Android_Low",
                          size: list[int] | None = None, samples: int = 12, duration: float = 2.5,
                          max_particles: int | None = None, max_renderers: int | None = None,
                          max_pixel_texture_samples: int | None = None, max_changed_fraction: float | None = None,
                          disable_plugins: list[str] | None = None) -> dict:
    """Build a draggable UMG in a private project, cold-reopen it, and sample visible Niagara output in PIE."""
    size = [192, 192] if size is None else size
    if (len(size) != 2 or not all(type(x) is int and 16 <= x <= 1024 for x in size)
            or not 3 <= samples <= 60 or not 0.2 <= duration <= 30):
        raise ValueError("Provide a 16–1024 widget size, 3–60 samples, and 0.2–30 seconds")
    if any(v is not None and (type(v) is not int or v < 0) for v in (max_renderers, max_particles, max_pixel_texture_samples)):
        raise ValueError("Resource budgets must be nonnegative integer counts")
    if max_changed_fraction is not None and not 0 <= max_changed_fraction <= 1:
        raise ValueError("max_changed_fraction must be between 0 and 1")
    if package_parts(output_package)[0] != "Game":
        raise ValueError("Choose the new widget package under /Game")
    package_parts(system)
    if reference_widget:
        package_parts(reference_widget)
    if reference_control and not reference_widget:
        raise ValueError("A reference control requires its owning widget package")
    overrides = material_remap or {}
    for key, value in overrides.items():
        package_parts(key)
        package_parts(value)
    area = Workspace(project, editor, output_dir, disable_plugins or [])
    limits = {"max_particles": max_particles, "max_renderers": max_renderers,
              "max_pixel_texture_samples": max_pixel_texture_samples, "max_changed_fraction": max_changed_fraction}
    report = {"project": str(area.project), "system": system, "output_package": output_package,
              "budgets": {name: value for name, value in limits.items() if value is not None}}
    def stop(status, reason):
        return _save(area, dict(report, status=status, reason=reason))

    try:
        if area.source_file(output_package):
            return stop("conflict", f"An asset already exists at {output_package}")
        if not area.source_file(system):
            if area.directory_errors:
                report["directory_errors"] = area.directory_errors
                return stop("incomplete", "Could not enumerate all project plugin directories")
            return stop("no_match", f"No saved system at {system}")
        index = _index(area)
        report["unreadable_directories"] = len(index.get("directory_errors", {}))
        report["unreadable_packages"] = len(index["errors"])
        row = next((r for r in index["systems"] if r["package"] == system), None)
        if not row:
            if report["unreadable_directories"]:
                return stop("incomplete", "The requested system was not indexed and some directories could not be read")
            return stop("unsupported", index["errors"].get(system, "The requested asset is not a saved Niagara system"))
        report["referencing_widgets"] = row["widgets"]
        tags = row["tags"]
        if "ActiveRenderers" in tags:
            report["renderers"] = int(tags["ActiveRenderers"])
        if tags.get("HasGPUEmitter", "").lower() == "true":
            return stop("unsupported", "Niagara UI Renderer cannot reproduce GPU simulation")
        if max_renderers is not None and int(tags.get("ActiveRenderers", 0)) > max_renderers:
            return stop("over_budget", "The saved system exceeds max_renderers")
        bindings = [b for b in index["bindings"] if b["system"] == system]
        examples = [b for b in index["bindings"] if b["widget"] == reference_widget
                    and (not reference_control or b["control"] == reference_control)]
        if reference_widget and not examples:
            return stop("unsupported", "The reference widget has no readable saved Niagara material remap")
        selected = [b for b in examples if b["system"] == system]
        if selected:
            bindings = selected
        materials = imported_materials(area.source_file(system))
        known = {b["source"] for b in bindings + examples}
        inherited = [b for b in index["bindings"] if b["source"] in materials - known]
        parents = index.get("material_parents", {})
        templates = {}
        for mat in materials:
            if reference_widget or mat not in parents or mat in known or mat in overrides or area.source_file(mat + "_UI"):
                continue
            candidates = {(b["source"], b["ui"]) for b in index["bindings"]
                          if b["source"] != mat and parents.get(b["source"]) == parents[mat]}
            templates[mat] = sorted(candidates)
        report["template_choices"] = {m: pairs for m, pairs in templates.items() if len(pairs) > 1}
        choices = {}
        for b in bindings:
            choices.setdefault(b["source"], set()).add(b["ui"])
        if any(len(uis) > 1 and src not in overrides for src, uis in choices.items()):
            report["choices"] = bindings
            return stop("ambiguous", "The project uses different looks for this system. Select its reference_widget and reference_control.")
        roots = {system, *overrides.values()}
        roots.update(mat + "_UI" for mat in materials if area.source_file(mat + "_UI"))
        roots.update(b[k] for b in bindings + examples + inherited for k in ("source", "ui"))
        for pairs in templates.values():
            for pair in pairs:
                roots.update(pair)
        packages, external, missing = _collect(area, roots)
        if missing:
            return stop("unsupported", f"Saved dependencies are missing: {sorted(missing)}")
        modules = [m for m in read(area.project).get("Modules", []) if "/Script/" + m["Name"] in external]
        for module in modules:
            names = set(module.get("AdditionalDependencies", []))
            for rules in (area.project.parent / "Source").rglob(module["Name"] + ".Build.cs"):
                names.update(re.findall(r'"([A-Za-z][A-Za-z0-9_]*)"', rules.read_text(encoding="utf-8-sig")))
            external.update("/Script/" + name for name in names)
        files = [area.source_file(p) for p in packages]
        originals = [part for file in files for suffix in (file.suffix, ".uexp", ".ubulk", ".uptnl", ".m.ubulk")
                     if (part := file.with_suffix(suffix)).is_file()]
        before = {file: _signature(file) for file in originals}
        host = area.host(packages, _engine_plugins(area, external), modules)
        report["copied_packages"] = len(packages)
        plan = area.invoke("plan", host, {"system": system, "output_package": output_package,
                                         "material_remap": overrides, "bindings": bindings, "examples": examples,
                                         "inherited": inherited, "templates": templates})
        if plan["status"] != "ok":
            return stop(plan["status"], plan["reason"])
        report["renderers"] = int(plan["tags"]["ActiveRenderers"])
        if max_renderers is not None and report["renderers"] > max_renderers:
            return stop("over_budget", "The loaded system exceeds max_renderers")
        outputs = {output_package}
        for source, rule in plan["mapping"].items():
            if rule["rule"] == "adapt_template":
                folder = rule["ui_example"].rsplit("/", 1)[0]
                new = folder + "/" + source.rsplit("/", 1)[-1] + "_UI"
                if not new.startswith("/Game/") or new in outputs or area.source_file(new):
                    return stop("conflict", f"UI instance output is unavailable: {new}")
                outputs.add(new)
                rule["new_package"] = new
        report["material_rules"] = plan["mapping"]
        result = area.invoke("author", host, dict(plan, output_package=output_package, size=size))
        if result["status"] != "ok":
            return stop(result["status"], result["reason"])
        report["parameter_edits"] = result["parameter_edits"]
        # The comparison's mapping must come from saved project widget data, independently of the author.
        reference = {}
        for source in result["mapping"]:
            targets = {b["ui"] for b in bindings if b["source"] == source}
            if len(targets) == 1:
                reference[source] = targets.pop()
        play = area.invoke("play", host, dict(result, system=system, size=size, samples=samples,
                           duration=duration, preview_platform=preview_platform, frames_dir=str(area.run_dir / "frames"),
                           reference=reference if set(reference) == set(result["mapping"]) else None,
                           reference_tolerance=0.05), graphical=True, timeout=420)
        report["playback"] = play
        report["verification"] = _log_evidence(area.run_dir, preview_platform)
        report["verification"]["reference"] = "saved widget remap" if set(reference) == set(result["mapping"]) else None
        if play["status"] != "verified":
            return stop(play["status"], play["reason"])
        if report["verification"]["blueprint_errors"]:
            return stop("unverified", "Blueprint errors during authoring or PIE playback require review")
        if report["verification"]["compile_errors"] or not report["verification"]["preview_confirmed"]:
            return stop("unverified", "Compile diagnostics or unconfirmed preview settings require review")
        if max_particles is not None and play["sampled_peak_particles"] > max_particles:
            return stop("over_budget", "Observed particle count exceeds max_particles")
        if max_changed_fraction is not None and play["peak_changed_fraction"] > max_changed_fraction:
            return stop("over_budget", "Visible coverage exceeds max_changed_fraction at this widget size")
        if max_pixel_texture_samples is not None:
            stats = play.get("editor_material_statistics", {})
            if not stats or not all(stats.values()):
                return stop("unverified", "Pixel texture-sample budget could not be measured from editor shader statistics")
            if max(row["num_pixel_texture_samples"] for row in stats.values()) > max_pixel_texture_samples:
                return stop("over_budget", "Editor shader statistics exceed max_pixel_texture_samples")
        if any(_signature(file) != digest for file, digest in before.items()):
            return stop("input_changed", "At least one source package changed during verification")
        if any(area.source_file(p) for p in outputs):
            return stop("conflict", "A destination asset appeared during verification")
        # Only verified, genuinely new packages are delivered. Input copies stay in the private host.
        if set(result["generated"]) != outputs:
            return stop("unverified", "The authored package list differs from the planned outputs")
        pending = area.run_dir / "pending" / "Content"
        for package in result["generated"]:
            relative = Path(*package_parts(package)[1:])
            src = (host.parent / "Content" / relative).with_suffix(".uasset")
            if not src.is_file():
                raise RuntimeError(f"Missing authored package {src}")
            for ext in (".uasset", ".uexp", ".ubulk", ".uptnl", ".m.ubulk"):
                if src.with_suffix(ext).is_file():
                    dest = (pending / relative).with_suffix(ext)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src.with_suffix(ext), dest)
        deliverable = area.run_dir / "deliverable" / "Content"
        pending.parent.rename(deliverable.parent)
        return _save(area, dict(report, status="verified", deliverable=str(deliverable), generated=result["generated"]))
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        return stop("error", str(exc))
