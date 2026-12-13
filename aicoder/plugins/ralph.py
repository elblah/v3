"""
Ralph Plugin - Self-referential AI loops for iterative development

Simple loop where the same prompt is fed repeatedly until completion.
The AI sees its previous work in files and git history, allowing self-correction.
"""

import os
from typing import Optional

from aicoder.utils.log import LogUtils
from aicoder.core.config import Config


class RalphService:
    """Ralph Wiggum loop service - simple self-referential iteration"""

    # Static loop state (persists across sessions)
    _active: bool = False
    _prompt: str = ""
    _completion_promise: str = "DONE"
    _max_iterations: int = 0
    _iteration: int = 0
    _continuous: bool = False
    _reset_context: bool = False
    _system_prompt: Optional[str] = None

    @classmethod
    def is_active(cls) -> bool:
        """Check if Ralph loop is active"""
        return cls._active

    @classmethod
    def start_loop(
        cls,
        prompt: str,
        completion_promise: Optional[str] = None,
        max_iterations: int = 10,
        continuous: bool = False,
        reset_context: bool = False,
        system_prompt: Optional[str] = None
    ) -> None:
        """Start Ralph loop"""
        cls._active = True
        cls._prompt = prompt
        cls._completion_promise = completion_promise or "DONE"
        cls._max_iterations = max_iterations
        cls._iteration = 1
        cls._continuous = continuous
        cls._reset_context = reset_context
        cls._system_prompt = system_prompt

    @classmethod
    def stop_loop(cls) -> None:
        """Stop Ralph loop"""
        cls._active = False
        cls._prompt = ""
        cls._completion_promise = "DONE"
        cls._max_iterations = 0
        cls._iteration = 0
        cls._continuous = False

    @classmethod
    def get_prompt(cls) -> str:
        """Get current prompt"""
        return cls._prompt

    @classmethod
    def get_iteration(cls) -> int:
        """Get current iteration"""
        return cls._iteration

    @classmethod
    def increment_iteration(cls) -> None:
        """Increment iteration counter"""
        cls._iteration += 1

    @classmethod
    def check_completion_promise(cls, text: str) -> bool:
        """Check if completion promise is in text (format: <promise>TEXT</promise>)"""
        import re

        pattern = r"<promise>\s*([^<]+)\s*</promise>"
        matches = re.findall(pattern, text, re.IGNORECASE)

        for match in matches:
            # Strip whitespace and compare
            if match.strip() == cls._completion_promise:
                return True

        return False

    @classmethod
    def should_continue(cls) -> bool:
        """Check if loop should continue (not at max iterations)"""
        if cls._max_iterations == 0:
            return True
        return cls._iteration < cls._max_iterations

    @classmethod
    def is_continuous(cls) -> bool:
        """Check if continuous mode is enabled (ignore promise)"""
        return cls._continuous

    @classmethod
    def should_reset_context(cls) -> bool:
        """Check if context should be reset each iteration"""
        return cls._reset_context

    @classmethod
    def get_system_prompt(cls) -> Optional[str]:
        """Get cached system prompt"""
        return cls._system_prompt


