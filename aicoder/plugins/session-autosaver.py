"""
Session Autosaver Plugin - AI Coder v3 session persistence

Automatically loads and saves session to SESSION_FILE in JSONL format.
- SESSION_FILE environment variable
- Auto-load on startup
- Auto-append messages (user, assistant, tool)
- Saves only chat messages (no system prompt) — matches /save behavior
- On load, preserves current system prompt — matches /load behavior
- Support both JSON and JSONL based on file extension
- Respect debug mode configuration
- Before history is replaced (compaction, /m, /load) the session file is copied
  to .aicoder/logs/sessions/ — the old transcript is otherwise truncated
- AICODER_SESSION_ARCHIVE=0 disables those archives
- AICODER_SESSION_ARCHIVE_DAYS=N keeps N days of archives (default 10)
"""

import sys
import os
import shutil
import fcntl
from datetime import datetime, timedelta
from pathlib import Path

from aicoder.utils.bool_utils import env_bool, TRUTHY, FALSY
from aicoder.utils.input_utils import prompt_choice
from aicoder.utils.log import LogUtils

# Pre-compaction session archives: a byte copy of SESSION_FILE taken before
# history is replaced, i.e. before the transcript in that file is lost.
# Kept next to the other diagnostic artifacts so /privacy clear can wipe them.
ARCHIVE_DIR = ".aicoder/logs/sessions"
ARCHIVE_ENABLED_ENV = "AICODER_SESSION_ARCHIVE"
ARCHIVE_DAYS_ENV = "AICODER_SESSION_ARCHIVE_DAYS"
ARCHIVE_DAYS_DEFAULT = 10


def _file_sha256(path):
    """Hex digest of a file's content, streaming (None if unreadable)."""
    import hashlib
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 16), b""):
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def _archive_days():
    """Retention window in days from the environment (invalid -> default)."""
    raw = os.environ.get(ARCHIVE_DAYS_ENV)
    if not raw:
        return ARCHIVE_DAYS_DEFAULT
    try:
        days = int(raw)
    except ValueError:
        LogUtils.warn(
            f"[!] {ARCHIVE_DAYS_ENV}={raw!r} is not an integer, "
            f"using {ARCHIVE_DAYS_DEFAULT} days"
        )
        return ARCHIVE_DAYS_DEFAULT
    return days if days > 0 else ARCHIVE_DAYS_DEFAULT


def _prune_archives(archive_dir, days):
    """Delete archives older than `days` (by mtime). Returns removed count."""
    cutoff = datetime.now() - timedelta(days=days)
    removed = 0
    try:
        entries = list(Path(archive_dir).iterdir())
    except OSError:
        return 0
    for entry in entries:
        try:
            if not entry.is_file():
                continue
            if datetime.fromtimestamp(entry.stat().st_mtime) >= cutoff:
                continue
            entry.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def archive_session_file(session_path, archive_dir, enabled=None, days=None):
    """Copy the session file into the archive dir before it is overwritten.

    Returns the archive path, or None when nothing was written (disabled,
    missing/empty source, or content already archived). The content hash check
    makes repeated calls for the same history a no-op, which matters: several
    hooks can fire around a single compaction.

    Never raises — archiving is a safety net, not a step the session can fail on.
    """
    if enabled is None:
        enabled = env_bool(ARCHIVE_ENABLED_ENV, True)
    if not enabled:
        return None
    if days is None:
        days = _archive_days()

    src = Path(session_path)
    try:
        if not src.is_file() or src.stat().st_size == 0:
            return None
    except OSError:
        return None

    digest = _file_sha256(src)
    if digest is None:
        return None

    out_dir = Path(archive_dir)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        # Archive names sort by time, so the newest is the last one scanned.
        # The hash of the most recent archive is the whole dedup state.
        def archive_order(path):
            stamp, separator, suffix = path.stem.rpartition("-")
            if separator and suffix.isdigit():
                return stamp, int(suffix)
            return path.stem, 0

        existing = sorted(out_dir.glob("*.jsonl"), key=archive_order)
        if existing and _file_sha256(existing[-1]) == digest:
            return None

        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        dest = out_dir / f"{stamp}.jsonl"
        suffix = 0
        while dest.exists():
            suffix += 1
            dest = out_dir / f"{stamp}-{suffix}.jsonl"

        # Copy first, then tighten the mode: the file holds the full transcript.
        shutil.copyfile(src, dest)
        os.chmod(dest, 0o600)
    except OSError as e:
        LogUtils.warn(f"[!] Session archive failed: {e}")
        return None

    _prune_archives(out_dir, days)
    return str(dest)

