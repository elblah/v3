"""Tests for copy plugin: last non-empty assistant message selection."""
import aicoder.plugins.copy as copy_mod


class FakeHistory:
    def __init__(self, messages):
        self._messages = messages

    def get_messages(self):
        return self._messages


class FakeApp:
    def __init__(self, messages):
        self.message_history = FakeHistory(messages)


class FakeCtx:
    def __init__(self, messages):
        self.app = FakeApp(messages)
        self.commands = {}

    def register_command(self, name, handler, description=""):
        self.commands[name] = handler
        self.commands["/" + name] = handler


class FakeProc:
    captured = None

    def __init__(self, *a, **kw):
        pass

    def communicate(self, input=None):
        FakeProc.captured = input
        self.returncode = 0
        return (b"", b"")


class FakeRunResult:
    returncode = 0


def _handler(messages, monkeypatch):
    ctx = FakeCtx(messages)
    copy_mod.create_plugin(ctx)
    monkeypatch.setattr(copy_mod.shutil, "which", lambda name: "/usr/bin/tmux")
    monkeypatch.setattr(copy_mod.subprocess, "run", lambda *a, **kw: FakeRunResult())
    monkeypatch.setattr(copy_mod.subprocess, "Popen", FakeProc)
    FakeProc.captured = None
    return ctx.commands["copy"]


S = {"role": "system", "content": "sys"}


def test_empty_bare_over_assistant_skipped(monkeypatch):
    msgs = [S,
            {"role": "user", "content": "design it"},
            {"role": "assistant", "content": "the real answer"},
            {"role": "user", "content": "You stopped without [OVER]..."},
            {"role": "assistant", "content": ""}]
    _handler(msgs, monkeypatch)("tmux")
    assert FakeProc.captured == b"the real answer"


def test_over_only_and_tagged_cleaned(monkeypatch):
    msgs = [S, {"role": "assistant", "content": "real text\n[OVER]"}]
    _handler(msgs, monkeypatch)("tmux")
    assert FakeProc.captured == b"real text"


def test_list_content_assistant(monkeypatch):
    msgs = [S, {"role": "assistant", "content": [
        {"type": "text", "text": "hello"},
        {"type": "tool_use", "text": "ignored"},
        {"type": "text", "text": "world"}]}]
    _handler(msgs, monkeypatch)("tmux")
    assert FakeProc.captured == b"hello world"


def test_no_assistant_reports_none(monkeypatch, capsys):
    msgs = [S, {"role": "user", "content": "hi"}]
    _handler(msgs, monkeypatch)("tmux")
    assert FakeProc.captured is None
    assert "No messages in history to copy" in capsys.readouterr().out


def test_only_empty_assistant_reports_none(monkeypatch, capsys):
    msgs = [S, {"role": "assistant", "content": "[OVER]"}]
    _handler(msgs, monkeypatch)("tmux")
    assert FakeProc.captured is None
    assert "No messages in history to copy" in capsys.readouterr().out
