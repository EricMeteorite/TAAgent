import argparse
import json

from . import evaluate_pie_trace, run_pie_regression


def main(argv=None):
    parser = argparse.ArgumentParser(description="TAAgent Unreal PIE regression runner")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Start PIE and evaluate the saved map")
    run.add_argument("--config", required=True, help="Path to the JSON configuration")
    run.add_argument("--output-dir", help="Evidence directory, relative to the configuration or absolute")
    evaluate = commands.add_parser("evaluate", help="Evaluate an existing .utrace without starting UE")
    evaluate.add_argument("--config", required=True, help="Path to the JSON configuration")
    evaluate.add_argument("--trace", required=True, help="Trace file, relative to the configuration or absolute")
    commands.add_parser("serve", help="Start the stdio MCP server")
    args = parser.parse_args(argv)
    if args.command == "serve":
        from .server import mcp
        mcp.run(transport="stdio")
        return 0
    try:
        if args.command == "run":
            result = run_pie_regression(args.config, args.output_dir)
        else:
            result = evaluate_pie_trace(args.config, args.trace)
    except (OSError, ValueError) as exc:
        result = {"status": "unverified", "reasons": [str(exc)]}
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return {"pass": 0, "fail": 1, "unverified": 2}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
