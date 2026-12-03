"""Save a layout through Unreal's own text and binary package serializers."""

import hashlib
import os
import shutil
import tempfile
from pathlib import Path

from .native_editor import execute, file_argument
from .text_positions import edit_position_exports


def _check_single_file(asset):
    for suffix in (".uexp", ".ubulk", ".uptnl", ".m.ubulk"):
        if asset.with_suffix(suffix).exists():
            raise ValueError(f"Multi-file Unreal packages are unsupported: {asset.name}")


def update_positions(asset_file, graph_path, moves, *, editor, project, map_path, evidence_dir, timeout,
                     disable_plugins=()):
    """Publish a new .uasset only after UE has loaded and saved the edited text package."""
    if not any(move["from"] != move["to"] for move in moves):
        return
    asset = Path(asset_file).resolve(strict=True)
    content = (Path(project).resolve(strict=True).parent / "Content").resolve(strict=True)
    package = graph_path.split(".", 1)[0]
    if not asset.is_relative_to(content) or asset.suffix != ".uasset":
        raise ValueError("Expected a Blueprint file inside the staged Content folder")
    if package != "/Game/" + asset.relative_to(content).with_suffix("").as_posix():
        raise ValueError("Graph and staged asset package differ")
    _check_single_file(asset)
    mounted_text = asset.with_suffix(".utxt")
    if mounted_text.exists():
        raise ValueError(f"The staged asset already has a text package: {mounted_text}")

    work = Path(tempfile.mkdtemp(prefix="save-", dir=evidence_dir)).resolve()
    original_text = work / "before.utxt"
    edited_text = work / "edited.utxt"
    backup = work / "original.uasset"
    output_dir = work / "binary"
    output_dir.mkdir()
    candidate = output_dir / asset.name
    user_dir = work / "User"
    before_hash = hashlib.sha256(asset.read_bytes()).digest()

    def save_package(output, log_name):
        command = f"OBJ SAVEPACKAGE PACKAGE={package} FILE={file_argument(output)} SILENT=True"
        execute(editor, project, map_path, [command], user_dir=user_dir, log=work / log_name,
                timeout=timeout, disable_plugins=disable_plugins)
        if not output.is_file() or output.stat().st_size == 0:
            raise ValueError(f"UE did not save the requested package. See {work / log_name}")

    save_package(original_text, "export-text.log")
    shutil.copyfile(original_text, edited_text)
    edit_position_exports(edited_text, graph_path, moves)
    if hashlib.sha256(asset.read_bytes()).digest() != before_hash:
        raise ValueError("The staged asset changed during text export")

    # UE resolves the binary first if both formats are mounted. Park the original
    # outside Content, on the same volume, until the replacement is ready.
    os.rename(asset, backup)
    created_text = False
    published = False
    try:
        with mounted_text.open("xb") as output:
            created_text = True
            with edited_text.open("rb") as source:
                shutil.copyfileobj(source, output)
        save_package(candidate, "save-binary.log")
        _check_single_file(candidate)
        if asset.exists():
            raise ValueError("Another writer created a binary at the staged asset path")
        mounted_text.unlink()
        created_text = False
        os.rename(candidate, asset)
        published = True
    finally:
        try:
            if created_text:
                mounted_text.unlink(missing_ok=True)
        finally:
            if not published and not asset.exists():
                os.rename(backup, asset)
