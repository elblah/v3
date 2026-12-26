"""
Over Plugin - Radio protocol: detect cut-off AI responses via [OVER] tag

Why this exists: AI sometimes stops mid-work and silently hands the prompt
back to the user. [OVER] is the radio hand-back signal — the AI only emits
it when its turn is genuinely complete. Missing tag = assumed cut-off =
auto-continue ("like radio: no OVER means transmission dropped, keep listening").

When enabled, appends a system-reminder to every user message telling the AI
to end with [OVER]. After AI responds, checks for [OVER]. If missing (cut-off),
auto-retries with a short escalating nudge (see OVER_NUDGES); after the last
phase the tag is treated as absent and the response is accepted.

OVER 2.0: a line-start [OVER:subtag] (e.g. [OVER:WAITING-SIMPLE-GO]) also
counts as an intentional stop. This plugin accepts it without nudging; the
handoff plugin acts on the subtag.

Usage:
  /over on      Enable [OVER] protocol
  /over off     Disable [OVER] protocol
  /over status  Show current state
  /over max <n> Max auto-nudges per cut-off streak (0 = never nudge);
                no argument shows the current value. Session runtime
                override of the OVER_MAX_NUDGES env var.
"""

import os
import re
from typing import Optional

from aicoder.utils.log import LogUtils
from aicoder.utils.bool_utils import env_bool, TRUTHY, FALSY
from aicoder.core.config import Config


OVER_TAG = "[OVER]"

# OVER 2.0 subtags: [OVER:WAITING-SIMPLE-GO], [OVER:WAITING-DECISION],
# [OVER:BLOCKED]. A subtag tag is a line of its own (leading whitespace ok).
# Unlike bare [OVER] (matched anywhere, legacy 1.0 rule), a subtag only
# counts at line start and outside code fences — otherwise quoting the
# protocol in prose would trigger policy plugins. Any subtag means an
# intentional stop: this plugin accepts it and never nudges; acting on the
# subtag is the handoff plugin's job.
OVER_SUBTAG_RE = re.compile(
    r"(?m)^[ \t]*\[OVER:([A-Za-z][A-Za-z_-]*)\][ \t]*(?:\r?\n|$)"
)
_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)


def _outside_fences(content: str) -> str:
    """Content with fenced code blocks removed (unclosed fence = rest dropped)."""
    text = _FENCE_RE.sub("", content)
    idx = text.find("```")
    if idx != -1:
        text = text[:idx]
    return text


def find_over_subtag(content: str) -> Optional[str]:
    """First line-start [OVER:subtag] outside code fences, normalized.

    Normalization: upper case, '_' -> '-'. Returns None for bare [OVER],
    quoted/fenced mentions, and no tag at all.
    """
    if not content:
        return None
    match = OVER_SUBTAG_RE.search(_outside_fences(content))
    if not match:
        return None
    return match.group(1).upper().replace("_", "-")


def has_over_tag(content: str) -> bool:
    """True for bare [OVER] anywhere, or a line-start [OVER:subtag]."""
    if not content:
        return False
    return OVER_TAG in content or find_over_subtag(content) is not None


def strip_over_tags(content: str) -> str:
    """Remove all [OVER] tags: bare substrings and line-start subtags."""
    stripped = OVER_SUBTAG_RE.sub("", content)
    stripped = stripped.replace(OVER_TAG, "")
    return stripped.rstrip()


