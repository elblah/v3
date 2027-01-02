"""Tests for aicoder/core/nudges.py: canonical wrapper + category clearing."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from aicoder.core.nudges import (
    NUDGE_TAG_RE,
    add_nudge,
    clear_nudges,
    ends_with_marker,
    is_nudge_body,
    is_standalone_nudge,
    strip_trailing_reminders,
    wrap,
)


class MockHistory:
    def __init__(self):
        self.messages = []

    def get_messages(self):
        return self.messages

    def add_user_message(self, content):
        self.messages.append({"role": "user", "content": content})

    def set_messages(self, msgs):
        self.messages = list(msgs)


class MockApp:
    def __init__(self):
        self.message_history = MockHistory()


def test_wrap_format():
    text = wrap("COMPACTION", "hello")
    assert text == "<system-reminder>\n[NUDGE:COMPACTION]\nhello\n</system-reminder>"


def test_add_nudge_appends_standalone():
    app = MockApp()
    add_nudge(app, "COMPACTION", "do it")
    assert app.message_history.messages[-1]["content"] == wrap("COMPACTION", "do it")


def test_clear_nudges_removes_only_category():
    app = MockApp()
    add_nudge(app, "COMPACTION", "compact now")
    add_nudge(app, "REMINDER", "weekly")
    app.message_history.add_user_message("real question")

    clear_nudges(app, "COMPACTION")

    contents = [m["content"] for m in app.message_history.messages]
    assert not any("compact now" in c for c in contents)
    assert any("weekly" in c for c in contents)
    assert "real question" in contents


def test_clear_nudges_keeps_appended_reminders():
    """Nudge appended to real user content is part of that turn — kept."""
    app = MockApp()
    app.message_history.add_user_message(
        {"role": "user",
         "content": "question\n\n<system-reminder>\n[NUDGE:COMPACTION]\nappended\n</system-reminder>"}
    )
    clear_nudges(app, "COMPACTION")
    assert len(app.message_history.messages) == 1


def test_clear_nudges_noop_when_none():
    app = MockApp()
    app.message_history.add_user_message({"role": "user", "content": "plain"})
    clear_nudges(app, "COMPACTION")
    assert len(app.message_history.messages) == 1


def test_tag_re_matches():
    assert NUDGE_TAG_RE.search("[NUDGE:COMPACTION]").group(1) == "COMPACTION"
    assert NUDGE_TAG_RE.search("plain") is None


def test_add_nudge_user_voice_format():
    app = MockApp()
    add_nudge(app, "COMPACTION", "do it", user_voice=True)
    assert app.message_history.messages[-1]["content"] == "do it\n\n[NUDGE:COMPACTION]"


def test_clear_nudges_removes_user_voice():
    app = MockApp()
    add_nudge(app, "COMPACTION", "compact now", user_voice=True)
    app.message_history.add_user_message("real question")

    clear_nudges(app, "COMPACTION")

    contents = [m["content"] for m in app.message_history.messages]
    assert not any("compact now" in c for c in contents)
    assert "real question" in contents


def test_clear_nudges_keeps_other_category_user_voice():
    app = MockApp()
    add_nudge(app, "COMPACTION", "compact now", user_voice=True)
    add_nudge(app, "REMINDER", "weekly", user_voice=True)

    clear_nudges(app, "COMPACTION")

    contents = [m["content"] for m in app.message_history.messages]
    assert not any("[NUDGE:COMPACTION]" in c for c in contents)
    assert any("[NUDGE:REMINDER]" in c for c in contents)


def test_is_standalone_nudge():
    wrapped = wrap("COMPACTION", "do it")
    user_voice = "do it\n\n[NUDGE:COMPACTION]"
    assert is_standalone_nudge({"role": "user", "content": wrapped}, "COMPACTION")
    assert is_standalone_nudge({"role": "user", "content": user_voice}, "COMPACTION")
    # Appended to real user content (reminder voice) — never standalone.
    assert not is_standalone_nudge(
        {"role": "user", "content": "question\n\n" + wrapped}, "COMPACTION"
    )
    assert not is_standalone_nudge({"role": "assistant", "content": wrapped}, "COMPACTION")
    assert not is_standalone_nudge({"role": "user", "content": "plain"}, "COMPACTION")


STYLE_BLOCK = (
    "\n\n<system-reminder>\nRESPONSE STYLE (user preference: terse). Answer "
    "first.\n</system-reminder>"
)


def test_user_voice_nudge_still_matched_with_appended_reminder():
    """Other plugins append a <system-reminder> block to EVERY prompt, so the
    marker is no longer the last text — the nudge must still be recognised
    (regression: a stale [NUDGE:COMPACTION] survived forever this way)."""
    content = "do it\n\n[NUDGE:COMPACTION]" + STYLE_BLOCK
    assert is_standalone_nudge({"role": "user", "content": content}, "COMPACTION")


def test_clear_nudges_removes_nudge_with_appended_reminder():
    app = MockApp()
    app.message_history.messages.append(
        {"role": "user", "content": "compact now\n\n[NUDGE:COMPACTION]" + STYLE_BLOCK}
    )
    app.message_history.messages.append({"role": "user", "content": "real question"})

    clear_nudges(app, "COMPACTION")

    contents = [m["content"] for m in app.message_history.messages]
    assert contents == ["real question"]


def test_stacked_appended_reminders_still_matched():
    """Memory/over/reminder blocks can stack after the marker."""
    content = (
        "compact now\n\n[NUDGE:COMPACTION]" + STYLE_BLOCK
        + "\n\n<system-reminder>\nupdate memory\n</system-reminder>"
    )
    assert is_standalone_nudge({"role": "user", "content": content}, "COMPACTION")


def test_quoted_marker_is_not_a_nudge():
    """A user message that merely QUOTES the marker is real user text."""
    quoted = "cache compact shows this:\n\n[NUDGE:COMPACTION]\n\nand I got confused" + STYLE_BLOCK
    assert not is_standalone_nudge({"role": "user", "content": quoted}, "COMPACTION")
    assert not is_nudge_body(quoted)


def test_strip_trailing_reminders_keeps_inner_blocks():
    text = "Q\n\n<system-reminder>\ninner\n</system-reminder>\n\nmore" + STYLE_BLOCK
    assert strip_trailing_reminders(text).endswith("more")
    assert "<system-reminder>\ninner" in strip_trailing_reminders(text)


def test_ends_with_marker_ignores_appended_reminder():
    assert ends_with_marker("body\n\n[NUDGE:COMPACTION]" + STYLE_BLOCK, "[NUDGE:COMPACTION]")
    assert not ends_with_marker("body\n\n[NUDGE:COMPACTION]\nmore", "[NUDGE:COMPACTION]")


def test_is_nudge_body_detects_any_tag():
    assert is_nudge_body(wrap("COMPACTION", "do it"))
    assert is_nudge_body("do it\n\n[NUDGE:COMPACTION]")
    assert is_nudge_body("do it\n\n[NUDGE:REMINDER]" + STYLE_BLOCK)
    assert not is_nudge_body("hello, real user text")
    assert not is_nudge_body("")
