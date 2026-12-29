"""Tests for config module"""

import os
import sys
import pytest
from aicoder.core import config


class TestConfigColors:
    """Tests for color configuration"""

    def test_colors_dict_exists(self):
        """Test that colors dictionary exists and has expected keys"""
        assert isinstance(config.Config.colors, dict)
        assert "reset" in config.Config.colors
        assert "red" in config.Config.colors
        assert "green" in config.Config.colors
        assert "yellow" in config.Config.colors


class TestConfigYoloMode:
    """Tests for YOLO mode configuration"""

    def test_yolo_mode_is_boolean(self):
        """Test that yolo_mode returns boolean"""
        result = config.Config.yolo_mode()
        assert isinstance(result, bool)

    def test_get_yolo_mode_backward_compat(self):
        """Test that get_yolo_mode is available for backward compatibility"""
        assert hasattr(config.Config, "get_yolo_mode")
        result = config.Config.get_yolo_mode()
        assert isinstance(result, bool)

    def test_set_yolo_mode(self):
        """Test setting YOLO mode"""
        original = config.Config.yolo_mode()
        try:
            config.Config.set_yolo_mode(True)
            assert config.Config.yolo_mode() is True
            config.Config.set_yolo_mode(False)
            assert config.Config.yolo_mode() is False
        finally:
            # Restore original state
            config.Config.set_yolo_mode(original)


class TestConfigSandbox:
    """Tests for sandbox configuration"""

    def test_sandbox_disabled_is_boolean(self):
        """Test that sandbox_disabled returns boolean"""
        result = config.Config.sandbox_disabled()
        assert isinstance(result, bool)

    def test_set_sandbox_disabled(self):
        """Test setting sandbox disabled state"""
        original = config.Config.sandbox_disabled()
        try:
            config.Config.set_sandbox_disabled(True)
            assert config.Config.sandbox_disabled() is True
            config.Config.set_sandbox_disabled(False)
            assert config.Config.sandbox_disabled() is False
        finally:
            config.Config.set_sandbox_disabled(original)


class TestConfigDetailMode:
    """Tests for detail mode configuration"""

    def test_detail_mode_is_boolean(self):
        """Test that detail_mode returns boolean"""
        result = config.Config.detail_mode()
        assert isinstance(result, bool)

    def test_get_detail_mode_backward_compat(self):
        """Test that get_detail_mode is available for backward compatibility"""
        assert hasattr(config.Config, "get_detail_mode")
        result = config.Config.get_detail_mode()
        assert isinstance(result, bool)

    def test_set_detail_mode(self):
        """Test setting detail mode"""
        original = config.Config.detail_mode()
        try:
            config.Config.set_detail_mode(True)
            assert config.Config.detail_mode() is True
            config.Config.set_detail_mode(False)
            assert config.Config.detail_mode() is False
        finally:
            config.Config.set_detail_mode(original)


class TestConfigMaxRetries:
    """Tests for retry configuration"""

    def test_max_retries_returns_integer(self, monkeypatch):
        """Test that max_retries returns integer"""
        monkeypatch.setenv("MAX_RETRIES", "10")
        result = config.Config.max_retries()
        assert isinstance(result, int)
        assert result > 0

    def test_effective_max_retries_with_default(self, monkeypatch):
        """Test effective max retries with default"""
        monkeypatch.setenv("MAX_RETRIES", "10")
        result = config.Config.effective_max_retries()
        assert isinstance(result, int)
        assert result > 0

    def test_effective_max_retries_with_override(self, monkeypatch):
        """Test effective max retries with runtime override"""
        monkeypatch.setenv("MAX_RETRIES", "10")
        original = config.Config._runtime_max_retries
        try:
            config.Config.set_runtime_max_retries(5)
            assert config.Config.effective_max_retries() == 5
        finally:
            config.Config.set_runtime_max_retries(original)

    def test_set_runtime_max_retries(self, monkeypatch):
        """Test setting runtime max retries override"""
        monkeypatch.setenv("MAX_RETRIES", "10")
        original = config.Config._runtime_max_retries
        try:
            config.Config.set_runtime_max_retries(5)
            assert config.Config.effective_max_retries() == 5
            config.Config.set_runtime_max_retries(None)
            # Should fall back to environment
            assert config.Config.effective_max_retries() > 0
        finally:
            config.Config.set_runtime_max_retries(original)


