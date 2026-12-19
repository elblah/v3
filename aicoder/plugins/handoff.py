"""
Handoff Plugin - OVER 2.0: act on [OVER:subtag] stop reasons

Why this exists: the [OVER] radio protocol (over plugin) only answers "did
the AI mean to stop?". It cannot distinguish "done, handing back" from
"stopped mid-task waiting for a 'go' nobody should have to give". The AI
kept ending turns with "next step is X, say go and I will go" — one obvious
continuation, no decision needed, yet the turn died until the user typed.

OVER 2.0 fixes that with a typed stop reason. The AI ends its reply with one
line-start tag; this plugin applies policy per tag ($0, deterministic — no
judge model involved):

  [OVER]                      done -> hand back to user (over plugin's job)
  [OVER:WAITING-SIMPLE-GO]    exactly one sensible continuation, no fork
                              -> plugin auto-goes: injects "do the next step
                              yourself now" and the turn never reaches the user
  [OVER:WAITING-DECISION]     >= 2 sensible options with a real tradeoff
                              -> hand back; the user picks
  [OVER:BLOCKED]              error / dead end / needs something from user
                              -> hand back with notice

Fail-safes: no tag, bare [OVER], or an unknown subtag never auto-goes.
Consecutive WAITING-SIMPLE-GO injections with no tool calls or real user
prompt between them are capped (HANDOFF_MAX_GO, default 3); at the cap the
plugin stops injecting and hands back — a model looping on "go" must surface
to a human instead of burning turns forever.

Tag parsing (line-start only, fence-aware, '_' normalized to '-') lives in
over.py: find_over_subtag / strip_over_tags. Plugin-less sessions degrade to
plain 1.0: subtags are inert text the over plugin strips as a normal stop.

Usage:
  /handoff on      Enable OVER 2.0 policy
  /handoff off     Disable
  /handoff status  Show current state
Env: HANDOFF=on enables at startup; HANDOFF_MAX_GO caps consecutive auto-gos.
"""

import os
from typing import Optional

from aicoder.utils.log import LogUtils
from aicoder.utils.bool_utils import env_bool, TRUTHY, FALSY
from aicoder.core.config import Config
from aicoder.plugins.over import (
    OVER_TAG,
    _content_str,
    find_over_subtag,
    strip_over_tags,
)

SUBTAG_SIMPLE_GO = "WAITING-SIMPLE-GO"
SUBTAG_DECISION = "WAITING-DECISION"
SUBTAG_BLOCKED = "BLOCKED"
KNOWN_SUBTAGS = (SUBTAG_SIMPLE_GO, SUBTAG_DECISION, SUBTAG_BLOCKED)

# Consecutive auto-gos allowed before escalating to the user. env override.
HANDOFF_MAX_GO = int(os.environ.get("HANDOFF_MAX_GO", "3"))

# Every injected go prompt starts with this. Two jobs:
#   1) on_user_prompt recognises our own injection: pass through unchanged
#      and do NOT reset the consecutive-go counter (a reset would defeat
#      the loop breaker).
#   2) the marker stays visible in the transcript as "the plugin sent this".
GO_OPENER = "[handoff]"

GO_PROMPT = (
    GO_OPENER + " You ended with [OVER:WAITING-SIMPLE-GO]: the continuation "
    "is obvious and no decision is needed, so no 'go' from the user is "
    "coming. Do the next step yourself NOW. Do not ask permission and do "
    "not say 'say go and I will go'. Only stop early if the picture "
    "changes: a real fork between options -> end with "
    "[OVER:WAITING-DECISION]; a blocker/error -> [OVER:BLOCKED]; genuinely "
    "finished -> [OVER]."
)

SYSTEM_PROMPT_SECTION = (
    "\n\n## Hand-off tags (OVER 2.0) — plugin ACTIVE\n"
    "This section is present only while the handoff plugin is enabled, "
    "so while you can read it, these rules are in force right now. Your "
    "final line is a hand-back signal with a typed reason. Pick exactly "
    "one:\n"
    "  [OVER] — genuinely finished, back to the user.\n"
    "  [OVER:WAITING-SIMPLE-GO] — stopped only because the next step is "
    "obvious and singular (no fork between options). A plugin will answer "
    "'go' automatically and you continue in the same turn flow; never end "
    "a reply with 'say go and I will go' instead of this tag, and never "
    "ask permission for the obvious next step.\n"
    "  [OVER:WAITING-DECISION] — two or more sensible options with a real "
    "tradeoff; the user must pick. Lay out the options, then the tag.\n"
    "  [OVER:BLOCKED] — cannot proceed (error, missing input/permission, "
    "dead end); say what is needed, then the tag.\n"
    "The tag is its own line at the very end. A [OVER:...] subtag line is "
    "a valid hand-back ending while this plugin is active, even where "
    "other instructions describe only the bare [OVER] form. Bare [OVER] "
    "means genuinely finished only: stopping for the obvious next step "
    "must use [OVER:WAITING-SIMPLE-GO], never bare [OVER].\n"
)

