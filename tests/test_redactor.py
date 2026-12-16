"""Redactor plugin: mask outbound payload, keep local values real."""

import importlib.util
import os
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

PLUGIN_PATH = Path(__file__).parent.parent / "aicoder" / "plugins" / "redactor.py"


@pytest.fixture
def make_redactor(tmp_path, monkeypatch):
    def _make(enabled="0", map_content=None, rules_content=None):
        map_file = tmp_path / "redactor-map"
        rules_file = tmp_path / "redactor.rules"
        if map_content is not None:
            map_file.write_text(map_content, encoding="utf-8")
        if rules_content is not None:
            rules_file.write_text(rules_content, encoding="utf-8")
        monkeypatch.setenv("AICODER_REDACTOR_FILE", str(map_file))
        monkeypatch.setenv("AICODER_REDACTOR_RULES", str(rules_file))
        monkeypatch.setenv("REDACTOR", enabled)

        from aicoder.core.plugin_system import PluginSystem

        ps = PluginSystem()
        ps.set_app(types.SimpleNamespace(message_history=None, stats=None))

        spec = importlib.util.spec_from_file_location(
            "plugin_redactor_test", str(PLUGIN_PATH)
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.create_plugin(ps.context)
        return types.SimpleNamespace(ps=ps, module=module, map_file=map_file, rules_file=rules_file)

    return _make


@pytest.fixture
def r(make_redactor):
    return make_redactor(enabled="1")


def fire(ps, event, *args):
    results = ps.call_hooks(event, *args)
    return results


def transform(ps, data):
    return ps.call_hooks_with_return("transform_request", data)


def test_disabled_by_default_no_masking(make_redactor):
    t = make_redactor(enabled="0")
    data = {"messages": [{"role": "user", "content": "me@family.example"}]}
    out = transform(t.ps, data)
    assert out["messages"][0]["content"] == "me@family.example"
    assert fire(t.ps, "on_system_prompt_append")[0] == ""


def test_masks_email_and_domain_stably(r):
    msg = {"role": "user", "content": "write to me@family.example or bob@family.example"}
    fire(r.ps, "after_user_message_added", msg)

    data = {"messages": [msg, {"role": "tool", "content": "see family.example docs"}]}
    out = transform(r.ps, data)
    wire = out["messages"][0]["content"] + " | " + out["messages"][1]["content"]
    assert "me@family.example" not in wire
    assert "bob@family.example" not in wire
    assert "family.example" not in wire
    assert "[REDACTOR:email_1]" in wire
    assert "[REDACTOR:email_2]" in wire
    assert "[REDACTOR:domain_1]" in wire


def test_local_history_untouched_by_transform(r):
    msg = {"role": "user", "content": "me@family.example"}
    fire(r.ps, "after_user_message_added", msg)
    data = {"messages": [msg]}
    transform(r.ps, data)
    assert msg["content"] == "me@family.example"


def test_map_file_persisted_and_preseeded(make_redactor):
    t = make_redactor(enabled="1", map_content="email_7=seeded@handmade.example\n")
    data = {"messages": [{"role": "user", "content": "seeded@handmade.example handmade.example"}]}
    out = transform(t.ps, data)
    wire = out["messages"][0]["content"]
    assert "[REDACTOR:email_7]" in wire
    # Domain caught by explicit domain rule (lookbehind matches part of
    # seeded email in outbound scan), not by hidden derivation.
    assert "[REDACTOR:domain_1]" in wire

    fire(t.ps, "after_user_message_added",
         {"role": "tool", "content": "new person@other.example"})
    saved = t.map_file.read_text(encoding="utf-8")
    assert "email_7=seeded@handmade.example" in saved
    assert "email_8=new person@other.example" not in saved  # space breaks regex
    assert "person@other.example" in saved
    # Domain from that email IS caught by the explicit domain rule
    assert "domain_" in saved


def test_assistant_output_unmasked_in_place(r):
    fire(r.ps, "after_user_message_added",
         {"role": "user", "content": "me@family.example"})
    msg = {
        "role": "assistant",
        "content": "mail [REDACTOR:email_1] at [REDACTOR:domain_1]",
        "tool_calls": [{
            "id": "1", "type": "function",
            "function": {"name": "write_file",
                         "arguments": '{"path": "x", "content": "[REDACTOR:email_1]"}'},
        }],
    }
    fire(r.ps, "after_assistant_message_added", msg)
    assert msg["content"] == "mail me@family.example at family.example"
    args = msg["tool_calls"][0]["function"]["arguments"]
    assert "me@family.example" in args


def test_tool_arguments_unmasked_before_execution(r):
    fire(r.ps, "after_user_message_added",
         {"role": "user", "content": "me@family.example"})
    args = {"path": "cfg.txt", "content": "contact [REDACTOR:email_1]"}
    fire(r.ps, "before_tool_execution", "write_file", args)
    assert args["content"] == "contact me@family.example"


def test_unknown_tag_left_alone(r):
    assert r.module.Redactor().unmask_text("[REDACTOR:email_99]") == "[REDACTOR:email_99]"


def test_case_insensitive_masking(r):
    fire(r.ps, "after_user_message_added",
         {"role": "user", "content": "ME@Family.Example"})
    data = {"messages": [{"role": "user", "content": "me@FAMILY.example"}]}
    out = transform(r.ps, data)
    assert "me@FAMILY.example" not in out["messages"][0]["content"]


def test_toggle_on_off_via_command(r):
    cmd = r.ps.commands["redactor"]["fn"]

    cmd("off")
    data = {"messages": [{"role": "user", "content": "me@family.example"}]}
    out = transform(r.ps, data)
    assert out["messages"][0]["content"] == "me@family.example"
    assert fire(r.ps, "on_system_prompt_append")[0] == ""

    # While off, scanning stops too
    fire(r.ps, "after_user_message_added",
         {"role": "user", "content": "hidden@secret.example"})
    cmd("on")
    data = {"messages": [{"role": "user", "content": "hidden@secret.example"}]}
    # Outbound safety net registers + masks even without add-time scan.
    out = transform(r.ps, data)
    assert "[REDACTOR:email_" in out["messages"][0]["content"]
    assert "hidden@secret.example" not in out["messages"][0]["content"]

    assert "REDACTOR" in fire(r.ps, "on_system_prompt_append")[0]


def test_defaults_rules_created_on_enable(make_redactor):
    t = make_redactor(enabled="0")
    assert not t.rules_file.exists()
    t.ps.commands["redactor"]["fn"]("on")
    assert t.rules_file.exists()
    assert "email =" in t.rules_file.read_text(encoding="utf-8")


def test_existing_rules_not_overwritten(make_redactor):
    custom = "# mine\nemail = custom[^@]*@example\\.com\n"
    t = make_redactor(enabled="1", rules_content=custom)
    assert t.rules_file.read_text(encoding="utf-8") == custom


def test_rules_reloaded_on_enable_and_subdomain_rule(make_redactor):
    t = make_redactor(enabled="1", rules_content="email=[A-Za-z0-9._%+\\-]+@[A-Za-z0-9.\\-]+\\.[A-Za-z]{2,}\n")
    t.rules_file.write_text(
        "email = [A-Za-z0-9._%+\\-]+@[A-Za-z0-9.\\-]+\\.[A-Za-z]{2,}\n"
        "# Filter subdomains\n"
        "subdomain = (?:[a-z0-9-]+\\.)+example\\.com\n", encoding="utf-8")
    t.ps.commands["redactor"]["fn"]("on")
    fire(t.ps, "after_user_message_added",
         {"role": "user", "content": "open app-123.example.com please"})
    out = transform(t.ps, {"messages": [{"role": "user", "content": "app-123.example.com"}]})
    assert out["messages"][0]["content"] == "[REDACTOR:subdomain_1]"


def test_bad_regex_line_skipped(make_redactor):
    t = make_redactor(enabled="1", rules_content="bad = ([unclosed\nemail = a+@b\\.com\n")
    fire(t.ps, "after_user_message_added",
         {"role": "user", "content": "mail aa@b.com"})
    out = transform(t.ps, {"messages": [{"role": "user", "content": "aa@b.com"}]})
    assert "[REDACT" + "OR:email_1]" in out["messages"][0]["content"]


def test_transform_registers_unseen_values(r):
    # Value never scanned at add-time (predates enable): outbound safety
    # net must still catch + mask it, and create the map file.
    data = {"messages": [{"role": "user", "content": "ask me@family.example"}]}
    out = transform(r.ps, data)
    assert "me@family.example" not in out["messages"][0]["content"]
    assert "[REDACT" + "OR:email_1]" in out["messages"][0]["content"]
    assert r.map_file.exists()


def test_enable_backfills_existing_history(make_redactor):
    t = make_redactor(enabled="0")
    t.ps._app.message_history = types.SimpleNamespace(
        messages=[{"role": "user", "content": "old me@family.example"}])
    t.ps.commands["redactor"]["fn"]("on")
    assert "email_1=me@family.example" in t.map_file.read_text(encoding="utf-8")


def test_toggle_rebuilds_system_prompt(make_redactor):
    # System prompt built once at startup: enabling mid-session must
    # trigger rebuild, else model never sees the explanation note.
    t = make_redactor(enabled="0")
    calls = []
    t.ps._app.rebuild_system_prompt = lambda: calls.append(1)
    cmd = t.ps.commands["redactor"]["fn"]
    cmd("on")
    assert calls == [1]
    cmd("off")
    assert calls == [1, 1]


def test_stream_display_unmasks_split_tags(r, capsys):
    # Live screen output must show real values, not tags, even when a
    # tag is split across streamed chunks.
    from unittest.mock import Mock

    from aicoder.core.stream_processor import StreamProcessor

    fire(r.ps, "after_user_message_added",
         {"role": "user", "content": "me@family.example"})
    tag = "[REDACT" + "OR:email_1]"
    client = Mock()
    client.process_with_colorization.side_effect = lambda t: t
    client.stream_request.return_value = iter([
        {"choices": [{"delta": {"content": "mail " + tag[:8]}}]},
        {"choices": [{"delta": {"content": tag[8:] + " done"}}]},
    ])
    proc = StreamProcessor(client, plugin_system=r.ps)
    result = proc.process_stream([{"role": "user", "content": "hi"}],
                                  Mock(return_value=True), Mock())
    out = capsys.readouterr().out
    assert "me@family.example" in out
    assert tag not in out
    assert tag in result["full_response"]


def test_system_note_present_only_when_on(r):
    note = fire(r.ps, "on_system_prompt_append")[0]
    assert "[REDACTOR:<tag>]" in note
