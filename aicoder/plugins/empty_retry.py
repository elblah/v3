"""
Empty Retry Plugin - Detects empty AI responses and retries with delay

When AI returns empty message (no content, no tool calls), automatically
retries with a nudge after a 10-second delay. Retries are bounded:
after AICODER_EMPTY_RETRY_MAX (default 5) consecutive empty replies the
plugin gives up and returns control to the user (0 = unlimited).
"""

import os
import time
from typing import Optional

from aicoder.utils.log import LogUtils
from aicoder.utils.bool_utils import TRUTHY, FALSY
from aicoder.core.config import Config


class EmptyRetryService:
    """Service for empty message retry logic"""

    _enabled: bool = True
    _delay_seconds: int = 10
    _retry_count: int = 0
    # Max automatic retries for consecutive empty replies (0 = unlimited).
    _max_retries: int = 5

    # Message priority: custom > env > default
    _custom_message: Optional[str] = None
    _env_message: Optional[str] = None
    _default_message: str = (
        "Your previous response was empty. This is unusual. Before continuing, reflect: "
        "Are you overthinking, rate-limited, context-overflowed, output-timing-out, or writing too much? "
        "If context is long, summarize first. If planning too much, act immediately on one small step. "
        "If your response was getting long, split it into shorter pieces. "
        "Break into simpler pieces if needed. Keep the session goal in mind. "
        "Output even a small action now, then continue step by step until the goal is achieved."
    )

    @classmethod
    def is_enabled(cls) -> bool:
        return cls._enabled

    @classmethod
    def set_enabled(cls, enabled: bool) -> None:
        cls._enabled = enabled
        if not enabled:
            cls._retry_count = 0

    @classmethod
    def get_delay(cls) -> int:
        return cls._delay_seconds

    @classmethod
    def set_delay(cls, seconds: int) -> None:
        cls._delay_seconds = max(1, seconds)

    @classmethod
    def get_retry_count(cls) -> int:
        return cls._retry_count

    @classmethod
    def increment_retry(cls) -> int:
        cls._retry_count += 1
        return cls._retry_count

    @classmethod
    def get_max_retries(cls) -> int:
        return cls._max_retries

    @classmethod
    def set_max_retries(cls, max_retries: int) -> None:
        cls._max_retries = max(0, max_retries)

    @classmethod
    def reset_retry(cls) -> None:
        cls._retry_count = 0

    @classmethod
    def set_env_message(cls, message: str) -> None:
        """Set message from env var (called once at plugin load)"""
        cls._env_message = message

    @classmethod
    def set_custom_message(cls, message: Optional[str]) -> None:
        """Set custom message via command (overrides env and default)"""
        cls._custom_message = message

    @classmethod
    def get_message(cls) -> str:
        """Get effective message based on priority: custom > env > default"""
        if cls._custom_message is not None:
            return cls._custom_message
        if cls._env_message is not None:
            return cls._env_message
        return cls._default_message

    @classmethod
    def get_message_source(cls) -> str:
        """Get source of current effective message"""
        if cls._custom_message is not None:
            return "user override"
        if cls._env_message is not None:
            return "env var (AICODER_EMPTY_RETRY_MESSAGE)"
        return "default"


