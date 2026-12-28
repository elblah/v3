"""
Direction plugin - a locked direction, restated at the tail of every request.

Why this exists: a task agreed with the user ("port these apps one by one",
"never touch the public API") washes out after enough turns or after a
compaction. A goal file or a todo list is not the answer - this is an entity in
CONTEXT: a small block appended to the OUTBOUND request every turn, so it can
never be summarized away and never drifts.

Two states:
  EXPLORING  the task is not worked out yet (the injected block says so)
  LOCKED     the AI emitted a direction; goal/must/done_when are frozen

The AI writes the direction in its own reply as one tagged line:

    [DIRECTION] state=LOCKED | goal=... | must=... | done_when=... | position=...

The lock is the AI's own private commit: it writes the line and keeps working,
no confirmation turn. STICKY: after locking, the AI must not rewrite
goal/must/done_when itself - only a real user message that changes the task
can. position is the odometer (may move without a user change).
If the locked task turns out impossible, the AI says so and emits
[DIRECTION] state=EXPLORING.

Voices: anything tagged [DIRECTION], [NUDGE:*] or wrapped in <system-reminder>
is the HARNESS, not the user. Harness text never adds to the project - it only
restates what is already agreed or serves the flow.

State lives in plugin memory (no file): lock, write history, enabled flag.

OFF by default. Enable with AICODER_DIRECTION=1 or /direction on.

Usage:
  /direction on|off          toggle (rebuilds the system prompt)
  /direction status          enabled? locked?
  /direction show            the exact block injected now
  /direction history         every write since start
  /direction reset           drop the lock (back to EXPLORING)
"""

import re
from typing import Optional

from aicoder.utils.log import LogUtils
from aicoder.utils.bool_utils import env_bool, TRUTHY, FALSY

DIRECTION_TAG = "[DIRECTION]"

# Fields the AI may write in the tagged line. Values must not contain "|".
FIELDS = ("state", "goal", "must", "done_when", "position")

_TAG_LINE_RE = re.compile(r"\[DIRECTION\]([^\n]*)")

# Messages carrying these markers are the harness speaking, never the user.
HARNESS_MARKERS = (
    "[DIRECTION]",
    "[NUDGE:",
    "[SUMMARY]",
    "[COMPACT_SUMMARY]",
    "[OVER]",
)

SYSTEM_PROMPT_SECTION = """
## Direction ([DIRECTION])

A [DIRECTION] block at the end of the conversation is the HARNESS restating the
direction already agreed with the user. It is not the user speaking and it adds
nothing new to the project. Precedence: newest real user message > [DIRECTION]
block > older history. Same for anything tagged [NUDGE:*] or wrapped in
<system-reminder>: harness, flow only. Only an untagged user message is the
user - only that can change the direction.

The block sits physically last, but it is NOT the newest voice: the real user
message right above it is always newer and wins. state=EXPLORING never means
stop, re-ask or wait for permission - an "ok" or "go" from the user is a real
user message and starts the work immediately. Keep working; lock the direction
once the task is clear.

When you understand the task, lock it: emit this line in your reply

  [DIRECTION] state=LOCKED | goal=<what we are achieving> | must=<constraints that hold until the end> | done_when=<how we verify it is finished>

and keep working in the same turn - the lock is your own commit, not a request
for permission. Re-emit the line with state=EXPLORING only if the locked task
turns out impossible or contradicted by the user.

Once locked, goal/must/done_when are frozen: do not rewrite them yourself. A
new user request that changes the task rewrites them (re-emit the line). Add
position=<progress> whenever that is useful; position may move freely.
"""


