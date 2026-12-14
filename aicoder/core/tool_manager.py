"""
Tool manager for AI Coder - Internal tools only

"""

import json
from typing import Dict, Any, Optional, List

from aicoder.core.config import Config
from aicoder.core.stats import Stats
from aicoder.core.tool_formatter import ToolFormatter
from aicoder.tools.internal.tool_definitions import TOOL_DEFINITIONS


_LAZY_TOOL_METHODS = frozenset(
    ("execute", "formatArguments", "validateArguments", "generatePreview")
)


class LazyToolDefinition(dict):
    """Internal tool metadata that imports its implementation on first use."""

    def __init__(self, name, definition, manager):
        super().__init__(definition)
        self.name = name
        self.manager = manager
        self.module = None
        self.loaded = False

    def _load(self):
        if self.loaded:
            return
        module = __import__(
            f"aicoder.tools.internal.{self.name}", fromlist=["TOOL_DEFINITION"]
        )
        self.update(
            (key, value)
            for key, value in module.TOOL_DEFINITION.items()
            if key in _LAZY_TOOL_METHODS
        )
        self.module = module
        set_plugin_system = getattr(module, "set_plugin_system", None)
        if set_plugin_system and self.manager.plugin_system is not None:
            set_plugin_system(self.manager.plugin_system)
        self.loaded = True

    def _copy_state_to(self, copied):
        copied.module = self.module
        copied.loaded = self.loaded
        return copied

    def __copy__(self):
        return self._copy_state_to(
            LazyToolDefinition(self.name, dict(self), self.manager)
        )

    def copy(self):
        return self.__copy__()

    def __deepcopy__(self, memo):
        import copy

        copied = LazyToolDefinition(
            self.name, copy.deepcopy(dict(self), memo), self.manager
        )
        return self._copy_state_to(copied)

    def get(self, key, default=None):
        if key in _LAZY_TOOL_METHODS:
            self._load()
        return super().get(key, default)

    def __getitem__(self, key):
        if key in _LAZY_TOOL_METHODS:
            self._load()
        return super().__getitem__(key)