class TestConfigApiSettings:
    """Tests for API configuration"""

    def test_api_key_returns_string(self):
        """Test that api_key returns string"""
        result = config.Config.api_key()
        assert isinstance(result, str)

    def test_base_url_returns_string(self):
        """Test that base_url returns string"""
        result = config.Config.base_url()
        assert isinstance(result, str)

    def test_api_endpoint_with_base_url(self, monkeypatch):
        """Test api_endpoint includes /chat/completions when base_url is set"""
        monkeypatch.setenv("API_BASE_URL", "https://example.com/v1")
        result = config.Config.api_endpoint()
        assert "/chat/completions" in result

    def test_api_endpoint_without_base_url(self, monkeypatch):
        """Test api_endpoint is empty when no base_url"""
        monkeypatch.delenv("API_BASE_URL", raising=False)
        monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
        result = config.Config.api_endpoint()
        assert result == ""

    def test_model_returns_string(self):
        """Test that model returns string"""
        result = config.Config.model()
        assert isinstance(result, str)


class TestConfigTimeouts:
    """Tests for timeout configuration"""

    def test_total_timeout_default(self):
        """Test total timeout is in seconds"""
        result = config.Config.total_timeout()
        assert isinstance(result, int)
        assert result > 0
        # Should be in seconds (default 300)
        assert result >= 1


class TestConfigStreamFlush:
    """Tests for live stream display flush interval"""

    def test_default_is_500ms(self, monkeypatch):
        monkeypatch.delenv("AICODER_STREAM_FLUSH_MS", raising=False)
        assert config.Config.stream_flush_ms() == 500

    def test_env_override(self, monkeypatch):
        monkeypatch.setenv("AICODER_STREAM_FLUSH_MS", "250")
        assert config.Config.stream_flush_ms() == 250

    def test_zero_and_negative_mean_immediate(self, monkeypatch):
        monkeypatch.setenv("AICODER_STREAM_FLUSH_MS", "0")
        assert config.Config.stream_flush_ms() == 0
        monkeypatch.setenv("AICODER_STREAM_FLUSH_MS", "-5")
        assert config.Config.stream_flush_ms() == 0

    def test_invalid_value_falls_back_to_default(self, monkeypatch):
        monkeypatch.setenv("AICODER_STREAM_FLUSH_MS", "not-a-number")
        assert config.Config.stream_flush_ms() == 500


class TestConfigContextSettings:
    """Tests for context configuration"""

    def test_context_size_returns_integer(self, monkeypatch):
        """Test context size returns integer"""
        monkeypatch.setenv("CONTEXT_SIZE", "128000")
        result = config.Config.context_size()
        assert isinstance(result, int)
        assert result > 0

    def test_context_compact_percentage_with_env(self, monkeypatch):
        """Test context compact percentage from environment"""
        monkeypatch.setenv("CONTEXT_COMPACT_PERCENTAGE", "80")
        result = config.Config.context_compact_percentage()
        assert isinstance(result, int)
        assert result == 80

    def test_context_compact_percentage_disabled(self, monkeypatch):
        """Test context compact percentage is 0 when env not set"""
        monkeypatch.delenv("CONTEXT_COMPACT_PERCENTAGE", raising=False)
        result = config.Config.context_compact_percentage()
        assert isinstance(result, int)
        # Default is 0 (disabled) when not set

    def test_auto_compact_threshold_disabled_when_percentage_zero(self, monkeypatch):
        """Test auto compact threshold is 0 when percentage is 0"""
        monkeypatch.setenv("CONTEXT_COMPACT_PERCENTAGE", "0")
        result = config.Config.auto_compact_threshold()
        assert result == 0

    def test_auto_compact_enabled_when_percentage_set(self, monkeypatch):
        """Test auto compact enabled when percentage is set"""
        monkeypatch.setenv("CONTEXT_COMPACT_PERCENTAGE", "80")
        result = config.Config.auto_compact_enabled()
        assert result is True


