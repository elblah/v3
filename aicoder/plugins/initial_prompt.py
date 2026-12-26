"""
Plugin: initial_prompt

Reads AICODER_INITIAL_PROMPT or AICODER_INITIAL_PROMPT_FILE env vars
and sends the prompt automatically at startup.

Usage:
    export AICODER_INITIAL_PROMPT="Explain this video thoroughly"
    # or for large prompts:
    export AICODER_INITIAL_PROMPT_FILE=/path/to/prompt.txt
    aicoder
"""

import os
import sys

from aicoder.core.config import Config

_initial_prompt_sent = False


def _read_initial_prompt():
    """Try AICODER_INITIAL_PROMPT first, then AICODER_INITIAL_PROMPT_FILE."""
    direct = os.environ.get("AICODER_INITIAL_PROMPT", "").strip()
    if direct:
        return direct

    path = os.environ.get("AICODER_INITIAL_PROMPT_FILE", "").strip()
    if path:
        try:
            with open(path) as f:
                return f.read().strip()
        except (OSError, UnicodeDecodeError) as e:
            c = Config.colors
            print(f"{c['red']}[initial_prompt] Error reading {path}: {e}{c['reset']}")
            return ""

    return ""


def create_plugin(ctx):
    """Register hook to inject initial prompt at startup"""
    def inject_initial_prompt():
        global _initial_prompt_sent
        if _initial_prompt_sent:
            return

        initial = _read_initial_prompt()
        if not initial:
            return

        # Someone else (e.g. autoexec) already queued a prompt in this
        # before_user_prompt dispatch. next_prompt is a single slot, so
        # setting ours now would clobber theirs. Defer to the next loop
        # iteration (flag stays unset so we retry).
        has_next = getattr(ctx.app, "has_next_prompt", None)
        if has_next is not None and has_next():
            return

        _initial_prompt_sent = True
        if not os.environ.get("AICODER_INITIAL_PROMPT_QUIET"):
            c = Config.colors
            preview = initial[:2048] + "..." if len(initial) > 2048 else initial
            print(f"\n{c['cyan']}[initial_prompt] Injecting first message: {preview}{c['reset']}")
        ctx.app.set_next_prompt(initial)

    ctx.register_hook("before_user_prompt", inject_initial_prompt)

    # Also fire on after_session_initialized for pipe mode (non-interactive)
    # where before_user_prompt never fires
    def inject_initial_prompt_on_init(messages):
        if _initial_prompt_sent:
            return
        if sys.stdin.isatty():
            return  # interactive mode handled by before_user_prompt
        inject_initial_prompt()

    ctx.register_hook("after_session_initialized", inject_initial_prompt_on_init)
