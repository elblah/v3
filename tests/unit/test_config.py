"""
Unit tests for Config AI prefix behavior.
"""

from unittest.mock import patch

from aicoder.core.config import Config


class TestAiPrefix:
    """Test Config.ai_prefix()."""

    def test_default_shows_current_model(self):
        """Unset env: prefix shows the model current at print time."""
        with patch.object(Config, '_ai_prefix_override', None), \
             patch.object(Config, 'model', return_value="deepseek/deepseek-v4.1-flash"), \
             patch.object(Config, 'reasoning_effort', return_value=None):
            assert Config.ai_prefix() == "AI (deepseek-v4.1-flash): "

    def test_default_missing_model_falls_back_to_unknown(self):
        """Unset env and no model configured: prefix says unknown."""
        with patch.object(Config, '_ai_prefix_override', None), \
             patch.object(Config, 'model', return_value=""), \
             patch.object(Config, 'reasoning_effort', return_value=None):
            assert Config.ai_prefix() == "AI (unknown): "

    def test_default_shows_effort_after_at(self):
        """Reasoning effort set: prefix appends @effort to the model."""
        with patch.object(Config, '_ai_prefix_override', None), \
             patch.object(Config, 'model', return_value="deepseek/deepseek-v4.1-flash"), \
             patch.object(Config, 'reasoning_effort', return_value="max"):
            assert Config.ai_prefix() == "AI (deepseek-v4.1-flash@max): "

    def test_default_effort_hidden_when_thinking_off(self):
        """Thinking off: prefix omits @effort even when effort is set."""
        with patch.object(Config, '_ai_prefix_override', None), \
             patch.object(Config, 'model', return_value="deepseek/deepseek-v4.1-flash"), \
             patch.object(Config, 'reasoning_effort', return_value="max"), \
             patch.object(Config, 'thinking', return_value="off"):
            assert Config.ai_prefix() == "AI (deepseek-v4.1-flash): "

    def test_default_no_effort_no_at(self):
        """No reasoning effort set: prefix has no @ suffix."""
        with patch.object(Config, '_ai_prefix_override', None), \
             patch.object(Config, 'model', return_value="deepseek/deepseek-v4.1-flash"), \
             patch.object(Config, 'reasoning_effort', return_value=None):
            assert Config.ai_prefix() == "AI (deepseek-v4.1-flash): "

class TestResponsesThinkingFields:
    """Responses client must not leak chat-shape thinking fields."""

    def _build(self, mode, effort):
        """Build a Responses request payload under mocked Config state."""
        from aicoder.core.responses_client import ResponsesClient
        client = ResponsesClient()
        with patch.object(Config, 'model', return_value="test-model"), \
             patch.object(Config, 'effective_max_tokens', return_value=1000), \
             patch.object(Config, 'reasoning_effort', return_value=effort), \
             patch.object(Config, 'thinking', return_value=mode):
            # thinking_extra_body is a classmethod reading Config.thinking;
            # call the real one with thinking mocked.
            return client._prepare_request_data(
                [{"role": "user", "content": "hi"}], send_tools=False, stream=False)

    def test_thinking_off_sends_no_thinking_or_reasoning(self):
        """Off mode: payload has neither 'thinking' nor 'reasoning' keys."""
        data = self._build("off", "minimal")
        assert "thinking" not in data
        assert "reasoning" not in data
        assert "include" not in data

    def test_thinking_on_sends_reasoning_not_thinking(self):
        """On mode: effort goes to 'reasoning', never a 'thinking' block."""
        data = self._build("on", "minimal")
        assert "thinking" not in data
        assert data["reasoning"] == {"effort": "minimal"}

    def test_thinking_off_extra_body_omitted(self):
        """Off mode: thinking_extra_body() returns None for openai/responses."""
        with patch.object(Config, 'thinking', return_value="off"), \
             patch.dict("os.environ", {"API_PROVIDER": "responses"}, clear=False):
            assert Config.thinking_extra_body() is None
        with patch.object(Config, 'thinking', return_value="off"), \
             patch.object(Config, 'get_reasoning_format', return_value="openai"):
            assert Config.thinking_extra_body() is None

    def test_thinking_on_no_effort_sends_neither(self):
        """On mode without effort: no 'thinking' block leaks either."""
        data = self._build("on", None)
        assert "thinking" not in data


class TestAiPrefixExtra:
    """Env override still wins over all other prefix logic."""

    def test_env_override_replaces_whole_marker2(self):
        """Set env: the value replaces the whole marker verbatim."""
        with patch.object(Config, '_ai_prefix_override', 'Sage: '):
            assert Config.ai_prefix() == "Sage: "
