"""Named sessions: /save <name> + /load list|#N|<name> (core commands)."""

import json
import os
from types import SimpleNamespace

from aicoder.core.commands.load import LoadCommand
from aicoder.core.commands.save import SaveCommand
from aicoder.core.commands.session_files import is_session_name

SYSTEM = {"role": "system", "content": "sys"}


class FakeHistory:
    def __init__(self, messages):
        self.messages = list(messages)

    def get_messages(self):
        return list(self.messages)

    def get_chat_messages(self):
        return [m for m in self.messages if m.get("role") != "system"]

    def set_messages(self, messages):
        self.messages = list(messages)

    def remove_orphan_tool_results(self):
        pass


class FakePluginSystem:
    def __init__(self):
        self.calls = []

    def call_hooks(self, *args):
        self.calls.append(args)


def _context(messages):
    history = FakeHistory(messages)
    return SimpleNamespace(
        message_history=history,
        command_handler=SimpleNamespace(plugin_system=FakePluginSystem()),
    ), history


def _seed(content="hello"):
    return [SYSTEM, {"role": "user", "content": content}, {"role": "assistant", "content": "hi"}]


def test_is_session_name():
    assert is_session_name("work-1")
    assert is_session_name("A_b")
    assert not is_session_name("a/b")
    assert not is_session_name("a.json")
    assert not is_session_name("../x")
    assert not is_session_name("")


def test_save_named_goes_to_sessions_dir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    ctx, history = _context(_seed())
    SaveCommand(ctx).execute(["work"])

    saved = tmp_path / ".aicoder" / "sessions" / "work.json"
    assert saved.is_file()
    assert not (tmp_path / "work").exists()
    assert json.loads(saved.read_text()) == history.get_chat_messages()


def test_save_path_unchanged(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    ctx, _ = _context(_seed())
    SaveCommand(ctx).execute(["plain.json"])

    assert (tmp_path / "plain.json").is_file()
    assert not (tmp_path / ".aicoder" / "sessions").exists()


def test_load_by_name_list_and_number(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    ctx, history = _context(_seed("alpha text"))
    SaveCommand(ctx).execute(["alpha"])
    alpha = tmp_path / ".aicoder" / "sessions" / "alpha.json"
    os.utime(alpha, (1000, 1000))  # alpha older than beta

    history.set_messages(_seed("beta text"))
    SaveCommand(ctx).execute(["beta"])

    LoadCommand(ctx).execute(["list"])
    out = capsys.readouterr().out
    assert "#1: beta" in out
    assert "#2: alpha" in out

    history.set_messages([SYSTEM])
    LoadCommand(ctx).execute(["alpha"])
    assert history.messages[0] == SYSTEM
    assert history.messages[1]["content"] == "alpha text"

    history.set_messages([SYSTEM])
    LoadCommand(ctx).execute(["#1"])  # newest first = beta
    assert history.messages[1]["content"] == "beta text"


def test_load_number_out_of_range(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    ctx, history = _context(_seed("keep me"))
    SaveCommand(ctx).execute(["only"])

    history.set_messages(_seed("current"))
    before = history.get_messages()
    LoadCommand(ctx).execute(["#9"])
    LoadCommand(ctx).execute(["#x"])
    assert history.messages == before


def test_save_load_multiword_title_slug(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    ctx, history = _context(_seed("garage text"))
    # Dispatch splits on whitespace: /save the garage start
    SaveCommand(ctx).execute(["the", "garage", "start"])
    saved = tmp_path / ".aicoder" / "sessions" / "the-garage-start.json"
    assert saved.is_file()

    history.set_messages([SYSTEM])
    LoadCommand(ctx).execute(["the", "garage", "start"])
    assert history.messages[1]["content"] == "garage text"

    # Quoted variant: /load 'the garage start'
    history.set_messages([SYSTEM])
    LoadCommand(ctx).execute(["'the", "garage", "start'"])
    assert history.messages[1]["content"] == "garage text"


def test_load_literal_path_still_works(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "solo.json").write_text(json.dumps(_seed("solo text")))
    ctx, history = _context([SYSTEM])
    LoadCommand(ctx).execute(["solo.json"])
    assert history.messages[1]["content"] == "solo text"
