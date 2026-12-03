"""Shared filesystem operations for isolated Blueprint reads and edits."""

import hashlib
import json

from mcps.ue_pie_regression.oracle import package_path


def write_json(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    temporary.replace(path)


def file_digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def blueprint_file(project_dir, blueprint, *, level=False):
    mount, _, relative = package_path(blueprint).lstrip("/").partition("/")
    if mount != "Game":
        raise ValueError("The native layout writer requires a /Game Blueprint")
    content = project_dir / "Content"
    asset = (content / (relative + (".umap" if level else ".uasset"))).resolve(strict=True)
    if not asset.is_file() or not asset.is_relative_to(content):
        raise ValueError("The editable Blueprint must be a file inside the staged project")
    return asset