def _content_str(content) -> str:
    """Flatten a message content (str or multimodal list) to text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts)
    return ""


def _is_harness_text(text: str) -> bool:
    """True when the text is written by the harness, not by the human."""
    if not text:
        return False
    if text.lstrip().startswith("<system-reminder>"):
        return True
    return any(marker in text for marker in HARNESS_MARKERS)


class DirectionState:
    enabled: bool = False
    lock: Optional[dict] = None
    history: list = []
    # genuine user messages seen at the moment the lock was written: a rewrite
    # of the locked fields is only accepted once more than this many exist.
    lock_user_count: int = 0


def _parse_fields(rest: str) -> dict:
    """Parse 'state=LOCKED | goal=... | ...' into a dict (empty values dropped)."""
    out = {}
    for part in rest.split("|"):
        if "=" not in part:
            continue
        key, _, value = part.partition("=")
        key = key.strip().lower()
        value = value.strip()
        if key in FIELDS and value:
            out[key] = value
    return out


def _find_block(text: str) -> Optional[dict]:
    """Return the fields of the first [DIRECTION] line in text, or None."""
    m = _TAG_LINE_RE.search(text)
    if not m:
        return None
    return _parse_fields(m.group(1))


def _genuine_user_count(app) -> int:
    """Count user messages that are a human speaking (harness text excluded)."""
    count = 0
    try:
        messages = app.message_history.get_messages()
    except Exception:
        return 0
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("role") != "user":
            continue
        if not _is_harness_text(_content_str(msg.get("content"))):
            count += 1
    return count


def _render_block() -> str:
    """The harness block injected at the tail of every outbound request."""
    lock = DirectionState.lock
    if not lock:
        return (
            "[DIRECTION]\n"
            "state=EXPLORING - no direction locked yet. Harness restatement, "
            "not the user: the human message above is newer and always wins. "
            "EXPLORING is never a stop sign - keep working, and lock the "
            "direction once the task is clear."
        )
    lines = ["[DIRECTION]", "state=LOCKED", f"goal: {lock.get('goal', '')}"]
    if lock.get("must"):
        lines.append(f"must: {lock['must']}")
    if lock.get("done_when"):
        lines.append(f"done_when: {lock['done_when']}")
    if lock.get("position"):
        lines.append(f"position: {lock['position']}")
    return "\n".join(lines)


def _record(kind: str, text: str) -> None:
    DirectionState.history.append(f"[{kind}] {text}")


_BANNER_RULE = "═" * 62
_BANNER_FIELDS = (
    ("goal", "goal"),
    ("must", "must"),
    ("done_when", "done_when"),
    ("position", "position"),
)


def _banner(title: str, lock: Optional[dict]) -> str:
    """Render a direction write as a boxed banner (visible, not a log line)."""
    lines = [_BANNER_RULE, f"  {title}"]
    if lock:
        for key, label in _BANNER_FIELDS:
            value = lock.get(key)
            if value:
                lines.append(f"    {label:<9}: {value}")
    lines.append(_BANNER_RULE)
    return "\n".join(lines)


def _emit_banner(title: str, lock: Optional[dict], color: str = "brightCyan") -> None:
    """Print the banner to the terminal, bold and colored."""
    LogUtils.printc(_banner(title, lock), color=color, bold=True)


class DirectionCommand:
    def __init__(self, app):
        self.app = app

    def handle(self, args_str: str) -> str:
        args = (args_str or "").strip().lower().split()
        cmd = args[0] if args else "status"

        if cmd in TRUTHY:
            return self._set_enabled(True)
        if cmd in FALSY:
            return self._set_enabled(False)
        if cmd == "status":
            if not DirectionState.enabled:
                return "[direction] off. Enable with /direction on or AICODER_DIRECTION=1."
            if DirectionState.lock:
                return "[direction] on, LOCKED.\n" + _render_block()
            return "[direction] on, EXPLORING (no lock)."
        if cmd == "show":
            return _render_block()
        if cmd == "history":
            if not DirectionState.history:
                return "[direction] no writes yet."
            return "\n".join(DirectionState.history[-50:])
        if cmd == "reset":
            DirectionState.lock = None
            _record("reset", "lock dropped by user command")
            return "[direction] lock dropped - back to EXPLORING."
        return (
            "[direction] commands: on | off | status | show | history | reset\n"
            "The AI locks a direction by emitting:\n"
            "  [DIRECTION] state=LOCKED | goal=... | must=... | done_when=... | position=..."
        )

    def _set_enabled(self, enabled: bool) -> str:
        DirectionState.enabled = enabled
        rebuild = getattr(self.app, "rebuild_system_prompt", None)
        if rebuild:
            rebuild()
        if enabled:
            return "[direction] on. The AI is told the mechanism; the block is injected at the tail."
        return "[direction] off. No system-prompt text, no injection."


def create_plugin(ctx):
    """Direction plugin - locked direction restated every turn (opt-in)."""
    cmd = DirectionCommand(ctx.app)

    if env_bool("AICODER_DIRECTION"):
        DirectionState.enabled = True

    ctx.register_command("/direction", lambda args: cmd.handle(args))

    def on_system_prompt_append():
        if not DirectionState.enabled:
            return ""
        return SYSTEM_PROMPT_SECTION

    def after_assistant_message_added(message: dict):
        if not DirectionState.enabled:
            return None
        if not isinstance(message, dict) or message.get("role", "assistant") != "assistant":
            return None
        text = _content_str(message.get("content", ""))
        if DIRECTION_TAG not in text:
            return None
        fields = _find_block(text)
        if fields is None:
            return None
        _handle_write(ctx.app, fields)
        return None

    def transform_request(data, endpoint=None):
        """Append the direction block to the outbound request only (never to history)."""
        if not DirectionState.enabled:
            return data
        if not isinstance(data, dict):
            return data
        messages = data.get("messages")
        if not isinstance(messages, list) or not messages:
            return data
        block = _render_block()
        last = messages[-1]
        if isinstance(last, dict) and last.get("role") == "user":
            # Copy the message: the history dict must not be mutated.
            last = dict(last)
            content = last.get("content")
            if isinstance(content, str):
                last["content"] = content + "\n\n" + block
            elif isinstance(content, list):
                last["content"] = list(content) + [{"type": "text", "text": block}]
            else:
                last["content"] = block
            messages = list(messages)
            messages[-1] = last
        else:
            messages = list(messages) + [{"role": "user", "content": block}]
        data = dict(data)
        data["messages"] = messages
        return data

    ctx.register_hook("on_system_prompt_append", on_system_prompt_append)
    ctx.register_hook("after_assistant_message_added", after_assistant_message_added)
    ctx.register_hook("transform_request", transform_request)

    from aicoder.core.config import Config
    if Config.debug():
        LogUtils.print("[+] Direction plugin loaded")
        LogUtils.print(
            f"    - /direction command (status: {'on' if DirectionState.enabled else 'off'})"
        )


def _handle_write(app, fields: dict) -> None:
    """Apply a [DIRECTION] line the AI wrote in its reply."""
    state = (fields.get("state") or "").lower()
    current = DirectionState.lock

    if state == "exploring":
        if current:
            DirectionState.lock = None
            _record("explore", "lock released by the AI (impossible or contradicted)")
            _emit_banner("[DIRECTION] EXPLORING - lock released", None)
        return

    if state != "locked":
        return

    proposed = {
        "goal": fields.get("goal", ""),
        "must": fields.get("must", ""),
        "done_when": fields.get("done_when", ""),
        "position": fields.get("position", ""),
    }
    if not proposed["goal"]:
        return

    if current is None:
        DirectionState.lock = proposed
        DirectionState.lock_user_count = _genuine_user_count(app)
        _record("lock", _summary_line(proposed))
        _emit_banner("[DIRECTION] LOCKED", proposed)
        return

    same_lock = (
        proposed["goal"] == current.get("goal")
        and proposed["must"] == current.get("must", "")
        and proposed["done_when"] == current.get("done_when", "")
    )

    if same_lock:
        # Only the odometer moved.
        if proposed["position"] != current.get("position", ""):
            current["position"] = proposed["position"]
            if proposed["position"]:
                _record("position", proposed["position"])
        return

    # The locked fields changed. Accepted only after a real user message
    # arrived since the lock (the AI may not rewrite its own commitment).
    if _genuine_user_count(app) > DirectionState.lock_user_count:
        DirectionState.lock = proposed
        DirectionState.lock_user_count = _genuine_user_count(app)
        _record("relock", _summary_line(proposed))
        _emit_banner("[DIRECTION] RE-LOCKED (user change)", proposed)
    else:
        _record("rejected", _summary_line(proposed))
        _emit_banner(
            "[DIRECTION] write REJECTED (no user change) - lock kept",
            current,
            color="brightRed",
        )


def _summary_line(lock: dict) -> str:
    parts = [f"goal={lock.get('goal', '')}"]
    if lock.get("must"):
        parts.append(f"must={lock['must']}")
    if lock.get("done_when"):
        parts.append(f"done_when={lock['done_when']}")
    if lock.get("position"):
        parts.append(f"position={lock['position']}")
    return " | ".join(parts)