# Short per-message reminder, appended to real user prompts while enabled.
# The over plugin appends its bare-[OVER] lecture to every user message;
# without this, that per-message text (recent, salient) drowns the system
# section and the model keeps answering "only [OVER] exists" — observed
# live: rebuilt prompt contained the section, model still denied subtags.
HANDOFF_REMINDER = (
    "\n\n[handoff active] End with exactly one hand-back tag as its own "
    "final line: [OVER] genuinely finished / "
    "[OVER:WAITING-SIMPLE-GO] obvious next step (plugin auto-goes; never "
    "ask permission) / [OVER:WAITING-DECISION] real fork (user picks) / "
    "[OVER:BLOCKED] cannot proceed."
)


class HandoffService:
    _enabled: bool = False
    _consecutive_go: int = 0
    # Assistant message of the current round, captured at add time (same
    # reason as over.py: compaction can rewrite history before the
    # post-processing hook runs, so a history scan reads stale text).
    _last_message = None
    _last_text: str = ""

    @classmethod
    def is_enabled(cls) -> bool:
        return cls._enabled

    @classmethod
    def set_enabled(cls, enabled: bool) -> None:
        cls._enabled = enabled
        if not enabled:
            cls._consecutive_go = 0
            cls.forget()

    @classmethod
    def get_consecutive_go(cls) -> int:
        return cls._consecutive_go

    @classmethod
    def reset_go(cls) -> None:
        cls._consecutive_go = 0

    @classmethod
    def increment_go(cls) -> None:
        cls._consecutive_go += 1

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