class EmptyRetryCommand:
    """Command handler for empty retry plugin"""

    def __init__(self, ctx):
        self.ctx = ctx
        self.app = ctx.app

    def show_help(self) -> str:
        return """
Empty Retry Plugin - Auto-retry on empty AI responses

Usage:
  /r                    Trigger retry manually (same as empty detection)
  /empty-retry on       Enable auto-retry
  /empty-retry off      Disable auto-retry
  /empty-retry delay N  Set delay in seconds (default: 10)
  /empty-retry max N    Max consecutive automatic retries (default: 5, 0 = unlimited)
  /empty-retry status   Show current settings
  /empty-retry message              Show current retry message
  /empty-retry message "text..."    Set custom retry message
  /empty-retry message --clear      Clear custom message (use env or default)

How it works:
  When AI returns empty response (no text, no tool calls), the plugin
  automatically waits 10 seconds and retries with a nudge message.
  After the max number of consecutive empty replies (default 5) it gives
  up and returns control to you — use /r to retry manually. A successful
  reply resets the counter.
"""

    def handle_r(self, args_str: str) -> str:
        """Handle /r command - manual retry"""
        EmptyRetryService.increment_retry()
        delay = EmptyRetryService.get_delay()

        LogUtils.warn(f"[EMPTY-RETRY] Manual retry triggered... retrying in {delay}s")
        time.sleep(delay)

        return EmptyRetryService.get_message()

    def handle_empty_retry(self, args_str: str) -> str:
        """Handle /empty-retry command"""
        args = args_str.strip().lower().split()

        if not args or args[0] == "help":
            return self.show_help()

        if args[0] in TRUTHY:
            EmptyRetryService.set_enabled(True)
            return "Empty retry enabled."

        if args[0] in FALSY:
            EmptyRetryService.set_enabled(False)
            return "Empty retry disabled."

        if args[0] == "status":
            status = "enabled" if EmptyRetryService.is_enabled() else "disabled"
            delay = EmptyRetryService.get_delay()
            count = EmptyRetryService.get_retry_count()
            max_retries = EmptyRetryService.get_max_retries()
            return f"Empty retry: {status}, delay: {delay}s, max: {max_retries}, retries so far: {count}"

        if args[0] == "max":
            if len(args) < 2:
                return f"Empty retry max: {EmptyRetryService.get_max_retries()} (0 = unlimited)"
            try:
                max_retries = int(args[1])
                EmptyRetryService.set_max_retries(max_retries)
                return f"Empty retry max set to {EmptyRetryService.get_max_retries()} (0 = unlimited)."
            except ValueError:
                return f"Error: Invalid max value '{args[1]}'"

        if args[0] == "delay" and len(args) >= 2:
            try:
                seconds = int(args[1])
                EmptyRetryService.set_delay(seconds)
                return f"Empty retry delay set to {seconds} seconds."
            except ValueError:
                return f"Error: Invalid delay value '{args[1]}'"

        if args[0] == "message":
            # Re-parse with original case for message text
            full_args = args_str.strip()
            # Find where "message" ends and get the rest
            msg_start = full_args.lower().find("message") + 7
            message_text = full_args[msg_start:].strip()

            if not message_text:
                # Show current message
                msg = EmptyRetryService.get_message()
                source = EmptyRetryService.get_message_source()
                return f"Current message: \"{msg}\"\nSource: {source}"

            if message_text == "--clear":
                EmptyRetryService.set_custom_message(None)
                source = EmptyRetryService.get_message_source()
                return f"Custom message cleared. Using: {source}"

            # Set custom message
            EmptyRetryService.set_custom_message(message_text)
            return f"Retry message set to: \"{message_text}\""

        return f"Unknown command: {args[0]}. Use 'on', 'off', 'delay N', 'max N', 'message', or 'status'."

    def handle_hook(self, has_tool_calls: bool) -> Optional[str]:
        """Called after_ai_processing for valid responses."""
        if not EmptyRetryService.is_enabled():
            return None
        EmptyRetryService.reset_retry()
        self.ctx.app.session_manager._retry_empty_content = False
        return None

    def handle_empty(self, **kwargs) -> Optional[str]:
        """Called on_empty_ai_response — handle retry for truly empty responses."""
        if not EmptyRetryService.is_enabled():
            return None

        # Don't override if another plugin already set next_prompt
        if self.app.has_next_prompt():
            return None

        count = EmptyRetryService.increment_retry()
        # Inform other plugins about the empty reply (with reasoning fields so
        # e.g. compaction plugins can recognize a summary tag that only made
        # it into the hidden reasoning). A truthy return means a plugin took
        # over the retry decision — retry directly without adding the nudge.
        hook_results = self.ctx.app.plugin_system.call_hooks(
            "on_empty_assistant_message",
            reasoning_content=kwargs.get("reasoning_content"),
            reasoning_field=kwargs.get("reasoning_field"),
            thinking_signature=kwargs.get("thinking_signature"),
        )
        taken_over = bool(hook_results) and any(hook_results)

        # Bounded retries: a model stuck returning empty replies (e.g.
        # reasoning-only at minimal effort) must not loop forever burning
        # requests. Hooks above already fired, so a compaction plugin could
        # still promote a hidden summary into history; we just stop the
        # automatic retry chain and hand control back to the user.
        max_retries = EmptyRetryService.get_max_retries()
        if max_retries > 0 and count > max_retries:
            LogUtils.error(
                f"[EMPTY-RETRY] Giving up after {max_retries} automatic retries "
                f"({count} empty replies in a row). Use /r to retry manually."
            )
            EmptyRetryService.reset_retry()
            self.ctx.app.session_manager._retry_empty_content = False
            return None  # No nudge, no flag: turn ends, prompt returns to user

        retry_msg = EmptyRetryService.get_message()
        delay = EmptyRetryService.get_delay()

        # Dedup: if last user msg already has nudge, retry without adding another
        messages = self.ctx.app.message_history.messages
        if messages:
            last_msg = messages[-1]
            if last_msg.get("role") == "user" and retry_msg in last_msg.get("content", ""):
                LogUtils.warn(
                    f"[EMPTY-RETRY] Empty again (retry #{count}), "
                    f"last msg already nudged — retrying directly"
                )
                self.ctx.app.session_manager._retry_empty_content = True
                time.sleep(delay)
                return None  # Signal: no history add, flag triggers direct retry

        if taken_over:
            LogUtils.warn(
                f"[EMPTY-RETRY] Empty again (retry #{count}), "
                f"another plugin took over — retrying directly, no nudge"
            )
            self.ctx.app.session_manager._retry_empty_content = True
            time.sleep(delay)
            return None  # Signal: no history add, flag triggers direct retry

        LogUtils.warn(f"[EMPTY-RETRY] Empty message detected (retry #{count})... retrying in {delay}s")
        time.sleep(delay)
        return retry_msg