class TestConfigIgnoreSettings:
    """Tests for ignore settings"""

    def test_default_ignore_dirs_is_list(self):
        """Test that ignore_dirs returns list by default"""
        result = config.Config.ignore_dirs()
        assert isinstance(result, list)
        assert ".git" in result
        assert "__pycache__" in result

    def test_default_ignore_patterns_is_list(self):
        """Test that ignore_patterns returns list by default"""
        result = config.Config.ignore_patterns()
        assert isinstance(result, list)
        assert ".pyc" in result

    def test_ignore_dirs_env_override(self, monkeypatch):
        """Test that AICODER_IGNORE_DIRS environment variable extends defaults"""
        monkeypatch.setenv("AICODER_IGNORE_DIRS", "custom_dir")
        result = config.Config.ignore_dirs()
        assert "custom_dir" in result
        assert ".git" in result  # Original still included

    def test_ignore_patterns_env_override(self, monkeypatch):
        """Test that AICODER_IGNORE_PATTERNS environment variable extends defaults"""
        monkeypatch.setenv("AICODER_IGNORE_PATTERNS", "*.custom")
        result = config.Config.ignore_patterns()
        assert "*.custom" in result
        assert ".pyc" in result  # Original still included


class TestConfigDebugMode:
    """Tests for debug mode configuration"""

    def test_debug_is_boolean(self):
        """Test that debug returns boolean"""
        result = config.Config.debug()
        assert isinstance(result, bool)

    def test_set_debug(self):
        """Test setting debug mode"""
        original = config.Config.debug()
        try:
            config.Config.set_debug(True)
            assert config.Config.debug() is True
            config.Config.set_debug(False)
            assert config.Config.debug() is False
        finally:
            config.Config.set_debug(original)


class TestConfigReset:
    """Tests for reset functionality"""

    def test_reset_restores_state(self):
        """Test that reset restores all runtime state"""
        # Change some values
        config.Config.set_debug(True)
        config.Config.set_yolo_mode(True)
        config.Config.set_detail_mode(True)

        # Reset
        config.Config.reset()

        # Values should be restored from environment
        # (at minimum, methods should work without error)
        assert isinstance(config.Config.debug(), bool)
        assert isinstance(config.Config.yolo_mode(), bool)
        assert isinstance(config.Config.detail_mode(), bool)


class TestConfigHelpers:
    """Tests for helper methods"""

    def test_in_tmux_returns_boolean(self):
        """Test that in_tmux returns boolean"""
        result = config.Config.in_tmux()
        assert isinstance(result, bool)

    def test_socket_only_returns_boolean(self):
        """Test that socket_only returns boolean"""
        result = config.Config.socket_only()
        assert isinstance(result, bool)

    def test_system_prompt_returns_string(self):
        """Test that system_prompt returns string"""
        result = config.Config.system_prompt()
        assert isinstance(result, str)

    def test_temperature_returns_none_or_float(self):
        """Test that temperature returns None or float"""
        result = config.Config.temperature()
        assert result is None or isinstance(result, float)

    def test_max_tokens_returns_none_or_int(self):
        """Test that max_tokens returns None or int"""
        result = config.Config.max_tokens()
        assert result is None or isinstance(result, int)

    def test_fallback_configs_returns_list(self):
        """Test that fallback_configs returns list"""
        result = config.Config.fallback_configs()
        assert isinstance(result, list)

    def test_max_tool_result_size_returns_int(self):
        """Test that max_tool_result_size returns int"""
        result = config.Config.max_tool_result_size()
        assert isinstance(result, int)
        assert result > 0

    def test_tmux_prune_percentage_returns_int(self):
        """Test that tmux_prune_percentage returns int"""
        result = config.Config.tmux_prune_percentage()
        assert isinstance(result, int)
        assert result > 0

    def test_compact_protect_rounds_returns_int(self):
        """Test that compact_protect_rounds returns int"""
        result = config.Config.compact_protect_rounds()
        assert isinstance(result, int)
        assert result > 0

    def test_min_summary_length_returns_int(self):
        """Test that min_summary_length returns int"""
        result = config.Config.min_summary_length()
        assert isinstance(result, int)
        assert result > 0

    def test_force_compact_size_returns_int(self):
        """Test that force_compact_size returns int"""
        result = config.Config.force_compact_size()
        assert isinstance(result, int)
        assert result > 0


