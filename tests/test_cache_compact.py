"""Tests for cache_compact plugin: single-hook injection design.

Injection lives entirely in after_assistant_message_added:
- [COMPACT_SUMMARY] tag -> compact.
- No tag + context past threshold -> EMERGENCY user-voice nudge injected into
  history; re-injected (escalating DEMAND #N) on every non-complying reply.
  User voice is deliberate: reminder-voice nudges were ignored by the model.
- Guards: below threshold, continuation turn (cont_prompt) never re-injects.
- Refusal: summary right after a fulfilled compaction is dropped.
"""

import os
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from aicoder.core.nudges import is_standalone_nudge

PLUGIN_PATH = Path(__file__).parent.parent / "aicoder" / "plugins" / "cache_compact.py"


class MockHistory:
    def __init__(self):
        self.messages = []
        self.compaction_count = 0

    def get_messages(self):
        return self.messages

    def add_user_message(self, content):
        self.messages.append({"role": "user", "content": content})

    def add_assistant_message(self, msg):
        self.messages.append(msg)  # same object — hook fires after append

    def set_messages(self, msgs):
        self.messages = list(msgs)

    def prune_old_summaries(self):
        pass

    def increment_compaction_count(self):
        self.compaction_count += 1


class MockApp:
    def __init__(self):
        self.message_history = MockHistory()
        self.stats = types.SimpleNamespace(current_prompt_size=0)
        self.next_prompt = None

    def set_next_prompt(self, prompt):
        self.next_prompt = prompt

    def has_next_prompt(self):
        return self.next_prompt is not None


@pytest.fixture
def make_ps():
    """Factory: fresh PluginSystem with cache_compact loaded."""
    from aicoder.core.config import Config  # noqa: F401 — freeze env at import

    def _make(threshold="65", autofire_max="2", stream_suppress="1"):
        os.environ["CACHE_COMPACT_THRESHOLD"] = threshold
        os.environ.setdefault("CACHE_COMPACT_KEEP_PERCENT", "15")
        os.environ["CACHE_COMPACT_AUTOFIRE_MAX"] = autofire_max
        if stream_suppress is None:
            os.environ.pop("CACHE_COMPACT_STREAM_SUPPRESS", None)
        else:
            os.environ["CACHE_COMPACT_STREAM_SUPPRESS"] = stream_suppress
        os.environ["CONTEXT_SIZE"] = "128000"  # isolate from dev env (100000)

        from aicoder.core.plugin_system import PluginSystem

        plugin_system = PluginSystem()
        app = MockApp()
        plugin_system.set_app(app)

        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "plugin_cache_compact_test", str(PLUGIN_PATH)
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.create_plugin(plugin_system.context)

        return types.SimpleNamespace(ps=plugin_system, app=app, module=module)

    return _make


@pytest.fixture
def ps(make_ps):
    return make_ps()


def _seed(ps):
    """Seed message history (system first)."""
    ps.app.message_history.add_user_message({"role": "system", "content": "sys"})


def _assistant_turn(ps, content, pct_tokens, tool_calls=False):
    """Append an assistant reply and fire the hook (real flow: fires after append)."""
    ps.app.stats.current_prompt_size = pct_tokens
    msg = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = [{"id": "t1", "type": "function",
                              "function": {"name": "f", "arguments": "{}"}}]
    ps.app.message_history.add_assistant_message(msg)
    ps.ps.call_hooks("after_assistant_message_added", msg)
    return msg


def _reminders(ps):
    return [m for m in ps.app.message_history.get_messages()
            if is_standalone_nudge(m, "COMPACTION")]


def _pct(ps, pct):
    from aicoder.core.config import Config
    return int(Config.context_size() * pct / 100)


