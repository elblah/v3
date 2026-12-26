"""Tests for the /plugin-help command (prints a plugin's module docstring)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from aicoder.plugins import plugin_help as ph_mod


FAKE_PLUGIN_DOC = """demo.py - Demo plugin

Env vars:
  DEMO_MODE=1 enables demo mode

Commands:
  /demo - run demo
"""


class FakePluginSystem:
    def __init__(self):
        self.plugin_info = []


class FakeApp:
    def __init__(self):
        self.plugin_system = FakePluginSystem()


class FakeCtx:
    def __init__(self):
        self.app = FakeApp()
        self.commands = {}

    def register_command(self, name, fn, description=None):
        self.commands[name] = fn


def _make_entry(tmp_path, plugin_id, source="bundled", error=None, with_file=True):
    path = ""
    if with_file:
        p = tmp_path / f"{plugin_id}.py"
        p.write_text(f'"""{FAKE_PLUGIN_DOC}"""\n', encoding="utf-8")
        path = str(p)
    return {
        "id": plugin_id,
        "name": plugin_id.title(),
        "description": "first line only",
        "source": source,
        "path": path,
        "error": error,
    }


def _setup(tmp_path):
    ctx = FakeCtx()
    ctx.app.plugin_system.plugin_info.append(_make_entry(tmp_path, "demo"))
    ph_mod.create_plugin(ctx)
    return ctx


def test_registers_command_and_alias(tmp_path):
    ctx = _setup(tmp_path)
    assert "plugin-help" in ctx.commands
    assert "ph" in ctx.commands
    assert ctx.commands["ph"] is ctx.commands["plugin-help"]


def test_prints_full_docstring(tmp_path):
    ctx = _setup(tmp_path)
    out = ctx.commands["plugin-help"]("demo")
    assert "Name: Demo" in out
    assert "Source: internal" in out
    assert "Env vars:" in out
    assert "DEMO_MODE=1 enables demo mode" in out
    assert "/demo - run demo" in out


def test_no_arg_lists_ids(tmp_path):
    ctx = _setup(tmp_path)
    out = ctx.commands["plugin-help"]("")
    assert "demo" in out
    assert "/plugin-help <id>" in out


def test_unknown_id(tmp_path):
    ctx = _setup(tmp_path)
    out = ctx.commands["plugin-help"]("nope")
    assert out.startswith("Plugin not found: nope")
    assert "demo" in out


def test_missing_file_falls_back_to_description(tmp_path):
    ctx = FakeCtx()
    ctx.app.plugin_system.plugin_info.append(
        _make_entry(tmp_path, "broken", with_file=False, error="no create_plugin()")
    )
    ph_mod.create_plugin(ctx)
    out = ctx.commands["plugin-help"]("broken")
    assert "Error: no create_plugin()" in out
    assert "first line only" in out


def test_syntax_error_falls_back(tmp_path):
    p = tmp_path / "syntaxerr.py"
    p.write_text("def broken(:\n", encoding="utf-8")
    ctx = FakeCtx()
    ctx.app.plugin_system.plugin_info.append({
        "id": "syntaxerr",
        "name": "syntaxerr",
        "description": "fallback description",
        "source": "local",
        "path": str(p),
        "error": None,
    })
    ph_mod.create_plugin(ctx)
    out = ctx.commands["plugin-help"]("syntaxerr")
    assert "Source: project" in out
    assert "fallback description" in out