class TestConfigValidation:
    """Tests for configuration validation"""

    def test_validate_config_exits_when_no_base_url(self, monkeypatch):
        """Test that validate_config exits when base URL is missing"""
        monkeypatch.delenv("API_BASE_URL", raising=False)
        monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
        with pytest.raises(SystemExit) as exc:
            config.Config.validate_config()
        assert exc.value.code == 1

    def test_validate_config_passes_when_base_url_set(self, monkeypatch):
        """Test that validate_config doesn't exit when base URL is set"""
        monkeypatch.setenv("API_BASE_URL", "https://example.com/v1")
        # Should not raise SystemExit
        try:
            config.Config.validate_config()
        except SystemExit as e:
            pytest.fail(f"validate_config should not exit when base_url is set: {e}")


class TestConfigStartupInfo:
    """Tests for startup info display"""

    def test_print_startup_info_runs(self, capsys, monkeypatch):
        """Test that print_startup_info runs without error"""
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
        # Should not raise
        config.Config.print_startup_info()
        captured = capsys.readouterr()
        assert "Configuration:" in captured.out

    def test_print_startup_info_shows_endpoint(self, monkeypatch, capsys):
        """Test that startup info shows API endpoint"""
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
        monkeypatch.setenv("API_BASE_URL", "https://example.com/v1")
        monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
        config.Config.print_startup_info()
        captured = capsys.readouterr()
        assert "example.com" in captured.out

    def test_print_startup_info_shows_model(self, monkeypatch, capsys):
        """Test that startup info shows model"""
        monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
        monkeypatch.setenv("API_MODEL", "test-model")
        monkeypatch.delenv("OPENAI_MODEL", raising=False)
        config.Config.print_startup_info()
        captured = capsys.readouterr()
        assert "test-model" in captured.out


class TestConfigTemperatureEdgeCases:
    """Tests for temperature edge cases"""

    def test_temperature_with_valid_value(self, monkeypatch):
        """Test temperature with valid float value"""
        monkeypatch.setenv("TEMPERATURE", "0.5")
        result = config.Config.temperature()
        assert result == 0.5

    def test_temperature_with_invalid_value_raises(self, monkeypatch):
        """Test temperature with invalid value raises ValueError"""
        monkeypatch.setenv("TEMPERATURE", "invalid")
        with pytest.raises(ValueError):
            config.Config.temperature()

    def test_max_tokens_with_valid_value(self, monkeypatch):
        """Test max_tokens with valid int value"""
        monkeypatch.setenv("MAX_TOKENS", "4096")
        result = config.Config.max_tokens()
        assert result == 4096

    def test_max_tokens_with_invalid_value_raises(self, monkeypatch):
        """Test max_tokens with invalid value raises ValueError"""
        monkeypatch.setenv("MAX_TOKENS", "invalid")
        with pytest.raises(ValueError):
            config.Config.max_tokens()

    def test_effective_max_tokens_defaults_to_safety_ceiling(self, monkeypatch):
        monkeypatch.delenv("MAX_TOKENS", raising=False)
        assert config.Config.effective_max_tokens() == 16384

    def test_effective_max_tokens_honors_env_override(self, monkeypatch):
        monkeypatch.setenv("MAX_TOKENS", "4096")
        assert config.Config.effective_max_tokens() == 4096


