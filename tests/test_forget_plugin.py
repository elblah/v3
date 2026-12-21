"""Tests for the /forget plugin."""

import json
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


class FakeCommandHandler:
    """Mimics core /save and /load: save writes non-system messages as
    JSON, load preserves the current system message and restores the
    rest. Does not touch FakeHistory.replaced (that probes the plugin's
    own _replace_messages fallback)."""

    def __init__(self, history):
        self.history = history
        self.lines = []

    def handle_command(self, line):
        self.lines.append(line)
        cmd, _, arg = line.partition(" ")
        path = Path(arg)
        if cmd == "save":
            msgs = [m for m in self.history.messages if m.get("role") != "system"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(msgs))
        elif cmd == "load":
            loaded = json.loads(path.read_text())
            system = [m for m in self.history.messages if m.get("role") == "system"][:1]
            rest = [m for m in loaded if m.get("role") != "system"]
            self.history.messages = system + rest


class FakeApp:
    def __init__(self, messages):
        self.message_history = FakeHistory(messages)
        self.command_handler = FakeCommandHandler(self.message_history)


class FakeCtx:
    def __init__(self, messages):
        self.app = FakeApp(messages)
        self.commands = {}
        self.hooks = {}

    def register_hook(self, name, fn, *args, **kwargs):
        self.hooks[name] = fn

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


def test_list_numbers_prompts_and_deletes_nothing(capsys):
    ctx, handler = _setup()
    handler(["list"])
    out = capsys.readouterr().out
    assert "#1: first prompt" in out
    assert "#2: second prompt" in out
    assert ctx.app.message_history.replaced is None


def test_list_collapses_multiline_and_strips_reminder_suffix(capsys):
    msgs = _history() + [
        _msg("user", "third\nbig   prompt\n\n<system-reminder>radio</system-reminder>")]
    ctx, handler = _setup(msgs)
    handler(["list"])
    out = capsys.readouterr().out
    assert "#3: third big prompt" in out
    assert "radio" not in out
    assert forget_mod.list_user_turns(msgs)[2] == (3, "third big prompt")


def test_forget_to_removes_from_number_onwards():
    ctx, handler = _setup()
    handler(["to", "2"])
    assert [m["content"] for m in ctx.app.message_history.messages] == [
        "sys", "first prompt", "first reply", "tool result"]


def test_forget_to_first_keeps_only_system():
    ctx, handler = _setup()
    handler(["to", "1"])
    assert ctx.app.message_history.messages == [_msg("system", "sys")]


def test_forget_to_out_of_range_rejected():
    ctx, handler = _setup()
    handler(["to", "3"])
    handler(["to", "0"])
    handler(["to", "x"])
    handler(["to"])
    assert ctx.app.message_history.replaced is None
    assert forget_mod.forget_from_turn(_history(), 3) is None


def test_string_args_as_passed_by_dispatcher(capsys):
    ctx, handler = _setup()
    handler("list")
    assert "#1: first prompt" in capsys.readouterr().out
    handler("to 2")
    assert [m["content"] for m in ctx.app.message_history.messages] == [
        "sys", "first prompt", "first reply", "tool result"]


def test_forget_hash_number_erases_from_that_prompt_onwards():
    ctx, handler = _setup()
    handler("#2")
    assert [m["content"] for m in ctx.app.message_history.messages] == [
        "sys", "first prompt", "first reply", "tool result"]
    ctx, handler = _setup()
    handler("#3")
    assert ctx.app.message_history.replaced is None
    handler("to #2")
    assert ctx.app.message_history.messages[1]["content"] == "first prompt"


def _setup_detour(tmp_path, monkeypatch, messages=None):
    ctx, handler = _setup(messages)
    snap = tmp_path / "snap.json"
    monkeypatch.setattr(forget_mod, "_detour_path", lambda: snap)
    return ctx, handler, snap