class RalphCommand:
    """Ralph command handler"""

    def __init__(self, app):
        self.app = app
        self.service = RalphService()

    def show_help(self) -> str:
        """Show Ralph help"""
        return """
Ralph Plugin - Self-referential AI loops

Usage:
  /ralph "prompt" [--max-iterations N|--max N] [--forever|--endless] [--continuous] [--completion-promise "TEXT"] [--reset-context|--forget|--fresh]

Commands:
  /ralph <prompt>           Start Ralph loop with prompt
  /ralph edit [flags]       Write prompt in $EDITOR (new tmux window), then start loop
  /ralph-cancel             Cancel active Ralph loop
  /ralph help               Show this help

Options:
  --max-iterations N        Stop after N iterations (default: 10)
  --max N                   Alias for --max-iterations (also --max=N)
  --forever                 Run forever (equivalent to --max-iterations 0)
  --endless                 Run forever AND ignore the promise: only /ralph-cancel stops it
  --continuous              Loop until max iterations, ignore completion promise
  --completion-promise TEXT Phrase that signals completion (default: DONE)
  --reset-context           Reset context each iteration (fresh start each time)
  --forget                  Alias for --reset-context (easier to remember)
  --fresh                   Alias for --reset-context (clean memory each iteration)

How it works:
  1. Run /ralph "Your task description"
  2. AI works on the task
  3. When AI finishes, same prompt is fed back
  4. AI sees its previous work in files/git
  5. Loop repeats until completion promise found or max iterations reached

With --reset-context:
  - Each iteration starts fresh (system prompt + user prompt only)
  - Conversation history is cleared each turn
  - AI relies on files and git history instead of memory
  - Better for focused, independent iterations

Completion:
  To stop the loop, the AI must output: <promise>TEXT</promise>
  Default: <promise>DONE</promise>
  --continuous ignores the promise and loops until max iterations
  --endless ignores the promise and has no max: only /ralph-cancel ends the loop

Examples:
  /ralph "Build a REST API for todos"
  /ralph "Fix the auth bug" --max-iterations 20
  /ralph "Fix the auth bug" --max 20
  /ralph "Refactor code" --forever
  /ralph "Grind on the backlog" --endless
  /ralph "Improve test coverage" --continuous --max-iterations 20
  /ralph "Analyze this codebase" --reset-context
  /ralph "Start fresh each iteration" --forget
  /ralph "Clean slate development" --fresh
  /ralph edit                 Write a long prompt in $EDITOR first
  /ralph edit --forever       Same, with flags still applying
"""

    def handle_ralph(self, args_str: str) -> str:
        """Handle /ralph command"""
        if not args_str.strip() or args_str.strip().lower() == "help":
            return self.show_help()

        # Parse arguments
        args = self._parse_args(args_str)

        # Edit mode: /ralph edit [flags] [prefill] — write prompt in $EDITOR
        if self._is_edit_mode(args_str):
            edit_args = self._parse_args(" ".join(args_str.split()[1:]))
            prompt = self._edit_prompt(edit_args["prompt"])
            if prompt is None:
                return "Error: Empty prompt after editing. Loop not started."
            args["prompt"] = prompt

        if not args["prompt"]:
            LogUtils.error("No prompt provided")
            return "Error: Prompt is required. Use /ralph \"your prompt\""

        # Start loop
        RalphService.start_loop(
            prompt=args["prompt"],
            completion_promise=args["completion_promise"],
            max_iterations=args["max_iterations"],
            continuous=args["continuous"],
            reset_context=args["reset_context"]
        )

        # Show startup message
        max_iter_str = str(args["max_iterations"]) if args["max_iterations"] > 0 else "unlimited"
        promise_str = args["completion_promise"] or "DONE"

        LogUtils.success("Ralph loop activated!")
        LogUtils.info(f"  Iteration: {RalphService.get_iteration()}")
        LogUtils.info(f"  Max iterations: {max_iter_str}")
        LogUtils.info(f"  Completion promise: {promise_str}")
        if args["continuous"]:
            LogUtils.warn("  Mode: continuous (ignores promise)")
        if args["reset_context"]:
            LogUtils.info("  Mode: reset-context (fresh start each iteration)")
        LogUtils.print()
        LogUtils.info("The AI will repeatedly work on the same task until completion.")
        LogUtils.info("Each iteration sees previous work in files and git history.")
        if args["reset_context"]:
            LogUtils.dim("  (context cleared each iteration - fresh start)")
        if args["continuous"] and args["max_iterations"] == 0:
            LogUtils.warn("  (ignores <promise> and has no max - only /ralph-cancel stops it)")
        elif args["continuous"]:
            LogUtils.warn("  (ignores <promise> - loops until max iterations)")
        else:
            LogUtils.warn(f"To stop: output <{{promise}}>{promise_str}</{{promise}}>")
        LogUtils.print()

        # Build full prompt with completion instructions for AI
        prompt_with_instructions = self._build_prompt_with_instructions(args["prompt"])

        # Set next prompt to trigger AI
        self.app.set_next_prompt(prompt_with_instructions)

        return ""

    def handle_cancel(self, args_str: str) -> str:
        """Handle /ralph-cancel command"""
        if not RalphService.is_active():
            return "No active Ralph loop to cancel."

        RalphService.stop_loop()
        return "Ralph loop cancelled."

    def _build_prompt_with_instructions(self, base_prompt: str) -> str:
        """Build prompt with completion promise instructions for AI"""
        promise = RalphService._completion_promise

        if RalphService.is_continuous():
            instructions = f"""
---

CRITICAL INSTRUCTIONS:

This task runs in a self-referential loop: after you finish, the same task is fed back to you. If you already worked on it in a previous iteration, review what you did before continuing.

The loop has no completion signal: it ends only when the user cancels it. So do NOT stop early and do NOT wait for confirmation - on every iteration pick the next most valuable unfinished piece of work and do it.

The user guidance set at the start of the loop process:

{base_prompt}
"""
            return instructions

        instructions = f"""
---

CRITICAL INSTRUCTIONS:

This task runs in a self-referential loop: after you finish, the same task is fed back to you. If you already worked on it in a previous iteration, review what you did before continuing.

HOW TO SIGNAL COMPLETION:
When the task is truly complete, end your FINAL message with this exact line:
<promise>{promise}</promise>

This is the only way to stop the loop. Do not output it unless the task is COMPLETE.

COMPLETION MEANS:
The task's own requirements are fully met — nothing left undone.

WARNING: DO NOT output <promise>{promise}</promise> until the task is TRULY COMPLETE.

---

This is the user guidance set at the start of the loop process:

{base_prompt}
"""
        return instructions

    def _is_edit_mode(self, args_str: str) -> bool:
        """True if args are /ralph edit [flags] — bare 'edit' as first token.

        Prompt strings starting with "edit" are NOT editor mode unless the
        second token is a flag (e.g. "edit --forever"). So /ralph "edit foo"
        stays a prompt.
        """
        parts = args_str.split()
        if not parts:
            return False
        if parts[0].lower() != "edit":
            return False
        return len(parts) == 1 or parts[1].startswith("--")

    def _edit_prompt(self, prefill: str) -> Optional[str]:
        """Write the loop prompt in $EDITOR (new tmux window). Returns prompt text or None."""
        from aicoder.utils.temp_file_utils import create_temp_file, delete_file
        from aicoder.utils.tmux_edit_utils import tmux_open_editor

        if not os.environ.get("TMUX"):
            LogUtils.error("Ralph edit requires a tmux environment")
            return None

        temp_file = create_temp_file("aicoder-ralph-prompt", ".md")
        if prefill:
            try:
                with open(temp_file, "w", encoding="utf-8") as f:
                    f.write(prefill)
            except OSError:
                delete_file(temp_file)
                LogUtils.error("Failed to write prefill to temp file")
                return None

        LogUtils.info("Opening editor in tmux window...")
        LogUtils.dim("Save and exit when done. The editor is running in a separate tmux window.")

        if not tmux_open_editor(temp_file, window_name_prefix="ralph"):
            delete_file(temp_file)
            LogUtils.error("Editor session failed")
            return None

        try:
            with open(temp_file, "r", encoding="utf-8") as f:
                content = f.read().strip()
        except OSError:
            content = ""
        finally:
            delete_file(temp_file)

        if not content:
            LogUtils.error("Empty prompt — aborting (nothing to loop on)")
            return None

        return content

    def _parse_args(self, args_str: str) -> dict:
        """Parse Ralph command arguments"""
        result = {
            "prompt": "",
            "completion_promise": None,
            "max_iterations": 10,
            "continuous": False,
            "reset_context": False
        }

        parts = args_str.split()
        prompt_parts = []
        i = 0

        while i < len(parts):
            part = parts[i]

            # --max is a short alias for --max-iterations; both accept "N" and "=N".
            # A dangling flag with no value stays part of the prompt (legacy behaviour).
            flag_name, _, inline_value = part.partition("=")
            has_value = bool(inline_value) or i + 1 < len(parts)
            if flag_name in ("--max-iterations", "--max") and has_value:
                value = inline_value if inline_value else parts[i + 1]
                i += 1 if inline_value else 2

                try:
                    result["max_iterations"] = int(value)
                except ValueError:
                    LogUtils.error(f"Invalid {flag_name} value: {value}")
            elif part == "--forever":
                result["max_iterations"] = 0
                i += 1
            elif part == "--endless":
                # Unlimited iterations and no stop condition: only /ralph-cancel ends it
                result["max_iterations"] = 0
                result["continuous"] = True
                i += 1
            elif part == "--continuous":
                result["continuous"] = True
                i += 1
            elif part == "--completion-promise" and i + 1 < len(parts):
                result["completion_promise"] = parts[i + 1]
                i += 2
            elif part in ["--reset-context", "--forget", "--fresh"]:
                result["reset_context"] = True
                i += 1
            else:
                # Part of prompt
                prompt_parts.append(part)
                i += 1

        result["prompt"] = " ".join(prompt_parts)
        return result

    def on_context_bar(self) -> Optional[str]:
        """Context bar suffix with loop progress, e.g. "ralph:3/10".

        Returns None while no loop is running so the bar stays untouched.
        Unlimited loops (--forever/--endless) render as "ralph:7/∞".
        """
        if not RalphService.is_active():
            return None

        iteration = RalphService.get_iteration()
        max_iterations = RalphService._max_iterations
        limit = str(max_iterations) if max_iterations > 0 else "∞"

        # Cyan: the loop ignores the completion promise, only /ralph-cancel ends it.
        # Yellow: this is the last iteration before the max is reached.
        if RalphService.is_continuous():
            color = Config.colors["cyan"]
        elif max_iterations > 0 and iteration >= max_iterations:
            color = Config.colors["yellow"]
        else:
            color = ""

        reset = Config.colors["reset"] if color else ""
        return f"ralph:{color}{iteration}/{limit}{reset}"

    def handle_ralph_trigger(self, has_tool_calls: bool) -> Optional[str]:
        """Hook called after AI processing - trigger next Ralph iteration"""
        if not RalphService.is_active():
            return None

        # Only trigger when AI is done (no tool calls)
        if has_tool_calls:
            return None

        # Check max iterations
        if not RalphService.should_continue():
            LogUtils.warn("Ralph loop: Max iterations reached")
            RalphService.stop_loop()
            return None

        # Get last AI message to check for completion promise
        if not self.app.message_history:
            RalphService.stop_loop()
            return None

        messages = self.app.message_history.get_messages()
        last_assistant_msg = None

        for msg in reversed(messages):
            if msg.get("role") == "assistant":
                content = msg.get("content", "")
                if content:
                    last_assistant_msg = content
                    break

        if not last_assistant_msg:
            RalphService.stop_loop()
            return None

        # Check for completion promise (skip in continuous mode)
        if not RalphService.is_continuous() and RalphService.check_completion_promise(last_assistant_msg):
            LogUtils.success(f"Ralph loop: Completion promise detected: {RalphService._completion_promise}")
            RalphService.stop_loop()
            return None

        # Continue loop - increment iteration
        RalphService.increment_iteration()
        base_prompt = RalphService.get_prompt()

        LogUtils.info(f"Ralph iteration {RalphService.get_iteration()}")

        # If reset-context is enabled, clear and rebuild context fresh
        if RalphService.should_reset_context():
            LogUtils.dim("  (forgetting previous context - fresh start)")

            # Reset message history (preserves system prompt, clears chat)
            self.app.message_history.clear()

            # Build fresh prompt with instructions
            prompt_with_instructions = self._build_prompt_with_instructions(base_prompt)

            # Add user message to fresh context
            self.app.message_history.add_user_message(prompt_with_instructions)

            # Return prompt for next AI call
            return prompt_with_instructions

        # Normal mode: just continue with accumulated context
        LogUtils.dim(f"  Prompt: {base_prompt[:80]}{'...' if len(base_prompt) > 80 else ''}")

        # Rebuild prompt with instructions for next iteration
        prompt_with_instructions = self._build_prompt_with_instructions(base_prompt)

        # Set next prompt to trigger AI again
        return prompt_with_instructions


def create_plugin(ctx):
    """Ralph plugin"""
    cmd = RalphCommand(ctx.app)

    # Register commands
    ctx.register_command("/ralph", lambda args: cmd.handle_ralph(args))
    ctx.register_command("/ralph-cancel", lambda args: cmd.handle_cancel(args))

    # Register hook for auto-loop trigger
    ctx.register_hook("after_ai_processing", cmd.handle_ralph_trigger)

    # Register hook for loop progress in the context bar
    ctx.register_hook("on_context_bar", cmd.on_context_bar)

    if Config.debug():
        LogUtils.print("[+] Ralph plugin loaded")
    return {}
