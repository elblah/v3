"""Tests for Config.missing_config() and the on_config_missing startup hook"""

import pytest

from aicoder.core.aicoder import AICoder
from aicoder.core.config import Config


@pytest.fixture(autouse=True)
def clean_config_env(monkeypatch):
    """Remove every variable that could satisfy the configuration check."""
    for name in ("API_BASE_URL", "OPENAI_BASE_URL", "API_ENDPOINT", "API_PROVIDER"):
        monkeypatch.delenv(name, raising=False)


class TestMissingConfig:
    """Tests for Config.missing_config()"""

    def test_default_provider_reports_base_url(self):
        """Without any endpoint the base URL variable is reported"""
        assert Config.missing_config() == ["API_BASE_URL"]

    def test_anthropic_reports_api_endpoint(self, monkeypatch):
        """The anthropic provider asks for API_ENDPOINT instead"""
        monkeypatch.setenv("API_PROVIDER", "anthropic")
        assert Config.missing_config() == ["API_ENDPOINT"]

    def test_empty_when_base_url_is_set(self, monkeypatch):
        """A configured base URL satisfies the default provider"""
        monkeypatch.setenv("API_BASE_URL", "https://example.com/v1")
        assert Config.missing_config() == []

    def test_empty_when_openai_base_url_is_set(self, monkeypatch):
        """OPENAI_BASE_URL is an accepted alias"""
        monkeypatch.setenv("OPENAI_BASE_URL", "https://example.com/v1")
        assert Config.missing_config() == []

    def test_empty_when_anthropic_endpoint_is_set(self, monkeypatch):
        """The anthropic provider is satisfied by API_ENDPOINT"""
        monkeypatch.setenv("API_PROVIDER", "anthropic")
        monkeypatch.setenv("API_ENDPOINT", "https://example.com/anthropic/v1/messages")
        assert Config.missing_config() == []

    def test_responses_reports_api_endpoint(self, monkeypatch):
        """The responses dialect asks for API_ENDPOINT when no URL is set"""
        monkeypatch.setenv("API_PROVIDER", "responses")
        assert Config.missing_config() == ["API_ENDPOINT"]

    def test_responses_accepts_an_endpoint(self, monkeypatch):
        """A stored endpoint URL is enough for the responses dialect"""
        monkeypatch.setenv("API_PROVIDER", "responses")
        monkeypatch.setenv("API_ENDPOINT", "https://example.com/v1/responses")
        assert Config.missing_config() == []

    def test_responses_accepts_a_base_url(self, monkeypatch):
        """The client appends /responses, so a base URL also satisfies it"""
        monkeypatch.setenv("API_PROVIDER", "responses")
        monkeypatch.setenv("OPENAI_BASE_URL", "https://example.com/v1")
        assert Config.missing_config() == []


class TestValidateConfigWithMissingConfig:
    """validate_config() keeps its error output and exit code"""

    def test_anthropic_branch_reports_endpoint_and_exits(self, monkeypatch, capsys):
        """The anthropic branch names API_ENDPOINT and exits with 1"""
        monkeypatch.setenv("API_PROVIDER", "anthropic")
        with pytest.raises(SystemExit) as exc:
            Config.validate_config()
        assert exc.value.code == 1
        captured = capsys.readouterr()
        output = captured.out + captured.err
        assert "API_ENDPOINT" in output
        assert "API_BASE_URL" not in output

    def test_responses_branch_reports_the_endpoint_and_exits(self, monkeypatch, capsys):
        """The responses example names API_PROVIDER=responses and exits with 1"""
        monkeypatch.setenv("API_PROVIDER", "responses")
        with pytest.raises(SystemExit) as exc:
            Config.validate_config()
        assert exc.value.code == 1
        captured = capsys.readouterr()
        output = captured.out + captured.err
        assert "API_ENDPOINT" in output
        assert "API_PROVIDER=responses" in output
        assert "API_BASE_URL" not in output

    def test_default_branch_reports_base_url_and_exits(self, capsys):
        """The default branch names API_BASE_URL and exits with 1"""
        with pytest.raises(SystemExit) as exc:
            Config.validate_config()
        assert exc.value.code == 1
        captured = capsys.readouterr()
        output = captured.out + captured.err
        assert "API_BASE_URL or OPENAI_BASE_URL" in output

    def test_passes_when_config_is_complete(self, monkeypatch):
        """No exit when every required variable is present"""
        monkeypatch.setenv("API_BASE_URL", "https://example.com/v1")
        Config.validate_config()  # must not raise


