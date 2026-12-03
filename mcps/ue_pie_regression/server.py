from fastmcp import FastMCP

from . import evaluate_pie_trace, run_pie_regression
from .interaction import run_pie_input_comparison


mcp = FastMCP(name="TAAgent PIE Regression")
mcp.tool(run_pie_regression)
mcp.tool(evaluate_pie_trace)
mcp.tool(run_pie_input_comparison)