class ToolManager:
    """Tool manager"""

    def __init__(self, stats: Stats):
        self.stats = stats
        self.tools: Dict[str, Dict[str, Any]] = {}
        self.plugin_system = None  # Will be set by aicoder

        # Register internal tools
        self._register_internal_tools()

    def set_plugin_system(self, plugin_system) -> None:
        """Set plugin system reference and initialize tools that need it"""
        self.plugin_system = plugin_system

        from aicoder.utils.file_utils import set_plugin_system as file_utils_set_plugin_system
        file_utils_set_plugin_system(plugin_system)

        for tool_def in self.tools.values():
            if isinstance(tool_def, LazyToolDefinition) and tool_def.loaded:
                set_plugin_system = getattr(tool_def.module, "set_plugin_system", None)
                if set_plugin_system:
                    set_plugin_system(plugin_system)

    def _register_internal_tools(self):
        """Register all internal tools (filtered by TOOLS_ALLOW and TOOLS_DENY)"""
        all_tools = {
            name: LazyToolDefinition(name, definition, self)
            for name, definition in TOOL_DEFINITIONS.items()
        }

        allowed = Config.tools_allow()
        if allowed is not None:
            # Only register allowed tools
            for name, tool_def in all_tools.items():
                if name in allowed:
                    self.tools[name] = tool_def
        else:
            # Register all tools
            self.tools.update(all_tools)

        # Filter by TOOLS_DENY (deny wins)
        denied = Config.tools_deny()
        for name in denied:
            self.tools.pop(name, None)

    def get_tool_definitions(self) -> List[Dict[str, Any]]:
        """Get all tool definitions for API request"""
        # Allow plugins to modify tool definitions before sending
        if self.plugin_system:
            self.tools = self.plugin_system.call_hooks_with_return("modify_tool_definitions", self.tools) or self.tools

        definitions = []

        for name, tool_def in self.tools.items():
            definition = {
                "type": "function",
                "function": {
                    "name": name,
                    "description": tool_def.get("description"),
                    "parameters": tool_def.get("parameters"),
                },
            }
            definitions.append(definition)

        return definitions

    def execute_tool_call(
        self, tool_call: Dict[str, Any], skip_preview: bool = False
    ) -> Dict[str, Any]:
        """Execute a tool call (internal tools only)"""
        tool_id = tool_call.get("id")
        func = tool_call.get("function", {})
        name = func.get("name")
        args = func.get("arguments", "{}")

        # Execution gate (TOOLS_EXECUTE). Checked before validation and
        # before any tool body runs, so nothing upstream can bypass it.
        if name and not self._is_execution_allowed(name):
            return {
                "tool": name,
                "friendly": f"✗ Tool execution disabled: {name}",
                "detailed": (
                    f"ERROR: Tool execution is disabled for '{name}' in this session; "
                    "DO NOT TRY TO CALL IT AGAIN!"
                ),
                "success": False,
            }

        try:
            tool_def = self._validate_tool(name)
            args_obj = self._parse_arguments(args)

            # Validate required arguments for each tool
            self._validate_tool_arguments(name, args_obj)

            # Execute the appropriate tool
            tool_output = self._execute_tool(name, args_obj, tool_def)

            return self._format_result(tool_output, tool_def, name, tool_id)

        except Exception as error:
            return {
                "tool": name,
                "friendly": f"✗ Error executing {name}: {str(error)}",
                "detailed": f"Tool execution failed: {str(error)}",
                "success": False,
            }

    def _validate_tool(self, name: Optional[str]) -> Dict[str, Any]:
        """Validate tool exists"""
        if not name:
            raise Exception("Tool name is required")

        tool_def = self.tools.get(name)
        if not tool_def:
            raise Exception(f"Unknown tool: {name}")

        return tool_def

    def _parse_arguments(self, args: str) -> Dict[str, Any]:
        """Parse tool arguments from JSON string"""
        try:
            return json.loads(args)
        except json.JSONDecodeError as e:
            raise Exception(f"Invalid JSON in tool arguments: {e}")

    def _validate_tool_arguments(self, name: str, args_obj: Dict[str, Any]) -> None:
        """Validate required arguments for each tool"""
        # Validation handled by individual tools in execute
        pass

    def _execute_tool(
        self, name: str, args_obj: Dict[str, Any], tool_def: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Execute the tool"""
        try:
            execute_func = tool_def.get("execute")
            if not execute_func:
                raise Exception(f"Tool {name} has no execute method")

            tool_output = execute_func(args_obj)

            return tool_output

        except Exception as exec_error:
            raise Exception(f"Tool execution failed for {name}: {str(exec_error)}")

    def _format_result(
        self,
        tool_output: Dict[str, Any],
        tool_def: Dict[str, Any],
        tool_name: str,
        tool_call_id: str,
    ) -> Dict[str, Any]:
        """Format result for AI and display"""
        # Format for AI and display
        ai_result = ToolFormatter.format_for_ai(tool_output)
        friendly_result = ToolFormatter.format_for_display(tool_output)

        # Check if result is too large
        ai_result = self._check_size(ai_result, tool_def, tool_name)

        return {
            "tool": tool_name,
            "friendly": friendly_result,
            "detailed": ai_result,
            "success": True,
        }

    def _check_size(
        self, content: str, tool_def: Dict[str, Any], tool_name: str
    ) -> str:
        """Check if content is too large and truncate if needed"""
        max_size = Config.max_tool_result_size()
        max_len = max_size - (max_size // 100)  # Leave 1% room for error message

        if len(content) > max_len:
            warning = f"\n\nWARNING: Content for {tool_name} is too large ({len(content)} bytes). Truncating to {max_len} bytes."
            return content[:max_len] + warning

        return content

    def needs_approval(self, tool_name: str) -> bool:
        """Check if a tool needs approval"""
        if not self._is_execution_allowed(tool_name):
            # Never prompt for a call that is refused at execution time anyway.
            return False
        tool_def = self.tools.get(tool_name)
        if not tool_def:
            return True
        return not tool_def.get("auto_approved", False)

    def _is_execution_allowed(self, tool_name: Optional[str]) -> bool:
        """Check TOOLS_EXECUTE for a tool name (None = all allowed)"""
        allowed = Config.tools_execute()
        if allowed is None:
            return True
        return tool_name in allowed

    def execute_tool_with_args(self, execution_args: Dict[str, Any]) -> Dict[str, Any]:
        """Execute tool with ToolExecutionArgs (compatibility method)"""
        # Create ToolCall dict from execution args
        name = execution_args["name"]
        args = execution_args["arguments"]
        tool_call = {
            "id": f"tool_{name}_{hash(str(args))}",
            "type": "function",
            "function": {
                "name": name,
                "arguments": json.dumps(args),
            },
        }

        # Execute using existing method
        return self.execute_tool_call(tool_call)
