"""Tests for the quiet display plugin (print gate + tool counter)."""

import builtins
import re
import sys

import pytest

from aicoder.plugins import quiet as quiet_mod

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


class FakeConfig:
    colors = {"yellow": "\x1b[33m", "reset": "\x1b[0m"}
    yolo = False
    thinking = True

    @staticmethod
    def yolo_mode():
        return FakeConfig.yolo

    @staticmethod
    def set_yolo_mode(value):
        FakeConfig.yolo = value

    @staticmethod
    def show_thinking():
        return FakeConfig.thinking

    @staticmethod
    def set_show_thinking(value):
        FakeConfig.thinking = value


class FakeOut:
    """Fake sys.stdout: collects every write, optional tty."""

    def __init__(self, tty=True):
        self.chunks = []
        self._tty = tty

    def write(self, text):
        self.chunks.append(text)
        return len(text)

    def flush(self):
        pass

    def isatty(self):
        return self._tty

    @property
    def text(self):
        return "".join(self.chunks)


class FakeCtx:
    def __init__(self):
        self.hooks = {}
        self.commands = {}

    def register_hook(self, name, fn):
        self.hooks.setdefault(name, []).append(fn)

    def register_command(self, name, fn, description=""):
        self.commands[name] = fn


@pytest.fixture
def env(monkeypatch):
    """Load the plugin with a fake Config, fake stdout and a print recorder."""
    monkeypatch.setattr(builtins, "print", builtins.print)  # undo our patch later
    monkeypatch.setattr(quiet_mod, "Config", FakeConfig)
    monkeypatch.delenv("QUIET", raising=False)
    # pin the locale so the count line is English whatever the host uses
    monkeypatch.delenv("QUIET_LANG", raising=False)
    monkeypatch.delenv("LC_ALL", raising=False)
    monkeypatch.delenv("LC_MESSAGES", raising=False)
    monkeypatch.delenv("LANGUAGE", raising=False)
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    FakeConfig.yolo = False
    FakeConfig.thinking = True

    def _load(quiet_on=False, tty=True):
        real_print = builtins.print
        printed = []
        raw = []

        def recorder(*args, **kwargs):
            line = " ".join(str(a) for a in args)
            raw.append(line)
            printed.append(ANSI_RE.sub("", line))

        monkeypatch.setattr(quiet_mod, "_ORIG_PRINT", recorder)
        builtins.print = real_print
        monkeypatch.setenv("QUIET", "1" if quiet_on else "0")
        ctx = FakeCtx()
        quiet_mod.create_plugin(ctx)
        out = FakeOut(tty=tty)
        monkeypatch.setattr(sys, "stdout", out)
        state = {"printed": printed, "raw": raw, "ctx": ctx, "out": out}

        def hook(name, *args):
            for fn in ctx.hooks.get(name, []):
                fn(*args)

        state["hook"] = hook
        state["cmd"] = lambda s: ctx.commands["quiet"](s)
        return state

    return _load


def test_off_passes_everything(env):
    e = env(quiet_on=False)
    e["hook"]("before_ai_processing")
    builtins.print("[*] Tool: bash")
    assert e["printed"] == ["[*] Tool: bash"]
    assert e["out"].text == ""


def test_ai_turn_drops_tool_lines_and_keeps_stream_text(env):
    e = env(quiet_on=True)
    e["hook"]("before_ai_processing")
    builtins.print("[*] Tool: edit_file")
    builtins.print("Path: .aicoder/memory/autoload.md")
    builtins.print("[x] Error: Must read file first before editing.")
    builtins.print("thinking text", end="")
    assert e["printed"] == ["thinking text"]


def test_stderr_always_passes(env):
    e = env(quiet_on=True)
    e["hook"]("before_ai_processing")
    builtins.print("[x] boom", file=sys.stderr)
    assert e["printed"] == ["[x] boom"]


def test_user_turn_passes_but_drops_context_bar(env):
    e = env(quiet_on=True)
    e["hook"]("before_ai_processing")
    e["hook"]("on_prompt_available")
    builtins.print("/quiet ON (session-only)")
    builtins.print("Ctx: 1234 tokens (12%)")
    assert e["printed"] == ["", "/quiet ON (session-only)"]


def test_blank_line_after_user_prompt(env):
    """One empty line follows the typed prompt line before any AI output."""
    e = env(quiet_on=True, tty=True)
    e["hook"]("before_user_prompt")
    e["hook"]("on_prompt_available")
    e["hook"]("after_user_message_added", {"role": "user", "content": "hi"})
    assert e["out"].text == "\n"          # empty line after the prompt line
    builtins.print("answer", end="")      # streamed text starts below it
    assert e["out"].text == "\n"
    assert e["printed"] == ["", "answer"]