def test_is_compaction_request_only_standalone(ps):
    """Standalone requests (wrapped or user-voice) filtered; others pass."""
    standalone = {"role": "user", "content": "<system-reminder>\nSYSTEM: COMPACTION REQUIRED.\n</system-reminder>"}
    user_voice = {"role": "user", "content": "COMPACT NOW\n\n[NUDGE:COMPACTION]"}
    appended = {"role": "user", "content": "Q\n\n<system-reminder>\nSYSTEM: x\n</system-reminder>"}
    assistant = {"role": "assistant", "content": "reply"}

    assert ps.module._is_compaction_request(standalone)
    assert ps.module._is_compaction_request(user_voice)
    assert not ps.module._is_compaction_request(appended)
    assert not ps.module._is_compaction_request(assistant)


def test_is_compaction_request_user_voice(ps):
    """/ccr-style user-voice request is excluded from the kept recent window."""
    _seed(ps)
    req = {"role": "user", "content": "body\n\n[NUDGE:COMPACTION]"}
    assert ps.module._is_compaction_request(req)


STYLE_BLOCK = (
    "\n\n<system-reminder>\nRESPONSE STYLE (user preference: terse). Answer "
    "first.\n</system-reminder>"
)


def test_is_compaction_request_with_appended_reminder(ps):
    """Live regression: response_style appends its block to EVERY prompt, so an
    autofired compaction demand no longer ends with the marker. It must still
    be recognised as a plugin request (else it is kept as a 'recent' message)."""
    req = {"role": "user", "content": "COMPACT NOW\n\n[NUDGE:COMPACTION]" + STYLE_BLOCK}
    assert ps.module._is_compaction_request(req)


def test_compaction_demand_with_reminder_not_kept_as_recent(ps):
    """A demand that got a style block appended must not survive compaction as
    an ordinary recent message (stale demand poisoned later turns)."""
    _seed(ps)
    _assistant_turn(ps, "working...", _pct(ps, 78))
    demand = _reminders(ps)[0]
    demand["content"] += STYLE_BLOCK  # what after_user_prompt did to it

    _assistant_turn(ps, "[COMPACT_SUMMARY] summary", _pct(ps, 78))

    contents = [str(m.get("content", "")) for m in ps.app.message_history.get_messages()]
    assert not any("[NUDGE:COMPACTION]" in c for c in contents)


def test_own_compaction_clears_stale_nudges(ps):
    """cache_compact rebuilds history via set_messages (after_messages_set, not
    after_compaction), so it must clear fulfilled demands itself."""
    _seed(ps)
    _assistant_turn(ps, "working...", _pct(ps, 78))
    assert len(_reminders(ps)) == 1

    _assistant_turn(ps, "[COMPACT_SUMMARY] summary", _pct(ps, 78))

    contents = [str(m.get("content", "")) for m in ps.app.message_history.get_messages()]
    assert not any("[NUDGE:COMPACTION]" in c for c in contents)
    assert _reminders(ps) == []


def test_no_injection_below_threshold(ps):
    """Reply at 0% context: no reminder injected."""
    _seed(ps)
    _assistant_turn(ps, "plain reply", 0)
    assert _reminders(ps) == []


def test_injection_above_threshold(ps):
    """Reply at 78%: EMERGENCY user-voice nudge injected into history."""
    _seed(ps)
    _assistant_turn(ps, "plain reply", _pct(ps, 78))
    reminders = _reminders(ps)
    assert len(reminders) == 1
    assert "YOU MUST COMPACT NOW" in reminders[0]["content"]


def test_nudge_is_user_voice(ps):
    """Injected nudge is plain user text with a trailing marker — not a wrapped
    system-reminder (those were deprioritized and ignored by the model)."""
    _seed(ps)
    _assistant_turn(ps, "plain reply", _pct(ps, 78))
    nudge = _reminders(ps)[0]
    assert nudge["role"] == "user"
    assert not nudge["content"].startswith("<system-reminder>")
    assert nudge["content"].rstrip().endswith("[NUDGE:COMPACTION]")


