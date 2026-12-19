"""Tests for the handoff plugin (OVER 2.0 subtag policy) + over subtag acceptance.

Core regression under test: an AI that stops with "next step is X, say go"
must not die on the prompt when the continuation is obvious. It emits
[OVER:WAITING-SIMPLE-GO] and the plugin auto-goes. Real forks
([OVER:WAITING-DECISION]) and blockers ([OVER:BLOCKED]) hand back. No tag,
bare [OVER], and unknown subtags never auto-go. Consecutive auto-gos with
no progress between them are capped.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from aicoder.plugins import over as over_mod
from aicoder.plugins import handoff as handoff_mod


class FakeMessageHistory:
    def __init__(self):
        self.messages = []

    def get_messages(self):
        return self.messages

    def set_messages(self, messages):
        self.messages = list(messages)


class FakeApp:
    def __init__(self):
        self.message_history = FakeMessageHistory()
        self.last_finish_reason = "stop"
        self.next_prompt = None
        self.rebuild_count = 0

    def has_next_prompt(self):
        return self.next_prompt is not None

    def rebuild_system_prompt(self):
        self.rebuild_count += 1


class FakeCtx:
    def __init__(self):
        self.app = FakeApp()
        self.hooks = {}
        self.commands = {}

    def register_hook(self, name, fn):
        self.hooks.setdefault(name, []).append(fn)

    def register_command(self, name, fn, **kwargs):
        self.commands[name] = fn


def _setup():
    ctx = FakeCtx()
    handoff_mod.HandoffService.set_enabled(False)
    handoff_mod.create_plugin(ctx)
    ctx.commands["/handoff"]("on")
    handoff_mod.HandoffService.reset_go()
    return ctx


def _fire(ctx, name, *args):
    results = []
    for fn in ctx.hooks.get(name, []):
        results.append(fn(*args))
    return [r for r in results if r]


def _turn(ctx, text, tool_calls=False):
    """Simulate one assistant round: add message, then post-processing."""
    message = {"role": "assistant", "content": text}
    ctx.app.message_history.messages.append(message)
    _fire(ctx, "after_assistant_message_added", message)
    return _fire(ctx, "after_ai_processing", tool_calls), message


def test_simple_go_returns_go_prompt_and_strips():
    ctx = _setup()
    results, message = _turn(
        ctx, "Next I will rebuild the image.\n[OVER:WAITING-SIMPLE-GO]"
    )
    assert len(results) == 1
    assert results[0].startswith(handoff_mod.GO_OPENER)
    assert "[OVER:WAITING-SIMPLE-GO]" not in message["content"]
    assert handoff_mod.HandoffService.get_consecutive_go() == 1


def test_underscore_subtag_is_normalized():
    ctx = _setup()
    results, _ = _turn(ctx, "continuing\n[OVER:WAITING_SIMPLE_GO]")
    assert len(results) == 1
    assert results[0].startswith(handoff_mod.GO_OPENER)


def test_consecutive_go_cap_escalates_to_user():
    ctx = _setup()
    original = handoff_mod.HANDOFF_MAX_GO
    handoff_mod.HANDOFF_MAX_GO = 2
    try:
        first, _ = _turn(ctx, "step done\n[OVER:WAITING-SIMPLE-GO]")
        second, _ = _turn(ctx, "step done\n[OVER:WAITING-SIMPLE-GO]")
        assert len(first) == 1 and len(second) == 1
        third, _ = _turn(ctx, "step done\n[OVER:WAITING-SIMPLE-GO]")
        assert third == []  # cap: hands back instead of injecting go #3
        assert handoff_mod.HandoffService.get_consecutive_go() == 0
    finally:
        handoff_mod.HANDOFF_MAX_GO = original


def test_tool_round_resets_consecutive_go():
    ctx = _setup()
    original = handoff_mod.HANDOFF_MAX_GO
    handoff_mod.HANDOFF_MAX_GO = 1
    try:
        _turn(ctx, "step done\n[OVER:WAITING-SIMPLE-GO]")
        assert handoff_mod.HandoffService.get_consecutive_go() == 1
        # AI demonstrably progressed: tool calls happened
        results, _ = _turn(ctx, "running the build", tool_calls=True)
        assert results == []
        assert handoff_mod.HandoffService.get_consecutive_go() == 0
        # cap of 1 no longer bites because the counter restarted
        again, _ = _turn(ctx, "step done\n[OVER:WAITING-SIMPLE-GO]")
        assert len(again) == 1
    finally:
        handoff_mod.HANDOFF_MAX_GO = original


def test_real_user_prompt_resets_but_own_go_does_not():
    ctx = _setup()
    _turn(ctx, "step done\n[OVER:WAITING-SIMPLE-GO]")
    assert handoff_mod.HandoffService.get_consecutive_go() == 1

    _fire(ctx, "after_user_prompt", handoff_mod.GO_PROMPT)
    assert handoff_mod.HandoffService.get_consecutive_go() == 1

    _fire(ctx, "after_user_prompt", "please continue")
    assert handoff_mod.HandoffService.get_consecutive_go() == 0


def test_decision_and_blocked_hand_back_without_go():
    ctx = _setup()
    for tag in ("WAITING-DECISION", "BLOCKED"):
        results, message = _turn(ctx, f"stopping here\n[OVER:{tag}]")
        assert results == []
        assert f"[OVER:{tag}]" not in message["content"]


def test_bare_over_and_no_tag_never_auto_go():
    ctx = _setup()
    results, _ = _turn(ctx, "all done\n[OVER]")
    assert results == []
    results, _ = _turn(ctx, "half finished...")
    assert results == []


def test_unknown_subtag_never_auto_goes_and_is_stripped():
    ctx = _setup()
    results, message = _turn(ctx, "weird\n[OVER:WAITING-FOO]")
    assert results == []
    assert "[OVER:WAITING-FOO]" not in message["content"]


def test_midline_and_fenced_mentions_are_not_parsed():
    ctx = _setup()
    results, _ = _turn(
        ctx, "the protocol uses [OVER:WAITING-SIMPLE-GO] inline\nmore text"
    )
    assert results == []
    results, _ = _turn(
        ctx, "example:\n```\n[OVER:WAITING-SIMPLE-GO]\n```\ndone explaining"
    )
    assert results == []


def test_disabled_plugin_is_inert():
    ctx = FakeCtx()
    handoff_mod.HandoffService.set_enabled(False)
    handoff_mod.create_plugin(ctx)
    results, _ = _turn(ctx, "step done\n[OVER:WAITING-SIMPLE-GO]")
    assert results == []


def test_system_prompt_section_only_when_enabled():
    ctx = FakeCtx()
    handoff_mod.HandoffService.set_enabled(False)
    handoff_mod.create_plugin(ctx)
    assert _fire(ctx, "on_system_prompt_append") == []
    ctx.commands["/handoff"]("on")
    sections = _fire(ctx, "on_system_prompt_append")
    assert len(sections) == 1
    assert "WAITING-SIMPLE-GO" in sections[0]


def test_toggle_rebuilds_system_prompt():
    """Mid-session /handoff on|off must rebuild: system prompt is built
    once at startup, so without a rebuild the model never sees the
    subtag section (live bug: ipcam session, model denied tag knowledge)."""
    ctx = FakeCtx()
    handoff_mod.HandoffService.set_enabled(False)
    handoff_mod.create_plugin(ctx)
    assert ctx.app.rebuild_count == 0

    ctx.commands["/handoff"]("on")
    assert ctx.app.rebuild_count == 1
    assert "WAITING-SIMPLE-GO" in _fire(ctx, "on_system_prompt_append")[0]

    ctx.commands["/handoff"]("status")
    assert ctx.app.rebuild_count == 1  # status is read-only

    ctx.commands["/handoff"]("off")
    assert ctx.app.rebuild_count == 2
    assert _fire(ctx, "on_system_prompt_append") == []


def test_system_prompt_section_is_unconditional():
    """Live bug #2: the rebuilt prompt DID contain the section, but its
    conditional wording ("optional", "when a hand-off block is present")
    let a minimal-effort model rule the condition false and keep answering
    "only bare [OVER] exists". Section must read as in-force-now."""
    section = handoff_mod.SYSTEM_PROMPT_SECTION
    assert "plugin ACTIVE" in section
    assert "optional" not in section.lower()
    assert "when a hand-off instruction block is present" not in section.lower()
    assert "when no hand-off block is present" not in section.lower()
    # Explicit override of bare-only lectures elsewhere (over.py's
    # per-message instruction teaches only plain [OVER]).
    assert "even where" in section
    assert "[OVER:WAITING-SIMPLE-GO]" in section


def test_reminder_appended_to_real_user_prompt_only():
    """The per-message reminder rides beside over.py's bare-[OVER] lecture
    so subtags are taught where they compete. Must NOT appear when disabled,
    on command input, or on our own go injection (loop breaker)."""
    ctx = _setup()
    results = _fire(ctx, "after_user_prompt", "continue please")
    assert results == ["continue please" + handoff_mod.HANDOFF_REMINDER]

    results = _fire(ctx, "after_user_prompt", "/handoff status")
    assert results == []

    results = _fire(ctx, "after_user_prompt", handoff_mod.GO_PROMPT)
    assert results == [handoff_mod.GO_PROMPT]

    ctx.commands["/handoff"]("off")
    results = _fire(ctx, "after_user_prompt", "continue please")
    assert results == []


def test_over_plugin_accepts_subtags_without_nudging():
    """over.py: any [OVER:subtag] = intentional stop (known or not)."""
    ctx = FakeCtx()
    over_mod.create_plugin(ctx)
    ctx.commands["/over"]("on")
    over_mod.OverService.reset_retry()

    results, message = _turn(ctx, "paused\n[OVER:WAITING-SIMPLE-GO]")
    assert results == []
    assert "[OVER:WAITING-SIMPLE-GO]" not in message["content"]
    assert over_mod.OverService.get_retry_count() == 0

    results, message = _turn(ctx, "paused\n[OVER:SOMETHING-NEW]")
    assert results == []
    assert over_mod.OverService.get_retry_count() == 0
