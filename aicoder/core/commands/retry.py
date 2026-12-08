"""
Retry command implementation - minimalist approach

Includes `/retry at HH:MM`: a plain one-shot scheduler that sleeps until a
local wall-clock time and then retries the last request. Nothing more - it has
no relationship with peak pricing or the /peak-wait gate.
"""

import sys
import time
from datetime import datetime, timedelta
from typing import List
from .base import BaseCommand, CommandResult
from aicoder.core.config import Config
from aicoder.utils.log import LogUtils


def _fmt_dur(secs: float) -> str:
    """Seconds -> HH:MM:SS (days prefixed when longer than a day)."""
    secs = int(max(0, secs))
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, seconds = divmod(rem, 60)
    text = f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{days}d {text}" if days else text


def _countdown(target_epoch: float, label: str) -> None:
    """Block until target_epoch, ticking once per second on a tty."""
    if sys.stdout.isatty():
        while True:
            rem = target_epoch - time.time()
            if rem <= 0:
                break
            sys.stdout.write(f"\r\033[2K[retry] {_fmt_dur(rem)} until {label} "
                             "- ^C cancels")
            sys.stdout.flush()
            time.sleep(min(1.0, rem))
        sys.stdout.write("\r\033[2K")
        sys.stdout.flush()
        return
    rem = target_epoch - time.time()
    print(f"[retry] waiting {_fmt_dur(rem)} until {label} - ^C cancels")
    while True:
        rem = target_epoch - time.time()
        if rem <= 0:
            return
        time.sleep(min(30.0, rem))


class RetryCommand(BaseCommand):
    """Retry the last message or configure retry limit"""

    def __init__(self, context):
        super().__init__(context)
        self._name = "retry"
        self._description = "Retry the last message or configure retry limit"

    def get_name(self) -> str:
        """Command name"""
        return self._name

    def get_description(self) -> str:
        """Command description"""
        return self._description

    def get_aliases(self) -> List[str]:
        return ["r"]

    def execute(self, args: List[str] = None) -> CommandResult:
        """Execute retry command"""
        if args is None:
            args = []

        # Handle /retry help
        if len(args) >= 1 and args[0].lower() == "help":
            self.show_help()
            return CommandResult(should_quit=False, run_api_call=False)

        # Handle /retry at HH:MM
        if len(args) >= 1 and args[0].lower() == "at":
            if len(args) >= 2:
                return self.handle_at(args[1])
            LogUtils.error("[*] Usage: /retry at HH:MM (local time)")
            return CommandResult(should_quit=False, run_api_call=False)

        # Handle /retry limit [n]
        if len(args) >= 1 and args[0].lower() == "limit":
            if len(args) >= 2:
                self.handle_limit(args[1])
            else:
                self.show_current_limit()
            return CommandResult(should_quit=False, run_api_call=False)

        # Handle /retry max_backoff [n]
        if len(args) >= 1 and args[0].lower() == "max_backoff":
            if len(args) >= 2:
                self.handle_max_backoff(args[1])
            else:
                self.show_current_max_backoff()
            return CommandResult(should_quit=False, run_api_call=False)

        # Default: retry last request
        messages = self.context.message_history.get_messages()
        has_user_message = any(msg.get("role") == "user" for msg in messages)

        if not has_user_message:
            LogUtils.error("[*] Cannot retry: No user messages found")
            return CommandResult(should_quit=False, run_api_call=False)

        LogUtils.print("[*] Retrying last request...")
        return CommandResult(should_quit=False, run_api_call=True)

    def handle_limit(self, value: str) -> None:
        """Handle /retry limit <n> command"""
        try:
            num_value = int(value)
            if num_value < 0:
                LogUtils.error("[*] Invalid number. Use: /retry limit <number> (0 = unlimited)")
                return

            Config.set_runtime_max_retries(num_value)
            display = "UNLIMITED" if num_value == 0 else str(num_value)
            LogUtils.print(f"[*] Max retries set to: {display}")
        except ValueError:
            LogUtils.error("[*] Invalid number. Use: /retry limit <number> (0 = unlimited)")

    def show_current_limit(self) -> None:
        """Show current retry limit"""
        current = Config.effective_max_retries()
        display = "UNLIMITED" if current == 0 else str(current)
        LogUtils.print(f"[*] Current retry limit: {display}")

    def handle_max_backoff(self, value: str) -> None:
        """Handle /retry max_backoff <n> command"""
        try:
            num_value = int(value)
            if num_value < 1:
                LogUtils.error("[*] Invalid number. Use: /retry max_backoff <seconds> (minimum: 1)")
                return

            Config.set_runtime_max_backoff(num_value)
            LogUtils.print(f"[*] Max backoff set to: {num_value}s")
        except ValueError:
            LogUtils.error("[*] Invalid number. Use: /retry max_backoff <seconds> (minimum: 1)")

    def show_current_max_backoff(self) -> None:
        """Show current max backoff"""
        current = Config.effective_max_backoff()
        LogUtils.print(f"[*] Current max backoff: {current}s")

    def handle_at(self, value: str) -> CommandResult:
        """Handle /retry at HH:MM — sleep until that local wall time, then retry.

        Self-contained scheduler: no plugins, no hooks, no shared state with
        the peak-wait gate (peak-wait is a pricing feature, this is not).
        """
        try:
            hour_s, minute_s = value.split(":")
            hour, minute = int(hour_s), int(minute_s)
            if not (0 <= hour <= 23 and 0 <= minute <= 59):
                raise ValueError
        except (AttributeError, TypeError, ValueError):
            LogUtils.error("[*] Invalid time. Use: /retry at HH:MM (local time)")
            return CommandResult(should_quit=False, run_api_call=False)

        now = datetime.now()
        target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)

        label = target.strftime("%H:%M") + (target.strftime(" %Z").rstrip()
                                            if target.strftime("%Z") else "")
        if target.date() != now.date():
            label += " (tomorrow)"
        try:
            _countdown(target.timestamp(), label)
        except KeyboardInterrupt:
            print("\r\033[2K[retry] cancelled - not retrying")
            return CommandResult(should_quit=False, run_api_call=False)
        LogUtils.print(f"[retry] {label} reached - retrying last request")
        return CommandResult(should_quit=False, run_api_call=True)

    def show_help(self) -> None:
        """Show retry command help"""
        current_limit = Config.effective_max_retries()
        current_backoff = Config.effective_max_backoff()
        limit_display = "UNLIMITED" if current_limit == 0 else str(current_limit)
        
        help_text = f"""Usage:
  /retry              Retry the last message
  /retry at HH:MM     Defer the retry until that local time (^C cancels)
  /retry limit        Show current retry limit
  /retry limit <n>    Set retry limit (0 = unlimited)
  /retry max_backoff        Show current max backoff
  /retry max_backoff <n>    Set max backoff in seconds
  /retry help         Show this help message

Current Settings:
  Max retries: {limit_display}
  Max backoff: {current_backoff}s

Examples:
  /retry              Retry last message
  /retry limit        Show current limit
  /retry limit 3      Set max retries to 3
  /retry limit 0      Unlimited retries
  /retry max_backoff  Show current max backoff
  /retry max_backoff 120 Set max backoff to 120s

The retry limit controls how many times AI Coder will retry failed API calls.
Exponential backoff is used: 2s, 4s, 8s, 16s, 32s, max_backoff between retries.

Environment Variables:
  MAX_RETRIES=<n>         Set default retry limit (default: 10)
  MAX_BACKOFF_SECONDS=<n> Set default max backoff in seconds (default: 64)"""
        LogUtils.print(help_text)