def test_nudge_escalates_on_non_compliance(ps):
    """Each ignored reminder returns with a louder DEMAND #N head."""
    _seed(ps)
    _assistant_turn(ps, "reply 1", _pct(ps, 78))
    _assistant_turn(ps, "reply 2", _pct(ps, 78))
    reminders = _reminders(ps)
    assert len(reminders) == 2
    assert "DEMAND #" not in reminders[0]["content"]
    assert "DEMAND #2" in reminders[1]["content"]


def test_escalation_resets_after_compaction(ps):
    """A fulfilled compaction resets the demand counter: fresh cycle starts
    with the plain EMERGENCY head again."""
    _seed(ps)
    _assistant_turn(ps, "reply 1", _pct(ps, 78))
    _assistant_turn(ps, "reply 2", _pct(ps, 78))
    _assistant_turn(ps, "[COMPACT_SUMMARY] done", _pct(ps, 78))
    _assistant_turn(ps, "resuming", _pct(ps, 78))  # continuation — no inject
    _assistant_turn(ps, "new work", _pct(ps, 78))  # fresh cycle
    reminders = _reminders(ps)
    assert len(reminders) == 1
    assert "DEMAND #" not in reminders[0]["content"]


def test_injection_uses_forced_instruction(ps):
    """Injection always uses the demanding instruction (no soft variant)."""
    _seed(ps)
    _assistant_turn(ps, "plain reply", _pct(ps, 78))
    assert "COMPLY NOW" in _reminders(ps)[0]["content"]


def test_injection_past_defer_zone(ps):
    """Reply at 85%: still injects — plugin owns its threshold, no defer."""
    _seed(ps)
    _assistant_turn(ps, "plain reply", _pct(ps, 85))
    assert len(_reminders(ps)) == 1


def test_reinject_until_compliance(ps):
    """Every non-complying reply past threshold gets another injection."""
    _seed(ps)
    for i in range(4):
        _assistant_turn(ps, f"reply {i}", _pct(ps, 78))
    assert len(_reminders(ps)) == 4


def test_reasoning_only_summary_is_accepted(ps):
    """A hidden summary is promoted before empty-retry can add a nudge."""
    _seed(ps)
    _assistant_turn(ps, "working...", _pct(ps, 78))
    reasoning = "thinking\n[COMPACT_SUMMARY]\nDone in reasoning."

    results = ps.ps.call_hooks(
        "on_empty_assistant_message",
        reasoning_content=reasoning,
        reasoning_field="",
        thinking_signature="sig",
    )

    assert any(results)
    promoted = ps.app.message_history.get_messages()[-1]
    assert promoted["content"].rstrip() == "[COMPACT_SUMMARY]\nDone in reasoning."
    assert promoted["thinking_signature"] == "sig"
    ps.ps.call_hooks("after_assistant_message_added", promoted)
    assert any(str(m.get("content", "")).startswith("[SUMMARY]")
               for m in ps.app.message_history.get_messages())


def test_reasoning_without_summary_is_not_accepted(ps):
    """Ordinary hidden reasoning still follows normal empty-retry handling."""
    results = ps.ps.call_hooks(
        "on_empty_assistant_message",
        reasoning_content="ordinary hidden reasoning",
        reasoning_field="",
    )
    assert not any(results)


def test_summary_triggers_compact(ps):
    """Summary reply compacts: [SUMMARY] in history, reminder consumed, continuation set."""
    _seed(ps)
    _assistant_turn(ps, "working...", _pct(ps, 78))
    assert len(_reminders(ps)) == 1

    _assistant_turn(ps, "[COMPACT_SUMMARY] all done", _pct(ps, 78))

    contents = [m["content"] for m in ps.app.message_history.get_messages()]
    assert any(str(c).startswith("[SUMMARY]") for c in contents)
    assert _reminders(ps) == []  # request consumed, excluded from new history
    assert ps.app.next_prompt is not None  # continuation prompt set


