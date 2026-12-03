"""Shared launch switches for the stock UE regression processes."""

import re


def disabled_plugin_switches(names=()):
    """Build the UE PluginManager switch from explicit plugin identifiers."""
    if not isinstance(names, (list, tuple)) or any(
        not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_]+", name) for name in names
    ):
        raise ValueError("disable_plugins must be an array of plugin names containing only letters, digits or underscores")
    # FPluginManager::ParsePluginsList splits this value on commas. Explicit
    # identifiers also avoid its optional wildcard and external list-file forms.
    return ["-DisablePlugins=" + ",".join(names)] if names else []