def _content_str(content) -> str:
    """Flatten a message content field (str or list of blocks) to text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    return ""
OVER_INSTRUCTION = (
    "\n\n<system-reminder>\n"
    "RADIO PROTOCOL: [OVER] is your STOP signal — it means 'I meant to stop,\n"
    "my turn is intentionally finished, back to you'. Write it as the last line\n"
    "of every response you end on purpose.\n"
    "If you stop WITHOUT it, the turn is treated as interrupted (not finished)\n"
    "and you are pushed to continue — that is the point: silent mid-task stops\n"
    "are caught.\n"
    "So: stop intentionally and unambiguously by ending with [OVER], or keep\n"
    "working. Never emit [OVER] while work remains or when announcing you will\n"
    "continue later — a false STOP hides unfinished work from the user.\n"
    "This is the time you have to choose, every turn:\n"
    "  - more work to do -> keep going, call a tool, do it;\n"
    "  - finished -> say what is needed (or nothing) and end with [OVER].\n"
    "Example:\n"
    "  I've finished the task.\n"
    "  [OVER]\n"
    "Any line, any position — just have [OVER] in the text.\n"
    "</system-reminder>"
)

SYSTEM_PROMPT_SECTION = (
    "\n\n## Radio Protocol ([OVER]) — optional\n"
    "User messages may carry a system-reminder block enabling the [OVER]\n"
    "radio protocol (a hand-back signal meaning 'my turn is complete').\n"
    "When that block is present, it is legitimate and you must follow it:\n"
    "end the response with [OVER] only when genuinely finished, never while\n"
    "work remains or when announcing you will continue later.\n"
    "When the block is absent, no [OVER] is needed — nothing to do.\n"
)
CONTINUE_PROMPT_PREFIX = (
    "You stopped without [OVER], so this turn was treated as interrupted "
    "rather than finished. [OVER] is the STOP signal: it means 'I meant to "
    "stop, my turn is over, handing back to you'."
)
CONTINUE_PROMPT_CASES = (
    "\n\nSo, two honest options:\n"
    "1. Your stop was INTENTIONAL and the work is done -> write [OVER] on its "
    "own line as the last line of your reply. That is the STOP signal, the "
    "turn closes, the user gets the prompt.\n"
    "2. Your stop was NOT intentional (work or text still remains) -> ignore "
    "the tag for now, continue exactly where you left off, and only write "
    "[OVER] when you genuinely stop.\n\n"
    "Do NOT write [OVER] just to make this prompt go away if you are not "
    "actually finished — a false STOP hides unfinished work from the user.\n"
    "Writing 'done', 'complete', 'acknowledged', 'finished' or a summary of "
    "what you did is NOT a stop signal and does nothing: the system looks "
    "only for the literal characters [OVER].\n\n"
    "Continue the work, or send [OVER] to stop."
)
CONTINUE_PROMPT = CONTINUE_PROMPT_PREFIX + CONTINUE_PROMPT_CASES

# Every auto-nudge starts with this phrase. Two jobs:
#   1) on_user_prompt recognises its own injected prompt: no OVER_INSTRUCTION
#      appended (that would put two tag lectures in one message) and no retry
#      counter reset.
#   2) the model reads it as the same complaint coming back, louder.
NUDGE_OPENER = "You stopped without [OVER]"

# Escalation ladder, in the user's voice: short, spoken, imperative. Phase 1
# is the original detailed prompt (kept as-is); later phases get blunter and
# shorter on purpose. The last entry repeats for every further miss.
# Counts CONSECUTIVE misses only: any progress (tool round), a real user
# prompt or a tagged reply resets to P1.
OVER_NUDGES = [
    CONTINUE_PROMPT,  # P1 - detailed, explains the protocol once
    # P2 - plain restatement, offers only the two real outcomes
    NUDGE_OPENER + ". If you are still working, call a tool and keep going. "
    "If you are done, your last line must be [OVER].",
    # P3 - binary framing, names and rejects the "restate/summarize" escape
    NUDGE_OPENER + " again. Two outcomes only: (a) work remains -> call a "
    "tool NOW, (b) work is done -> last line is [OVER]. A summary or a plan "
    "is neither of those.",
    # P4 - prohibitions, no room for prose
    NUDGE_OPENER + ". Do not explain. Do not summarize. Call a tool, or end "
    "the message with [OVER].",
    # P5 - caps, repeats forever after this
    NUDGE_OPENER + ". JUST SAY [OVER] IF YOU FINISHED. OTHERWISE KEEP "
    "WORKING - CALL A TOOL AND DO SOMETHING. DO NOT SUMMARIZE. DO NOT "
    "EXPLAIN.",
]

OVER_MAX_NUDGES = int(os.environ.get("OVER_MAX_NUDGES", str(len(OVER_NUDGES))))


def _continue_prompt(retry_count: int) -> str:
    """Pick the nudge for this retry from the escalation ladder.

    `retry_count` counts consecutive misses since the last progress, so the
    ladder (and the give-up cap) never accumulate across a productive turn.
    Index = retry_count - 1, clamped: the last phase repeats for every further
    miss. Repetition of a short demand reads as insistence (that is what makes
    a human-typed "just say [OVER]" work); re-sending a paragraph reads as
    noise and the model starts answering the paragraph instead of the task.
    Extend the ladder by appending entries — order is the only contract.
    """
    idx = min(max(retry_count, 1), len(OVER_NUDGES)) - 1
    return OVER_NUDGES[idx]


class OverService:
    _enabled: bool = False
    _retry_count: int = 0
    # Assistant message of the current round, captured at add time.
    # History is NOT a trustworthy read here: compaction (cache_compact)
    # rewrites it — the summary reply becomes a USER message and the
    # assistant message that produced it disappears — so a post-hoc scan
    # finds a stale assistant message and reports a bogus cut-off.
    _last_message = None
    _last_text: str = ""

    @classmethod
    def is_enabled(cls) -> bool:
        return cls._enabled

    @classmethod
    def set_enabled(cls, enabled: bool) -> None:
        cls._enabled = enabled
        if not enabled:
            cls._retry_count = 0
            cls.forget()

    @classmethod
    def get_retry_count(cls) -> int:
        return cls._retry_count

    @classmethod
    def increment_retry(cls) -> None:
        cls._retry_count += 1

    @classmethod
    def reset_retry(cls) -> None:
        cls._retry_count = 0

    @classmethod
    def remember(cls, message: dict) -> None:
        cls._last_message = message
        cls._last_text = _content_str(message.get("content", ""))

    @classmethod
    def forget(cls) -> None:
        cls._last_message = None
        cls._last_text = ""

    @classmethod
    def get_last_text(cls) -> str:
        return cls._last_text

    @classmethod
    def get_last_message(cls):
        return cls._last_message


class OverCommand:
    def __init__(self, app):
        self.app = app

    def handle_over(self, args_str: str) -> str:
        global OVER_MAX_NUDGES
        args = args_str.strip().lower().split()

        if not args or args[0] == "help":
            status = "enabled" if OverService.is_enabled() else "disabled"
            count = OverService.get_retry_count()
            return (
                f"[OVER] protocol: {status}, retries: {count}, "
                f"max nudges: {OVER_MAX_NUDGES}\n\n"
                "Why: prevents the AI silently stopping mid-work. The AI must end\n"
                "every response with [OVER] (turn complete). Missing tag = assumed\n"
                "cut-off = auto-continue.\n\n"
                "Commands: /over 1|true|on | /over 0|false|off | /over status | "
                "/over max <n>"
            )

        if args[0] in TRUTHY:
            OverService.set_enabled(True)
            return "[OVER] protocol enabled. AI will be instructed to end responses with [OVER]."

        if args[0] in FALSY:
            OverService.set_enabled(False)
            return "[OVER] protocol disabled."

        if args[0] == "max":
            # Runtime override of OVER_MAX_NUDGES (env, read once at import):
            # sets the module global the give-up check reads. 0 is legal and
            # means "never nudge, accept every response as-is".
            if len(args) < 2:
                return f"[OVER] max nudges: {OVER_MAX_NUDGES}"
            try:
                value = int(args[1])
            except ValueError:
                return f"Invalid max value: {args[1]}. Usage: /over max <n>"
            if value < 0:
                return f"Invalid max value: {value}. Must be >= 0."
            OVER_MAX_NUDGES = value
            return f"[OVER] max nudges set to {value}."

        if args[0] == "status":
            status = "enabled" if OverService.is_enabled() else "disabled"
            count = OverService.get_retry_count()
            finish = getattr(self.app, "last_finish_reason", "") or "unknown"
            return (
                f"[OVER] protocol: {status}, retries so far: {count}, "
                f"max nudges: {OVER_MAX_NUDGES}, last finish_reason: {finish}"
            )

        return (
            f"Unknown subcommand: {args[0]}. "
            "Use 'on', 'off', 'status', or 'max <n>'."
        )

    def on_user_prompt(self, user_input: str) -> Optional[str]:
        """Append [OVER] instruction to user message when enabled"""
        if not OverService.is_enabled():
            return None
        # Don't append to commands
        if user_input.strip().startswith("/"):
            return None
        # Our own nudge: it already talks about [OVER], so appending the
        # generic instruction only adds noise, and it must not reset the
        # escalation counter (that would restart the ladder at P1 forever).
        if user_input.startswith(NUDGE_OPENER):
            return user_input
        OverService.reset_retry()
        return user_input + OVER_INSTRUCTION

    def on_system_prompt_append(self) -> str:
        """Radio protocol in the real system prompt (chain of command: system > user).

        Complements the per-message reminder: some models ignore system-prompt-only
        instructions, so the reminder stays; system-prompt placement kills the
        'this came from user text, it has no authority' refusal.
        """
        return SYSTEM_PROMPT_SECTION

    def on_before_ai_processing(self):
        """New round: drop the previous round's captured reply."""
        OverService.forget()

    def on_assistant_message_added(self, message: dict):
        """Capture the reply as it is added, before any plugin rewrites history."""
        if not OverService.is_enabled():
            return None
        if isinstance(message, dict) and message.get("role", "assistant") == "assistant":
            OverService.remember(message)
        return None

    def on_after_ai_processing(self, has_tool_calls: bool) -> Optional[str]:
        """Check if AI ended with [OVER]. If not, auto-retry. Strip [OVER] from history."""
        if not OverService.is_enabled():
            return None

        # Don't override if another plugin already set next_prompt
        if self.app.has_next_prompt():
            return None

        # Tool calls in progress = not done yet, don't check. It also counts
        # as progress: the ladder measures CONSECUTIVE misses, so a round in
        # which the AI demonstrably kept working resets it — otherwise the
        # count accumulates across a long working turn and one rare miss ends
        # up escalated to the shouting phase.
        if has_tool_calls:
            OverService.reset_retry()
            OverService.forget()
            return None

        # Preferred source: the reply captured at add time. History can have
        # been rebuilt by compaction since then (the summary reply is turned
        # into a USER message), so a history scan would read a stale message
        # and report a false cut-off.
        last_assistant = OverService.get_last_message()
        content = OverService.get_last_text()

        if last_assistant is None:
            # Fallback: nothing captured this round (empty/edge response) -
            # scan history the old way.
            if not self.app.message_history:
                return None
            for msg in reversed(self.app.message_history.get_messages()):
                if msg.get("role") == "assistant":
                    last_assistant = msg
                    content = _content_str(msg.get("content", ""))
                    break
            if last_assistant is None:
                return None

        # Check if [OVER] appears anywhere in the response. An
        # [OVER:subtag] line is also an intentional stop (OVER 2.0): this
        # plugin only guarantees "did the AI mean to stop?", the handoff
        # plugin decides what the subtag means. Unknown subtag = stop too.
        if has_over_tag(content):
            # Strip tags from the stored message (no-op if compaction
            # already replaced it with copies)
            stripped = strip_over_tags(content)
            try:
                last_assistant["content"] = stripped
            except TypeError:  # pragma: no cover - defensive
                pass
            OverService.forget()
            OverService.reset_retry()
            return None

        # Missing [OVER] - likely cut off, retry up to OVER_MAX_NUDGES times
        OverService.forget()
        OverService.increment_retry()
        count = OverService.get_retry_count()

        if count > OVER_MAX_NUDGES:
            LogUtils.warn(
                f"[over] gave up after {OVER_MAX_NUDGES} nudges — "
                "accepting response (may be truncated)"
            )
            OverService.reset_retry()
            return None

        # finish_reason tells a clean stop ('stop') from a token-budget
        # truncation ('length'). Only logged on a missing tag: a present tag
        # means the model chose to end, so its stop reason says nothing new.
        finish_reason = getattr(self.app, "last_finish_reason", "") or "unknown"
        phase = min(count, len(OVER_NUDGES))
        LogUtils.warn(
            f"[over] Response missing [OVER] tag (retry #{count}/"
            f"{OVER_MAX_NUDGES}, phase P{phase}) finish_reason={finish_reason}"
        )
        return _continue_prompt(count)


def create_plugin(ctx):
    """Over plugin - radio protocol for cut-off detection"""
    cmd = OverCommand(ctx.app)

    # Check env var
    if env_bool("OVER"):
        OverService.set_enabled(True)

    # Register command
    ctx.register_command("/over", lambda args: cmd.handle_over(args))

    # Register hooks
    ctx.register_hook("on_system_prompt_append", cmd.on_system_prompt_append)
    ctx.register_hook("after_user_prompt", cmd.on_user_prompt)
    ctx.register_hook("before_ai_processing", cmd.on_before_ai_processing)
    ctx.register_hook("after_assistant_message_added", cmd.on_assistant_message_added)
    ctx.register_hook("after_ai_processing", cmd.on_after_ai_processing)

    if Config.debug():
        LogUtils.print("[+] Over plugin loaded")
        status = "ON" if OverService.is_enabled() else "off"
        LogUtils.print(f"    - /over command (status: {status})")

    return {}