def test_quoted_tag_does_not_compact(ps):
    """Aug 8 dogfood regression: AI quoting the tag (backtick-wrapped at line
    start) must NOT compact — byte-identical to an old-style wrapped tag."""
    _seed(ps)
    _assistant_turn(ps, "working...", _pct(ps, 78))
    _assistant_turn(
        ps,
        "`[COMPACT_SUMMARY]` (without `:TOOLS`) is full-conversation "
        "compaction, not the tools variant.",
        _pct(ps, 78),
    )
    assert len(_reminders(ps)) == 2, "quote must not consume the request — non-complying reply gets a fresh injection (old lenient regex would have compacted, dropping the request)"
    assert not any(str(m.get("content", "")).startswith("[SUMMARY]")
                   for m in ps.app.message_history.get_messages())


def test_bold_wrapped_tag_does_not_compact(ps):
    """Markdown-wrapped tag (**...**) is a quote, not a summary — no compact."""
    _seed(ps)
    _assistant_turn(ps, "working...", _pct(ps, 78))
    _assistant_turn(ps, "**[COMPACT_SUMMARY]** is the full-compaction tag.",
                    _pct(ps, 78))
    assert len(_reminders(ps)) == 2  # quote -> no consume -> fresh injection
    assert ps.app.next_prompt is None


def test_own_line_tag_compacts(ps):
    """Canonical form: tag alone on its own line, summary below."""
    _seed(ps)
    _assistant_turn(ps, "working...", _pct(ps, 78))
    _assistant_turn(ps, "[COMPACT_SUMMARY]\nDone: fixed regex, ran tests.",
                    _pct(ps, 78))
    contents = [str(m.get("content", ""))
                for m in ps.app.message_history.get_messages()]
    assert any(c.startswith("[SUMMARY]") for c in contents)


def test_continuation_turn_no_reinject(ps):
    """After compaction, the continuation reply clears the guard without injecting."""
    _seed(ps)
    _assistant_turn(ps, "working...", _pct(ps, 78))
    _assistant_turn(ps, "[COMPACT_SUMMARY] done", _pct(ps, 78))
    _assistant_turn(ps, "resuming work...", _pct(ps, 78))  # continuation reply
    assert _reminders(ps) == []

    # Guard cleared — next reply injects again if context is still high
    _assistant_turn(ps, "still working", _pct(ps, 78))
    assert len(_reminders(ps)) == 1


def test_refusal_drops_junk_summary(ps):
    """Summary right after a fulfilled compaction is refused and dropped."""
    _seed(ps)
    _assistant_turn(ps, "working...", _pct(ps, 78))
    _assistant_turn(ps, "[COMPACT_SUMMARY] first", _pct(ps, 78))
    n = len(ps.app.message_history.get_messages())

    junk = _assistant_turn(ps, "[COMPACT_SUMMARY] again", _pct(ps, 78))
    msgs = ps.app.message_history.get_messages()
    assert junk not in msgs, "junk summary not dropped"
    assert len(msgs) == n


def test_tool_calls_summary_keeps_assistant(ps):
    """Summary with tool_calls: assistant msg kept intact, normalized to [SUMMARY]."""
    _seed(ps)
    _assistant_turn(ps, "working...", _pct(ps, 78))
    _assistant_turn(ps, "[COMPACT_SUMMARY] summarizing", _pct(ps, 78), tool_calls=True)

    msgs = ps.app.message_history.get_messages()
    last = msgs[-1]
    assert last.get("tool_calls")  # assistant message kept
    assert str(last["content"]).startswith("[SUMMARY]")
    assert ps.app.next_prompt is not None


def test_reminder_strip_regex(ps):
    """_RE_SYSTEM_REMINDER strips appended reminder, keeps question."""
    text = "Q\n\n<system-reminder>\nSYSTEM: x\n</system-reminder>"
    stripped = ps.module._RE_SYSTEM_REMINDER.sub("", text)
    assert stripped == "Q"


