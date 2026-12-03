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


def _turn(ctx, text):
    """Simulate one assistant round: add message, then post-processing."""
    message = {"role": "assistant", "content": text}
    ctx.app.message_history.messages.append(message)
    _fire(ctx, "after_assistant_message_added", message)
    return _fire(ctx, "after_ai_processing", False), message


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
    over_mod.OVER_MAX_NUDGES = 1
    try:
        first, _ = _turn(ctx, "still no tag")
        assert len(first) == 1
        second, _ = _turn(ctx, "still no tag")
        assert second == []  # gave up, accepts the response
    finally:
        over_mod.OVER_MAX_NUDGES = 3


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