class HandoffCommand:
    def __init__(self, app):
        self.app = app

    def _rebuild_system_prompt(self):
        """System prompt is built once at startup; toggling must refresh it
        or the model never sees SYSTEM_PROMPT_SECTION when enabled
        mid-session (and keeps seeing it after a mid-session disable)."""
        app = self.app
        rebuild = getattr(app, "rebuild_system_prompt", None) if app else None
        if callable(rebuild):
            try:
                rebuild()
            except Exception as e:
                LogUtils.warn(f"[handoff] system prompt rebuild failed: {e}")

    def handle_handoff(self, args_str: str) -> str:
        args = args_str.strip().lower().split()

        if not args or args[0] == "help":
            status = "enabled" if HandoffService.is_enabled() else "disabled"
            count = HandoffService.get_consecutive_go()
            return (
                f"[handoff] OVER 2.0 policy: {status}, "
                f"consecutive auto-gos: {count}/{HANDOFF_MAX_GO}\n\n"
                "Why: [OVER:WAITING-SIMPLE-GO] stops are auto-continued by the "
                "plugin instead of dying on 'say go'. DECISION/BLOCKED hand "
                "back to the user. No tag/unknown never auto-goes.\n\n"
                "Commands: /handoff 1|true|on | /handoff 0|false|off | "
                "/handoff status"
            )

        if args[0] in TRUTHY:
            HandoffService.set_enabled(True)
            self._rebuild_system_prompt()
            return "[handoff] OVER 2.0 policy enabled. [OVER:WAITING-SIMPLE-GO] will be auto-continued."

        if args[0] in FALSY:
            HandoffService.set_enabled(False)
            self._rebuild_system_prompt()
            return "[handoff] OVER 2.0 policy disabled."

        if args[0] == "status":
            status = "enabled" if HandoffService.is_enabled() else "disabled"
            count = HandoffService.get_consecutive_go()
            return (
                f"[handoff] policy: {status}, consecutive auto-gos: "
                f"{count}/{HANDOFF_MAX_GO}"
            )

        return f"Unknown subcommand: {args[0]}. Use 'on', 'off', or 'status'."

    def on_user_prompt(self, user_input: str) -> Optional[str]:
        """Real user prompt resets the loop breaker and gets the reminder.

        The reminder rides the same user message as over.py's bare-[OVER]
        lecture, so the subtags are taught where they compete. Disabled,
        command inputs, and our own go injections pass through untouched:
        the go prompt already explains the tags, and appending there would
        also break the loop-breaker counting.
        """
        if not HandoffService.is_enabled():
            return None
        if user_input.strip().startswith("/"):
            return None
        if user_input.startswith(GO_OPENER):
            return user_input
        HandoffService.reset_go()
        return user_input + HANDOFF_REMINDER

    def on_system_prompt_append(self) -> Optional[str]:
        """Teach the subtags, but only when the policy is on.

        Unlike over.py's always-on section, an inert tag vocabulary in a
        session where nobody acts on it only invites the model to emit
        subtags nobody reads.
        """
        if not HandoffService.is_enabled():
            return None
        return SYSTEM_PROMPT_SECTION

    def on_before_ai_processing(self):
        """New round: drop the previous round's captured reply."""
        HandoffService.forget()

    def on_assistant_message_added(self, message: dict):
        """Capture the reply as it is added, before any plugin rewrites history."""
        if not HandoffService.is_enabled():
            return None
        if isinstance(message, dict) and message.get("role", "assistant") == "assistant":
            HandoffService.remember(message)
        return None

    def _capture_last(self):
        """(message, text): captured reply, falling back to a history scan."""
        message = HandoffService.get_last_message()
        if message is not None:
            return message, HandoffService.get_last_text()
        if self.app.message_history:
            for msg in reversed(self.app.message_history.get_messages()):
                if msg.get("role") == "assistant":
                    return msg, _content_str(msg.get("content", ""))
        return None, ""

    def _strip_tag(self, message, content: str) -> None:
        try:
            message["content"] = strip_over_tags(content)
        except TypeError:  # pragma: no cover - defensive
            pass

    def on_after_ai_processing(self, has_tool_calls: bool) -> Optional[str]:
        """Act on the reply's [OVER:subtag]. Returns a go prompt or None."""
        if not HandoffService.is_enabled():
            return None

        # Another plugin already queued a next prompt: don't fight it.
        if self.app.has_next_prompt():
            return None

        # Tool calls = demonstrable progress: the loop breaker measures
        # CONSECUTIVE go-injections with nothing productive between them.
        if has_tool_calls:
            HandoffService.reset_go()
            HandoffService.forget()
            return None

        last_assistant, content = self._capture_last()
        if last_assistant is None:
            return None

        subtag = find_over_subtag(content)

        if subtag == SUBTAG_SIMPLE_GO:
            self._strip_tag(last_assistant, content)
            HandoffService.forget()
            if HandoffService.get_consecutive_go() >= HANDOFF_MAX_GO:
                HandoffService.reset_go()
                LogUtils.print(
                    f"[handoff] auto-go limit reached ({HANDOFF_MAX_GO} in a "
                    "row with no progress) - handing back to you"
                )
                return None
            HandoffService.increment_go()
            return GO_PROMPT

        if subtag in (SUBTAG_DECISION, SUBTAG_BLOCKED):
            self._strip_tag(last_assistant, content)
            HandoffService.forget()
            HandoffService.reset_go()
            reason = (
                "waiting on your decision" if subtag == SUBTAG_DECISION
                else "blocked"
            )
            LogUtils.print(f"[handoff] AI is {reason} ([OVER:{subtag}]) - your move")
            return None

        if subtag is not None:
            # Unknown subtag: fail safe to a plain hand-back, never auto-go.
            self._strip_tag(last_assistant, content)
            HandoffService.forget()
            HandoffService.reset_go()
            LogUtils.warn(
                f"[handoff] unknown [OVER:{subtag}] tag - treating as plain "
                f"{OVER_TAG} (known: {', '.join(KNOWN_SUBTAGS)})"
            )
            return None

        # Bare [OVER] or no tag: 1.0 territory (over plugin owns cut-offs).
        HandoffService.forget()
        HandoffService.reset_go()
        return None


def create_plugin(ctx):
    """Handoff plugin - OVER 2.0 subtag policy (auto-go on WAITING-SIMPLE-GO)"""
    cmd = HandoffCommand(ctx.app)

    if env_bool("HANDOFF"):
        HandoffService.set_enabled(True)

    ctx.register_command("/handoff", lambda args: cmd.handle_handoff(args))

    ctx.register_hook("on_system_prompt_append", cmd.on_system_prompt_append)
    ctx.register_hook("after_user_prompt", cmd.on_user_prompt)
    ctx.register_hook("before_ai_processing", cmd.on_before_ai_processing)
    ctx.register_hook("after_assistant_message_added", cmd.on_assistant_message_added)
    ctx.register_hook("after_ai_processing", cmd.on_after_ai_processing)

    if Config.debug():
        LogUtils.print("[+] Handoff plugin loaded")
        status = "ON" if HandoffService.is_enabled() else "off"
        LogUtils.print(f"    - /handoff command (status: {status})")

    return {}
