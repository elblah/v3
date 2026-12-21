"""
Forget Plugin - Remove the last N user-prompt turns from context

Usage:
    /forget      - show usage and how many user turns can be forgotten
    /forget list - list prompts numbered 1..N (oldest first)
    /forget 1    - forget the last user prompt and everything after it
    /forget N    - forget the last N user prompts (and their replies)
    /forget to K - forget prompt K (from /forget list) and everything after it
    /forget #K   - same as /forget to K
    /forget start - save context to file; /forget end - restore it

This only rewrites in-memory context. It does NOT undo file edits,
shell commands, or other side effects already performed by the AI,
and the forgotten text may still exist in saved session/prompt history.
Detour start/end use the real /save and /load on a snapshot file
(.aicoder/forget-detour.json, deleted by /forget end), so compactions
or autosaves during the detour cannot corrupt the restore point.
Detour text may still linger in the session autosave until the next
save after /forget end.
"""

from pathlib import Path

from aicoder.core.config import Config
from aicoder.utils.json_utils import read_file as _json_read
from aicoder.utils.json_utils import write_file as _json_write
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


_DETOUR_FILENAME = ".aicoder/forget-detour.json"


def _detour_path():
    return Path(_DETOUR_FILENAME)


def _execute_core_command(ctx, line):
    """Run a core command (save/load) via the app command handler.
    Path in `line` must contain no spaces (dispatcher splits on whitespace)."""
    handler = getattr(getattr(ctx, "app", None), "command_handler", None)
    for name in ("handle_command", "execute_command"):
        fn = getattr(handler, name, None)
        if callable(fn):
            try:
                fn(line)
            except Exception:
                return False
            return True
    registry = getattr(handler, "registry", None)
    fn = getattr(registry, "execute_command", None)
    if callable(fn):
        try:
            fn(line)
        except Exception:
            return False
        return True
    return False


def _read_session_file(path):
    try:
        data = _json_read(str(path))
    except Exception:
        return None
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("messages"), list):
        return data["messages"]
    return None


def _save_detour_snapshot(ctx, history, path):
    """Persist current context via core /save (fallback: direct JSON write).
    Returns the saved message list, or None on failure."""
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    saved = None
    if _execute_core_command(ctx, f"save {path}"):
        saved = _read_session_file(path)
    if saved is None:
        getter = getattr(history, "get_chat_messages", None)
        messages = getter() if callable(getter) else _get_messages(history)
        try:
            _json_write(str(path), messages)
            saved = _read_session_file(path)
        except Exception:
            return None
    return saved if saved else None


def _load_detour_snapshot(ctx, history, path):
    """Restore context from the snapshot file via core /load (fallback:
    direct replace). True only if restored context matches the file."""
    saved = _read_session_file(path)
    if not saved:
        return False
    if not _execute_core_command(ctx, f"load {path}"):
        current = _get_messages(history)
        system = next((m for m in current if isinstance(m, dict) and m.get("role") == "system"), None)
        loaded = ([system] if system else []) + [
            m for m in saved if not (isinstance(m, dict) and m.get("role") == "system")
        ]
        _replace_messages(history, loaded)
    expected = [m for m in saved if not (isinstance(m, dict) and m.get("role") == "system")]
    current = [m for m in _get_messages(history) if not (isinstance(m, dict) and m.get("role") == "system")]
    return current == expected


def create_plugin(ctx):
    """Register the /forget command."""

    # File-backed detour snapshot: /forget start runs core /save to
    # _detour_path(), /forget end runs core /load. Single slot; active
    # iff detour["path"] is not None. Survives compaction/autosave.
    detour = {"path": None, "count": 0}

    def _print_help(history, available):
        LogUtils.print("[*] /forget - remove user turns from context")
        LogUtils.dim("    Usage: /forget N")
        LogUtils.dim("      /forget     - this help (deletes nothing)")
        LogUtils.dim("      /forget list - list prompts numbered 1..N (deletes nothing)")
        LogUtils.dim("      /forget 1   - forget last user prompt + its replies")
        LogUtils.dim("      /forget N   - forget last N user prompts")
        LogUtils.dim("      /forget to K - forget prompt K from the list, and all after it")
        LogUtils.dim("      /forget #K   - same as /forget to K")
        LogUtils.dim("      /forget start - save context to file; /forget end - restore it (rollback); /forget cancel - keep detour chat, exit detour mode")
        LogUtils.dim(f"    Detour snapshot: {_DETOUR_FILENAME} (deleted on /forget end or cancel).")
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
            if detour["path"] is not None:
                LogUtils.warn("[*] Detour already in progress - /forget end first, then start again.")
                return
            path = _detour_path()
            saved = _save_detour_snapshot(ctx, history, path)
            if saved is None:
                LogUtils.warn("[*] Detour start failed: could not save context snapshot. Nothing changed.")
                return
            detour["path"] = path
            detour["count"] = len(_get_messages(history))
            LogUtils.print(
                f"[*] Detour started: context saved to {path} ({detour['count']} message(s)). "
                "Chat away - /forget end rolls back to here, /forget cancel keeps the detour chat."
            )
            return

        if first == "end":
            if detour["path"] is None:
                LogUtils.warn("[*] No detour session in progress (/forget start not called). Nothing restored.")
                return
            path = detour["path"]
            if not _load_detour_snapshot(ctx, history, path):
                LogUtils.warn("[*] Detour end failed: snapshot load failed. Detour still active - try /forget end again.")
                return
            detour["path"] = None
            detour["count"] = 0
            try:
                Path(path).unlink(missing_ok=True)
            except Exception:
                pass
            LogUtils.print(f"[*] Detour over: context restored to pre-detour state ({len(_get_messages(history))} message(s)).")
            return

        if first == "cancel":
            # Not a detour after all: keep detour messages, drop snapshot.
            if detour["path"] is None:
                LogUtils.warn("[*] No detour session in progress (/forget start not called). Nothing to cancel.")
                return
            path = detour["path"]
            detour["path"] = None
            detour["count"] = 0
            try:
                Path(path).unlink(missing_ok=True)
            except Exception:
                pass
            LogUtils.print(f"[*] Detour cancelled: detour messages kept ({len(_get_messages(history))} message(s) in context).")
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
        if detour["path"] is None:
            return None
        colors = getattr(Config, "colors", {}) or {}
        text = "forget:on"
        try:
            extra = len(_get_messages(ctx.app.message_history)) - detour["count"]
        except Exception:
            extra = 0
        if extra > 0:
            text += f" +{extra}"
        return f"{colors.get('red', '')}{colors.get('bold', '')}{text}{colors.get('reset', '')}"

    ctx.register_hook("on_context_bar", on_context_bar)
    ctx.register_command("forget", forget_handler, "Forget last N user-prompt turns from context")
