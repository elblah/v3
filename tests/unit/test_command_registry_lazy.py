"""Unit tests for the lazy built-in command registry."""

import sys
from unittest.mock import MagicMock

import pytest

from aicoder.core.commands.base import CommandContext
from aicoder.core.commands.registry import CommandRegistry, _BUILT_IN_COMMANDS
from aicoder.core.message_history import MessageHistory
from aicoder.core.input_handler import InputHandler
from aicoder.core.stats import Stats

# Registry name -> aliases of every built-in command
BUILT_IN_COMMANDS = {
    "help": ["?", "h"],
    "quit": ["q"],
    "stats": [],
    "save": ["s"],
    "load": ["l"],
    "compact": ["c"],
    "sandbox-fs": ["sfs"],
    "edit": ["e"],
    "retry": ["r"],
    "edit-session": ["es"],
    "yolo": ["y"],
    "detail": ["d"],
    "new": ["n"],
    "debug": ["dbg"],
    "thinking": [],
    "context-size": ["cs"],
}

EFFORT_SHORTCUTS = ["+", "-", "=", "++", "--"]


def _context():
    return CommandContext(
        MagicMock(spec=MessageHistory),
        MagicMock(spec=InputHandler),
        MagicMock(spec=Stats),
    )


class TestLazyRegistry:
    def test_built_in_table_matches_expected_names(self):
        assert {name for name, _, _ in _BUILT_IN_COMMANDS} == set(BUILT_IN_COMMANDS)

    def test_construction_does_not_import_command_modules(self):
        """Building the registry must not import any new command module."""
        prefix = "aicoder.core.commands."
        before = {name for name in sys.modules if name.startswith(prefix)}
        registry = CommandRegistry(_context())
        after = {name for name in sys.modules if name.startswith(prefix)}
        assert after == before
        # Nothing was materialized eagerly: built-ins are still pending.
        assert set(registry._pending) == set(BUILT_IN_COMMANDS)
        assert set(registry.commands) == set(EFFORT_SHORTCUTS)

    def test_every_built_in_name_resolves(self):
        registry = CommandRegistry(_context())
        for name in BUILT_IN_COMMANDS:
            command = registry.get_command(name)
            assert command is not None, name
            assert command.get_name() == name

    def test_every_alias_resolves_to_its_command(self):
        registry = CommandRegistry(_context())
        for name, aliases in BUILT_IN_COMMANDS.items():
            for alias in aliases:
                assert registry.aliases.get(alias) == name, alias
                command = registry.get_command(alias)
                assert command is not None, alias
                assert command.get_name() == name

    def test_aliases_match_the_command_classes(self):
        """The hardcoded alias table must agree with the real classes."""
        registry = CommandRegistry(_context())
        registry.get_all_commands()
        for name in BUILT_IN_COMMANDS:
            command = registry.get_command(name)
            assert sorted(command.get_aliases()) == sorted(
                BUILT_IN_COMMANDS[name]
            ), name
        # No stale alias entries beyond the built-in table
        assert set(registry.aliases) == {
            alias for aliases in BUILT_IN_COMMANDS.values() for alias in aliases
        }

    def test_effort_shortcuts_are_registered(self):
        registry = CommandRegistry(_context())
        for name in EFFORT_SHORTCUTS:
            assert registry.get_command(name) is not None, name

    def test_effort_shortcut_delegates_to_thinking(self):
        registry = CommandRegistry(_context())
        thinking = registry.get_command("thinking")
        thinking.execute = MagicMock()
        registry.get_command("+").execute([""])
        thinking.execute.assert_called_once_with(["effort", "+"])

    def test_get_all_commands_loads_everything(self):
        registry = CommandRegistry(_context())
        commands = registry.get_all_commands()
        for name in BUILT_IN_COMMANDS:
            assert name in commands
        for name in EFFORT_SHORTCUTS:
            assert name in commands

    def test_get_all_commands_returns_copy(self):
        registry = CommandRegistry(_context())
        commands = registry.get_all_commands()
        commands["test_modification"] = "modified"
        assert "test_modification" not in registry.get_all_commands()

    def test_list_commands_includes_descriptions(self):
        registry = CommandRegistry(_context())
        listing = registry.list_commands()
        names = {entry["name"] for entry in listing}
        assert "help" in names
        assert "thinking" in names
        assert all(entry["description"] for entry in listing)
