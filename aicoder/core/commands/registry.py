"""
Command registry implementation
"""

import importlib
from typing import Dict, List, Callable, Optional, Tuple, Union
from .base import BaseCommand, CommandResult, CommandContext
from aicoder.utils.log import LogUtils

# Built-in commands as (registry name, module, class name). They are imported
# on first use: importing all 16 modules costs ~0.09s at every startup.
_BUILT_IN_COMMANDS: Tuple[Tuple[str, str, str], ...] = (
    ("help", ".help", "HelpCommand"),
    ("quit", ".quit", "QuitCommand"),
    ("stats", ".stats", "StatsCommand"),
    ("save", ".save", "SaveCommand"),
    ("load", ".load", "LoadCommand"),
    ("compact", ".compact", "CompactCommand"),
    ("sandbox-fs", ".sandbox", "SandboxCommand"),
    ("edit", ".edit", "EditCommand"),
    ("retry", ".retry", "RetryCommand"),
    ("edit-session", ".edit_session", "EditSessionCommand"),
    ("yolo", ".yolo", "YoloCommand"),
    ("detail", ".detail", "DetailCommand"),
    ("new", ".new", "NewCommand"),
    ("debug", ".debug", "DebugCommand"),
    ("thinking", ".thinking", "ThinkingCommand"),
    ("context-size", ".context_size", "ContextSizeCommand"),
)

# Aliases of the built-in commands. Kept here so completers and lookups work
# without importing the command modules.
_BUILT_IN_ALIASES: Dict[str, str] = {
    "?": "help",
    "h": "help",
    "q": "quit",
    "s": "save",
    "l": "load",
    "c": "compact",
    "sfs": "sandbox-fs",
    "e": "edit",
    "r": "retry",
    "es": "edit-session",
    "y": "yolo",
    "d": "detail",
    "n": "new",
    "dbg": "debug",
    "cs": "context-size",
}


def _is_quit_exception(e):
    """Check if exception is a quit type - lazy import to avoid 5ms bdb cost"""
    if isinstance(e, SystemExit):
        return True
    try:
        from bdb import BdbQuit
        return isinstance(e, BdbQuit)
    except ImportError:
        return False


class SimplePluginCommand:
    """Wrapper for simple plugin command functions"""

    def __init__(self, name: str, handler: Callable, description: Optional[str] = None):
        self.name = name
        self.handler = handler
        self.description = description or f"Plugin command: {name}"

    def get_name(self) -> str:
        return self.name

    def get_description(self) -> str:
        return self.description

    def get_aliases(self) -> List[str]:
        return []

    def execute(self, args: List[str]) -> CommandResult:
        """Execute the plugin command"""
        try:
            args_str = " ".join(args)
            result = self.handler(args_str)
            if result:
                LogUtils.print(result)
            return CommandResult(should_quit=False, run_api_call=False)
        except Exception as e:
            # Handle BdbQuit (quitting debugger with 'q') gracefully
            if _is_quit_exception(e):
                pass  # Silently ignore debugger quit
            else:
                LogUtils.error(f"Error executing command: {e}")
            return CommandResult(should_quit=False, run_api_call=False)


