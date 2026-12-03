"""Command-line entry point for the TAAgent Blueprint layout planner."""

from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mcps.ue_blueprint_regression.layout import Node, Pin, main, parse_graph, plan_layout


if __name__ == "__main__":
    raise SystemExit(main())