def test_detour_start_end_rolls_back(tmp_path, monkeypatch):
    msgs = _history()
    ctx, handler, snap = _setup_detour(tmp_path, monkeypatch, msgs)
    handler("start")
    hist = ctx.app.message_history
    assert snap.exists()
    hist.messages += [_msg("user", "secret detour"), _msg("assistant", "oooh")]
    handler("end")
    assert hist.messages == msgs
    assert not snap.exists()
    lines = ctx.app.command_handler.lines
    assert any(line.startswith("save ") for line in lines)
    assert any(line.startswith("load ") for line in lines)
    handler("end")  # second end: no-op, snapshot cleared
    assert hist.messages == msgs


def test_detour_double_start_keeps_first_snapshot(tmp_path, monkeypatch):
    ctx, handler, snap = _setup_detour(tmp_path, monkeypatch)
    handler("start")
    first_content = snap.read_text()
    hist = ctx.app.message_history
    hist.messages = hist.messages[:1]
    handler("start")  # must not overwrite with truncated snapshot
    assert snap.read_text() == first_content
    handler("end")
    assert len(hist.messages) == 6


def test_detour_end_without_start_is_noop():
    ctx, handler = _setup()
    handler("end")
    assert ctx.app.message_history.replaced is None


def test_detour_survives_compaction_during_detour(tmp_path, monkeypatch):
    msgs = _history()
    ctx, handler, snap = _setup_detour(tmp_path, monkeypatch, msgs)
    handler("start")
    hist = ctx.app.message_history
    # Simulate compaction rewriting history mid-detour.
    hist.messages = [
        _msg("system", "sys"),
        _msg("user", "[SUMMARY] compacted earlier chat"),
        _msg("user", "secret detour prompt"),
        _msg("assistant", "detour reply"),
    ]
    handler("end")
    assert hist.messages == msgs
    assert not snap.exists()


def test_detour_end_failure_keeps_active(tmp_path, monkeypatch):
    ctx, handler, snap = _setup_detour(tmp_path, monkeypatch)
    handler("start")
    on_bar = ctx.hooks["on_context_bar"]
    hist = ctx.app.message_history
    hist.messages += [_msg("user", "detour"), _msg("assistant", "reply")]
    before = list(hist.messages)
    snap.unlink()  # snapshot file lost mid-detour
    handler("end")
    assert "forget:on" in on_bar()  # still active, retry possible
    assert hist.messages == before


def test_detour_cancel_keeps_messages(tmp_path, monkeypatch):
    ctx, handler, snap = _setup_detour(tmp_path, monkeypatch)
    handler("start")
    hist = ctx.app.message_history
    hist.messages += [_msg("user", "actually legit"), _msg("assistant", "reply")]
    before = list(hist.messages)
    handler("cancel")
    assert hist.messages == before  # nothing rolled back
    assert not snap.exists()
    assert ctx.hooks["on_context_bar"]() is None  # detour mode off
    handler("cancel")  # second cancel: no-op
    assert hist.messages == before


def test_detour_cancel_without_start_is_noop():
    ctx, handler = _setup()
    handler("cancel")
    assert ctx.app.message_history.replaced is None


def test_context_bar_label_only_while_detour_active(tmp_path, monkeypatch):
    ctx, handler, snap = _setup_detour(tmp_path, monkeypatch)
    on_bar = ctx.hooks["on_context_bar"]
    assert on_bar() is None
    handler("start")
    label = on_bar()
    assert "forget:on" in label
    hist = ctx.app.message_history
    hist.messages += [_msg("user", "detour"), _msg("assistant", "reply")]
    assert "forget:on +2" in on_bar()
    handler("end")
    assert on_bar() is None


def test_pure_helpers():
    msgs = _history()
    assert forget_mod.count_user_turns(msgs) == 2
    assert forget_mod.forget_turns(msgs, 3) is None
    assert forget_mod.forget_turns(msgs, 0) is None
    assert len(forget_mod.forget_turns(msgs, 1)) == 4
