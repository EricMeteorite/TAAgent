"""
Unreal Render MCP Server Entry Point

FastMCP server for Unreal Engine rendering operations.
"""

import sys
import os

# Ensure current directory is in path for imports when running as script
_current_dir = os.path.dirname(os.path.abspath(__file__))
if _current_dir not in sys.path:
    sys.path.insert(0, _current_dir)
if not __package__:
    # Direct launches must use tools from this checkout even if another version is installed.
    sys.path.insert(1, os.path.dirname(os.path.dirname(_current_dir)))

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import gettempdir
from typing import AsyncIterator, Dict, Any

from fastmcp import FastMCP
from mcps.ue_blueprint_regression import find_blueprint_layout_selection, run_blueprint_layout_regression
from mcps.ue_pie_regression import run_pie_regression
from mcps.ue_pie_regression.interaction import run_pie_input_comparison
from mcps.ue_niagara_ui import convert_niagara_to_ui, find_niagara_effects, search_niagara_catalog

# Use absolute imports for MCP runtime compatibility
from connection import reset_unreal_connection
from tools import (
    # Material
    build_material_graph,
    get_material_graph,
    # Texture
    import_texture,
    # Mesh
    import_fbx,
    # Actor
    spawn_actor,
    delete_actor,
    get_actors,
    set_actor_properties,
    get_actor_properties,
    batch_spawn_actors,
    batch_delete_actors,
    batch_set_actors_properties,
    # Asset
    create_asset,
    delete_asset,
    set_asset_properties,
    get_asset_properties,
    get_assets,
    batch_create_assets,
    batch_set_assets_properties,
    # Niagara
    get_niagara_graph,
    update_niagara_graph,
    get_niagara_emitter,
    update_niagara_emitter,
    get_niagara_compiled_code,
    get_niagara_particle_attributes,
    bake_niagara_system,
    # Viewport
    get_viewport_screenshot,
    set_viewport_camera,
    get_viewport_camera,
    # Editor
    get_editor_context,
    get_open_asset_editors,
    get_selected_assets,
    get_selected_actors,
    open_asset,
    focus_asset_editor,
    close_asset_editors,
    save_asset,
    create_level,
    load_level,
    save_current_level,
    get_current_level,
    # Unreal Insights
    list_unreal_insights_traces,
    get_unreal_insights_timing_summary,
    export_unreal_insights_timing_events,
    # Blueprint
    analyze_blueprint_graph,
    create_blueprint_variable,
    delete_blueprint_variable,
    get_blueprint_info,
    read_blueprint_content,
    set_blueprint_variable_properties,
    update_blueprint,
)


_checkout = Path(__file__).resolve().parents[2]
_default_runtime = _checkout / ".taagent-local" if (_checkout / "pyproject.toml").is_file() else Path(gettempdir()) / "TAAgent"
_log_dir = Path(os.environ.get("TAAGENT_RUNTIME_ROOT") or _default_runtime) / "logs"
try:
    _log_dir.mkdir(parents=True, exist_ok=True)
    _log_handler = logging.FileHandler(_log_dir / "unreal_render_mcp.log", encoding="utf-8")
except OSError:
    _log_handler = logging.StreamHandler(sys.stderr)

logging.basicConfig(
    level=logging.DEBUG,
    format='%(asctime)s - %(name)s - %(levelname)s - [%(filename)s:%(lineno)d] - %(message)s',
    handlers=[_log_handler],
)
logger = logging.getLogger("UnrealRenderMCP")


@asynccontextmanager
async def server_lifespan(server: FastMCP) -> AsyncIterator[Dict[str, Any]]:
    logger.info("Unreal Render MCP server starting up")
    logger.info("Connection will be established lazily on first tool call")

    try:
        yield {}
    finally:
        reset_unreal_connection()
        logger.info("Unreal Render MCP server shut down")


# Initialize server
mcp = FastMCP(
    "UnrealRenderMCP",
    lifespan=server_lifespan
)

mcp.tool()(run_pie_regression)
mcp.tool()(run_pie_input_comparison)
mcp.tool()(run_blueprint_layout_regression)
mcp.tool()(find_blueprint_layout_selection)
mcp.tool()(find_niagara_effects)
mcp.tool()(search_niagara_catalog)
mcp.tool()(convert_niagara_to_ui)


# ============================================================================
# Register Material Tools
# ============================================================================

mcp.tool()(build_material_graph)
mcp.tool()(get_material_graph)


# ============================================================================
# Register Texture Tools
# ============================================================================

mcp.tool()(import_texture)


# ============================================================================
# Register Mesh Tools
# ============================================================================

mcp.tool()(import_fbx)


# ============================================================================
# Register Actor Tools
# ============================================================================

mcp.tool()(spawn_actor)
mcp.tool()(delete_actor)
mcp.tool()(get_actors)
mcp.tool()(set_actor_properties)
mcp.tool()(get_actor_properties)
mcp.tool()(batch_spawn_actors)
mcp.tool()(batch_delete_actors)
mcp.tool()(batch_set_actors_properties)


# ============================================================================
# Register Asset Tools
# ============================================================================

mcp.tool()(create_asset)
mcp.tool()(delete_asset)
mcp.tool()(set_asset_properties)
mcp.tool()(get_asset_properties)
mcp.tool()(get_assets)
mcp.tool()(batch_create_assets)
mcp.tool()(batch_set_assets_properties)


# ============================================================================
# Register Niagara Tools
# ============================================================================

mcp.tool()(get_niagara_graph)
mcp.tool()(update_niagara_graph)
mcp.tool()(get_niagara_emitter)
mcp.tool()(update_niagara_emitter)
mcp.tool()(get_niagara_compiled_code)
mcp.tool()(get_niagara_particle_attributes)
mcp.tool()(bake_niagara_system)


# ============================================================================
# Register Viewport Tools
# ============================================================================

mcp.tool()(get_viewport_screenshot)
mcp.tool()(set_viewport_camera)
mcp.tool()(get_viewport_camera)


# ============================================================================
# Register Editor Tools
# ============================================================================

mcp.tool()(get_editor_context)
mcp.tool()(get_open_asset_editors)
mcp.tool()(get_selected_assets)
mcp.tool()(get_selected_actors)
mcp.tool()(open_asset)
mcp.tool()(focus_asset_editor)
mcp.tool()(close_asset_editors)
mcp.tool()(save_asset)
mcp.tool()(create_level)
mcp.tool()(load_level)
mcp.tool()(save_current_level)
mcp.tool()(get_current_level)


# ============================================================================
# Register Unreal Insights Tools
# ============================================================================

mcp.tool()(list_unreal_insights_traces)
mcp.tool()(get_unreal_insights_timing_summary)
mcp.tool()(export_unreal_insights_timing_events)


# ============================================================================
# Register Blueprint Tools
# ============================================================================

mcp.tool()(create_blueprint_variable)
mcp.tool()(delete_blueprint_variable)
mcp.tool()(get_blueprint_info)
mcp.tool()(read_blueprint_content)
mcp.tool()(analyze_blueprint_graph)
mcp.tool()(set_blueprint_variable_properties)
mcp.tool()(update_blueprint)


# ============================================================================
# Main Entry Point
# ============================================================================

if __name__ == "__main__":
    mcp.run()
