"""Run and evaluate isolated Unreal Editor PIE regression tests."""

import json
from pathlib import Path


def _read_config(config_path):
    from .oracle import validate_config

    path = Path(config_path).expanduser().resolve()
    with path.open(encoding="utf-8-sig") as stream:
        config = json.load(stream)
    if not isinstance(config, dict):
        raise ValueError("The configuration must be a JSON object")
    validate_config(config)
    return path, config


def run_pie_regression(config_path: str, output_dir: str | None = None) -> dict:
    """Run PIE and check component world scales and/or static mesh material slots.

    Each case can specify expected_world_scale, or material_slot with either expected_material
    or expected_material_parent (a dynamic instance's immediate parent), or both assertions.
    Relative paths use the config's directory.
    """
    from .runner import run_regression

    path, config = _read_config(config_path)
    for key in ("editor_exe", "project"):
        value = config.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Missing configuration path: {key}")
        config[key] = str((path.parent / Path(value).expanduser()).resolve())
    if output_dir is None:
        dest = path.parent / "PIERegressionResults"
    else:
        if not output_dir.strip():
            raise ValueError("output_dir cannot be blank")
        dest = path.parent / Path(output_dir).expanduser()
    return run_regression(config, dest.resolve())


def evaluate_pie_trace(config_path: str, trace_path: str) -> dict:
    """Check a previously captured .utrace against a config. This only evaluates trace evidence."""
    from .oracle import evaluate_trace

    path, config = _read_config(config_path)
    trace = (path.parent / Path(trace_path).expanduser()).resolve()
    result = evaluate_trace(trace, config)
    return {**result, "evidence_scope": "trace_only"}
