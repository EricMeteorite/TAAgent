"""Run a Niagara UI workflow from a JSON request or search a saved catalog."""

import argparse
import json
from pathlib import Path

from . import convert_niagara_to_ui, find_niagara_effects, search_niagara_catalog
from .workspace import read


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["find", "convert", "search"])
    parser.add_argument("file", type=Path, help="JSON request, or a catalog for search")
    parser.add_argument("query", nargs="?", help="Search terms for a saved catalog")
    args = parser.parse_args()
    if args.operation == "search":
        if not args.query:
            parser.error("search requires a query")
        result = search_niagara_catalog(str(args.file), args.query)
    else:
        op = find_niagara_effects if args.operation == "find" else convert_niagara_to_ui
        result = op(**read(args.file))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] in {"verified", "found", "no_match"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