def test_nudge_format_tagged(ps):
    """Compaction reminders carry [NUDGE:COMPACTION] (clearable category)."""
    _seed(ps)
    _assistant_turn(ps, "plain reply", _pct(ps, 78))
    assert "[NUDGE:COMPACTION]" in _reminders(ps)[0]["content"]


def test_external_compaction_clears_nudges(ps):
    """after_compaction (compact_strategy/core//compact): COMPACTION nudges
    removed + guard set. Stale-reminder compliance refused, no second
    compaction; next normal reply clears guard without injecting; fresh
    cycle still works."""
    _seed(ps)
    _assistant_turn(ps, "working...", _pct(ps, 78))
    assert len(_reminders(ps)) == 1

    ps.ps.call_hooks("after_compaction")  # external compaction fired
    assert _reminders(ps) == []  # stale reminder gone

    # AI still emits a summary (empty-retry / continuation compliance):
    # refused and dropped, no second compaction.
    n = len(ps.app.message_history.get_messages())
    junk = _assistant_turn(ps, "[COMPACT_SUMMARY] stale compliance", _pct(ps, 78))
    msgs = ps.app.message_history.get_messages()
    assert junk not in msgs
    assert len(msgs) == n
    assert ps.app.message_history.compaction_count == 0

    # Next normal reply: guard cleared, no re-inject.
    _assistant_turn(ps, "resuming", _pct(ps, 78))
    assert _reminders(ps) == []

    # Fresh cycle works.
    _assistant_turn(ps, "more", _pct(ps, 78))
    assert len(_reminders(ps)) == 1


def _ccr(ps, args=""):
    """Invoke the /ccr plugin command handler."""
    return ps.ps.commands["ccr"]["fn"](args)


def test_ccr_injects_request_below_threshold(ps):
    """/ccr injects the forced instruction as a user message at 0% context."""
    _seed(ps)
    out = _ccr(ps)
    reminders = _reminders(ps)
    assert len(reminders) == 1
    assert "[NUDGE:COMPACTION]" in reminders[0]["content"]
    assert "direct user command" in reminders[0]["content"]
    assert "not optional" in reminders[0]["content"]
    assert "COMPLY NOW" in reminders[0]["content"]
    assert out  # handler prints a confirmation


def test_ccr_replaces_pending_nudge(ps):
    """A pending threshold reminder is not stacked: /ccr leaves exactly one."""
    _seed(ps)
    _assistant_turn(ps, "plain reply", _pct(ps, 78))
    _ccr(ps)
    reminders = _reminders(ps)
    assert len(reminders) == 1
    assert "direct user command" in reminders[0]["content"]


def test_ccr_unlocks_summary_after_compaction(ps):
    """/ccr clears the continuation guard: a fresh summary is accepted, not dropped."""
    _seed(ps)
    _assistant_turn(ps, "[COMPACT_SUMMARY] first round", 0)
    assert ps.app.message_history.compaction_count == 1

    _ccr(ps)
    _assistant_turn(ps, "[COMPACT_SUMMARY] second round", 0)
    assert ps.app.message_history.compaction_count == 2
    contents = [m["content"] for m in ps.app.message_history.get_messages()]
    assert any(c.startswith("[SUMMARY] second round") for c in contents)


def test_ccr_refused_when_disabled(make_ps):
    """CACHE_COMPACT_THRESHOLD=0: no detection, so /ccr refuses and injects nothing."""
    ps = make_ps(threshold="0")
    _seed(ps)
    out = _ccr(ps)
    assert "disabled" in out
    assert _reminders(ps) == []


# --- before_user_prompt auto-fire (hot-cache compaction turn) -----------------


def _prompt_available(ps):
    """Fire the before_user_prompt hook (loop top, right after an AI turn)."""
    ps.ps.call_hooks("before_user_prompt")