def test_no_prompt_blank_line_for_injected_prompt(env):
    """A prompt injected without on_prompt_available leaves no stray blank."""
    e = env(quiet_on=True, tty=True)
    e["hook"]("after_user_message_added", {"role": "user", "content": "hi"})
    assert e["out"].text == ""


def test_blank_line_before_every_prompt(env):
    e = env(quiet_on=True)
    for _ in range(2):
        e["hook"]("before_user_prompt")
        e["hook"]("on_prompt_available")
    assert e["printed"] == ["", ""]


def test_prompt_blank_line_closes_open_line(env):
    e = env(quiet_on=True, tty=True)
    e["hook"]("before_ai_processing")
    builtins.print("streamed answer", end="")
    e["hook"]("after_ai_processing", False)          # closes the line itself
    e["hook"]("before_user_prompt")
    e["hook"]("on_prompt_available")
    assert e["out"].text == "\n"     # one newline closing the streamed line
    assert e["printed"] == ["streamed answer", ""]


def test_markdown_colors_pass_through(env):
    e = env(quiet_on=True)
    e["hook"]("before_ai_processing")
    colored = "\x1b[1mHeading\x1b[0m and \x1b[32m`code`\x1b[0m"
    builtins.print(colored, end="")
    assert e["raw"] == [colored]        # ANSI untouched, still colorized


def test_tools_are_counted_and_flushed_at_turn_end(env):
    e = env(quiet_on=True, tty=False)
    e["hook"]("before_ai_processing")
    e["hook"]("after_single_tool_execution", "read_file", {}, {"success": True})
    e["hook"]("after_single_tool_execution", "bash", {}, {"success": False})
    assert e["printed"] == []
    e["hook"]("after_ai_processing", False)
    assert e["printed"] == ["2 tools executed."]


def test_counter_line_replaces_tool_output(env):
    e = env(quiet_on=True, tty=True)
    e["hook"]("before_ai_processing")
    e["hook"]("after_single_tool_execution", "read_file", {}, {})
    assert e["out"].text.endswith("1 tool executed.\x1b[0m")
    e["hook"]("after_single_tool_execution", "bash", {}, {})
    assert "\r\x1b[K" in e["out"].text
    assert e["out"].text.endswith("2 tools executed.\x1b[0m")
    e["hook"]("after_ai_processing", False)
    assert e["out"].text.endswith("\n")
    assert e["printed"] == []  # the count was already on screen


def test_stream_text_closes_counter_line_first(env):
    e = env(quiet_on=True, tty=True)
    e["hook"]("before_ai_processing")
    e["hook"]("after_single_tool_execution", "bash", {}, {})
    builtins.print("done, here is what I found", end="")
    assert e["out"].text.endswith("1 tool executed.\x1b[0m\n\n")  # line + blank
    assert e["printed"] == ["done, here is what I found"]
    e["hook"]("after_ai_processing", False)  # nothing left to count
    assert e["printed"] == ["done, here is what I found"]


def test_blank_line_after_text_before_counter(env):
    e = env(quiet_on=True, tty=True)
    e["hook"]("before_ai_processing")
    builtins.print("I'll inspect the project.", end="")
    e["hook"]("after_single_tool_execution", "bash", {}, {})
    # streamed text line closed, one empty line, then the count line
    assert e["out"].text == "\n\n\x1b[33m1 tool executed.\x1b[0m"
    assert e["printed"] == ["I'll inspect the project."]


def test_chunk_ending_with_newline_still_separated_from_counter(env):
    """A text chunk that already ended its line still gets the empty line."""
    e = env(quiet_on=True, tty=True)
    e["hook"]("before_ai_processing")
    builtins.print("line one\n", end="")
    e["hook"]("after_single_tool_execution", "bash", {}, {})
    assert e["out"].text == "\n\x1b[33m1 tool executed.\x1b[0m"
    assert e["printed"] == ["line one\n"]


def test_text_ending_with_blank_line_adds_no_extra_blank(env):
    """Text that already left an empty line is not separated a second time."""
    e = env(quiet_on=True, tty=True)
    e["hook"]("before_ai_processing")
    builtins.print("line one\n\n", end="")
    e["hook"]("after_single_tool_execution", "bash", {}, {})
    assert e["out"].text == "\x1b[33m1 tool executed.\x1b[0m"
    assert e["printed"] == ["line one\n\n"]


def test_pure_newline_chunks_accumulate_before_the_counter(env):
    """Two all-newline chunks together leave one empty line, not two."""
    e = env(quiet_on=True, tty=True)
    e["hook"]("before_ai_processing")
    builtins.print("line one", end="")
    builtins.print("\n", end="")
    builtins.print("\n", end="")
    e["hook"]("after_single_tool_execution", "bash", {}, {})
    assert e["out"].text == "\x1b[33m1 tool executed.\x1b[0m"
    assert e["printed"] == ["line one", "\n", "\n"]