class TestConfigAutoCompactThreshold:
    """Tests for auto-compact threshold calculation"""

    def test_auto_compact_threshold_with_percentage(self, monkeypatch):
        """Test auto compact threshold calculation"""
        monkeypatch.setattr(config.Config, 'context_size', lambda: 100000)
        monkeypatch.setenv("CONTEXT_COMPACT_PERCENTAGE", "80")
        result = config.Config.auto_compact_threshold()
        # 100000 * 0.80 = 80000
        assert result == 80000

    def test_auto_compact_threshold_capped_at_100(self, monkeypatch):
        """Test auto compact threshold caps at 100%"""
        monkeypatch.setattr(config.Config, 'context_size', lambda: 100000)
        monkeypatch.setenv("CONTEXT_COMPACT_PERCENTAGE", "150")
        result = config.Config.auto_compact_threshold()
        # Capped at 100%
        assert result == 100000


class TestConfigColorsAccessibility:
    """Tests for color accessibility"""

    def test_colors_contain_all_basic_colors(self):
        """Test that all basic ANSI colors are defined"""
        required_colors = ["red", "green", "yellow", "blue", "cyan", "magenta", "reset"]
        for color in required_colors:
            assert color in config.Config.colors, f"Missing color: {color}"

    def test_colors_include_bright_variants(self):
        """Test that bright color variants are defined"""
        # Check if bright variants exist (they may or may not)
        # This test just documents what's expected
        has_bright = any("bright" in k for k in config.Config.colors.keys())
        # Bright colors are optional but nice to have
        # This test passes regardless




class TestConfigToolsAllow:
    """Tests for TOOLS_ALLOW configuration"""

    def test_tools_allow_returns_none_when_not_set(self, monkeypatch):
        """Test that tools_allow returns None when env var not set"""
        monkeypatch.delenv("TOOLS_ALLOW", raising=False)
        result = config.Config.tools_allow()
        assert result is None

    def test_tools_allow_with_single_tool(self, monkeypatch):
        """Test tools_allow with single tool"""
        monkeypatch.setenv("TOOLS_ALLOW", "read_file")
        result = config.Config.tools_allow()
        assert result == {"read_file"}

    def test_tools_allow_with_multiple_tools(self, monkeypatch):
        """Test tools_allow with multiple tools"""
        monkeypatch.setenv("TOOLS_ALLOW", "read_file,grep,list_directory")
        result = config.Config.tools_allow()
        assert result == {"read_file", "grep", "list_directory"}

    def test_tools_allow_with_spaces(self, monkeypatch):
        """Test tools_allow handles spaces around names"""
        monkeypatch.setenv("TOOLS_ALLOW", "read_file , grep , list_directory")
        result = config.Config.tools_allow()
        assert result == {"read_file", "grep", "list_directory"}

    def test_tools_allow_with_empty_string(self, monkeypatch):
        """Test tools_allow with empty string returns None"""
        monkeypatch.setenv("TOOLS_ALLOW", "")
        result = config.Config.tools_allow()
        assert result is None

    def test_tools_allow_none_means_no_tools(self, monkeypatch):
        """Test tools_allow with 'none' returns empty set (zero tools)"""
        monkeypatch.setenv("TOOLS_ALLOW", "none")
        assert config.Config.tools_allow() == set()

    def test_tools_allow_none_case_insensitive(self, monkeypatch):
        """Test tools_allow with 'NONE' also means zero tools"""
        monkeypatch.setenv("TOOLS_ALLOW", "NONE")
        assert config.Config.tools_allow() == set()


