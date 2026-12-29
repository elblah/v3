"""
Thinking command implementation
"""

from typing import List, Optional
from .base import BaseCommand, CommandResult
from aicoder.core.config import Config
from aicoder.utils.log import LogUtils
from aicoder.utils.bool_utils import parse_bool, TRUTHY, FALSY


class ThinkingCommand(BaseCommand):
    """Control thinking mode for models that support it"""

    def __init__(self, context):
        super().__init__(context)
        self._name = "thinking"
        self._description = "Control thinking mode (default/on/off)"

    def get_name(self) -> str:
        """Command name"""
        return self._name

    def get_description(self) -> str:
        """Command description"""
        return self._description

    def execute(self, args: List[str] = None) -> CommandResult:
        """Execute thinking command"""
        current_mode = Config.thinking()
        current_effort = Config.reasoning_effort()
        current_clear_thinking = Config.clear_thinking()

        if not args:
            self._show_status(current_mode, current_effort, current_clear_thinking)
            return CommandResult(should_quit=False, run_api_call=False)

        action = args[0].lower()

        if action == "effort":
            if len(args) >= 2:
                self._set_effort(" ".join(args[1:]))
            else:
                self._show_effort(current_effort)
            return CommandResult(should_quit=False, run_api_call=False)

        if action == "clear":
            if len(args) >= 2:
                self._set_clear_thinking(args[1])
            else:
                self._show_clear_thinking(current_clear_thinking)
            return CommandResult(should_quit=False, run_api_call=False)

        if action == "discard":
            self._discard_reasoning()
            return CommandResult(should_quit=False, run_api_call=False)

        if action == "default":
            if current_mode == "default":
                LogUtils.warn("[*] Thinking is already set to default")
            else:
                Config.set_thinking("default")
                LogUtils.success("[*] Thinking set to default")
                LogUtils.info("Model will use its default thinking behavior")
        elif action in TRUTHY:
            if current_mode == "on":
                LogUtils.warn("[*] Thinking is already enabled")
            else:
                Config.set_thinking("on")
                LogUtils.success("[*] Thinking ENABLED")
                LogUtils.info("Sending thinking enabled in API requests")
        elif action in FALSY:
            if current_mode == "off":
                LogUtils.warn("[*] Thinking is already disabled")
            else:
                Config.set_thinking("off")
                LogUtils.warn("[*] Thinking DISABLED")
                LogUtils.info("Sending thinking disabled in API requests")
        elif action == "toggle":
            # Toggle between on and off
            if current_mode == "on":
                Config.set_thinking("off")
                LogUtils.warn("[*] Thinking DISABLED")
                LogUtils.info("Sending thinking disabled in API requests")
            elif current_mode == "off":
                Config.set_thinking("on")
                LogUtils.success("[*] Thinking ENABLED")
                LogUtils.info("Sending thinking enabled in API requests")
            else:
                # If default, turn it on
                Config.set_thinking("on")
                LogUtils.success("[*] Thinking ENABLED")
                LogUtils.info("Sending thinking enabled in API requests")
        else:
            # Bare level: '/thinking high', '/thinking max', '/thinking +'
            if self._is_effort_token(action):
                self._set_effort(action)
            else:
                self._show_help()

        return CommandResult(should_quit=False, run_api_call=False)

    @staticmethod
    def _is_effort_token(word: str) -> bool:
        """True when the word names an effort level, a positional symbol or an alias."""
        if word in ("+", "-", "=", "++", "--"):
            return True
        ladder = Config._effort_ladder()
        if word in ladder:
            return True
        return Config._resolve_effort_alias(word, ladder) is not None

    def _show_status(self, mode: str, effort: Optional[str], clear_thinking: Optional[bool]) -> None:
        """Show current thinking and reasoning effort status"""
        # Show thinking mode
        if mode == "default":
            status = "default (not controlling behavior, using API defaults)"
            status_color = "yellow"
        elif mode == "on":
            status = "on (explicitly enabled)"
            status_color = "green"
        else:
            status = "off (explicitly disabled)"
            status_color = "brightRed"

        LogUtils.print(f"Thinking: {status}", color=status_color, bold=True)

        # Show reasoning effort
        if effort:
            effort_msg = f"Reasoning effort: {effort}"
            ladder = Config._effort_ladder()
            effort_msg += f"  (ladder: {', '.join(ladder)})"
            LogUtils.print(effort_msg, color="green", bold=True)
        elif mode == "on":
            LogUtils.info("Reasoning effort: API default (medium)")

        # Show reasoning strip (clear_thinking)
        if mode == "on":
            if clear_thinking is None:
                LogUtils.success("Reasoning strip: AUTO (preserving across turns - default for coding)")
            elif clear_thinking:
                LogUtils.info("Reasoning strip: ON (stripping reasoning from non-tool-call messages)")
            else:
                LogUtils.success("Reasoning strip: OFF (preserving all reasoning across turns)")

        # Show what will be sent
        if mode == "default":
            LogUtils.info("Model will use its default thinking behavior")
        elif mode == "on":
            extra_body = {"thinking": {"type": "enabled"}}
            if effort:
                effort_field = Config.get_effort_field()
                LogUtils.info(f'Sending top-level: {effort_field}="{effort}"')
            if clear_thinking is not None:
                LogUtils.info(f'With extra_body: {extra_body} (clear_thinking={clear_thinking})')
            else:
                LogUtils.info(f'With extra_body: {extra_body}')
        else:
            LogUtils.info('With extra_body: {"thinking": {"type": "disabled"}}')

        LogUtils.dim("Use: /thinking [default|on|off|<level>] [effort <level>] [clear <true|false>] [discard]")

    def _show_effort(self, effort: Optional[str]) -> None:
        """Show current reasoning effort level"""
        ladder = Config._effort_ladder()
        env_ladder = Config._get_valid_reasoning_efforts()

        if effort:
            LogUtils.print(f"Reasoning effort: {effort}", color="green", bold=True)
        else:
            LogUtils.info("Reasoning effort: not set (API will use default)")

        if env_ladder:
            LogUtils.info(f"Valid effort levels: {', '.join(ladder)}")
        else:
            LogUtils.info(f"Effort levels: {', '.join(ladder)} (built-in default ladder)")

        aliases = "  ".join(
            f"{word} -> {Config._resolve_effort_alias(word, ladder)}"
            for word in ("min", "med", "max")
        )
        LogUtils.dim(f"Positional words: {aliases}")
        LogUtils.dim("Use: /thinking effort <level> or /thinking <level>  (append --force to bypass the ladder)")

    def _report_ladder(self, current_effort: Optional[str]) -> None:
        """Print the active effort ladder with the current level highlighted."""
        ladder = Config._effort_ladder()
        parts = []
        for v in ladder:
            if v == current_effort:
                parts.append(f"{Config.colors['yellow']}{v}{Config.colors['reset']}")
            else:
                parts.append(v)
        LogUtils.print(f"Ladder: {' '.join(parts)}", color=None)
        if Config._get_valid_reasoning_efforts() is None:
            LogUtils.dim("Built-in default ladder - set REASONING_EFFORT_VALID to use the model's own list")

    def _ensure_thinking_on(self) -> None:
        """An effort level is only sent while thinking is on."""
        mode = Config.thinking()
        if mode == "on":
            return
        if mode == "default":
            Config.set_thinking("on")
            LogUtils.info("Thinking ENABLED - reasoning effort is only sent while thinking is on")
        else:
            LogUtils.warn("Thinking is OFF - the effort level is stored but not sent")
            LogUtils.dim("Run /thinking on to send it")

    def _set_effort(self, value: str) -> None:
        """Set reasoning effort level. Trailing --force bypasses the ladder check."""
        force = value.endswith("--force")
        if force:
            value = value[: -len("--force")].rstrip()
        if not value.strip():
            LogUtils.error("[*] Missing effort level. Use: /thinking effort <level> [--force]")
            return
        typed = value.strip().lower()
        try:
            Config.set_reasoning_effort(value, force=force)
            new_effort = Config.reasoning_effort()
            msg = f"[*] Reasoning effort set to: {new_effort}"
            if typed != new_effort and not force and typed not in ("+", "-", "=", "++", "--"):
                msg += f" (from {typed})"
            if force:
                msg += " (forced)"
            LogUtils.success(msg)
            self._report_ladder(new_effort)
            self._ensure_thinking_on()
        except ValueError as e:
            LogUtils.printc(f"[*] {e}", color="red", stderr=True)
            if value.strip() not in ("+", "-", "=", "++", "--"):
                LogUtils.dim("Tip: append --force to set it anyway, e.g. /thinking effort <level> --force")

    def _show_clear_thinking(self, clear_thinking: Optional[bool]) -> None:
        """Show current reasoning strip setting"""
        if clear_thinking is None:
            LogUtils.info("Reasoning strip: AUTO (preserving across turns - default for coding)")
        elif clear_thinking:
            LogUtils.info("Reasoning strip: ON (stripping reasoning from non-tool-call messages)")
        else:
            LogUtils.success("Reasoning strip: OFF (preserving all reasoning across turns)")
        LogUtils.dim("Use: /thinking clear <true|false>")

    def _set_clear_thinking(self, value: str) -> None:
        """Set reasoning strip (true=strip from non-tool-call msgs, false=preserve)"""
        try:
            clear = parse_bool(value)
        except ValueError:
            LogUtils.error("Invalid value. Use: /thinking clear <true|false>")
            return
        Config.set_clear_thinking(clear)
        if clear:
            LogUtils.warn("[*] Reasoning strip enabled")
            LogUtils.info("Reasoning stripped from non-tool-call messages (saves bandwidth)")
        else:
            LogUtils.success("[*] Reasoning strip disabled")
            LogUtils.info("All reasoning preserved across turns (recommended for coding)")

    def _discard_reasoning(self) -> None:
        """Remove every stored reasoning attribute from all history messages.

        Reasoning blobs (text fields, encrypted items/details, thinking
        signatures) are opaque and bound to the model/connection that produced
        them: replaying them after a model switch is rejected by the endpoint.
        Dropping the attributes lets the same session continue on another
        model. History is re-set afterwards so the token cache is refreshed
        and the session file on disk is rewritten from live memory.
        """
        history = self.context.message_history
        if history is None:
            LogUtils.error("[*] No message history available")
            return

        fields = list(Config.get_possible_reasoning_fields())
        explicit_field = Config.get_reasoning_field()
        if explicit_field:
            fields.append(explicit_field)
        # Encrypted reasoning artifacts and signatures are stored under their
        # own keys, not under the provider-agnostic text field list.
        fields.extend(("reasoning_items", "reasoning_details", "thinking_signature"))
        seen = set()
        fields = [f for f in fields if f and not (f in seen or seen.add(f))]

        messages = history.get_messages()
        removed: dict = {}
        touched = 0
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            hit = False
            for field in fields:
                if field in msg:
                    msg.pop(field, None)
                    removed[field] = removed.get(field, 0) + 1
                    hit = True
            if hit:
                touched += 1

        if not removed:
            LogUtils.info("No reasoning attributes found in history")
            return

        history.set_messages(messages)

        parts = ", ".join(f"{name} x{count}" for name, count in sorted(removed.items()))
        LogUtils.success(f"[*] Discarded reasoning from {touched} message(s): {parts}")
        LogUtils.dim("History cleaned - safe to switch this session to another model")

    def _show_help(self) -> None:
        """Show help for thinking command"""
        ladder = Config._effort_ladder()
        env_ladder = Config._get_valid_reasoning_efforts()
        alias_line = "  ".join(
            f"{word} -> {Config._resolve_effort_alias(word, ladder)}"
            for word in ("min", "med", "max")
        )

        help_text = """Usage:
  /thinking [on|off|default]      Set thinking mode
  /thinking <level>               Set reasoning effort level (e.g. /thinking high)
  /thinking effort <level>        Same, explicit form (symbols: + - = ++ --, see below)
  /thinking effort                Show current effort level
  /thinking                       Show current status
  /thinking toggle                Toggle between on/off
  /thinking discard               Strip all reasoning attributes from history (for switching models)

Examples:
  /thinking on                    Enable thinking with preserved reasoning (default for coding)
  /thinking off                   Disable thinking
  /thinking high                  Set reasoning effort to high (enables thinking if untouched)
  /thinking effort high           Same as above
  /thinking effort <level> --force  Store any effort level, bypassing the ladder
  /thinking effort +              Top of the ladder (highest level)
  /thinking effort -              Bottom of the ladder (lowest level)
  /thinking effort =              Middle of the ladder (even-length list: the lower
                                 of the two middles, e.g. medium for low,medium,high,xhigh)
  /thinking effort ++             Step up one level from current
  /thinking effort --             Step down one level from current
  /thinking discard               Remove stored reasoning so another model accepts the history

Environment Variables:
  THINKING=<mode>                  Set default thinking mode (default|on|off)
  REASONING_EFFORT=<level>        Set default reasoning effort
                                 (also accepts the symbols + - =, resolved at launch)
  REASONING_EFFORT_VALID=<vals>   Comma-separated effort ladder for the active model
                                 (pre-set at launch = override; provider plugins
                                 respect a pre-set value).
                                 When unset the built-in ladder is used: %s
  CLEAR_THINKING=<true|false>     Strip reasoning from non-tool-call messages (bandwidth optimization)
""" % ", ".join(ladder)

        help_text += f"\nActive effort ladder: {', '.join(ladder)}"
        help_text += " (from REASONING_EFFORT_VALID)" if env_ladder else " (built-in default)"
        help_text += f"\nPositional words: {alias_line}\n"

        LogUtils.print(help_text)