def test_text_after_trailing_newlines_is_measured_again(env):
    """A later chunk on the line resets the trailing-newline count."""
    e = env(quiet_on=True, tty=True)
    e["hook"]("before_ai_processing")
    builtins.print("line one\n\n", end="")
    builtins.print("line two", end="")
    e["hook"]("after_single_tool_execution", "bash", {}, {})
    assert e["out"].text == "\n\n\x1b[33m1 tool executed.\x1b[0m"
    assert e["printed"] == ["line one\n\n", "line two"]


def test_counter_follows_system_language(env, monkeypatch):
    monkeypatch.setenv("LANG", "pl_PL.UTF-8")
    e = env(quiet_on=True, tty=False)
    e["hook"]("before_ai_processing")
    e["hook"]("after_single_tool_execution", "bash", {}, {})
    e["hook"]("after_ai_processing", False)
    assert e["printed"] == ["Wykonano narzędzi: 1"]


def test_unknown_language_falls_back_to_english(env, monkeypatch):
    monkeypatch.setenv("LANG", "xx_YY.UTF-8")
    e = env(quiet_on=True, tty=False)
    e["hook"]("before_ai_processing")
    e["hook"]("after_single_tool_execution", "bash", {}, {})
    e["hook"]("after_ai_processing", False)
    assert e["printed"] == ["1 tool executed."]


def test_quiet_lang_env_overrides_locale(env, monkeypatch):
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    monkeypatch.setenv("QUIET_LANG", "de")
    e = env(quiet_on=True, tty=False)
    e["hook"]("before_ai_processing")
    for _ in range(2):
        e["hook"]("after_single_tool_execution", "bash", {}, {})
    e["hook"]("after_ai_processing", False)
    assert e["printed"] == ["2 Werkzeuge ausgeführt."]


def test_c_locale_is_english(env, monkeypatch):
    monkeypatch.setenv("LANG", "C")
    e = env(quiet_on=True, tty=False)
    e["hook"]("before_ai_processing")
    e["hook"]("after_single_tool_execution", "bash", {}, {})
    e["hook"]("after_ai_processing", False)
    assert e["printed"] == ["1 tool executed."]


def test_command_toggles_yolo_and_thinking_indicators(env):
    e = env(quiet_on=True)
    assert FakeConfig.yolo is True
    assert FakeConfig.thinking is False
    assert e["cmd"]("off").startswith("[quiet] OFF")
    assert FakeConfig.yolo is False
    assert FakeConfig.thinking is True
    assert e["cmd"]("on").startswith("[quiet] ON")
    assert FakeConfig.yolo is True
    assert FakeConfig.thinking is False
    assert e["cmd"]("").startswith("[quiet] ON")
    assert e["cmd"]("bogus").startswith("[quiet] usage:")


def test_plugin_lines_printed_on_before_ai_processing_are_dropped(env):
    """A plugin whose before_ai_processing hook runs before ours still gets filtered."""
    e = env(quiet_on=True)
    e["hook"]("on_prompt_available")
    e["hook"]("after_user_message_added", {"role": "user", "content": "hi"})
    builtins.print("[!] COMPACTION: 97 → 17 messages, hashes reset")
    assert e["printed"] == [""]     # only the blank line before the prompt
    assert e["out"].text == "\n"    # plus the empty line after the prompt line


def test_full_transcript(env):
    """Prompt, streamed text, two tools, closing text, prompt again."""
    e = env(quiet_on=True, tty=True)
    e["hook"]("on_prompt_available")
    e["hook"]("after_user_message_added", {"role": "user", "content": "go"})
    e["hook"]("before_ai_processing")
    builtins.print("Let me check.", end="")            # streamed chat text
    e["hook"]("after_assistant_message_added", {})
    builtins.print("[*] Tool: read_file")              # dropped
    e["hook"]("after_single_tool_execution", "read_file", {}, {})
    builtins.print("[*] Tool: bash")                   # dropped
    e["hook"]("after_single_tool_execution", "bash", {}, {})
    e["hook"]("after_ai_processing", True)             # tool loop continues
    builtins.print("All done.", end="")
    e["hook"]("after_ai_processing", False)
    e["hook"]("before_user_prompt")
    e["hook"]("on_prompt_available")
    text = e["out"].text + "\n".join(e["printed"])
    assert "[*] Tool" not in text
    # text / blank / count / blank / text / (closed line) / blank at prompt
    assert e["out"].text == (
        "\n"                                          # empty line after the prompt
        "\n\n\x1b[33m1 tool executed.\x1b[0m"        # after-text blank + count
        "\r\x1b[K\x1b[33m2 tools executed.\x1b[0m"    # live repaint
        "\n\n"                                        # end count line + blank
        "\n"                                          # close the answer line
    )
    assert e["printed"] == ["", "Let me check.", "All done.", ""]
