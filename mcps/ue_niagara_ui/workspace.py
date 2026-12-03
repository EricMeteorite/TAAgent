"""Read project mounts and stage independent editor inputs outside the project."""

import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

from mcps.ue_pie_regression.launch_options import disabled_plugin_switches


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _preview_config(project_dir, host):
    source = project_dir / "Config"
    dest = host / "Config"
    dest.mkdir()
    for name in ("DefaultDeviceProfiles.ini", "DefaultScalability.ini", "DefaultGameplayTags.ini"):
        if (source / name).is_file():
            shutil.copyfile(source / name, dest / name)
    if (source / "Tags").is_dir():
        shutil.copytree(source / "Tags", dest / "Tags")
    for sub, name in (("", "DefaultEngine.ini"), ("Android", "AndroidEngine.ini")):
        ini = source / sub / name
        sections = []
        if ini.is_file():
            for text in re.split(r"(?m)(?=^\[)", ini.read_text(encoding="utf-8-sig")):
                header = text.split("\n", 1)[0].strip().casefold()
                if header in {"[/script/engine.renderersettings]", "[systemsettings]", "[consolevariables]"}:
                    sections.append(text.rstrip())
        if not sub:
            sections.append("[/Script/EngineSettings.GameMapsSettings]\nEditorStartupMap=/Engine/Maps/Entry\nGameDefaultMap=/Engine/Maps/Entry")
        if sections:
            (dest / sub).mkdir(exist_ok=True)
            (dest / sub / name).write_text("\n\n".join(sections) + "\n", encoding="utf-8")


def _stage_runtime_data(project_dir, host):
    # Native game classes can read loose data that has no UObject package dependency.
    ini = project_dir / "Config" / "DefaultGame.ini"
    if not ini.is_file():
        return
    content = (project_dir / "Content").resolve()
    settings = ini.read_text(encoding="utf-8-sig")
    dirs = re.findall(r'(?im)^\s*\+?DirectoriesToAlwaysStageAs(?:UFS|NonUFS)\s*=\s*\(Path="([^"]+)"\)', settings)
    for relative in sorted(set(dirs)):
        path = (content / relative).resolve()
        if not path.is_relative_to(content) or path == content or not path.is_dir():
            continue
        shutil.copytree(path, host / "Content" / path.relative_to(content), dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns(".svn", ".git", "*.uasset", "*.umap", "*.ubulk", "*.uexp", "*.uptnl"))


def package_parts(package):
    if not isinstance(package, str) or not re.fullmatch(r"/[\w-]+(?:/[\w-]+)+", package):
        raise ValueError(f"Expected a saved UE package path, got {package!r}")
    return package[1:].split("/")


def walk_directory(root, directory_errors, *, optional=False):
    """Record gaps in the inventory while continuing through accessible siblings."""
    def on_error(exc):
        path = Path(exc.filename) if exc.filename else root
        if optional and path == root and isinstance(exc, FileNotFoundError):
            return
        directory_errors[str(path)] = str(exc)

    return os.walk(root, onerror=on_error)


def plugin_descriptors(project, directory_errors):
    found = {}
    project_config = read(project)
    extras = [project.parent / path for path in project_config.get("AdditionalPluginDirectories", [])]
    default = project.parent / "Plugins"
    for base in [default, *extras]:
        for here, children, files in walk_directory(base, directory_errors, optional=base == default):
            children[:] = [c for c in children if c not in {"Binaries", "Content", "Intermediate", "Saved", ".svn", ".git"}]
            for name in files:
                if name.lower().endswith(".uplugin"):
                    descriptor = Path(here) / name
                    if descriptor.stem in found and descriptor != found[descriptor.stem]:
                        raise ValueError(f"Multiple plugin descriptors named {descriptor.stem}")
                    found[descriptor.stem] = descriptor
    return found


class Inventory:
    def __init__(self, project, output_dir):
        self.project = Path(project).resolve(strict=True)
        if self.project.suffix.lower() != ".uproject" or not self.project.is_file():
            raise ValueError("Provide a saved .uproject")
        output = Path(output_dir).resolve()
        if output.is_relative_to(self.project.parent):
            raise ValueError("Choose an output directory outside the source project")
        self.directory_errors = {}
        self.plugins = plugin_descriptors(self.project, self.directory_errors)
        self.mounts = {"Game": self.project.parent / "Content"}
        for name, descriptor in self.plugins.items():
            content = descriptor.parent / "Content"
            try:
                plugin = read(descriptor)
            except (OSError, ValueError) as exc:
                self.directory_errors[str(descriptor.parent)] = f"{descriptor.name}: {exc}"
                continue
            if plugin.get("CanContainContent"):
                self.mounts[name] = content
        if any(output.is_relative_to(folder.resolve()) for folder in self.mounts.values()):
            raise ValueError("Choose an output directory outside all project content mounts")
        output.mkdir(parents=True, exist_ok=True)
        self.run_dir = Path(tempfile.mkdtemp(prefix="niagara-ui-", dir=output))