def test_autofire_past_threshold_fires_immediately(ps):
    """AI ended over the threshold -> compaction turn is queued NOW, not on the
    next user message (which would happen long after the cache went cold)."""
    _seed(ps)
    _assistant_turn(ps, "plain reply", _pct(ps, 78))
    assert len(_reminders(ps)) == 1  # history nudge injected by the turn hook

    _prompt_available(ps)

    assert ps.app.next_prompt is not None
    assert "COMPLY NOW" in ps.app.next_prompt
    assert ps.app.next_prompt.rstrip().endswith("[NUDGE:COMPACTION]")
    # history copy removed: exactly one request in flight
    assert _reminders(ps) == []


def test_autofire_below_threshold_no_fire(ps):
    """Below threshold nothing is queued."""
    _seed(ps)
    _assistant_turn(ps, "plain reply", _pct(ps, 40))
    _prompt_available(ps)
    assert ps.app.next_prompt is None


def test_autofire_respects_queued_prompt(ps):
    """A prompt another plugin already queued is never clobbered."""
    _seed(ps)
    _assistant_turn(ps, "plain reply", _pct(ps, 78))
    ps.app.set_next_prompt("other plugin prompt")
    _prompt_available(ps)
    assert ps.app.next_prompt == "other plugin prompt"


def test_autofire_is_bounded(ps):
    """An AI that ignores the demand cannot spin: budget per cycle is limited."""
    _seed(ps)
    _assistant_turn(ps, "reply 1", _pct(ps, 78))
    _prompt_available(ps)
    assert ps.app.next_prompt is not None

    # AI ignores demand -> new nudge in history
    ps.app.next_prompt = None
    _assistant_turn(ps, "reply 2", _pct(ps, 78))
    _prompt_available(ps)
    assert ps.app.next_prompt is not None  # second and last auto-fire

    # Third time: budget exhausted, falls back to the history nudge path.
    ps.app.next_prompt = None
    _assistant_turn(ps, "reply 3", _pct(ps, 78))
    _prompt_available(ps)
    assert ps.app.next_prompt is None
    assert len(_reminders(ps)) == 1


def test_autofire_no_continuation_after_compaction(ps):
    """Auto-fired compaction returns to waiting for the user: no 'resume your
    task' continuation turn is burned right after the summary."""
    _seed(ps)
    _assistant_turn(ps, "plain reply", _pct(ps, 78))
    _prompt_available(ps)
    assert ps.app.next_prompt is not None

    ps.app.next_prompt = None  # loop consumed the queued request
    _assistant_turn(ps, "[COMPACT_SUMMARY] summary of everything", _pct(ps, 78))

    assert ps.app.message_history.compaction_count == 1
    assert ps.app.next_prompt is None


def test_autofire_continues_after_manual_compaction_cycle(ps):
    """A normal (non auto-fired) compaction still queues the continuation prompt."""
    _seed(ps)
    _assistant_turn(ps, "[COMPACT_SUMMARY] summary", _pct(ps, 78))
    assert ps.app.message_history.compaction_count == 1
    assert ps.app.next_prompt is not None
    assert "Context was compacted" in ps.app.next_prompt


def test_autofire_disabled(make_ps):
    """CACHE_COMPACT_AUTOFIRE_MAX=0: old behaviour, request waits for the user."""
    ps = make_ps(autofire_max="0")
    _seed(ps)
    _assistant_turn(ps, "plain reply", _pct(ps, 78))
    _prompt_available(ps)
    assert ps.app.next_prompt is None
    assert len(_reminders(ps)) == 1


def _display(ps, text, channel="content"):
    result = ps.ps.call_hooks("on_stream_display", channel, text)
    return bool(result and result[0])


def test_stream_display_suppresses_after_complete_tag(ps, capsys):
    ps.ps.call_hooks("on_stream_start")
    assert _display(ps, "intro\n") is False
    assert _display(ps, "[COMPACT_SUMMARY]\nbody one") is True
    assert _display(ps, " body two") is True
    out = capsys.readouterr().out
    assert "summary detected" in out
    assert "suppressed" in out
    assert "chars" in out


