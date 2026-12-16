"""
autoexec.py - Execute .aicoder/autoexec line by line at startup

Each line is fed as the next prompt. The main loop handles commands/prompts.

Example .aicoder/autoexec:
  /cs 100k
  /detail on
  hello my name is Blah

Env var AICODER_AUTOEXEC (newline-separated commands) is executed after
the file lines:
  AICODER_AUTOEXEC='/verbose on
  /detail off' aicoder

Env var AICODER_AUTOEXEC_SILENT=1 suppresses all plugin output
(startup banner, per-line echo, /autoexec apply notice).

Commands:
  /autoexec help       - Show usage
  /autoexec show       - Show current autoexec contents
  /autoexec edit       - Open $EDITOR to edit .aicoder/autoexec
  /autoexec apply      - Re-read file and run all lines now (no restart)

Aliases: /ae (= /autoexec), /aee (= edit), /aea (= apply)
"""
import os
from aicoder.core.config import Config
from aicoder.utils.bool_utils import env_bool
from aicoder.utils.log import LogUtils

_AUTOEXEC_FILE = ".aicoder/autoexec"
_SILENT_ENV = "AICODER_AUTOEXEC_SILENT"


def _silent() -> bool:
    """True when AICODER_AUTOEXEC_SILENT is set truthy: suppress plugin output."""
    try:
        return env_bool(_SILENT_ENV)
    except ValueError:
        return False


def _say(msg: str):
    """Print a plugin status line unless running silently."""
    if not _silent():
        print(msg)


def _keep_line(line: str):
    """Return cleaned line, or None if blank/comment-only."""
    line = line.strip()
    if not line or line.startswith('#'):
        return None
    if ' #' in line:
        line = line[:line.index(' #')].strip()
    return line or None


def _read_autoexec():
    """Return list of non-comment, non-empty lines from autoexec file,
    then AICODER_AUTOEXEC env var (file lines first, env lines last)."""
    lines = []
    if os.path.exists(_AUTOEXEC_FILE):
        try:
            with open(_AUTOEXEC_FILE, 'r') as f:
                for raw in f:
                    line = _keep_line(raw)
                    if line:
                        lines.append(line)
        except Exception:
            return []
    for raw in os.environ.get("AICODER_AUTOEXEC", "").splitlines():
        line = _keep_line(raw)
        if line:
            lines.append(line)
    return lines


def _show_autoexec():
    """Print autoexec file contents."""
    if not os.path.exists(_AUTOEXEC_FILE):
        LogUtils.info("No .aicoder/autoexec file found.")
        return
    try:
        with open(_AUTOEXEC_FILE, 'r') as f:
            content = f.read()
    except Exception as e:
        LogUtils.error(f"Read error: {e}")
        return
    if not content.strip():
        LogUtils.info("autoexec file is empty.")
        return
    c = Config.colors
    print(f"\n{c['cyan']}── .aicoder/autoexec ──{c['reset']}")
    print(content.rstrip())
    print(f"{c['cyan']}─────────────────────{c['reset']}")


def _edit_autoexec():
    """Open .aicoder/autoexec in $EDITOR via tmux."""
    if not os.environ.get("TMUX"):
        LogUtils.error("This command only works inside a tmux environment.")
        return
    if not os.path.exists(_AUTOEXEC_FILE):
        open(_AUTOEXEC_FILE, "a").close()
        LogUtils.dim(f"Created {_AUTOEXEC_FILE}")

    from aicoder.utils.tmux_edit_utils import tmux_open_editor

    if tmux_open_editor(_AUTOEXEC_FILE, window_name_prefix="autoexec"):
        LogUtils.success("autoexec file saved.")
    else:
        LogUtils.error("Failed to open editor.")


def create_plugin(ctx):
    """Load .aicoder/autoexec and feed lines one by one via hook"""
    app = ctx.app
    lines = []
    started = False

    def ensure_loaded():
        """Read the autoexec file once; idempotent, safe from any hook."""
        nonlocal lines, started

        if started:
            return
        started = True
        lines.extend(_read_autoexec())
        if lines:
            c = Config.colors
            _say(f"\n{c['cyan']}[autoexec] {len(lines)} line(s){c['reset']}")

    def feed_next():
        nonlocal lines

        ensure_loaded()

        if not lines:
            return

        c = Config.colors
        next_line = lines.pop(0)
        _say(f"\n{c['cyan']}[autoexec] {next_line}{c['reset']}")
        app.set_next_prompt(next_line)

    def veto_compaction_while_pending():
        """Skip auto-compaction until queued lines are consumed: a queued
        command (e.g. /cs) must resize context before any compaction."""
        ensure_loaded()
        return bool(lines)

    def cmd_autoexec(args: str) -> str:
        """Handle /autoexec subcommands"""
        nonlocal lines, started
        parts = args.strip().split()
        sub = parts[0] if parts else "show"

        if sub == "help":
            return (
                "Usage: /autoexec <subcommand>\n"
                "  help       Show this help\n"
                "  show       Display .aicoder/autoexec contents\n"
                "  edit       Open $EDITOR in tmux to edit .aicoder/autoexec\n"
                "  apply      Re-read file and run all lines now\n"
                "Env: AICODER_AUTOEXEC (newline-separated) runs after file lines\n"
                "Env: AICODER_AUTOEXEC_SILENT=1 suppresses plugin output"
            )
        elif sub == "apply":
            new_lines = _read_autoexec()
            if not new_lines:
                LogUtils.info("Nothing to apply (.aicoder/autoexec empty or missing).")
                return ""
            started = True
            lines = new_lines
            c = Config.colors
            _say(f"\n{c['cyan']}[autoexec] applying {len(lines)} line(s){c['reset']}")
            return ""
        elif sub == "edit":
            _edit_autoexec()
            return ""
        elif sub == "show":
            _show_autoexec()
            return ""
        else:
            return f"Unknown subcommand: {sub}\nUsage: /autoexec help"

    ctx.register_hook("before_user_prompt", feed_next)
    ctx.register_hook("before_auto_compaction", veto_compaction_while_pending)
    ctx.register_command("autoexec", cmd_autoexec, "Manage autoexec commands")
    ctx.register_command("ae", cmd_autoexec, "Alias for /autoexec")

    def cmd_aee(args: str) -> str:
        """Alias for /autoexec edit"""
        return cmd_autoexec("edit")

    ctx.register_command("aee", cmd_aee, "Alias for /autoexec edit")

    def cmd_aea(args: str) -> str:
        """Alias for /autoexec apply"""
        return cmd_autoexec("apply")

    ctx.register_command("aea", cmd_aea, "Alias for /autoexec apply")
