"""
plugin_help.py - Show a plugin's full module docstring

Commands:
  /plugin-help <id>  - Print header + module docstring of a plugin file
  /plugin-help       - List plugins and show usage

Alias: /ph (= /plugin-help)

The docstring is read straight from the plugin file on disk (ast), so it
works for every loaded or failed plugin listed by /plugins list.
"""
import ast
import functools
import os

_SOURCE_LABELS = {
    "local": "project",
    "global": "global",
    "bundled": "internal",
}


def _entries(ctx):
    if ctx and ctx.app and ctx.app.plugin_system:
        return ctx.app.plugin_system.plugin_info
    return []


def _read_docstring(path: str):
    """Return the module docstring of a python file, or None."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
    except (OSError, SyntaxError, ValueError):
        return None
    return ast.get_docstring(tree)


def _list_ids(ctx) -> str:
    entries = sorted(_entries(ctx), key=lambda e: e["id"])
    ids = ", ".join(e["id"] for e in entries)
    return f"Plugins: {ids}\nUsage: /plugin-help <id>"


def _plugin_help(plugin_id: str, ctx) -> str:
    if not plugin_id:
        return _list_ids(ctx)

    matches = [e for e in _entries(ctx) if e["id"] == plugin_id]
    if not matches:
        return f"Plugin not found: {plugin_id}\n{_list_ids(ctx)}"

    blocks = []
    for entry in matches:
        label = _SOURCE_LABELS.get(entry["source"], entry["source"])
        lines = [
            f"Name: {entry['name']}",
            f"ID: {entry['id']}",
            f"Source: {label}",
            f"File: {entry['path']}",
        ]
        if entry["error"]:
            lines.append(f"Error: {entry['error']}")
        lines.append("-" * 40)
        doc = None
        if entry["path"] and os.path.exists(entry["path"]):
            doc = _read_docstring(entry["path"])
        if doc:
            lines.append(doc.strip())
        else:
            lines.append(entry["description"] or "(no docstring)")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _handle_plugin_help(args: str, ctx=None) -> str:
    return _plugin_help(args.strip(), ctx)


def create_plugin(
    ctx,
    name="Plugin Help",
    description="Print a plugin's module docstring (/plugin-help <id>)",
):
    handler = functools.partial(_handle_plugin_help, ctx=ctx)
    ctx.register_command("plugin-help", handler, "Print a plugin's module docstring")
    ctx.register_command("ph", handler, "Alias for /plugin-help")
    return {}
