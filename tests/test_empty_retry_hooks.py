"""
Hook-contract tests for empty_retry.handle_empty.

User directive: plugins stay self-contained — empty_retry only cares about
empty replies, but it FIRES on_empty_assistant_message (with the reasoning
kwargs it received) so other plugins can listen and act. A truthy hook
result means another plugin took over the retry decision -> retry DIRECTLY
without adding the nudge message (mirrors the dedup path). Falsy or absent
results -> normal retry_msg returned.

Why it matters (live bug): a nudge user-message inserted between the tool
pairs and a retried [COMPACT_SUMMARY:TOOLS] tag reply breaks tools_compact's
backward scan (it stops at real user content) -> consume silently never
runs -> tool loop dies at the prompt.

Run: python3 tests/test_empty_retry_hooks.py
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ["AICODER_EMPTY_RETRY_DELAY"] = "1"  # min clamp anyway; keep fast

from aicoder.plugins import empty_retry
from aicoder.plugins.empty_retry import EmptyRetryService


class FakeSessionManager:
    def __init__(self):
        self._retry_empty_content = False


class FakeMessageHistory:
    def __init__(self, msgs):
        self.messages = msgs


class FakePluginSystem:
    def __init__(self, results):
        self._results = results
        self.calls = []

    def call_hooks(self, name, **kwargs):
        self.calls.append((name, kwargs))
        return self._results


class FakeApp:
    def __init__(self, results, msgs):
        self.plugin_system = FakePluginSystem(results)
        self.message_history = FakeMessageHistory(msgs)
        self.session_manager = FakeSessionManager()

    def has_next_prompt(self):
        return False


class FakeCtx:
    def __init__(self, app):
        self.app = app
        self.hooks = {}
        self.commands = {}

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_command(self, name, fn, description=None):
        self.commands[name] = fn


def make_env(hook_results, msgs=None):
    app = FakeApp(hook_results, msgs if msgs is not None else [])
    ctx = FakeCtx(app)
    empty_retry.create_plugin(ctx)
    cmd = empty_retry.EmptyRetryCommand(ctx)
    return app, ctx, cmd


class EmptyRetryHookTests(unittest.TestCase):
    def setUp(self):
        EmptyRetryService.set_enabled(True)
        EmptyRetryService.set_delay(1)
        EmptyRetryService.set_max_retries(5)
        EmptyRetryService.reset_retry()
        EmptyRetryService.set_custom_message(None)
        EmptyRetryService.set_env_message(None)

    def test_truthy_hook_result_direct_retry_no_nudge(self):
        """Plugin took over -> handle_empty returns None (no history add),
        _retry_empty_content flag set -> session manager retries directly."""
        app, ctx, cmd = make_env([True], msgs=[{"role": "assistant", "content": "x"}])
        msgs = app.message_history.messages
        n_before = len(msgs)

        result = cmd.handle_empty(reasoning_content="thinking\n[COMPACT_SUMMARY:TOOLS]")

        self.assertIsNone(result)
        self.assertTrue(app.session_manager._retry_empty_content)
        self.assertEqual(len(msgs), n_before)  # no nudge message appended

    def test_falsy_hook_result_normal_retry_msg(self):
        """No plugin took over -> retry_msg returned (nudge added by caller)."""
        app, ctx, cmd = make_env([None])
        result = cmd.handle_empty(reasoning_content="plain thinking")
        self.assertEqual(result, EmptyRetryService.get_message())
        self.assertFalse(app.session_manager._retry_empty_content)

    def test_no_hooks_registered_normal_retry_msg(self):
        """Empty hook list (no listeners) -> normal retry, no flag."""
        app, ctx, cmd = make_env([])
        result = cmd.handle_empty(reasoning_content=None)
        self.assertEqual(result, EmptyRetryService.get_message())
        self.assertFalse(app.session_manager._retry_empty_content)

    def test_hook_receives_reasoning_kwargs(self):
        """The reasoning kwargs the session manager passed in are forwarded
        verbatim to on_empty_assistant_message."""
        app, ctx, cmd = make_env([None])
        cmd.handle_empty(
            reasoning_content="rc",
            reasoning_field="rf",
            thinking_signature="sig",
        )
        name, kwargs = app.plugin_system.calls[-1]
        self.assertEqual(name, "on_empty_assistant_message")
        self.assertEqual(kwargs["reasoning_content"], "rc")
        self.assertEqual(kwargs["reasoning_field"], "rf")
        self.assertEqual(kwargs["thinking_signature"], "sig")

    def test_any_truthy_result_takes_over(self):
        """Mixed results, one truthy -> takeover."""
        app, ctx, cmd = make_env([None, True, None])
        result = cmd.handle_empty(reasoning_content="")
        self.assertIsNone(result)
        self.assertTrue(app.session_manager._retry_empty_content)

    def test_direct_retry_still_honors_dedup_first(self):
        """Existing dedup path (last msg already nudged) unaffected by hooks:
        direct retry, no second nudge."""
        msg = EmptyRetryService.get_message()
        app, ctx, cmd = make_env([None],
                                 msgs=[{"role": "user", "content": msg}])
        result = cmd.handle_empty(reasoning_content="")
        self.assertIsNone(result)
        self.assertTrue(app.session_manager._retry_empty_content)
        self.assertEqual(len(app.message_history.messages), 1)

    def test_gives_up_after_max_consecutive_empties(self):
        """Bounded retries: after max automatic retries the plugin stops —
        returns None, no direct-retry flag, counter reset for the next turn.
        (Live bug: model stuck empty looped 24+ times until ^C.)"""
        EmptyRetryService.set_max_retries(2)
        app, ctx, cmd = make_env([])
        msg = EmptyRetryService.get_message()

        self.assertEqual(cmd.handle_empty(reasoning_content=None), msg)  # retry 1
        self.assertEqual(cmd.handle_empty(reasoning_content=None), msg)  # retry 2

        result = cmd.handle_empty(reasoning_content=None)  # would be retry 3: give up
        self.assertIsNone(result)
        self.assertFalse(app.session_manager._retry_empty_content)
        self.assertEqual(EmptyRetryService.get_retry_count(), 0)

    def test_counter_fresh_after_give_up(self):
        """Giving up resets the counter, so a later empty episode retries
        again instead of instantly giving up."""
        EmptyRetryService.set_max_retries(1)
        app, ctx, cmd = make_env([])
        msg = EmptyRetryService.get_message()

        cmd.handle_empty(reasoning_content=None)  # retry 1
        self.assertIsNone(cmd.handle_empty(reasoning_content=None))  # give up
        self.assertEqual(cmd.handle_empty(reasoning_content=None), msg)  # fresh retry

    def test_takeover_retries_also_capped(self):
        """Hook-takeover direct retries count toward the same cap; past it,
        the flag must not be set (session manager would keep recursing)."""
        EmptyRetryService.set_max_retries(1)
        app, ctx, cmd = make_env([True])

        result = cmd.handle_empty(reasoning_content="t\n[COMPACT_SUMMARY]")
        self.assertIsNone(result)
        self.assertTrue(app.session_manager._retry_empty_content)

        # Session manager consumed the flag, model replied empty again.
        app.session_manager._retry_empty_content = False
        result = cmd.handle_empty(reasoning_content="t\n[COMPACT_SUMMARY]")
        self.assertIsNone(result)
        self.assertFalse(app.session_manager._retry_empty_content)

    def test_max_zero_means_unlimited(self):
        """AICODER_EMPTY_RETRY_MAX=0 restores the old forever behavior."""
        EmptyRetryService.set_max_retries(0)
        app, ctx, cmd = make_env([])
        msg = EmptyRetryService.get_message()
        for _ in range(3):
            self.assertEqual(cmd.handle_empty(reasoning_content=None), msg)

    def test_max_command_and_status(self):
        app, ctx, cmd = make_env([])
        out = cmd.handle_empty_retry("max 3")
        self.assertIn("3", out)
        self.assertEqual(EmptyRetryService.get_max_retries(), 3)
        self.assertIn("max: 3", cmd.handle_empty_retry("status"))
        self.assertIn("Error", cmd.handle_empty_retry("max nope"))
        self.assertEqual(EmptyRetryService.get_max_retries(), 3)

    def test_env_max_loaded_at_plugin_load(self):
        os.environ["AICODER_EMPTY_RETRY_MAX"] = "7"
        try:
            make_env([])
            self.assertEqual(EmptyRetryService.get_max_retries(), 7)
        finally:
            del os.environ["AICODER_EMPTY_RETRY_MAX"]


if __name__ == "__main__":
    unittest.main(verbosity=2)
