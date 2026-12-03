"""Edit a persistent level's Blueprint graph in an independently staged map."""

from .ui import BlueprintEditorSession
from .asset_positions import _check_single_file
from .level_package import save_level_positions


class LevelGraphEditorSession(BlueprintEditorSession):
    """Cold-export and verify a graph owned by the persistent LevelScriptBlueprint."""

    _asset_suffix = ".umap"

    def __init__(self, editor_exe, staged_project, map_path, graph_name="EventGraph", **options):
        super().__init__(editor_exe, staged_project, map_path, graph_name, map_path=map_path, **options)

    @staticmethod
    def _graph_path(package, leaf, graph_name):
        return f"{package}.{leaf}:PersistentLevel.{leaf}.{graph_name}"

    def _write_positions(self, moves):
        _check_single_file(self.asset)
        save_level_positions(self.asset, self.graph_path, moves, self._hash, self.evidence)