def _stub_initialize_tail(app, monkeypatch):
    """Replace the heavy steps initialize() runs after config validation."""
    monkeypatch.setattr(app.plugin_system, "load_plugins", lambda: None)
    monkeypatch.setattr(app, "_calculate_tool_tokens", lambda: None)
    monkeypatch.setattr(app, "initialize_system_prompt", lambda: None)
    monkeypatch.setattr(app.message_history, "estimate_context", lambda: None)
    monkeypatch.setattr(app.socket_server, "start", lambda: None)
    monkeypatch.setattr(app, "register_auto_save", lambda: None)
    monkeypatch.setattr(app, "_setup_signal_handlers", lambda: None)


class TestOnConfigMissingHook:
    """The initialize() sequence: load plugins, hook, validate"""

    def test_hook_can_supply_missing_config(self, monkeypatch):
        """A hook that sets the variable lets initialization continue"""
        app = AICoder()
        seen = {}

        def hook(missing):
            seen["missing"] = list(missing)
            monkeypatch.setenv("API_BASE_URL", "https://example.com/v1")

        app.plugin_system.context.register_hook("on_config_missing", hook)
        _stub_initialize_tail(app, monkeypatch)

        app.initialize()  # must not exit

        assert seen["missing"] == ["API_BASE_URL"]
        assert Config.missing_config() == []

    def test_initialize_exits_when_hook_does_nothing(self, monkeypatch):
        """Without a hook that fills the gap, the normal error exits with 1"""
        app = AICoder()
        _stub_initialize_tail(app, monkeypatch)
        with pytest.raises(SystemExit) as exc:
            app.initialize()
        assert exc.value.code == 1

    def test_initialize_exits_when_hook_cannot_help(self, monkeypatch):
        """A hook that leaves the config incomplete still fails validation"""
        app = AICoder()
        app.plugin_system.context.register_hook(
            "on_config_missing", lambda missing: None
        )
        _stub_initialize_tail(app, monkeypatch)

        with pytest.raises(SystemExit) as exc:
            app.initialize()
        assert exc.value.code == 1

    def test_hook_is_not_called_when_config_is_complete(self, monkeypatch):
        """A complete configuration never dispatches the hook"""
        monkeypatch.setenv("API_BASE_URL", "https://example.com/v1")
        app = AICoder()
        calls = []
        app.plugin_system.context.register_hook(
            "on_config_missing", lambda missing: calls.append(list(missing))
        )
        _stub_initialize_tail(app, monkeypatch)

        app.initialize()

        assert calls == []

    def test_hook_runs_after_plugins_load_and_before_validate(self, monkeypatch):
        """Ordering guarantee: load_plugins -> on_config_missing -> validate_config"""
        app = AICoder()
        events = []

        monkeypatch.setattr(
            app.plugin_system, "load_plugins", lambda: events.append("load")
        )

        def hook(missing):
            events.append("hook")
            monkeypatch.setenv("API_BASE_URL", "https://example.com/v1")

        app.plugin_system.context.register_hook("on_config_missing", hook)
        monkeypatch.setattr(
            Config, "validate_config", staticmethod(lambda: events.append("validate"))
        )
        # Tail stubs that must not clobber the load_plugins recording above.
        monkeypatch.setattr(app, "_calculate_tool_tokens", lambda: None)
        monkeypatch.setattr(app, "initialize_system_prompt", lambda: None)
        monkeypatch.setattr(app.message_history, "estimate_context", lambda: None)
        monkeypatch.setattr(app.socket_server, "start", lambda: None)
        monkeypatch.setattr(app, "register_auto_save", lambda: None)
        monkeypatch.setattr(app, "_setup_signal_handlers", lambda: None)

        app.initialize()

        assert events == ["load", "hook", "validate"]
