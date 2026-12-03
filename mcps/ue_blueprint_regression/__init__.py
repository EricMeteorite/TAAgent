"""Public entry point for an isolated Blueprint layout and PIE regression."""

import json
from pathlib import Path
import tempfile


def _load_inputs(config_path, output_dir, selection_request):
    path = Path(config_path).expanduser().resolve()
    with path.open(encoding="utf-8-sig") as stream:
        config = json.load(stream)
    if not isinstance(config, dict):
        raise ValueError("The configuration must be a JSON object")
    for field in ("editor_exe", "project"):
        value = config.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Missing configuration path: {field}")
        config[field] = str((path.parent / Path(value).expanduser()).resolve())
    if selection_request is not None:
        if not isinstance(selection_request, str) or not selection_request.strip():
            raise ValueError("selection_request must be a nonempty string")
        config.pop("selection", None)
        config["selection_request"] = selection_request.strip()
    if output_dir is None:
        dest = Path(tempfile.gettempdir()) / "TAAgentBlueprintRegression"
    elif output_dir.strip():
        dest = path.parent / Path(output_dir).expanduser()
    else:
        raise ValueError("output_dir cannot be blank")
    return config, dest.resolve()


def find_blueprint_layout_selection(
    config_path: str, selection_request: str | None = None, output_dir: str | None = None,
) -> dict:
    """Find Blueprint layout candidates from a description without editing assets or running PIE.

    config_path provides the editor, .uproject and map. Provide blueprint for a standalone asset,
    or level_blueprint=true for the persistent level's EventGraph (graph can select another named graph).
    selection_request supplies a description. A unique result returns its node GUIDs. Ambiguous level
    results include candidate triggers, target values and boundary connections.
    """
    try:
        config, dest = _load_inputs(config_path, output_dir, selection_request)
        from .discover import locate_blueprint_selection
        return locate_blueprint_selection(config, dest)
    except (OSError, ValueError) as exc:
        return {"status": "unverified", "resolution": "unverified",
                "selection": [], "candidates": [], "reasons": [str(exc)]}


def run_blueprint_layout_regression(
    config_path: str, output_dir: str | None = None, selection_request: str | None = None,
) -> dict:
    """Copy a UE project, arrange selected Blueprint nodes, and compare baseline and edited PIE evidence.

    config_path is the JSON file describing the project, graph selection, test map, and expected
    component world scales/material slot assignments, or a paired key interaction. Use
    level_blueprint=true and explicit node selection for a persistent level's graph.
    output_dir is an optional evidence
    parent outside the source project.
    Relative paths resolve against the configuration file's directory.
    selection_request can override the configured selection with a description.
    """
    try:
        config, dest = _load_inputs(config_path, output_dir, selection_request)
        from .workflow import run_blueprint_regression
        return run_blueprint_regression(config, dest)
    except (OSError, ValueError) as exc:
        return {"status": "unverified", "reasons": [str(exc)]}
