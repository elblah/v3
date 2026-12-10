"""
Over Plugin - Radio protocol: detect cut-off AI responses via [OVER] tag

Why this exists: AI sometimes stops mid-work and silently hands the prompt
back to the user. [OVER] is the radio hand-back signal — the AI only emits
it when its turn is genuinely complete. Missing tag = assumed cut-off =
auto-continue ("like radio: no OVER means transmission dropped, keep listening").

When enabled, appends a system-reminder to every user message telling the AI
to end with [OVER]. After AI responds, checks for [OVER]. If missing (cut-off),
auto-retries with "continue" prompt (like empty_retry pattern).

Usage:
  /over on      Enable [OVER] protocol
  /over off     Disable [OVER] protocol
  /over status  Show current state
"""

import os
from typing import Optional

from aicoder.utils.log import LogUtils
from aicoder.utils.bool_utils import env_bool, TRUTHY, FALSY
from aicoder.core.config import Config


OVER_TAG = "[OVER]"
OVER_MAX_NUDGES = int(os.environ.get("OVER_MAX_NUDGES", "3"))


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


def _continue_prompt(retry_count: int) -> str:
    """User-voice retry demand, escalating on repeat non-compliance.

    Reminder-voice nudges are ignored by some models (see cache_compact);
    plain user text with an escalating DEMAND head is the voice that gets
    obeyed. Escalation sits after the fixed prefix so the on_user_prompt
    retry-reset guard (startswith on the prefix) keeps matching every variant.
    """
    if retry_count <= 1:
        return CONTINUE_PROMPT
    demand = (
        f"\n\n(Reminder #{retry_count}: still no [OVER]. Either you were not "
        "done — then keep working — or you were done and forgot the STOP "
        "signal — then your reply must contain [OVER].)"
    )
    return CONTINUE_PROMPT_PREFIX + demand + CONTINUE_PROMPT_CASES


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
        args = args_str.strip().lower().split()

        if not args or args[0] == "help":
            status = "enabled" if OverService.is_enabled() else "disabled"
            count = OverService.get_retry_count()
            return (
                f"[OVER] protocol: {status}, retries: {count}\n\n"
                "Why: prevents the AI silently stopping mid-work. The AI must end\n"
                "every response with [OVER] (turn complete). Missing tag = assumed\n"
                "cut-off = auto-continue.\n\n"
                "Commands: /over 1|true|on | /over 0|false|off | /over status"
            )

        if args[0] in TRUTHY:
            OverService.set_enabled(True)
            return "[OVER] protocol enabled. AI will be instructed to end responses with [OVER]."

        if args[0] in FALSY:
            OverService.set_enabled(False)
            return "[OVER] protocol disabled."

        if args[0] == "status":
            status = "enabled" if OverService.is_enabled() else "disabled"
            count = OverService.get_retry_count()
            finish = getattr(self.app, "last_finish_reason", "") or "unknown"
            return (
                f"[OVER] protocol: {status}, retries so far: {count}, "
                f"last finish_reason: {finish}"
            )

        return f"Unknown subcommand: {args[0]}. Use 'on', 'off', or 'status'."

    def on_user_prompt(self, user_input: str) -> Optional[str]:
        """Append [OVER] instruction to user message when enabled"""
        if not OverService.is_enabled():
            return None
        # Don't append to commands
        if user_input.strip().startswith("/"):
            return None
        # Reset nudge cap on real user prompts; own injected retry must not reset it
        if not user_input.startswith(CONTINUE_PROMPT_PREFIX):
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

        # Tool calls in progress = not done yet, don't check
        if has_tool_calls:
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

        # Check if [OVER] appears anywhere in the response
        if OVER_TAG in content:
            # Strip [OVER] from the stored message (no-op if compaction
            # already replaced it with copies)
            stripped = content.replace(OVER_TAG, "").rstrip()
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
        LogUtils.warn(
            f"[over] Response missing [OVER] tag (retry #{count}) "
            f"finish_reason={finish_reason}"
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
