"""
Load command implementation

"""

from datetime import datetime
from typing import List
from .base import BaseCommand, CommandResult
from .session_files import find_named_session, is_session_name, list_named_sessions
from aicoder.utils.log import LogUtils
from aicoder.utils.file_utils import file_exists
from aicoder.utils.json_utils import read_file
from aicoder.utils.jsonl_utils import read_file as read_jsonl
from pathlib import Path


class LoadCommand(BaseCommand):
    """Load session from file"""

    def __init__(self, context):
        super().__init__(context)
        self._name = "load"
        self._description = "Load session from file"

    def get_name(self) -> str:
        """Command name"""
        return self._name

    def get_description(self) -> str:
        """Command description"""
        return self._description

    def get_aliases(self) -> List[str]:
        return ["l"]

    @staticmethod
    def _preserve_system_prompt(loaded_messages: list, current_messages: list) -> list:
        """Preserve existing system prompt, replace the rest with loaded messages"""
        system_msg = None
        for msg in current_messages:
            if msg.get("role") == "system":
                system_msg = msg
                break
        if system_msg:
            loaded_messages = [system_msg] + [m for m in loaded_messages if m.get("role") != "system"]
        return loaded_messages

    @staticmethod
    def _list_named_sessions():
        """Print numbered named sessions (newest first) for /load #<n>."""
        sessions = list_named_sessions()
        if not sessions:
            LogUtils.print("[*] No named sessions yet. Save one with /save <name>.")
            return
        LogUtils.print(f"[*] Named sessions ({len(sessions)}):")
        for number, path in enumerate(sessions, 1):
            try:
                stat = path.stat()
                when = datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M")
                size_kb = stat.st_size // 1024
            except OSError:
                when, size_kb = "unknown", 0
            LogUtils.print(f"    #{number}: {path.stem} ({when}, {size_kb} KB)")
        LogUtils.dim("    Load with /load <name> or /load #<number>.")

    def execute(self, args: List[str] = None) -> CommandResult:
        """Load session from file"""
        if args is None:
            args = []

        filename = args[0] if args else None

        if len(args) > 1 and filename not in ("last", "l", "list") and not filename.startswith("#"):
            # Multi-word title matching /save slug behavior.
            slug = "-".join(arg.strip("'\"") for arg in args)
            filename = slug if is_session_name(slug) else " ".join(args)

        # Named sessions: /load list, /load #<n>, /load <name>
        if filename == "list":
            self._list_named_sessions()
            return CommandResult(should_quit=False, run_api_call=False)
        if filename and filename.startswith("#"):
            sessions = list_named_sessions()
            try:
                number = int(filename[1:])
            except ValueError:
                LogUtils.error(f"Invalid session number: {filename} (expected #<number> from /load list)")
                return CommandResult(should_quit=False, run_api_call=False)
            if 1 <= number <= len(sessions):
                filename = str(sessions[number - 1])
            else:
                LogUtils.error(f"No named session #{number}: {len(sessions)} saved. See /load list")
                return CommandResult(should_quit=False, run_api_call=False)
        elif filename and is_session_name(filename):
            found = find_named_session(filename)
            if found is not None:
                filename = str(found)

        # Handle no args: prefer session.json if exists, else load last
        if filename is None:
            session_exists = file_exists("session.json")
            last_exists = file_exists("last") or file_exists(".aicoder/last-session.json")

            if session_exists and last_exists:
                LogUtils.error("Both session.json and last-session.json exist. Use '/load session.json' or '/load last' to specify.")
                return CommandResult(should_quit=False, run_api_call=False)
            elif session_exists:
                filename = "session.json"
            elif file_exists("last"):
                filename = "last"
            elif file_exists(".aicoder/last-session.json"):
                filename = ".aicoder/last-session.json"
            else:
                LogUtils.error("No session file found (session.json or last-session.json)")
                return CommandResult(should_quit=False, run_api_call=False)

        # Handle /load last or /load l (load most recent session)
        elif filename in ("last", "l"):
            if file_exists("last"):
                filename = "last"
            elif file_exists(".aicoder/last-session.json"):
                filename = ".aicoder/last-session.json"
            else:
                LogUtils.error("No 'last' file found in current directory or .aicoder/last-session.json")
                return CommandResult(should_quit=False, run_api_call=False)

        try:
            if not file_exists(filename):
                LogUtils.error(f"Session file not found: {filename}")
                return CommandResult(should_quit=False, run_api_call=False)

            # Parse and validate before cleanup hooks: a failed load must not
            # delete the current session's autosave.
            is_jsonl = Path(filename).suffix.lower() == ".jsonl"
            if is_jsonl:
                messages = read_jsonl(filename)
            else:
                session_data = read_file(filename)
                # Handle both a direct array and an object with messages.
                messages = (
                    session_data
                    if isinstance(session_data, list)
                    else session_data.get("messages", [])
                    if isinstance(session_data, dict)
                    else []
                )

            if not messages or not isinstance(messages, list):
                LogUtils.error(f"Invalid {'JSONL' if is_jsonl else 'JSON'} session file format")
                return CommandResult(should_quit=False, run_api_call=False)

            invalid_count = sum(not isinstance(message, dict) for message in messages)
            if invalid_count:
                LogUtils.warn(f"[!] Skipped {invalid_count} non-object message(s) in {filename}")
                messages = [message for message in messages if isinstance(message, dict)]
            if not messages:
                LogUtils.error("Session contains no valid messages")
                return CommandResult(should_quit=False, run_api_call=False)

            # Cleanup only after the replacement is known to be loadable.
            self.context.command_handler.plugin_system.call_hooks("on_session_change", "load")
            loaded = self._preserve_system_prompt(
                messages, self.context.message_history.get_messages()
            )
            self.context.message_history.set_messages(loaded)
            LogUtils.success(
                f"Session loaded from {filename} ({'JSONL' if is_jsonl else 'JSON'} format)"
            )
                    
        except Exception as e:
            LogUtils.error(f"Error loading session: {e}")

        return CommandResult(should_quit=False, run_api_call=False)
