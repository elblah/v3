"""Tests for the [OVER] radio-protocol plugin.

Regression under test: a reply that carries [OVER] must be accepted even when
compaction rewrites history between the moment the reply is added and the
moment it is checked. History then no longer contains that assistant message
(the summary becomes a USER message), so a history scan reads a stale
assistant message and reports a bogus cut-off ("Response missing [OVER] tag").
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from aicoder.plugins import over as over_mod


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

    def has_next_prompt(self):
        return self.next_prompt is not None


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
    over_mod.create_plugin(ctx)
    ctx.commands["/over"]("on")
    over_mod.OverService.reset_retry()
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


def test_tag_present_accepts_and_strips():
    ctx = _setup()
    results, message = _turn(ctx, "done with the work\n[OVER]")
    assert results == []
    assert message["content"] == "done with the work"
    assert over_mod.OverService.get_retry_count() == 0


def test_missing_tag_triggers_retry():
    ctx = _setup()
    results, _ = _turn(ctx, "half finished...")
    assert len(results) == 1
    assert results[0].startswith(over_mod.CONTINUE_PROMPT_PREFIX)
    assert over_mod.OverService.get_retry_count() == 1


def test_gives_up_after_max_nudges():
    ctx = _setup()
    original = over_mod.OVER_MAX_NUDGES
    over_mod.OVER_MAX_NUDGES = 1
    try:
        first, _ = _turn(ctx, "still no tag")
        assert len(first) == 1
        second, _ = _turn(ctx, "still no tag")
        assert second == []  # gave up, accepts the response
    finally:
        over_mod.OVER_MAX_NUDGES = original


def test_nudge_ladder_escalates_and_repeats_last_phase():
    ctx = _setup()
    seen = []
    for _ in range(len(over_mod.OVER_NUDGES)):
        results, _ = _turn(ctx, "no tag")
        assert len(results) == 1
        seen.append(results[0])

    # each phase is delivered in order and differs from the previous one
    for idx in range(len(over_mod.OVER_NUDGES)):
        assert seen[idx] == over_mod.OVER_NUDGES[idx]
        if idx:
            assert seen[idx] != seen[idx - 1]
    # past the end (when the cap is raised) the final phase repeats verbatim
    assert over_mod._continue_prompt(len(over_mod.OVER_NUDGES) + 5) == (
        over_mod.OVER_NUDGES[-1]
    )


def test_every_nudge_shares_the_recognisable_opener():
    for nudge in over_mod.OVER_NUDGES:
        assert nudge.startswith(over_mod.NUDGE_OPENER)


def test_own_nudge_is_not_re_instrumented_and_keeps_counter():
    ctx = _setup()
    _turn(ctx, "no tag")
    assert over_mod.OverService.get_retry_count() == 1

    nudge = over_mod.OVER_NUDGES[0]
    out = _fire(ctx, "after_user_prompt", nudge)
    assert out == [nudge]  # no OVER_INSTRUCTION appended
    # counter not reset -> next response goes to phase 2
    results, _ = _turn(ctx, "no tag")
    assert results[0] == over_mod.OVER_NUDGES[1]


def test_progress_resets_the_ladder():
    """A tool round between two misses restarts the ladder at P1."""
    ctx = _setup()
    results, _ = _turn(ctx, "no tag")
    assert results[0] == over_mod.OVER_NUDGES[0]
    assert over_mod.OverService.get_retry_count() == 1

    # AI demonstrably continued: tool calls in progress
    results, _ = _turn(ctx, "running the build", tool_calls=True)
    assert results == []
    assert over_mod.OverService.get_retry_count() == 0

    # next miss must not be treated as a repeat offence
    results, _ = _turn(ctx, "no tag")
    assert results[0] == over_mod.OVER_NUDGES[0]
    assert over_mod.OverService.get_retry_count() == 1


def test_real_user_prompt_resets_counter_and_gets_instruction():
    ctx = _setup()
    _turn(ctx, "no tag")
    _turn(ctx, "no tag")
    assert over_mod.OverService.get_retry_count() == 2

    out = _fire(ctx, "after_user_prompt", "commit please")
    assert len(out) == 1
    assert out[0].startswith("commit please")
    assert "[OVER]" in out[0]
    assert over_mod.OverService.get_retry_count() == 0

    results, _ = _turn(ctx, "no tag")
    assert results[0] == over_mod.OVER_NUDGES[0]


def test_compaction_rewrite_does_not_fake_cutoff():
    """The reported bug: history rewritten before the tag is checked."""
    ctx = _setup()
    # Earlier reply (no tag) that survives compaction in "recent messages".
    stale = {"role": "assistant", "content": "old reply without tag"}
    ctx.app.message_history.messages = [stale]

    message = {
        "role": "assistant",
        "content": "[COMPACT_SUMMARY]\nTask: fix bug. Next: test.\n[OVER]",
    }
    ctx.app.message_history.messages.append(message)
    _fire(ctx, "after_assistant_message_added", message)

    # Compaction: summary reply becomes a user message, assistant one is gone.
    ctx.app.message_history.set_messages(
        [
            {"role": "user", "content": "[SUMMARY] Task: fix bug. Next: test. [OVER]"},
            stale,
        ]
    )

    results = _fire(ctx, "after_ai_processing", False)
    assert results == []
    assert over_mod.OverService.get_retry_count() == 0
    # Stored copy keeps the tag: history was rebuilt, the plugin cannot edit it,
    # but the tag as USER text is harmless for later checks.
    assert "[OVER]" in ctx.app.message_history.get_messages()[0]["content"]


def test_before_ai_processing_clears_capture():
    ctx = _setup()
    _turn(ctx, "no tag here")
    _fire(ctx, "before_ai_processing")
    assert over_mod.OverService.get_last_text() == ""


def test_block_content_list_is_scanned():
    ctx = _setup()
    message = {
        "role": "assistant",
        "content": [{"type": "text", "text": "all good\n[OVER]"}],
    }
    ctx.app.message_history.messages.append(message)
    _fire(ctx, "after_assistant_message_added", message)
    assert _fire(ctx, "after_ai_processing", False) == []


def test_next_prompt_set_blocks_retry():
    ctx = _setup()
    ctx.app.next_prompt = "something else"
    results, _ = _turn(ctx, "no tag")
    assert results == []


def test_tool_calls_skip_check():
    ctx = _setup()
    message = {"role": "assistant", "content": "calling tools"}
    ctx.app.message_history.messages.append(message)
    _fire(ctx, "after_assistant_message_added", message)
    assert _fire(ctx, "after_ai_processing", True) == []
    assert over_mod.OverService.get_retry_count() == 0


def test_over_max_command_sets_cap_once():
    """/over max 1: exactly one nudge, then the response is accepted."""
    ctx = _setup()
    original = over_mod.OVER_MAX_NUDGES
    try:
        out = ctx.commands["/over"]("max 1")
        assert out == "[OVER] max nudges set to 1."
        assert over_mod.OVER_MAX_NUDGES == 1
        assert ctx.commands["/over"]("max") == "[OVER] max nudges: 1"
        assert "max nudges: 1" in ctx.commands["/over"]("status")

        first, _ = _turn(ctx, "no tag")
        assert len(first) == 1
        second, _ = _turn(ctx, "no tag")
        assert second == []  # gave up after the single nudge
    finally:
        over_mod.OVER_MAX_NUDGES = original


def test_over_max_zero_never_nudges():
    ctx = _setup()
    original = over_mod.OVER_MAX_NUDGES
    try:
        ctx.commands["/over"]("max 0")
        results, _ = _turn(ctx, "no tag")
        assert results == []
    finally:
        over_mod.OVER_MAX_NUDGES = original


def test_over_max_rejects_bad_values():
    ctx = _setup()
    original = over_mod.OVER_MAX_NUDGES
    try:
        assert "Invalid max value" in ctx.commands["/over"]("max banana")
        assert "Invalid max value" in ctx.commands["/over"]("max -2")
        assert over_mod.OVER_MAX_NUDGES == original
    finally:
        over_mod.OVER_MAX_NUDGES = original
