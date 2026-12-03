import argparse
import json

from . import find_blueprint_layout_selection, run_blueprint_layout_regression


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run an isolated Blueprint layout and PIE regression")
    parser.add_argument("--config", required=True, help="Path to the workflow JSON configuration")
    parser.add_argument("--output-dir", help="Evidence parent directory outside the source UE project")
    parser.add_argument("--find", action="store_true", help="Only locate matching Blueprint nodes")
    parser.add_argument("--selection-request", help="Override the JSON selection with a node description")
    args = parser.parse_args(argv)
    operation = find_blueprint_layout_selection if args.find else run_blueprint_layout_regression
    result = operation(args.config, output_dir=args.output_dir, selection_request=args.selection_request)
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return {"pass": 0, "fail": 1, "unverified": 2}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