def _orphan_tool_result_count(messages):
    """Count tool results whose parent tool_calls message is missing."""
    call_ids = set()
    for m in messages:
        for tc in (m.get("tool_calls") or []):
            if isinstance(tc, dict) and tc.get("id"):
                call_ids.add(tc["id"])
    return sum(
        1
        for m in messages
        if m.get("role") == "tool"
        and m.get("tool_call_id")
        and m["tool_call_id"] not in call_ids
    )

def create_plugin(ctx):
    """Create session autosaver plugin"""
    
    session_file = os.environ.get("SESSION_FILE")
    if not session_file or session_file == "/dev/null":
        return None  # Silent disable if no SESSION_FILE or explicitly disabled
    
    session_path = Path(session_file)
    # Derived from the session file's own directory: for the default
    # .aicoder/current-session.jsonl this is .aicoder/logs/sessions.
    archive_dir = session_path.parent / "logs" / "sessions"
    is_jsonl = session_path.suffix.lower() == ".jsonl"
    
    if not is_jsonl and session_path.suffix.lower() != ".json":
        LogUtils.error(f"[!] Unsupported session file format: {session_path.suffix}, expected .json or .jsonl")
        return None
    
    # Multi-instance guard: exclusive advisory lock on a sidecar file.
    # flock (not lockf) — survives unrelated fd closes; sidecar (not the
    # session file itself) survives /new unlinking the session file.
    # Acquired here, before any load, so a second instance exits before
    # touching the session. Released automatically at process exit.
    lock_path = session_path.with_name(session_path.name + ".lock")
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR)
    except OSError as e:
        LogUtils.error(f"[!] Cannot create session lock {lock_path}: {e}")
        sys.exit(1)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock_fd)
        LogUtils.error(
            f"[!] Session file {session_file} is locked by another aicoder "
            f"instance (lock: {lock_path}). Use a distinct SESSION_FILE per "
            f"instance (e.g. per tmux pane) or exit the other instance first."
        )
        sys.exit(1)
    
    from aicoder.core.config import Config
    if Config.debug():
        LogUtils.print(f"[*] Session autosaver enabled: {session_file} ({'JSONL' if is_jsonl else 'JSON'} format)")
    
    def load_existing_session(messages):
        """Load existing session from file, preserving current system prompt."""
        if not session_path.exists():
            return False
        
        try:
            if is_jsonl:
                from aicoder.utils.jsonl_utils import read_file as read_jsonl
                existing_messages = read_jsonl(session_file)
            else:
                # JSON format (backward compatibility)
                from aicoder.utils.json_utils import read_file as read_json
                existing_messages = read_json(session_file)

            if not isinstance(existing_messages, list):
                raise ValueError("session root must be a list of messages")
            invalid_count = sum(
                not isinstance(message, dict) for message in existing_messages
            )
            if invalid_count:
                LogUtils.warn(
                    f"[!] Skipped {invalid_count} non-object message(s) "
                    f"in {session_file}"
                )
                existing_messages = [
                    message for message in existing_messages
                    if isinstance(message, dict)
                ]

            if existing_messages:
                # Preserve current system prompt, only load chat messages
                current = ctx.app.message_history.get_messages()
                system_msg = None
                for msg in current:
                    if msg.get("role") == "system":
                        system_msg = msg
                        break
                if system_msg:
                    loaded = [system_msg] + [m for m in existing_messages if m.get("role") != "system"]
                else:
                    loaded = existing_messages
                ctx.app.message_history.set_messages(loaded)
                
                # Drop orphaned tool results (parent tool call missing — e.g.
                # straggler results arriving after compaction). Keeping them
                # poisons every reload: provider 400 "tool role must follow
                # tool_calls". set_messages already cleans memory, so gate
                # the file rewrite on whether the FILE contained orphans.
                ctx.app.message_history.remove_orphan_tool_results()
                
                from aicoder.core.config import Config
                file_orphans = _orphan_tool_result_count(existing_messages)
                if Config.debug():
                    LogUtils.print(f"[*] Loaded {len(existing_messages)} messages from {session_file}")
                    if file_orphans:
                        LogUtils.print(f"[*] Removed {file_orphans} orphaned tool result(s) from session file")
                
                if file_orphans:
                    try:
                        chat_messages = ctx.app.message_history.get_chat_messages()
                        if is_jsonl:
                            from aicoder.utils.jsonl_utils import write_file as write_jsonl
                            write_jsonl(session_file, chat_messages)
                        else:
                            from aicoder.utils.json_utils import write_file as write_json
                            write_json(session_file, chat_messages)
                    except Exception as e:
                        LogUtils.error(f"[!] Failed to persist cleaned session: {e}")
                
                # Re-estimate context after loading
                ctx.app.message_history.estimate_context()
            return True
        except Exception as e:
            LogUtils.error(f"[!] Failed to load session from {session_file}: {e}")
            return False
    
    def save_current_state():
        """Save current chat messages to session file (for initialization)"""
        try:
            chat_messages = ctx.app.message_history.get_chat_messages()
            # The write below truncates the old transcript: snapshot it first,
            # while it is still on disk.
            archive_before_loss("history replacement")
            _write_all(chat_messages)
        except Exception as e:
            LogUtils.error(f"[!] Failed to save current state to {session_file}: {e}")
    
    def _write_all(chat_messages):
        """Rewrite the whole session file from live memory (source of truth).

        Not an archive point: this runs on every out-of-order append (tool
        results insert mid-list) and memory is always a superset of the file,
        so nothing is lost here.
        """
        nonlocal full_write_needed
        full_write_needed = True
        if is_jsonl:
            from aicoder.utils.jsonl_utils import write_file as write_jsonl
            write_jsonl(session_file, chat_messages)
        else:
            from aicoder.utils.json_utils import write_file as write_json
            write_json(session_file, chat_messages)
        full_write_needed = False

    full_write_needed = False

    def save_message_to_session(message):
        """Persist a message, keeping the FILE order equal to the MEMORY order.

        Appending blindly is unsafe: message history may insert a message in
        the middle of the list (tool results are placed right after their
        tool_calls, deferred plugin messages are released after the chain).
        A blind append then writes a different order than memory, and on reload
        the runtime sees a tool call followed by a user message, assumes the
        result was lost and injects a second output for the same call_id —
        which the provider rejects forever ("Duplicate function_call_output").

        So: append only when the message really is the last one in memory;
        otherwise rewrite the file from the (already correctly ordered) memory.
        """
        nonlocal full_write_needed
        try:
            chat_messages = ctx.app.message_history.get_chat_messages()
            if not full_write_needed and chat_messages and chat_messages[-1] is message:
                if is_jsonl:
                    from aicoder.utils.jsonl_utils import append_file as append_jsonl
                    append_jsonl(session_file, message)
                else:
                    _write_all(chat_messages)
            else:
                _write_all(chat_messages)
            full_write_needed = False
        except Exception as e:
            # A later append cannot fill a gap left by this failed write.
            # Force the next save to rebuild the file from complete memory.
            full_write_needed = True
            LogUtils.error(f"[!] Failed to save message to {session_file}: {e}")
    
    def _count_messages():
        """Quick count of messages in session file without full load"""
        if not session_path.exists():
            return 0
        try:
            if is_jsonl:
                with open(session_file, 'r') as f:
                    return sum(1 for line in f if line.strip())
            else:
                import json
                with open(session_file, 'r') as f:
                    data = json.load(f)
                return len(data) if isinstance(data, list) else 0
        except Exception:
            return 0

    def archive_before_loss(reason):
        """Snapshot the session file before its content is replaced.

        Fired from before_compaction (legacy compaction paths) and from
        after_messages_set (cache_compact, /m, /load). Both are kept because
        cache_compact replaces history without calling before_compaction; the
        hash guard in archive_session_file absorbs the overlap.
        """
        dest = archive_session_file(session_file, archive_dir)
        if dest:
            from aicoder.core.config import Config
            if Config.debug():
                LogUtils.debug(f"[*] Archived session before {reason}: {dest}")

    def on_before_compaction(*_args, **_kwargs):
        archive_before_loss("compaction")

    def on_session_initialized(messages):
        """Handle session initialization - load existing session"""
        if not session_path.exists():
            LogUtils.print(f"[*] No existing session at {session_file}, starting fresh")
            save_current_state()
            return
        
        # On TTY, optionally confirm before loading (opt-in via env var)
        should_confirm = (
            sys.stdin.isatty()
            and env_bool("SESSION_FILE_CONFIRM_AUTOLOAD")
        )
        if should_confirm:
            msg_count = _count_messages()
            extra = f" ({msg_count} messages)" if msg_count else ""
            c = Config.colors
            prompt = f"\n  {c['bold']}{c['brightYellow']}Load previous session from {session_file}{extra}? [Y/n]{c['reset']} "
            while True:
                answer = prompt_choice(prompt, ["no", "yes"]).lower()
                if not answer or answer in TRUTHY or answer in FALSY:
                    break
            print()
            if answer in FALSY:
                LogUtils.print("[*] Skipping session load, starting fresh")
                save_current_state()
                return
        
        try:
            if load_existing_session(messages):
                LogUtils.print(f"[*] Loaded session from {session_file}")
        except Exception as e:
            LogUtils.error(f"[!] Failed to load session from {session_file}: {e}")
    
    def on_user_message_added(message):
        """Handle user message addition"""
        save_message_to_session(message)
    
    def on_assistant_message_added(message):
        """Handle assistant message addition"""
        save_message_to_session(message)
    
    def on_tool_results_added(message):
        """Handle tool results addition"""
        # Defense: never persist a tool result whose parent tool_calls message
        # is missing from live history (add_tool_results now drops those, but
        # other hook paths could still surface an orphan — the file must not
        # re-poisons the next session load).
        if message.get("role") == "tool" and message.get("tool_call_id"):
            call_ids = {
                tc.get("id")
                for m in ctx.app.message_history.get_messages()
                for tc in (m.get("tool_calls") or [])
                if isinstance(tc, dict)
            }
            if message["tool_call_id"] not in call_ids:
                return
        save_message_to_session(message)
    
    def on_messages_set(messages):
        """Handle messages being set (serious operations like compaction, load, /m)"""
        # This is called for serious operations that replace entire message history
        # For JSONL, we need to recreate the file with current state to stay in sync
        # For JSON, we can use normal logic (always rewrites anyway)
        
        try:
            chat_messages = ctx.app.message_history.get_chat_messages()
            # The write below truncates the old transcript: snapshot it first,
            # while it is still on disk.
            archive_before_loss("history replacement")
            _write_all(chat_messages)
            if is_jsonl:
                from aicoder.core.config import Config
                if Config.debug():
                    LogUtils.debug(f"[*] JSONL file recreated with current state after serious operation ({len(chat_messages)} messages)")
        except Exception as e:
            LogUtils.error(f"[!] Failed to recreate session file after serious operation: {e}")
    
    def on_session_change(action=None):
        """Session reset (/new /load) — delete session file so next start is fresh"""
        try:
            if session_path.exists():
                session_path.unlink()
                if Config.debug():
                    LogUtils.debug(f"[*] Deleted session file {session_file} on session change")
        except Exception as e:
            LogUtils.error(f"[!] Failed to delete session file {session_file}: {e}")
    
    # Register hooks
    ctx.register_hook("after_session_initialized", on_session_initialized)
    ctx.register_hook("after_user_message_added", on_user_message_added)
    ctx.register_hook("after_assistant_message_added", on_assistant_message_added)
    ctx.register_hook("after_tool_results_added", on_tool_results_added)
    ctx.register_hook("after_messages_set", on_messages_set)
    ctx.register_hook("before_compaction", on_before_compaction)
    ctx.register_hook("on_session_change", on_session_change)
    
    from aicoder.core.config import Config
    if Config.debug():
        LogUtils.debug("[+] Session autosaver plugin loaded successfully")
    
    def cleanup():
        """Release the session lock"""
        try:
            os.close(lock_fd)
        except OSError:
            pass
        LogUtils.print("[-] Session autosaver plugin unloaded")
    
    return {"cleanup": cleanup}