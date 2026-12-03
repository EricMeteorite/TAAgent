"""Create an independent, writable copy of a saved Unreal project."""

import os
import shutil
import stat
from pathlib import Path


_GENERATED = {"saved", "intermediate", "deriveddatacache"}
_METADATA = {".git", ".svn", ".hg", ".vs", ".idea", ".taagent-local"}


def stage_project(project: Path, destination: Path) -> Path:
    project = Path(project).resolve(strict=True)
    if not project.is_file() or project.suffix.lower() != ".uproject":
        raise ValueError("Expected a saved .uproject file")
    source = project.parent
    destination = Path(destination).resolve()
    if destination.is_relative_to(source):
        raise ValueError("The staged project directory must be outside the source project")

    def ignore(directory, names):
        current = Path(directory)
        # Plugins have their own Intermediate and Saved folders. A folder named
        # Saved under Content, for example, may contain real game assets.
        project_or_plugin = current == source or any(current.glob("*.uplugin"))
        return {name for name in names if name.casefold() in _METADATA
                or (project_or_plugin and name.casefold() in _GENERATED)}

    def copy_tree(src, dst):
        dst.mkdir()
        with os.scandir(src) as entries:
            children = list(entries)
        skipped = ignore(src, [entry.name for entry in children])
        for entry in children:
            if entry.name in skipped:
                continue
            info = entry.stat(follow_symlinks=False)
            if (entry.is_symlink() or getattr(info, "st_file_attributes", 0)
                    & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
                raise ValueError(f"Cannot stage linked project content independently: {entry.path}")
            target = dst / entry.name
            if entry.is_dir(follow_symlinks=False):
                copy_tree(Path(entry.path), target)
            elif entry.is_file(follow_symlinks=False):
                shutil.copy2(entry.path, target)
                # Source-control read-only bits on a copy must not prevent UE saving it.
                target.chmod(target.stat().st_mode | stat.S_IWRITE)
            else:
                raise ValueError(f"Unsupported project entry: {entry.path}")

    copy_tree(source, destination)
    return destination / project.name