class Workspace(Inventory):
    def __init__(self, project, editor, output_dir, disable_plugins):
        self.editor = Path(editor).resolve(strict=True)
        if not self.editor.is_file():
            raise ValueError("Provide the full stock UnrealEditor executable")
        self.switches = disabled_plugin_switches(disable_plugins)
        super().__init__(project, output_dir)

    def source_file(self, package):
        mount, *parts = package_parts(package)
        folder = self.mounts.get(mount)
        if folder is None:
            return None
        stem = folder.joinpath(*parts)
        for ext in (".uasset", ".umap"):
            path = stem.with_suffix(ext)
            try:
                mode = path.stat().st_mode
            except (FileNotFoundError, NotADirectoryError):
                continue
            if stat.S_ISREG(mode):
                return path
        return None

    def host(self, packages, engine_plugins=(), modules=()):
        host = self.run_dir / "Project"
        host.mkdir()
        _preview_config(self.project.parent, host)
        enabled = {"PythonScriptPlugin", "Niagara", "EditorScriptingUtilities", "NiagaraUIRenderer", *engine_plugins}
        mounts = {package_parts(p)[0] for p in packages} | {"Game"}
        local_plugins = (mounts | enabled) & self.plugins.keys()
        staged = set()
        while pending := sorted(local_plugins - staged):
            for name in pending:
                desc = self.plugins[name]
                dest = host / "Plugins" / name
                dest.mkdir(parents=True)
                shutil.copyfile(desc, dest / desc.name)
                for child in ("Binaries", "Resources", "Config", "Shaders"):
                    if (desc.parent / child).is_dir():
                        shutil.copytree(desc.parent / child, dest / child,
                                        ignore=shutil.ignore_patterns("*.pdb", "*.lib", "*.exp", "*.patch_*"))
                if read(desc).get("Modules") and (desc.parent / "Content").is_dir():
                    # Native class defaults may load plugin assets by string, outside package imports.
                    shutil.copytree(desc.parent / "Content", dest / "Content",
                                    ignore=shutil.ignore_patterns(".svn", ".git"))
                for dep in read(desc).get("Plugins", []):
                    if dep.get("Enabled") and dep["Name"] in self.plugins:
                        local_plugins.add(dep["Name"])
                enabled.add(name)
                staged.add(name)
        for mount in sorted(mounts):
            if mount == "Game":
                content = host / "Content"
            else:
                content = host / "Plugins" / mount / "Content"
            content.mkdir(parents=True, exist_ok=True)
        for package in packages:
            mount, *parts = package_parts(package)
            src = self.source_file(package)
            if src is None:
                raise ValueError(f"Saved dependency disappeared: {package}")
            content = host / "Content" if mount == "Game" else host / "Plugins" / mount / "Content"
            target = content.joinpath(*parts).with_suffix(src.suffix)
            target.parent.mkdir(parents=True, exist_ok=True)
            for ext in (src.suffix, ".uexp", ".ubulk", ".uptnl", ".m.ubulk"):
                item = src.with_suffix(ext)
                if item.is_file():
                    shutil.copyfile(item, target.with_suffix(ext))
        descriptor = {"FileVersion": 3, "DisableEnginePluginsByDefault": True,
                      "Plugins": [{"Name": n, "Enabled": True} for n in sorted(enabled)]}
        project = host / (self.project.name if modules else "Review.uproject")
        if modules:
            _stage_runtime_data(self.project.parent, host)
            platform = self.editor.parent.name
            binaries = self.project.parent / "Binaries" / platform
            manifest = binaries / (self.editor.stem + ".modules")
            if not manifest.is_file():
                raise ValueError("The effect uses project-native classes; no matching compiled Editor modules were found")
            build = read(manifest)
            dest = host / "Binaries" / platform
            dest.mkdir(parents=True)
            build["Modules"] = {m["Name"]: build["Modules"][m["Name"]] for m in modules}
            for filename in build["Modules"].values():
                shutil.copyfile(binaries / filename, dest / filename)
            for dll in binaries.glob("*.dll"):
                if not dll.name.startswith("UnrealEditor-"):
                    shutil.copyfile(dll, dest / dll.name)
            dump(dest / manifest.name, build)
            descriptor["Modules"] = modules
        dump(project, descriptor)
        return project

    def invoke(self, phase, host, request, graphical=False, timeout=300):
        request_path = self.run_dir / (phase + "-request.json")
        result_path = self.run_dir / (phase + "-result.json")
        dump(request_path, request)
        entry = Path(__file__).with_name("native.py")
        bootstrap = self.run_dir / (phase + ".py")
        bootstrap.write_text(
            "import runpy\nrunpy.run_path(" + repr(str(entry)) + ", init_globals="
            + repr({"phase": phase, "request_file": str(request_path), "result_file": str(result_path)})
            + ")\n", encoding="utf-8")
        binary = self.editor
        args = ["-ExecutePythonScript=" + str(bootstrap), "-RenderOffscreen"] if graphical else [
            "-run=pythonscript", "-script=" + str(bootstrap), "-NullRHI", "-NoShaderCompile"]
        if not graphical:
            cmd = binary.with_name(binary.stem + "-Cmd" + binary.suffix)
            if cmd.is_file():
                binary = cmd
        args += ["-unattended", "-NoSplash", "-NoSound", "-NoAutoSave", "-NoLiveCoding", "-nop4",
                 "-NoSourceControl", "-NoCrashDialog", "-NoAssetRegistryCache",
                 "-UserDir=" + str(host.parent / "User"), "-abslog=" + str(self.run_dir / (phase + ".log"))]
        with (self.run_dir / (phase + "-console.log")).open("wb") as stream:
            proc = subprocess.run([str(binary), str(host), *args, *self.switches], cwd=host.parent,
                                  stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT, timeout=timeout,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if not result_path.is_file():
            raise RuntimeError(f"UE exited {proc.returncode} without {phase} evidence. See {self.run_dir / (phase + '.log')}")
        result = read(result_path)
        if proc.returncode and result.get("status") in {"ok", "verified"}:
            raise RuntimeError(f"UE exited {proc.returncode} during {phase}. See {self.run_dir / (phase + '.log')}")
        return result