def create_plugin(ctx):
    """Empty retry plugin"""
    cmd = EmptyRetryCommand(ctx)

    # Check env vars once at load time
    env_msg = os.environ.get("AICODER_EMPTY_RETRY_MESSAGE")
    if env_msg:
        EmptyRetryService.set_env_message(env_msg)
        if Config.debug():
            LogUtils.print(f"    - Env var message loaded: \"{env_msg}\"")

    env_delay = os.environ.get("AICODER_EMPTY_RETRY_DELAY")
    if env_delay:
        try:
            EmptyRetryService.set_delay(int(env_delay))
            if Config.debug():
                LogUtils.print(f"    - Env var delay loaded: {env_delay}s")
        except ValueError:
            if Config.debug():
                LogUtils.print(f"    - Invalid AICODER_EMPTY_RETRY_DELAY: '{env_delay}'")

    env_max = os.environ.get("AICODER_EMPTY_RETRY_MAX")
    if env_max:
        try:
            EmptyRetryService.set_max_retries(int(env_max))
            if Config.debug():
                LogUtils.print(f"    - Env var max retries loaded: {env_max}")
        except ValueError:
            if Config.debug():
                LogUtils.print(f"    - Invalid AICODER_EMPTY_RETRY_MAX: '{env_max}'")

    # Register commands
    ctx.register_command("/r", lambda args: cmd.handle_r(args))
    ctx.register_command("/empty-retry", lambda args: cmd.handle_empty_retry(args))

    # Register hooks
    ctx.register_hook("after_ai_processing", cmd.handle_hook)
    ctx.register_hook("on_empty_ai_response", cmd.handle_empty)

    if Config.debug():
        LogUtils.print("[+] Empty retry plugin loaded")
        LogUtils.print("    - /r command (manual retry)")
        LogUtils.print("    - /empty-retry command (settings)")
        LogUtils.print("    - /empty-retry message (custom message)")

    return {}
