"""
Tests for `/thinking discard` - strip stored reasoning attributes from history

Motivation: reasoning blobs are bound to the model/connection that produced
them, so replaying them after a model switch is rejected by the endpoint.
Discarding them lets the same session continue on another model.
"""

from unittest.mock import Mock

from aicoder.core.commands.thinking import ThinkingCommand
from aicoder.core.commands.base import CommandContext
from aicoder.core.stats import Stats
from aicoder.core.message_history import MessageHistory


class HookRecorder:
    """Minimal plugin system stand-in that records hook calls"""

    def __init__(self):
        self.calls = []

    def call_hooks(self, name, *args, **kwargs):
        self.calls.append((name, args))


def build_context():
    stats = Stats()
    history = MessageHistory(stats)
    recorder = HookRecorder()
    history.set_plugin_system(recorder)
    context = CommandContext(
        message_history=history,
        input_handler=Mock(),
        stats=stats,
    )
    return context, history, recorder


def poisoned_history():
    return [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "question one"},
        {
            "role": "assistant",
            "content": "answer one",
            "reasoning_content": "thinking text",
            "reasoning": "other thinking text",
            "thinking": "another thinking text",
            "reasoning_text": "yet another",
            "reasoning_items": [{"id": "rs_1", "type": "reasoning"}],
            "reasoning_details": [
                {"type": "reasoning.encrypted", "data": "opaque"}
            ],
            "thinking_signature": "sig",
        },
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                }
            ],
            "reasoning_content": "tool turn thinking",
            "reasoning_items": [{"id": "rs_2", "type": "reasoning"}],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "tool output"},
        {"role": "assistant", "content": "final answer"},
    ]


def test_discard_strips_all_reasoning_attributes():
    context, history, recorder = build_context()
    history.messages = poisoned_history()

    cmd = ThinkingCommand(context)
    result = cmd.execute(["discard"])

    assert not result.should_quit
    assert not result.run_api_call

    reasoning_keys = (
        "reasoning_content",
        "reasoning",
        "thinking",
        "reasoning_text",
        "reasoning_items",
        "reasoning_details",
        "thinking_signature",
    )
    for msg in history.get_messages():
        for key in reasoning_keys:
            assert key not in msg, f"{key} survived in {msg}"

    # Non-reasoning content is untouched, message count unchanged
    msgs = history.get_messages()
    assert len(msgs) == 6
    assert msgs[1]["content"] == "question one"
    assert msgs[2]["content"] == "answer one"
    assert msgs[3]["tool_calls"][0]["id"] == "call_1"
    assert msgs[4]["content"] == "tool output"
    assert msgs[5]["content"] == "final answer"

    # History was re-set so persistence hooks (session autosaver) run
    assert [name for name, _ in recorder.calls] == ["after_messages_set"]


def test_discard_twice_is_noop_second_time():
    context, history, recorder = build_context()
    history.messages = poisoned_history()

    cmd = ThinkingCommand(context)
    cmd.execute(["discard"])
    recorder.calls.clear()

    result = cmd.execute(["discard"])

    assert not result.should_quit
    assert not result.run_api_call
    # Nothing left to strip: hooks must not fire again
    assert recorder.calls == []


def test_discard_clean_history_keeps_messages():
    context, history, recorder = build_context()
    original = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
    ]
    history.messages = [dict(m) for m in original]

    cmd = ThinkingCommand(context)
    cmd.execute(["discard"])

    assert history.get_messages() == original
    assert recorder.calls == []


def test_discard_honors_explicit_reasoning_field(monkeypatch):
    monkeypatch.setenv("AICODER_REASONING_FIELD", "custom_reasoning_blob")
    context, history, recorder = build_context()
    history.messages = [
        {
            "role": "assistant",
            "content": "hi",
            "custom_reasoning_blob": "opaque",
        }
    ]

    cmd = ThinkingCommand(context)
    cmd.execute(["discard"])

    msgs = history.get_messages()
    assert "custom_reasoning_blob" not in msgs[0]
    assert msgs[0]["content"] == "hi"
    assert [name for name, _ in recorder.calls] == ["after_messages_set"]
