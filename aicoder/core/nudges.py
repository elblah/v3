"""Shared nudge helpers: two voices, one category marker.

Reminder voice (default) — advisory, system-ish, skippable by the model:

    <system-reminder>
    [NUDGE:TAG]
    body...
    </system-reminder>

User voice (user_voice=True) — plain user text, carries user authority,
must be obeyed:

    body...

    [NUDGE:TAG]

The marker [NUDGE:TAG] is a PROTOCOL TOKEN, so matching is position
independent: it may sit anywhere in the message, not only at its end. Other
plugins (response style, memory, over, reminder) append their own
<system-reminder> blocks to every prompt, so a suffix check would break.
The token must however stand ALONE ON ITS LINE: text that merely quotes the
marker inline (a pasted JSON dump, prose about the protocol) is real user
content and is never a nudge. A marker inside a <system-reminder> block only
counts when that block IS the message (reminder voice); a reminder appended
to real user content belongs to that turn and is left alone.

Plugins inject via add_nudge() and clear whole categories via clear_nudges()
(e.g. compaction reminders are stale once ANY compaction ran — see
cache_compact's after_compaction hook). is_standalone_nudge() is the single
matcher for both voices.
"""

import re

_IS_STANDALONE_RE = re.compile(r"^\s*<system-reminder>")

NUDGE_TAG_RE = re.compile(r"\[NUDGE:([A-Za-z0-9_]+)\]")

# A protocol marker standing alone on its own line.
_NUDGE_LINE_RE = re.compile(r"(?m)^[ \t]*\[NUDGE:([A-Za-z0-9_]+)\][ \t]*$")

# A whole <system-reminder> block, anywhere in the message.
_REMINDER_BLOCK_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL)


def wrap(tag, body):
    """Wrap body in the canonical reminder-voice format."""
    return f"<system-reminder>\n[NUDGE:{tag}]\n{body}\n</system-reminder>"


def strip_reminder_blocks(content: str) -> str:
    """Drop every <system-reminder> block from the text."""
    return _REMINDER_BLOCK_RE.sub("", content)


def own_line_tags(content):
    """Tags whose marker stands alone on a line, outside any reminder block."""
    if not isinstance(content, str):
        return []
    return _NUDGE_LINE_RE.findall(strip_reminder_blocks(content))


def is_standalone_nudge(msg, tag) -> bool:
    """True for a standalone nudge user message (either voice).

    Reminder voice: the whole message is a <system-reminder> block carrying
    the tag. User voice: the bare marker stands alone on its own line, at any
    position in the message (other plugins may append blocks after it)."""
    if not isinstance(msg, dict) or msg.get("role") != "user":
        return False
    content = msg.get("content")
    if not isinstance(content, str):
        return False
    marker = f"[NUDGE:{tag}]"
    if _IS_STANDALONE_RE.match(content) and marker in content:
        return True
    return tag in own_line_tags(content)


def is_nudge_body(content) -> bool:
    """True when content is a nudge of ANY tag (either voice). Used by plugins
    that decorate user prompts and must leave plugin-injected nudges alone."""
    if not isinstance(content, str):
        return False
    if _IS_STANDALONE_RE.match(content) and NUDGE_TAG_RE.search(content):
        return True
    return bool(own_line_tags(content))


def add_nudge(app, tag, body, user_voice=False):
    """Append a standalone nudge user message to history."""
    if user_voice:
        content = f"{body}\n\n[NUDGE:{tag}]"
    else:
        content = wrap(tag, body)
    app.message_history.add_user_message(content)


def clear_nudges(app, tag):
    """Remove standalone user messages tagged [NUDGE:tag]. No-op if none."""
    msgs = app.message_history.get_messages()
    kept = [m for m in msgs if not is_standalone_nudge(m, tag)]
    if len(kept) != len(msgs):
        app.message_history.set_messages(kept)
