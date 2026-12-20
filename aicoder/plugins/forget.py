"""
Forget Plugin - Remove the last N user-prompt turns from context

Usage:
    /forget      - show usage and how many user turns can be forgotten
    /forget 1    - forget the last user prompt and everything after it
    /forget N    - forget the last N user prompts (and their replies)

This only rewrites in-memory context. It does NOT undo file edits,
shell commands, or other side effects already performed by the AI,
and the forgotten text may still exist in saved session/prompt history.
"""

from aicoder.utils.log import LogUtils

_INJECTED_PREFIX = "<system-reminder>"


def _message_text(msg):
    content = msg.get("content", "") if isinstance(msg, dict) else ""
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                parts.append(part.get("text", ""))
            elif isinstance(part, str):
                parts.append(part)
        return " ".join(parts)
    return content if isinstance(content, str) else ""


def _is_real_user(msg):
    if not isinstance(msg, dict) or msg.get("role") != "user":
        return False
    return not _message_text(msg).lstrip().startswith(_INJECTED_PREFIX)


def count_user_turns(messages):
    return sum(1 for m in messages if _is_real_user(m))


def forget_turns(messages, n):
    """Return messages truncated before the Nth-from-last real user
    message, or None if fewer than n real user turns exist."""
    if n <= 0:
        return None
    indices = [i for i, m in enumerate(messages) if _is_real_user(m)]
    if n > len(indices):
        return None
    return list(messages[: indices[-n]])


def _get_messages(history):
    getter = getattr(history, "get_messages", None)
    if callable(getter):
        return list(getter())
    return list(getattr(history, "messages", []) or [])


def _replace_messages(history, messages):
    replacer = getattr(history, "replace_messages", None)
    if callable(replacer):
        replacer(messages)
        return
    setter = getattr(history, "set_messages", None)
    if callable(setter):
        setter(messages)
        return
    history.messages = list(messages)


def create_plugin(ctx):
    """Register the /forget command."""

    def _print_help(history, available):
        LogUtils.print("[*] /forget - remove user turns from context")
        LogUtils.dim("    Usage: /forget N")
        LogUtils.dim("      /forget     - this help (deletes nothing)")
        LogUtils.dim("      /forget 1   - forget last user prompt + its replies")
        LogUtils.dim("      /forget N   - forget last N user prompts")
        LogUtils.dim(f"    Available user turns: {available}")
        LogUtils.dim("    Note: context only - file edits/shell side effects are NOT undone.")

    def forget_handler(args):
        history = getattr(ctx.app, "message_history", None)
        if history is None:
            LogUtils.warn("[*] No message history available")
            return

        messages = _get_messages(history)
        available = count_user_turns(messages)

        if not args:
            _print_help(history, available)
            return

        try:
            n = int(args[0])
        except (TypeError, ValueError):
            LogUtils.warn(f"[*] Invalid argument: {args[0]!r} (expected a positive number)")
            _print_help(history, available)
            return

        if n <= 0:
            LogUtils.warn("[*] /forget needs a positive number, e.g. /forget 1")
            return

        if n > available:
            LogUtils.warn(
                f"[*] Cannot forget {n} turn(s): only {available} user turn(s) in context. Nothing deleted."
            )
            return

        new_messages = forget_turns(messages, n)
        if new_messages is None:
            LogUtils.warn("[*] Nothing to forget. Nothing deleted.")
            return

        removed = len(messages) - len(new_messages)
        _replace_messages(history, new_messages)
        LogUtils.print(
            f"[*] Forgot {n} user prompt(s), {removed} message(s) removed from context."
        )

    ctx.register_command("forget", forget_handler, "Forget last N user-prompt turns from context")
