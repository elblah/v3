"""Runtime toggle for the remote_browser plugin (/remote-browser on|off).

The plugin only registers anything when REMOTE_BROWSER_URL and
REMOTE_BROWSER_TOKEN were both set at process start. With them set, the
command removes/re-adds the three tools in both the tool manager and the
plugin system, then refreshes tool tokens + system prompt. The URL/token
values must never appear in any handler output.
"""

import importlib.util
import types
from pathlib import Path

import pytest

PLUGIN = Path(__file__).parent.parent / "aicoder" / "plugins" / "remote_browser.py"

URL = "http://127.0.0.1:17500"
TOKEN = "secret-token-xyz-123"
ALL_TOOLS = ["remote_browser_help", "remote_browser_workers", "remote_browser_call"]


class FakeApp:
    def __init__(self):
        self.tool_manager = types.SimpleNamespace(tools={})
        self.plugin_system = types.SimpleNamespace(tools={})
        self.refresh_calls = []

    def _calculate_tool_tokens(self):
        self.refresh_calls.append("_calculate_tool_tokens")

    def rebuild_system_prompt(self):
        self.refresh_calls.append("rebuild_system_prompt")


class FakeCtx:
    def __init__(self, app):
        self.app = app
        self.registered_tools = []
        self.commands = {}

    def register_tool(self, name=None, fn=None, description=None,
                      parameters=None, auto_approved=False, **kwargs):
        self.registered_tools.append(name)

    def register_command(self, name, handler, description=None):
        self.commands[name] = handler


def _load():
    spec = importlib.util.spec_from_file_location("test_remote_browser", PLUGIN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def harness(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("REMOTE_BROWSER_URL", URL)
    monkeypatch.setenv("REMOTE_BROWSER_TOKEN", TOKEN)
    monkeypatch.delenv("TOOLS_ALLOW", raising=False)
    monkeypatch.delenv("TOOLS_DENY", raising=False)
    app = FakeApp()
    ctx = FakeCtx(app)
    module = _load()
    module.create_plugin(ctx)
    return module, app, ctx


def test_env_set_registers_tools_in_both_stores_and_command(harness):
    module, app, ctx = harness
    for name in ALL_TOOLS:
        assert name in app.tool_manager.tools
        assert name in app.plugin_system.tools
    assert "remote-browser" in ctx.commands
    assert "rb" in ctx.commands
    # Direct dict writes, not the register_tool fallback path.
    assert ctx.registered_tools == []
    # Function identity preserved in both shapes.
    assert app.tool_manager.tools["remote_browser_call"]["execute"] is module.remote_browser_call
    assert app.plugin_system.tools["remote_browser_call"]["fn"] is module.remote_browser_call


def test_env_unset_registers_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("REMOTE_BROWSER_URL", URL)
    monkeypatch.delenv("REMOTE_BROWSER_TOKEN", raising=False)
    app = FakeApp()
    ctx = FakeCtx(app)
    module = _load()
    module.create_plugin(ctx)
    assert app.tool_manager.tools == {}
    assert app.plugin_system.tools == {}
    assert ctx.commands == {}
    assert ctx.registered_tools == []


def test_off_removes_tools_and_refreshes(harness):
    module, app, ctx = harness
    out = module._handle_remote_browser_command("off")
    assert "DISABLED" in out
    for name in ALL_TOOLS:
        assert name not in app.tool_manager.tools
        assert name not in app.plugin_system.tools
    assert app.refresh_calls == ["_calculate_tool_tokens", "rebuild_system_prompt"]


def test_off_then_on_restores(harness):
    module, app, ctx = harness
    module._handle_remote_browser_command("off")
    out = module._handle_remote_browser_command("on")
    assert "ENABLED" in out
    for name in ALL_TOOLS:
        assert name in app.tool_manager.tools
        assert name in app.plugin_system.tools


def test_on_when_already_on_is_idempotent_no_refresh(harness):
    module, app, ctx = harness
    out = module._handle_remote_browser_command("on")
    assert "ENABLED" in out
    assert app.refresh_calls == []


def test_status_reports_state(harness):
    module, app, ctx = harness
    assert "ENABLED (configured)" in module._handle_remote_browser_command("status")
    module._handle_remote_browser_command("off")
    out = module._handle_remote_browser_command("status")
    assert "DISABLED (configured)" in out


def test_unknown_and_empty_args(harness):
    module, app, ctx = harness
    assert "Unknown subcommand: frobnicate" in module._handle_remote_browser_command("frobnicate")
    assert "/remote-browser [on|off|status|help]" in module._handle_remote_browser_command("frobnicate")
    for empty in ("", "   ", "help"):
        out = module._handle_remote_browser_command(empty)
        assert "/remote-browser on" in out
        assert "Alias: /rb" in out


def test_case_insensitive_off(harness):
    module, app, ctx = harness
    out = module._handle_remote_browser_command("OFF")
    assert "DISABLED" in out
    assert "remote_browser_call" not in app.tool_manager.tools


def test_on_refused_after_token_removed(harness, monkeypatch):
    module, app, ctx = harness
    module._handle_remote_browser_command("off")
    monkeypatch.delenv("REMOTE_BROWSER_TOKEN")
    out = module._handle_remote_browser_command("on")
    assert "stays DISABLED" in out
    assert "REMOTE_BROWSER_TOKEN" in out
    assert "remote_browser_call" not in app.tool_manager.tools
    status = module._handle_remote_browser_command("status")
    assert "NOT configured" in status


def test_tools_deny_blocks_enable(harness, monkeypatch):
    module, app, ctx = harness
    module._handle_remote_browser_command("off")
    monkeypatch.setenv("TOOLS_DENY", ",".join(ALL_TOOLS))
    out = module._handle_remote_browser_command("on")
    assert "stays DISABLED" in out
    assert "TOOLS_ALLOW/TOOLS_DENY" in out
    for name in ALL_TOOLS:
        assert name not in app.tool_manager.tools


def test_no_url_or_token_leaks_in_any_output(harness):
    module, app, ctx = harness
    outputs = [
        module._handle_remote_browser_command(""),
        module._handle_remote_browser_command("help"),
        module._handle_remote_browser_command("status"),
        module._handle_remote_browser_command("off"),
        module._handle_remote_browser_command("status"),
        module._handle_remote_browser_command("on"),
        module._handle_remote_browser_command("bogus"),
    ]
    for out in outputs:
        assert TOKEN not in out
        assert URL not in out
        assert "127.0.0.1" not in out


def test_cfg_does_not_pull_in_urllib(harness, monkeypatch):
    """Plugin load must stay cheap: parsing the base URL by hand keeps
    urllib (about a fifth of a second here) out of startup."""
    module, _app, _ctx = harness
    module._urllib_modules = None

    def boom():
        raise AssertionError("plugin load must not import urllib")

    monkeypatch.setattr(module, "_get_urllib", boom)
    assert module._cfg() == (URL, TOKEN)


def test_base_url_validation(harness):
    module, _app, _ctx = harness
    assert module._valid_base("http://127.0.0.1:17500")
    assert module._valid_base("https://hub.example.com/base")
    assert not module._valid_base("ftp://hub.example.com")
    assert not module._valid_base("hub.example.com")
    assert not module._valid_base("http://")
    assert not module._valid_base("http:///path")
