"""Tests for the response-style plugin (per-project answer-style reminder)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from aicoder.plugins import response_style as rs


class FakeCtx:
    def __init__(self):
        self.hooks = {}
        self.commands = {}

    def register_hook(self, name, fn):
        self.hooks.setdefault(name, []).append(fn)

    def register_command(self, name, fn, description=None):
        self.commands[name] = fn


def _setup(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("STYLE_PREF", raising=False)
    rs.StylePref.set_level("off")
    ctx = FakeCtx()
    rs.create_plugin(ctx)
    return ctx


def _prompt(ctx, text):
    for fn in ctx.hooks.get("after_user_prompt", []):
        result = fn(text)
        if result is not None:
            text = result
    return text


def test_default_off_injects_nothing(monkeypatch, tmp_path):
    ctx = _setup(monkeypatch, tmp_path)
    assert rs.StylePref.level() == "off"
    assert _prompt(ctx, "hello") == "hello"


def test_command_sets_and_persists(monkeypatch, tmp_path):
    ctx = _setup(monkeypatch, tmp_path)
    out = ctx.commands["response-style"]("terse")
    assert out == "response style: terse"
    assert (tmp_path / ".aicoder" / "style").read_text().strip() == "terse"
    assert rs.StylePref.level() == "terse"


def test_status_without_args(monkeypatch, tmp_path):
    ctx = _setup(monkeypatch, tmp_path)
    ctx.commands["response-style"]("deep")
    assert ctx.commands["response-style"]("") == "response style: deep"


def test_nudge_prompt_gets_no_style_block(monkeypatch, tmp_path):
    """Plugin-injected nudges are the harness speaking: a style block appended
    after them would bury the trailing [NUDGE:*] marker."""
    ctx = _setup(monkeypatch, tmp_path)
    ctx.commands["response-style"]("terse")
    nudge = "CONTEXT IS FULL\n\n[NUDGE:COMPACTION]"
    assert _prompt(ctx, nudge) == nudge


def test_block_appended_to_prompt(monkeypatch, tmp_path):
    ctx = _setup(monkeypatch, tmp_path)
    ctx.commands["response-style"]("terse")
    result = _prompt(ctx, "is the cache hot?")
    assert result.startswith("is the cache hot?")
    assert rs.BLOCK_MARKER in result
    assert "terse" in result
    assert "system-reminder" in result


def test_each_level_has_its_own_block(monkeypatch, tmp_path):
    ctx = _setup(monkeypatch, tmp_path)
    for level in ("terse", "normal", "deep"):
        ctx.commands["response-style"](level)
        result = _prompt(ctx, "question")
        assert f"user preference: {level}" in result


def test_deep_and_normal_carry_bottom_line_rule(monkeypatch, tmp_path):
    ctx = _setup(monkeypatch, tmp_path)
    for level in ("normal", "deep"):
        ctx.commands["response-style"](level)
        assert "bottom line" in _prompt(ctx, "question")


def test_command_input_not_modified(monkeypatch, tmp_path):
    ctx = _setup(monkeypatch, tmp_path)
    ctx.commands["response-style"]("deep")
    assert _prompt(ctx, "/response-style off") == "/response-style off"


def test_no_double_injection(monkeypatch, tmp_path):
    ctx = _setup(monkeypatch, tmp_path)
    ctx.commands["response-style"]("normal")
    once = _prompt(ctx, "question")
    twice = _prompt(ctx, once)
    assert twice == once


def test_off_stops_injection(monkeypatch, tmp_path):
    ctx = _setup(monkeypatch, tmp_path)
    ctx.commands["response-style"]("terse")
    ctx.commands["response-style"]("off")
    assert _prompt(ctx, "hello") == "hello"
    assert (tmp_path / ".aicoder" / "style").read_text().strip() == "off"


def test_unknown_level_shows_usage_and_keeps_level(monkeypatch, tmp_path):
    ctx = _setup(monkeypatch, tmp_path)
    ctx.commands["response-style"]("terse")
    out = ctx.commands["response-style"]("verbose")
    assert "Usage: /response-style" in out
    assert rs.StylePref.level() == "terse"


def test_reload_reads_file(monkeypatch, tmp_path):
    ctx = _setup(monkeypatch, tmp_path)
    ctx.commands["response-style"]("deep")
    rs.StylePref.set_level("off")
    ctx2 = FakeCtx()
    rs.create_plugin(ctx2)
    assert rs.StylePref.level() == "deep"


def test_env_fallback_when_file_absent(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path)
    monkeypatch.setenv("STYLE_PREF", "terse")
    assert rs.load_style() == "terse"


def test_file_wins_over_env(monkeypatch, tmp_path):
    ctx = _setup(monkeypatch, tmp_path)
    ctx.commands["response-style"]("deep")
    monkeypatch.setenv("STYLE_PREF", "terse")
    assert rs.load_style() == "deep"


def test_invalid_file_falls_back_to_env(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path)
    (tmp_path / ".aicoder").mkdir(exist_ok=True)
    (tmp_path / ".aicoder" / "style").write_text("nonsense\n")
    monkeypatch.setenv("STYLE_PREF", "normal")
    assert rs.load_style() == "normal"


def test_save_failure_still_switches_session(monkeypatch, tmp_path):
    ctx = _setup(monkeypatch, tmp_path)

    def boom(*args, **kwargs):
        raise OSError("sealed")

    monkeypatch.setattr(rs.os, "makedirs", boom)
    out = ctx.commands["response-style"]("terse")
    assert rs.StylePref.level() == "terse"
    assert "session only" in out