class CommandRegistry:
    """Registry for all commands"""

    def __init__(self, context: CommandContext):
        self.context = context
        self.commands: Dict[str, Union[BaseCommand, SimplePluginCommand]] = {}
        self.aliases: Dict[str, str] = {}
        # name -> (module, class name) for built-in commands not imported yet
        self._pending: Dict[str, Tuple[str, str]] = {}
        self._register_all_commands()

    def _register_all_commands(self):
        """Set up all built-in commands without importing their modules.

        The modules are imported the first time a command is looked up, which
        keeps the ~0.09s of eager imports out of startup.
        """
        for name, module, class_name in _BUILT_IN_COMMANDS:
            self._pending[name] = (module, class_name)
        self.aliases.update(_BUILT_IN_ALIASES)

        # Shorthand reasoning-effort commands: /+ /- /= /++ /--
        # Mirror the /! precedent: real commands, not aliases. Each delegates to
        # `/thinking effort <symbol>` (reuses validation + status print).
        def _effort_shortcut(args_str: str, symbol: str) -> str:
            thinking_cmd = self.get_command("thinking")
            if thinking_cmd:
                thinking_cmd.execute(["effort", symbol])
            return ""

        for sym, desc in (
            ("+", "Reasoning effort: max (highest valid level)"),
            ("-", "Reasoning effort: min (lowest valid level)"),
            ("=", "Reasoning effort: middle (midpoint of valid levels)"),
            ("++", "Reasoning effort: step up one level"),
            ("--", "Reasoning effort: step down one level"),
        ):
            self.register_simple_command(
                sym,
                lambda args_str, s=sym: _effort_shortcut(args_str, s),
                desc,
            )

    def _load_built_in(self, name: str) -> Optional[Union[BaseCommand, SimplePluginCommand]]:
        """Import and instantiate one pending built-in command."""
        pending = self._pending.pop(name, None)
        if pending is None:
            return None
        module_name, class_name = pending
        module = importlib.import_module(module_name, __package__)
        command = getattr(module, class_name)(self.context)
        self.commands[name] = command
        return command

    def register_command(self, command: Union[BaseCommand, SimplePluginCommand]):
        """Register a command"""
        # Create an instance to call methods on
        name = command.get_name()
        self._pending.pop(name, None)
        self.commands[name] = command

        # Register aliases (only for BaseCommand)
        if hasattr(command, "get_aliases"):
            for alias in command.get_aliases():
                self.aliases[alias] = name

    def get_command(self, name: str) -> Optional[Union[BaseCommand, SimplePluginCommand]]:
        """Get command by name or alias"""
        # Check if it's an alias
        actual_name = self.aliases.get(name, name)
        command = self.commands.get(actual_name)
        if command is None and actual_name in self._pending:
            command = self._load_built_in(actual_name)
        return command

    def get_all_commands(self) -> Dict[str, Union[BaseCommand, SimplePluginCommand]]:
        """Get all registered commands"""
        for name in list(self._pending):
            self._load_built_in(name)
        return self.commands.copy()

    def register_simple_command(self, name: str, handler: Callable, description: Optional[str] = None):
        """Register a simple plugin command function"""
        # Remove leading slash if present
        name = name.lstrip("/")
        cmd = SimplePluginCommand(name, handler, description)
        self._pending.pop(name, None)
        self.commands[name] = cmd

    def list_commands(self) -> List[Dict[str, str]]:
        """List all commands with their descriptions"""
        return [
            {
                "name": cmd.get_name(),
                "description": cmd.get_description(),
                "aliases": cmd.get_aliases(),
            }
            for cmd in self.get_all_commands().values()
        ]

    def execute_command(self, command_line: str) -> CommandResult:
        """Execute a command line"""
        # Parse command line
        parts = command_line.strip().split()
        if not parts:
            return CommandResult(should_quit=False, run_api_call=False)

        # Remove leading slash if present
        command_name = parts[0].lstrip("/")
        args = parts[1:] if len(parts) > 1 else []

        # Get command
        command = self.get_command(command_name)
        if not command:
            # Give plugins a chance to handle unknown commands (e.g. aliases)
            command_handler = self.context.command_handler if self.context else None
            plugin_system = command_handler.plugin_system if command_handler else None
            if plugin_system:
                results = plugin_system.call_hooks(
                    "on_unknown_command", command_name, " ".join(args)
                )
                for result in results or []:
                    if result is not None:
                        return result
            LogUtils.error(f"Unknown command: {command_line}")
            return CommandResult(should_quit=False, run_api_call=False)

        # Execute command
        try:
            return command.execute(args)
        except Exception as e:
            # Handle BdbQuit (quitting debugger with 'q') gracefully
            if _is_quit_exception(e):
                pass  # Silently ignore debugger quit
            else:
                LogUtils.error(f"Error executing command: {e}")
            return CommandResult(should_quit=False, run_api_call=False)
