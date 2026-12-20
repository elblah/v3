"""Tests for the /forget plugin."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from aicoder.plugins import forget as forget_mod


class FakeHistory:
    def __init__(self, messages):
        self.messages = list(messages)
        self.replaced = None

    def get_messages(self):
        return list(self.messages)

    def replace_messages(self, messages):
        self.replaced = list(messages)
        self.messages = list(messages)


class FakeApp:
    def __init__(self, messages):
        self.message_history = FakeHistory(messages)


class FakeCtx:
    def __init__(self, messages):
        self.app = FakeApp(messages)
        self.commands = {}

    def register_command(self, name, fn, *args, **kwargs):
        # Real registry stores without slash; accept both in tests.
        self.commands[name] = fn
        self.commands["/" + name.lstrip("/")] = fn


def _msg(role, content):
    return {"role": role, "content": content}


def _history():
    return [
        _msg("system", "sys"),
        _msg("user", "first prompt"),
        _msg("assistant", "first reply"),
        _msg("tool", "tool result"),
        _msg("user", "second prompt"),
        _msg("assistant", "second reply"),
    ]


def _setup(messages=None):
    ctx = FakeCtx(_history() if messages is None else messages)
    forget_mod.create_plugin(ctx)
    return ctx, ctx.commands["forget"]


def test_no_args_deletes_nothing():
    ctx, handler = _setup()
    handler([])
    assert ctx.app.message_history.replaced is None
    assert len(ctx.app.message_history.messages) == 6


def test_forget_one_removes_last_turn_only():
    ctx, handler = _setup()
    handler(["1"])
    msgs = ctx.app.message_history.messages
    assert [m["content"] for m in msgs] == [
        "sys",
        "first prompt",
        "first reply",
        "tool result",
    ]


def test_forget_two_removes_two_turns():
    ctx, handler = _setup()
    handler(["2"])
    assert ctx.app.message_history.messages == [_msg("system", "sys")]


def test_system_reminder_not_counted():
    msgs = _history() + [_msg("user", "<system-reminder>hidden</system-reminder>")]
    ctx, handler = _setup(msgs)
    handler(["1"])
    contents = [m["content"] for m in ctx.app.message_history.messages]
    # Last REAL turn (second prompt) forgotten, reminder after it also gone.
    assert "second prompt" not in contents
    assert "first prompt" in contents


def test_invalid_and_zero_rejected():
    ctx, handler = _setup()
    handler(["abc"])
    handler(["0"])
    handler(["-1"])
    assert ctx.app.message_history.replaced is None


def test_too_many_rejected():
    ctx, handler = _setup()
    handler(["99"])
    assert ctx.app.message_history.replaced is None
    assert len(ctx.app.message_history.messages) == 6


def test_multipart_user_content_counted():
    msgs = [
        _msg("system", "sys"),
        _msg("user", [{"type": "text", "text": "hello"}]),
        _msg("assistant", "hi"),
    ]
    ctx, handler = _setup(msgs)
    handler(["1"])
    assert ctx.app.message_history.messages == [_msg("system", "sys")]


def test_pure_helpers():
    msgs = _history()
    assert forget_mod.count_user_turns(msgs) == 2
    assert forget_mod.forget_turns(msgs, 3) is None
    assert forget_mod.forget_turns(msgs, 0) is None
    assert len(forget_mod.forget_turns(msgs, 1)) == 4
