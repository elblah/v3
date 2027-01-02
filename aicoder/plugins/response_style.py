"""Response style plugin - per-project answer-style reminder.

Why this exists: the right answer length depends on the project and on the
moment. Sometimes a bare yes/no is wanted, sometimes a full explanation.
Telling the AI once does not survive: compaction drops it and the next project
has no memory at all. So the preference is kept on disk per project and
re-injected into EVERY user prompt, the same way the [OVER] protocol is.

Usage:
  /response-style            Show the current preference
  /response-style terse      Answer first: yes/no or 1-2 lines, nothing else
  /response-style normal     Answer first, short, bullets ok, no recap
  /response-style deep       Full explanation: reasoning, alternatives, examples
  /response-style off        Stop injecting the reminder (tool default)

Persistence: .aicoder/style (one word). Env STYLE_PREF is the fallback when
the file is absent. The command persists; the env var only sets the initial
value.
"""

import os
from typing import Optional

from aicoder.utils.log import LogUtils
from aicoder.utils.bool_utils import env_bool
from aicoder.core.nudges import is_nudge_body

STYLE_FILE = os.path.join(".aicoder", "style")

# Signature of our own block: used to avoid stacking the reminder twice when a
# prompt already carries one (retries, re-sent text).
BLOCK_MARKER = "RESPONSE STYLE (user preference"

LEVELS = ("terse", "normal", "deep")

BLOCKS = {
    "terse": (
        "<system-reminder>\n"
        "RESPONSE STYLE (user preference: terse). Answer first. A direct\n"
        "question gets yes/no, then at most 1-2 short lines. No preamble, no\n"
        "explanation of your reasoning, no caveats, no summary, no options\n"
        "menu. Elaborate only if the user asks.\n"
        "</system-reminder>"
    ),
    "normal": (
        "<system-reminder>\n"
        "RESPONSE STYLE (user preference: normal). Answer first, then only the\n"
        "detail needed to act. Target ~10 lines; short bullets are fine. No\n"
        "preamble, no recap of the question, no options menu, no caveats\n"
        "nobody asked for. Any answer over ~10 lines ends with a bottom line:\n"
        "2-3 lines stating the conclusion.\n"
        "</system-reminder>"
    ),
    "deep": (
        "<system-reminder>\n"
        "RESPONSE STYLE (user preference: deep). A full explanation is wanted\n"
        "here: cover the reasoning, alternatives and trade-offs, with examples\n"
        "where they help; length is fine. Still no preamble, no flattery, no\n"
        "recap of the question. Any answer over ~10 lines ends with a bottom line:\n"
        "2-3 lines stating the conclusion.\n"
        "</system-reminder>"
    ),
}


class StylePref:
    """Current preference, shared by the command and the prompt hook."""

    _level: str = "off"

    @classmethod
    def level(cls) -> str:
        return cls._level

    @classmethod
    def set_level(cls, level: str) -> None:
        cls._level = level if level in LEVELS else "off"


def load_style() -> str:
    """Preference from .aicoder/style, else STYLE_PREF, else off."""
    try:
        with open(STYLE_FILE, encoding="utf-8") as fh:
            level = fh.read().strip().lower()
        if level in LEVELS or level == "off":
            return level
    except OSError:
        pass
    env_level = os.environ.get("STYLE_PREF", "").strip().lower()
    if env_level in LEVELS:
        return env_level
    return "off"


def save_style(level: str) -> bool:
    """Write the preference to .aicoder/style. False when it could not be saved."""
    try:
        os.makedirs(os.path.dirname(STYLE_FILE), exist_ok=True)
        with open(STYLE_FILE, "w", encoding="utf-8") as fh:
            fh.write(level + "\n")
        return True
    except OSError as exc:
        LogUtils.warn(f"[style] could not save {STYLE_FILE}: {exc}")
        return False


def cmd_response_style(args: str) -> str:
    """Handle /response-style."""
    arg = args.strip().lower()
    if not arg or arg == "status":
        return f"response style: {StylePref.level()}"
    if arg not in LEVELS and arg != "off":
        return (
            "Usage: /response-style terse|normal|deep|off\n"
            "  terse   answer first, yes/no or 1-2 lines\n"
            "  normal  answer first, ~10 lines, bullets ok\n"
            "  deep    full explanation, alternatives, examples\n"
            "  off     no reminder injected (tool default)"
        )
    StylePref.set_level(arg)
    if save_style(arg):
        return f"response style: {StylePref.level()}"
    return f"response style: {StylePref.level()} (session only - not saved)"


def on_user_prompt(user_input: str) -> Optional[str]:
    """Append the style reminder to every user prompt when a level is set."""
    level = StylePref.level()
    if level == "off":
        return None
    if not user_input.strip() or user_input.lstrip().startswith("/"):
        return None
    if BLOCK_MARKER in user_input:
        return None
    # Plugin-injected nudges (compaction demands, memory/handoff reminders)
    # are not the user talking: appending a style block would bury their
    # trailing marker and change how the plugin itself reads the message.
    if is_nudge_body(user_input):
        return None
    return user_input + "\n\n" + BLOCKS[level]


def create_plugin(ctx):
    """Response style plugin - per-project answer-style reminder."""
    StylePref.set_level(load_style())

    ctx.register_command(
        "response-style",
        cmd_response_style,
        "Response style reminder: terse|normal|deep|off (.aicoder/style)",
    )
    ctx.register_hook("after_user_prompt", on_user_prompt)

    if env_bool("RESPONSE_STYLE_DEBUG"):
        LogUtils.print(f"[+] Response style plugin loaded (level: {StylePref.level()})")

    return {}