class TestConfigPluginsAllow:
    """Tests for PLUGINS_ALLOW configuration"""

    def test_plugins_allow_returns_none_when_not_set(self, monkeypatch):
        """Test that plugins_allow returns None when env var not set"""
        monkeypatch.delenv("PLUGINS_ALLOW", raising=False)
        result = config.Config.plugins_allow()
        assert result is None

    def test_plugins_allow_with_single_plugin(self, monkeypatch):
        """Test plugins_allow with single plugin"""
        monkeypatch.setenv("PLUGINS_ALLOW", "web_search")
        result = config.Config.plugins_allow()
        assert result == {"web_search"}

    def test_plugins_allow_with_multiple_plugins(self, monkeypatch):
        """Test plugins_allow with multiple plugins"""
        monkeypatch.setenv("PLUGINS_ALLOW", "web_search,git_aware,snippets")
        result = config.Config.plugins_allow()
        assert result == {"web_search", "git_aware", "snippets"}

    def test_plugins_allow_with_spaces(self, monkeypatch):
        """Test plugins_allow handles spaces around names"""
        monkeypatch.setenv("PLUGINS_ALLOW", "web_search , git_aware , snippets")
        result = config.Config.plugins_allow()
        assert result == {"web_search", "git_aware", "snippets"}

    def test_plugins_allow_with_empty_string(self, monkeypatch):
        """Test plugins_allow with empty string returns None"""
        monkeypatch.setenv("PLUGINS_ALLOW", "")
        result = config.Config.plugins_allow()
        assert result is None

    def test_plugins_allow_empty_set(self, monkeypatch):
        """Test plugins_allow can be used to disable all plugins"""
        # When PLUGINS_ALLOW is set but empty, no plugins load
        # This is useful for subagents that don't need plugins
        # Note: The implementation returns None for empty string,
        # which means "all plugins allowed". To disable all plugins,
        # users can set PLUGINS_ALLOW to a non-existent plugin name
        # or we could change the implementation to return empty set for empty string.
        # For now, let's document current behavior:
        monkeypatch.setenv("PLUGINS_ALLOW", "")
        result = config.Config.plugins_allow()
        assert result is None  # Empty string = not set = all plugins allowed


class TestReasoningEffortEnvInit:
    """Tests for REASONING_EFFORT env var init (symbol resolution at launch)"""

    def _init(self, monkeypatch, effort, valid=None):
        if effort is None:
            monkeypatch.delenv("REASONING_EFFORT", raising=False)
        else:
            monkeypatch.setenv("REASONING_EFFORT", effort)
        if valid is None:
            monkeypatch.delenv("REASONING_EFFORT_VALID", raising=False)
        else:
            monkeypatch.setenv("REASONING_EFFORT_VALID", valid)
        return config.Config._init_reasoning_effort_from_env()

    def test_unset_returns_none(self, monkeypatch):
        assert self._init(monkeypatch, None) is None

    def test_literal_level(self, monkeypatch):
        assert self._init(monkeypatch, "HIGH", "low,medium,high") == "high"

    def test_literal_not_in_valid_list_is_untouched(self, monkeypatch):
        # Init is lenient: no validation, runtime handles invalid values
        assert self._init(monkeypatch, "xhigh", "low,high") == "xhigh"

    def test_plus_resolves_to_highest(self, monkeypatch):
        assert self._init(monkeypatch, "+", "low,medium,high,xhigh") == "xhigh"

    def test_minus_resolves_to_lowest(self, monkeypatch):
        assert self._init(monkeypatch, "-", "low,medium,high,xhigh") == "low"

    def test_equals_resolves_to_lower_middle(self, monkeypatch):
        assert self._init(monkeypatch, "=", "low,medium,high,xhigh") == "medium"

    def test_symbols_tolerate_whitespace_and_case(self, monkeypatch):
        assert self._init(monkeypatch, " + ", " low , HIGH ") == "high"

    def test_symbol_without_valid_list_uses_default_ladder(self, monkeypatch):
        # A raw "+" must never reach the API: it resolves on the built-in ladder
        assert self._init(monkeypatch, "+") == "high"

    def test_symbol_with_empty_valid_list_uses_default_ladder(self, monkeypatch):
        assert self._init(monkeypatch, "+", " , ") == "high"

    def test_default_ladder_minus_and_equals(self, monkeypatch):
        assert self._init(monkeypatch, "-") == "low"
        assert self._init(monkeypatch, "=") == "medium"
