"""Tests for the direction plugin (locked direction restated every turn)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from aicoder.plugins import direction as dirp


class FakeMessageHistory:
    def __init__(self, messages=None):
        # keep the caller's list object: tests append to it to mimic new turns
        self.messages = messages if messages is not None else []

    def get_messages(self):
        return self.messages


class FakeApp:
    def __init__(self, messages=None):
        self.message_history = FakeMessageHistory(messages)
        self.rebuilds = 0

    def rebuild_system_prompt(self):
        self.rebuilds += 1


class FakeCtx:
    def __init__(self, app):
        self.app = app
        self.hooks = {}
        self.commands = {}

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_command(self, name, fn, **kwargs):
        self.commands[name] = fn


def _setup(messages=None, enabled=True):
    dirp.DirectionState.enabled = False
    dirp.DirectionState.lock = None
    dirp.DirectionState.history = []
    dirp.DirectionState.lock_user_count = 0
    app = FakeApp(messages)
    ctx = FakeCtx(app)
    dirp.create_plugin(ctx)
    if enabled:
        ctx.commands["/direction"]("on")
    return ctx


def _reply(text):
    return {"role": "assistant", "content": text}


USER = {"role": "user", "content": "port the apps one by one"}

LOCK_LINE = (
    "[DIRECTION] state=LOCKED | goal=port java apps to js | "
    "must=one by one, verify each | done_when=all apps ported and run"
)


def test_off_by_default_no_text_no_injection():
    ctx = _setup(enabled=False)
    assert ctx.hooks["on_system_prompt_append"]() == ""
    data = {"messages": [{"role": "user", "content": "hi"}]}
    out = ctx.hooks["transform_request"](data)
    assert out is data


def test_on_returns_system_section_and_rebuilds():
    ctx = _setup(enabled=False)
    ctx.commands["/direction"]("on")
    assert ctx.app.rebuilds == 1
    assert "[DIRECTION]" in ctx.hooks["on_system_prompt_append"]()
    ctx.commands["/direction"]("off")
    assert ctx.app.rebuilds == 2
    assert ctx.hooks["on_system_prompt_append"]() == ""


def test_injects_block_at_tail_without_mutating_history():
    ctx = _setup()
    msg = {"role": "user", "content": "hi"}
    out = ctx.hooks["transform_request"]({"messages": [msg]})
    assert "state=EXPLORING" in out["messages"][-1]["content"]
    assert msg["content"] == "hi"  # history dict untouched
    assert len(out["messages"]) == 1


def test_block_appends_as_new_message_after_tool_result():
    ctx = _setup()
    data = {"messages": [{"role": "tool", "content": "result"}]}
    out = ctx.hooks["transform_request"](data)
    assert out["messages"][-1]["role"] == "user"
    assert "[DIRECTION]" in out["messages"][-1]["content"]
    assert data["messages"][-1]["role"] == "tool"  # original untouched


def test_lock_captured_and_injected():
    ctx = _setup([USER])
    ctx.hooks["after_assistant_message_added"](_reply("ok\n" + LOCK_LINE))
    lock = dirp.DirectionState.lock
    assert lock["goal"] == "port java apps to js"
    assert lock["done_when"] == "all apps ported and run"
    out = ctx.hooks["transform_request"]({"messages": [dict(USER)]})
    text = out["messages"][-1]["content"]
    assert "state=LOCKED" in text
    assert "goal: port java apps to js" in text
    assert "must: one by one, verify each" in text


def test_sticky_rewrite_rejected_without_user_change():
    ctx = _setup([USER])
    ctx.hooks["after_assistant_message_added"](_reply(LOCK_LINE))
    ctx.hooks["after_assistant_message_added"](
        _reply("[DIRECTION] state=LOCKED | goal=something else | must=x | done_when=y")
    )
    assert dirp.DirectionState.lock["goal"] == "port java apps to js"
    assert any("[rejected]" in h for h in dirp.DirectionState.history)


def test_relock_allowed_after_real_user_message():
    msgs = [USER]
    ctx = _setup(msgs)
    ctx.hooks["after_assistant_message_added"](_reply(LOCK_LINE))
    msgs.append({"role": "user", "content": "actually port only the big ones"})
    ctx.hooks["after_assistant_message_added"](
        _reply("[DIRECTION] state=LOCKED | goal=port big apps | must=one by one | done_when=big ones run")
    )
    assert dirp.DirectionState.lock["goal"] == "port big apps"


def test_harness_message_does_not_authorize_relock():
    msgs = [USER]
    ctx = _setup(msgs)
    ctx.hooks["after_assistant_message_added"](_reply(LOCK_LINE))
    msgs.append({"role": "user", "content": "compact now\n\n[NUDGE:COMPACTION]"})
    ctx.hooks["after_assistant_message_added"](
        _reply("[DIRECTION] state=LOCKED | goal=other | must=m | done_when=d")
    )
    assert dirp.DirectionState.lock["goal"] == "port java apps to js"


def test_position_moves_without_relock():
    ctx = _setup([USER])
    ctx.hooks["after_assistant_message_added"](_reply(LOCK_LINE))
    ctx.hooks["after_assistant_message_added"](
        _reply(
            "[DIRECTION] state=LOCKED | goal=port java apps to js | "
            "must=one by one, verify each | done_when=all apps ported and run | "
            "position=47/200"
        )
    )
    assert dirp.DirectionState.lock["position"] == "47/200"
    assert not any("[rejected]" in h for h in dirp.DirectionState.history)


def test_exploring_releases_lock():
    ctx = _setup([USER])
    ctx.hooks["after_assistant_message_added"](_reply(LOCK_LINE))
    ctx.hooks["after_assistant_message_added"](_reply("[DIRECTION] state=EXPLORING"))
    assert dirp.DirectionState.lock is None


def test_exploring_block_never_stops_the_work():
    ctx = _setup()
    out = ctx.hooks["transform_request"]({"messages": [dict(USER)]})
    text = out["messages"][-1]["content"]
    assert "do not start executing" not in text
    assert "always wins" in text
    section = ctx.hooks["on_system_prompt_append"]()
    assert "EXPLORING never means" in section


def test_lock_prints_highlighted_banner(capsys):
    ctx = _setup([USER])
    capsys.readouterr()  # drain output from setup
    ctx.hooks["after_assistant_message_added"](_reply(LOCK_LINE))
    out = capsys.readouterr().out
    assert "═" in out
    assert "[DIRECTION] LOCKED" in out
    assert "port java apps to js" in out
    assert "done_when" in out and "all apps ported and run" in out


def test_rejected_write_prints_banner(capsys):
    ctx = _setup([USER])
    ctx.hooks["after_assistant_message_added"](_reply(LOCK_LINE))
    capsys.readouterr()
    ctx.hooks["after_assistant_message_added"](
        _reply("[DIRECTION] state=LOCKED | goal=something else | must=x | done_when=y")
    )
    out = capsys.readouterr().out
    assert "REJECTED" in out
    assert "port java apps to js" in out  # the kept lock is shown


def test_show_status_history_commands():
    ctx = _setup([USER])
    ctx.hooks["after_assistant_message_added"](_reply(LOCK_LINE))
    assert "state=LOCKED" in ctx.commands["/direction"]("show")
    assert "locked" in ctx.commands["/direction"]("status").lower()
    assert "goal=port java apps to js" in ctx.commands["/direction"]("history")
    assert "EXPLORING" in ctx.commands["/direction"]("reset")
    assert dirp.DirectionState.lock is None
