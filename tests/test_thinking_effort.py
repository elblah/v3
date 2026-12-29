"""
Tests for the reasoning effort ladder and the `/thinking` effort forms

The effort ladder is REASONING_EFFORT_VALID when the active model publishes
one, otherwise the built-in default ladder, so the positional symbols, the
positional words (min/med/max) and the bare `/thinking <level>` form all work
with no configuration.
"""

from unittest.mock import Mock

import pytest

from aicoder.core.config import Config
from aicoder.core.commands.thinking import ThinkingCommand
from aicoder.core.commands.base import CommandContext


@pytest.fixture
def clean_effort(monkeypatch):
    """Isolate the global effort/thinking state and the ladder env vars."""
    monkeypatch.delenv("REASONING_EFFORT_VALID", raising=False)
    monkeypatch.setattr(Config, "_reasoning_effort", None)
    monkeypatch.setattr(Config, "_thinking", "default")
    return monkeypatch


def build_command():
    context = CommandContext(
        message_history=Mock(),
        input_handler=Mock(),
        stats=Mock(),
    )
    return ThinkingCommand(context)


class TestEffortLadder:
    """The ladder reported to clients and used by the symbols."""

    def test_default_ladder_when_env_unset(self, clean_effort):
        assert Config._get_valid_reasoning_efforts() is None
        assert Config._effort_ladder() == ["low", "medium", "high"]

    def test_env_ladder_when_set(self, clean_effort):
        clean_effort.setenv("REASONING_EFFORT_VALID", "low,medium,high,xhigh,max")
        assert Config._effort_ladder() == ["low", "medium", "high", "xhigh", "max"]

    def test_ladder_is_never_empty(self, clean_effort):
        clean_effort.setenv("REASONING_EFFORT_VALID", " , ")
        assert Config._effort_ladder() == ["low", "medium", "high"]


class TestSetReasoningEffort:
    """set_reasoning_effort accepts symbols, words and literals."""

    @pytest.mark.parametrize("symbol,expected", [
        ("+", "high"),
        ("-", "low"),
        ("=", "medium"),
    ])
    def test_symbols_work_without_env_ladder(self, clean_effort, symbol, expected):
        Config.set_reasoning_effort(symbol)
        assert Config.reasoning_effort() == expected

    @pytest.mark.parametrize("word,expected", [
        ("min", "low"),
        ("minimum", "low"),
        ("med", "medium"),
        ("mid", "medium"),
        ("max", "high"),
        ("maximum", "high"),
    ])
    def test_positional_words_map_onto_default_ladder(self, clean_effort, word, expected):
        Config.set_reasoning_effort(word)
        assert Config.reasoning_effort() == expected

    def test_literal_in_ladder_is_kept(self, clean_effort):
        Config.set_reasoning_effort("medium")
        assert Config.reasoning_effort() == "medium"

    def test_env_ladder_drives_symbols(self, clean_effort):
        clean_effort.setenv("REASONING_EFFORT_VALID", "low,medium,high,xhigh,max")
        Config.set_reasoning_effort("+")
        assert Config.reasoning_effort() == "max"
        Config.set_reasoning_effort("=")
        assert Config.reasoning_effort() == "high"
        Config.set_reasoning_effort("-")
        assert Config.reasoning_effort() == "low"

    def test_max_is_literal_when_env_ladder_has_it(self, clean_effort):
        clean_effort.setenv("REASONING_EFFORT_VALID", "low,medium,high,max")
        Config.set_reasoning_effort("max")
        assert Config.reasoning_effort() == "max"

    def test_max_maps_to_top_when_env_ladder_lacks_it(self, clean_effort):
        clean_effort.setenv("REASONING_EFFORT_VALID", "minimal,low,medium,high")
        Config.set_reasoning_effort("max")
        assert Config.reasoning_effort() == "high"

    def test_min_maps_to_bottom_when_env_ladder_lacks_it(self, clean_effort):
        clean_effort.setenv("REASONING_EFFORT_VALID", "low,medium,high")
        Config.set_reasoning_effort("min")
        assert Config.reasoning_effort() == "low"

    def test_unknown_literal_rejected_when_ladder_set(self, clean_effort):
        clean_effort.setenv("REASONING_EFFORT_VALID", "low,high")
        with pytest.raises(ValueError):
            Config.set_reasoning_effort("bogus")

    def test_unknown_literal_accepted_when_no_ladder(self, clean_effort):
        # No provider ladder: the literal is stored instead of being rejected
        Config.set_reasoning_effort("bogus")
        assert Config.reasoning_effort() == "bogus"

    def test_force_stores_literal_verbatim(self, clean_effort):
        clean_effort.setenv("REASONING_EFFORT_VALID", "low,high")
        Config.set_reasoning_effort("max", force=True)
        assert Config.reasoning_effort() == "max"

    def test_step_up_and_down(self, clean_effort):
        Config.set_reasoning_effort("low")
        Config.set_reasoning_effort("++")
        assert Config.reasoning_effort() == "medium"
        Config.set_reasoning_effort("--")
        assert Config.reasoning_effort() == "low"

    def test_step_is_clamped_at_the_ends(self, clean_effort):
        Config.set_reasoning_effort("high")
        Config.set_reasoning_effort("++")
        assert Config.reasoning_effort() == "high"
        Config.set_reasoning_effort("low")
        Config.set_reasoning_effort("--")
        assert Config.reasoning_effort() == "low"

    def test_step_requires_current_level_in_ladder(self, clean_effort):
        clean_effort.setenv("REASONING_EFFORT_VALID", "low,high")
        Config.set_reasoning_effort("medium", force=True)
        with pytest.raises(ValueError):
            Config.set_reasoning_effort("++")


class TestThinkingCommandEffort:
    """The slash command forms for setting the effort level."""

    def test_bare_level_sets_effort(self, clean_effort):
        build_command().execute(["high"])
        assert Config.reasoning_effort() == "high"

    def test_bare_alias_sets_effort(self, clean_effort):
        build_command().execute(["max"])
        assert Config.reasoning_effort() == "high"

    def test_bare_symbol_sets_effort(self, clean_effort):
        build_command().execute(["+"])
        assert Config.reasoning_effort() == "high"

    def test_effort_subcommand_with_alias(self, clean_effort):
        build_command().execute(["effort", "min"])
        assert Config.reasoning_effort() == "low"

    def test_effort_turns_thinking_on_when_untouched(self, clean_effort):
        build_command().execute(["effort", "high"])
        assert Config.thinking() == "on"

    def test_effort_keeps_explicit_thinking_off(self, clean_effort):
        Config.set_thinking("off")
        build_command().execute(["effort", "high"])
        assert Config.thinking() == "off"

    def test_effort_keeps_thinking_on(self, clean_effort):
        Config.set_thinking("on")
        build_command().execute(["effort", "high"])
        assert Config.thinking() == "on"

    def test_bare_level_does_not_break_mode_commands(self, clean_effort):
        cmd = build_command()
        cmd.execute(["on"])
        assert Config.thinking() == "on"
        cmd.execute(["off"])
        assert Config.thinking() == "off"
        cmd.execute(["default"])
        assert Config.thinking() == "default"

    def test_unknown_word_shows_help_not_effort(self, clean_effort):
        build_command().execute(["nonsense"])
        assert Config.reasoning_effort() is None

    def test_effort_command_without_level_shows_status(self, clean_effort):
        Config.set_reasoning_effort("high")
        build_command().execute(["effort"])
        assert Config.reasoning_effort() == "high"
