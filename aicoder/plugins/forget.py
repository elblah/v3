"""
Forget Plugin - Remove the last N user-prompt turns from context

Usage:
    /forget      - show usage and how many user turns can be forgotten
    /forget list - list prompts numbered 1..N (oldest first)
    /forget 1    - forget the last user prompt and everything after it
    /forget N    - forget the last N user prompts (and their replies)
    /forget to K - forget prompt K (from /forget list) and everything after it
    /forget #K   - same as /forget to K
    /forget start - save context; /forget end - restore it

This only rewrites in-memory context. It does NOT undo file edits,
shell commands, or other side effects already performed by the AI,
and the forgotten text may still exist in saved session/prompt history.
"""

import copy

from aicoder.core.config import Config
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


def _prompt_snippet(msg, width=90):
    text = _message_text(msg).split("\n<system-reminder>")[0]
    text = " ".join(text.split())
    if len(text) > width:
        text = text[: width - 3].rstrip() + "..."
    return text or "(empty prompt)"


def list_user_turns(messages):
    """Return [(1-based number, snippet)] for each real user prompt, in order."""
    turns = []
    for msg in messages:
        if _is_real_user(msg):
            turns.append((len(turns) + 1, _prompt_snippet(msg)))
    return turns


def forget_from_turn(messages, number):
    """Truncate before the 1-based prompt `number`; None if out of range
    or it would remove nothing."""
    indices = [i for i, m in enumerate(messages) if _is_real_user(m)]
    if number < 1 or number > len(indices):
        return None
    return list(messages[: indices[number - 1]])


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

    # In-memory gossip snapshot: /forget start saves context, /forget end
    # restores it (discarding everything said in between). Single slot.
    gossip = {"snapshot": None}

    def _print_help(history, available):
        LogUtils.print("[*] /forget - remove user turns from context")
        LogUtils.dim("    Usage: /forget N")
        LogUtils.dim("      /forget     - this help (deletes nothing)")
        LogUtils.dim("      /forget list - list prompts numbered 1..N (deletes nothing)")
        LogUtils.dim("      /forget 1   - forget last user prompt + its replies")
        LogUtils.dim("      /forget N   - forget last N user prompts")
        LogUtils.dim("      /forget to K - forget prompt K from the list, and all after it")
        LogUtils.dim("      /forget #K   - same as /forget to K")
        LogUtils.dim("      /forget start - save context; /forget end - restore it (gossip, then rollback)")
        LogUtils.dim(f"    Available user turns: {available}")
        LogUtils.dim("    Note: context only - file edits/shell side effects are NOT undone.")

    def forget_handler(args):
        # SimplePluginCommand passes a joined string ("list", "to 2", "1");
        # tolerate list form too.
        if isinstance(args, str):
            args = args.split()
        history = getattr(ctx.app, "message_history", None)
        if history is None:
            LogUtils.warn("[*] No message history available")
            return

        messages = _get_messages(history)
        available = count_user_turns(messages)

        if not args:
            _print_help(history, available)
            return

        first = str(args[0]).lower()
        if first == "start":
            if gossip["snapshot"] is not None:
                LogUtils.warn("[*] Gossip already in progress - /forget end first, then start again.")
                return
            gossip["snapshot"] = copy.deepcopy(messages)
            LogUtils.print(
                f"[*] Gossip time: context saved ({len(messages)} message(s)). "
                "Chat away - /forget end rolls back to here."
            )
            return

        if first == "end":
            if gossip["snapshot"] is None:
                LogUtils.warn("[*] No gossip session in progress (/forget start not called). Nothing restored.")
                return
            snapshot = gossip["snapshot"]
            gossip["snapshot"] = None
            _replace_messages(history, copy.deepcopy(snapshot))
            LogUtils.print(f"[*] Gossip over: context restored to pre-gossip state ({len(snapshot)} message(s)).")
            return

        if first == "list":
            turns = list_user_turns(messages)
            if not turns:
                LogUtils.print("[*] No user prompts in context.")
                return
            LogUtils.print(f"[*] User prompts in context ({len(turns)}):")
            for number, snippet in turns:
                marker = "  <- last" if number == len(turns) else ""
                LogUtils.print(f"    #{number}: {snippet}{marker}")
            LogUtils.dim("    Erase from a prompt with /forget #<number> (e.g. /forget #4), or last N with /forget <N>.")
            return

        if first.startswith("#"):
            try:
                target = int(first[1:])
            except ValueError:
                LogUtils.warn(f"[*] Invalid argument: {args[0]!r} (expected #<prompt-number> from /forget list)")
                return
            new_messages = forget_from_turn(messages, target)
            if new_messages is None:
                LogUtils.warn(
                    f"[*] Prompt #{target} does not exist: {available} prompt(s) in context. Nothing deleted."
                )
                return
            gone = available - target + 1
            removed = len(messages) - len(new_messages)
            _replace_messages(history, new_messages)
            LogUtils.print(
                f"[*] Forgot prompt(s) #{target}..#{available} ({gone} turn(s)), {removed} message(s) removed from context."
            )
            return

        if first == "to":
            if len(args) < 2:
                LogUtils.warn("[*] /forget to needs a prompt number, e.g. /forget to 2 (see /forget list)")
                return
            try:
                target = int(str(args[1]).lstrip("#"))
            except (TypeError, ValueError):
                LogUtils.warn(f"[*] Invalid argument: {args[1]!r} (expected a prompt number from /forget list)")
                return
            new_messages = forget_from_turn(messages, target)
            if new_messages is None:
                LogUtils.warn(
                    f"[*] Prompt #{target} does not exist: {available} prompt(s) in context. Nothing deleted."
                )
                return
            gone = available - target + 1
            removed = len(messages) - len(new_messages)
            _replace_messages(history, new_messages)
            LogUtils.print(
                f"[*] Forgot prompt(s) #{target}..#{available} ({gone} turn(s)), {removed} message(s) removed from context."
            )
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

    def on_context_bar():
        if gossip["snapshot"] is None:
            return None
        colors = getattr(Config, "colors", {}) or {}
        text = "forget:on"
        try:
            extra = len(_get_messages(ctx.app.message_history)) - len(gossip["snapshot"])
        except Exception:
            extra = 0
        if extra > 0:
            text += f" +{extra}"
        return f"{colors.get('red', '')}{colors.get('bold', '')}{text}{colors.get('reset', '')}"

    ctx.register_hook("on_context_bar", on_context_bar)
    ctx.register_command("forget", forget_handler, "Forget last N user-prompt turns from context")