def test_stream_display_detects_tag_split_across_chunks(ps):
    ps.ps.call_hooks("on_stream_start")
    assert _display(ps, "prefix\n[COMP") is False
    assert _display(ps, "ACT_SUMMARY]\nrest") is True
    assert _display(ps, "more") is True


def test_stream_display_does_not_suppress_non_tag(ps):
    ps.ps.call_hooks("on_stream_start")
    text = "quoted '[COMPACT_SUMMARY]'\n**[COMPACT_SUMMARY]**\nprefix [COMPACT_SUMMARY]"
    assert _display(ps, text) is False
    assert _display(ps, "ordinary text") is False


def test_stream_display_state_resets_on_stream_start(ps):
    ps.ps.call_hooks("on_stream_start")
    assert _display(ps, "[COMPACT_SUMMARY]\nbody") is True
    ps.ps.call_hooks("on_stream_start")
    assert _display(ps, "ordinary reply") is False


def test_stream_display_disabled_when_plugin_threshold_zero(make_ps):
    ps = make_ps(threshold="0")
    ps.ps.call_hooks("on_stream_start")
    assert _display(ps, "[COMPACT_SUMMARY]\nbody") is False


def test_stream_display_can_be_disabled(make_ps):
    ps = make_ps(stream_suppress="0")
    ps.ps.call_hooks("on_stream_start")
    assert _display(ps, "[COMPACT_SUMMARY]\nbody") is False


def test_stream_display_defaults_to_on(make_ps):
    """No env var: summary streams live (suppression off)."""
    ps = make_ps(stream_suppress=None)
    ps.ps.call_hooks("on_stream_start")
    assert _display(ps, "[COMPACT_SUMMARY]\nbody") is False


def _cache_compact_cmd(ps, args=""):
    return ps.ps.commands["cache-compact"]["fn"](args)


def test_cache_compact_command_toggles_output(ps):
    ps.ps.call_hooks("on_stream_start")
    assert _display(ps, "[COMPACT_SUMMARY]\nbody") is True
    out = _cache_compact_cmd(ps, "output on")
    assert "on" in out
    ps.ps.call_hooks("on_stream_start")
    assert _display(ps, "[COMPACT_SUMMARY]\nbody") is False
    out = _cache_compact_cmd(ps, "output off")
    assert "off" in out
    ps.ps.call_hooks("on_stream_start")
    assert _display(ps, "[COMPACT_SUMMARY]\nbody") is True
    assert "off" in _cache_compact_cmd(ps, "status")


def test_stream_display_reports_periodic_status(ps, capsys):
    ps.ps.call_hooks("on_stream_start")
    assert _display(ps, "[COMPACT_SUMMARY]\n" + "x" * 100) is True
    capsys.readouterr()
    assert _display(ps, "y" * 16000) is True
    out = capsys.readouterr().out
    assert "summary streaming" in out
    assert "chars" in out
    assert "tokens" in out


def test_stream_display_ignores_reasoning_channel(ps):
    ps.ps.call_hooks("on_stream_start")
    assert _display(ps, "[COMPACT_SUMMARY]\nbody", channel="reasoning") is False


def test_cache_compact_summary_prints_last(ps):
    assert "no summary" in _cache_compact_cmd(ps, "summary")
    ps.app.message_history.messages.append(
        {"role": "assistant", "content": "[SUMMARY]\nold summary"}
    )
    ps.app.message_history.messages.append(
        {"role": "user", "content": "hello"}
    )
    ps.app.message_history.messages.append(
        {"role": "assistant", "content": "[SUMMARY]\nlast summary body"}
    )
    out = _cache_compact_cmd(ps, "summary")
    assert "last summary body" in out
    assert "old summary" not in out
