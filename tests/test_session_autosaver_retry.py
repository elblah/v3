import importlib.util
import json
from pathlib import Path

from aicoder.core.message_history import MessageHistory


ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location(
    "session_autosaver_retry",
    ROOT / "aicoder" / "plugins" / "session-autosaver.py",
)
autosaver = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(autosaver)


class FakeStats:
    current_prompt_size = 0

    def set_current_prompt_size(self, tokens, cached):
        self.current_prompt_size = tokens

    def increment_messages_sent(self):
        pass


class FakeHistoryApp:
    def __init__(self):
        self.stats = FakeStats()
        self.message_history = MessageHistory(self.stats)
        self.message_history.set_messages([{"role": "system", "content": "sys"}])


class FakeCtx:
    def __init__(self, app):
        self.app = app
        self.hooks = {}

    def register_hook(self, name, callback):
        self.hooks[name] = callback


def read_messages(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def test_failed_append_is_recovered_by_next_save(tmp_path, monkeypatch):
    session_file = tmp_path / "session.jsonl"
    monkeypatch.setenv("SESSION_FILE", str(session_file))
    ctx = FakeCtx(FakeHistoryApp())
    plugin = autosaver.create_plugin(ctx)
    ctx.hooks["after_session_initialized"]([])

    from aicoder.utils import jsonl_utils

    original_append = jsonl_utils.append_file

    def fail_first_append(path, message):
        jsonl_utils.append_file = original_append
        raise OSError("simulated append failure")

    monkeypatch.setattr(jsonl_utils, "append_file", fail_first_append)
    history = ctx.app.message_history
    history.add_user_message("first")
    ctx.hooks["after_user_message_added"](history.messages[-1])
    history.add_user_message("second")
    ctx.hooks["after_user_message_added"](history.messages[-1])

    assert [message["content"] for message in read_messages(session_file)] == [
        "first",
        "second",
    ]
    plugin["cleanup"]()


def test_failed_history_replacement_is_recovered_by_next_save(tmp_path, monkeypatch):
    session_file = tmp_path / "session.jsonl"
    monkeypatch.setenv("SESSION_FILE", str(session_file))
    ctx = FakeCtx(FakeHistoryApp())
    plugin = autosaver.create_plugin(ctx)
    ctx.hooks["after_session_initialized"]([])
    history = ctx.app.message_history
    history.add_user_message("old")
    ctx.hooks["after_user_message_added"](history.messages[-1])

    from aicoder.utils import jsonl_utils

    original_write = jsonl_utils.write_file

    def fail_first_rewrite(path, messages):
        jsonl_utils.write_file = original_write
        raise OSError("simulated rewrite failure")

    monkeypatch.setattr(jsonl_utils, "write_file", fail_first_rewrite)
    replacement = {"role": "assistant", "content": "replacement"}
    history.set_messages([{"role": "system", "content": "sys"}, replacement])
    ctx.hooks["after_messages_set"](history.messages)
    history.add_user_message("next")
    ctx.hooks["after_user_message_added"](history.messages[-1])

    assert [message["content"] for message in read_messages(session_file)] == [
        "replacement",
        "next",
    ]
    plugin["cleanup"]()
