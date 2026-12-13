import json
from pathlib import Path
from types import SimpleNamespace

from aicoder.plugins import shutdown_recovery
from aicoder.utils import json_utils


class FakeContext:
    def __init__(self, messages):
        self.app = SimpleNamespace(
            message_history=SimpleNamespace(get_messages=lambda: messages)
        )
        self.hooks = {}
        self.commands = {}

    def register_hook(self, name, handler):
        self.hooks[name] = handler

    def register_command(self, name, handler, description):
        self.commands[name] = handler


def test_failed_snapshot_is_retried_then_saved_only_once(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    messages = [{"role": "user", "content": "recover me"}]
    ctx = FakeContext(messages)
    shutdown_recovery.create_plugin(ctx)

    attempts = 0
    writes = []

    def fail_then_write(path, data):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("simulated write failure")
        writes.append((path, data))

    monkeypatch.setattr(json_utils, "write_file", fail_then_write)

    ctx.hooks["on_sigterm"](15)
    assert attempts == 1
    assert not list(tmp_path.glob(".aicoder/session_recovery_*.json"))

    ctx.hooks["on_sighup"](1)
    assert attempts == 2
    assert len(writes) == 1
    assert writes[0][1] == messages
    assert Path(writes[0][0]).name.startswith("session_recovery_")

    ctx.hooks["on_eof_error_readline"](None)
    assert attempts == 2


def test_successful_snapshot_writes_messages_and_does_not_repeat(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    messages = [{"role": "assistant", "content": "snapshot"}]
    ctx = FakeContext(messages)
    shutdown_recovery.create_plugin(ctx)

    ctx.hooks["on_sigterm"](15)
    ctx.hooks["on_sighup"](1)

    files = list(tmp_path.glob(".aicoder/session_recovery_*.json"))
    assert len(files) == 1
    assert json.loads(files[0].read_text()) == messages


def test_same_second_snapshots_do_not_overwrite_each_other(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    class FixedDatetime:
        @staticmethod
        def now():
            return SimpleNamespace(strftime=lambda fmt: "2026-08-04_12-00-00")

    monkeypatch.setattr(shutdown_recovery, "datetime", FixedDatetime)
    first = FakeContext([{"role": "user", "content": "first instance"}])
    second = FakeContext([{"role": "user", "content": "second instance"}])
    shutdown_recovery.create_plugin(first)
    shutdown_recovery.create_plugin(second)

    first.hooks["on_sigterm"](15)
    second.hooks["on_sigterm"](15)

    files = list(tmp_path.glob(".aicoder/session_recovery_*.json"))
    assert len(files) == 2
    assert {json.loads(path.read_text())[0]["content"] for path in files} == {
        "first instance",
        "second instance",
    }
