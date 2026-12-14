import builtins
import json
from types import SimpleNamespace

from aicoder.core.tool_manager import LazyToolDefinition, ToolManager


def test_metadata_does_not_import_implementation(monkeypatch):
    imports = []
    real_import = builtins.__import__
    execute = lambda args: args
    module = SimpleNamespace(TOOL_DEFINITION={"execute": execute})

    def fake_import(name, *args, **kwargs):
        if name == "aicoder.tools.internal.example":
            imports.append(name)
            return module
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    manager = SimpleNamespace(plugin_system=None)
    definition = LazyToolDefinition("example", {"description": "Example"}, manager)

    assert definition.get("description") == "Example"
    assert definition["description"] == "Example"
    assert imports == []

    assert definition.get("execute") is execute
    assert definition["execute"] is execute
    assert imports == ["aicoder.tools.internal.example"]


def test_implementation_receives_current_plugin_system(monkeypatch):
    real_import = builtins.__import__
    plugin_systems = []
    module = SimpleNamespace(
        TOOL_DEFINITION={"execute": lambda args: args},
        set_plugin_system=plugin_systems.append,
    )

    def fake_import(name, *args, **kwargs):
        if name == "aicoder.tools.internal.example":
            return module
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    first_plugin_system = object()
    manager = SimpleNamespace(plugin_system=first_plugin_system)
    definition = LazyToolDefinition("example", {}, manager)

    definition.get("execute")
    assert plugin_systems == [first_plugin_system]


def test_shallow_copy_preserves_lazy_loader(monkeypatch):
    imports = []
    real_import = builtins.__import__
    execute = lambda args: args
    module = SimpleNamespace(TOOL_DEFINITION={"execute": execute})

    def fake_import(name, *args, **kwargs):
        if name == "aicoder.tools.internal.example":
            imports.append(name)
            return module
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    manager = SimpleNamespace(plugin_system=None)
    original = LazyToolDefinition("example", {"description": "Example"}, manager)
    copied = original.copy()

    assert copied is not original
    assert isinstance(copied, LazyToolDefinition)
    assert copied.manager is manager
    assert imports == []
    assert copied.get("execute") is execute
    assert imports == ["aicoder.tools.internal.example"]


def test_tools_manager_disable_enable_preserves_lazy_execution(tmp_path):
    from aicoder.plugins import tools_manager

    manager = ToolManager(SimpleNamespace())
    commands = {}
    ctx = SimpleNamespace(
        app=SimpleNamespace(tool_manager=manager),
        register_command=lambda name, handler, **kwargs: commands.update(
            {name: handler}
        ),
    )
    tools_manager.create_plugin(ctx)

    assert "has been disabled" in commands["/tools"]("disable list_directory")
    assert "list_directory" not in manager.tools
    assert "has been enabled" in commands["/tools"]("enable list_directory")

    result = manager.execute_tool_call(
        {
            "id": "list-after-enable",
            "function": {
                "name": "list_directory",
                "arguments": json.dumps(
                    {"path": str(tmp_path), "max_depth": 1}
                ),
            },
        }
    )
    assert result["success"] is True


def test_confidence_schema_copy_preserves_lazy_loader(monkeypatch):
    from aicoder.plugins.confidence_monitor import create_plugin

    imports = []
    real_import = builtins.__import__
    execute = lambda args: args
    module = SimpleNamespace(TOOL_DEFINITION={"execute": execute})

    def fake_import(name, *args, **kwargs):
        if name == "aicoder.tools.internal.example":
            imports.append(name)
            return module
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    monkeypatch.setenv("MONITOR_CONFIDENCE_LEVEL", "1")
    hooks = {}
    ctx = SimpleNamespace(register_hook=hooks.__setitem__)
    create_plugin(ctx)

    manager = SimpleNamespace(plugin_system=None)
    original = LazyToolDefinition(
        "example",
        {"parameters": {"properties": {}, "required": []}},
        manager,
    )
    tools = hooks["modify_tool_definitions"]({"example": original})
    copied = tools["example"]

    assert copied is not original
    assert copied.manager is manager
    assert imports == []
    assert "confidence" in copied["parameters"]["properties"]
    assert copied.get("execute") is execute
    assert imports == ["aicoder.tools.internal.example"]
