"""Command-line entry point for comparing two UE Blueprint graph exports."""

from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mcps.ue_blueprint_regression.verify import (
    GUID, OBJECT_NAME, POSITION, checked_position, expected_positions, graph_index,
    main, object_records, parse_graph, read_text, resolve_name, set_changes, verify,
)


if __name__ == "__main__":
    raise SystemExit(main())
