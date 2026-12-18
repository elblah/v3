"""
tmux.py - Tmux session management for AI Coder

Session markers for pane scrollback, restore-session, and wintitle.
"""

import atexit
import os
import shlex
import subprocess
import sys
from datetime import datetime

from aicoder.utils.bool_utils import TRUTHY, FALSY

MARKER_PREFIX = "[tmux]"
MARKER_TEXT = "session-start"
WINTITLE_FILE = ".aicoder/tmux-wintitle"
WINTITLE_FILE_DISABLED = ".aicoder/_tmux-wintitle"
# Presence-only marker: exists => raw pty capture enabled for this project.
LOG_MARKER_FILE = ".aicoder/tmux-log"
LOG_DIR = ".aicoder/logs/tmux"
# When set, this env var wins over both files and all /tmux wintitle subcommands
OVERRIDE_ENV = "AICODER_TMUX_WINTITLE_OVERRIDE"
# Startup directive: on/off/<custom name>, applied once at session init.
# After that, normal file/subcommand control resumes (unlike OVERRIDE).
WINTITLE_ENV = "AICODER_TMUX_WINTITLE"
# Title is interpolated into a bash script (see _apply_title) — whitelist only
WINTITLE_SAFE_CHARS = set(
    "abcdefghijklmnopqrstuvwxyz"
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "0123456789"
    " _-./:+()"
)

_MARKER_LOADED = False


def _pane_target():
    """Validated TMUX_PANE ('%' + digits) of this aicoder pane, '' if absent.

    Every tmux command run by this plugin must carry an explicit -t target.
    Without one, tmux resolves the focused window — which may belong to a
    different project. Callers must treat '' as "refuse to touch tmux".
    """
    pane = os.environ.get("TMUX_PANE", "")
    if pane.startswith("%") and pane[1:].isdigit():
        return pane
    return ""


def _allocate_log_path(log_dir):
    """Exclusively create an empty log file inside log_dir, return its path.

    Two aicoders can start in the same project within the same second, so the
    timestamp alone is not unique. O_CREAT|O_EXCL makes the winner unambiguous
    without locks; the loser gets a -N suffix. Pre-creating is safe because the
    pty pipe appends to the file. Returns None on failure.
    """
    try:
        os.makedirs(log_dir, exist_ok=True)
    except OSError:
        return None
    base = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    for suffix in [""] + [f"-{i}" for i in range(1, 100)]:
        path = os.path.join(log_dir, base + suffix + ".log")
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            continue
        except OSError:
            return None
        os.close(fd)
        return path
    return None


def create_plugin(ctx):
    """Load tmux plugin - only activates inside a tmux session"""
    if not os.environ.get("TMUX"):
        return None

    global _MARKER_LOADED
    if _MARKER_LOADED:
        return {"name": "tmux"}
    _MARKER_LOADED = True

    from aicoder.core.config import Config
    from aicoder.utils.log import LogUtils

    colors = Config.colors
    reset = colors.get("reset", "")
    dim = colors.get("dim", "")

    if sys.stdout.isatty():
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        LogUtils.printc(f"{dim}{MARKER_PREFIX} {MARKER_TEXT} {ts}{reset}", stderr=True)

    def _wintitle_filepath():
        return os.path.join(os.getcwd(), WINTITLE_FILE)

    def _wintitle_filepath_disabled():
        return os.path.join(os.getcwd(), WINTITLE_FILE_DISABLED)

    def _safe_title(name):
        """Strip chars outside WINTITLE_SAFE_CHARS — title reaches a shell script"""
        return "".join(c for c in name if c in WINTITLE_SAFE_CHARS)

    _override_raw = os.environ.get(OVERRIDE_ENV, "").strip()
    override_name = _safe_title(_override_raw)
    override_active = bool(override_name)
    if _override_raw and not override_active:
        LogUtils.warn(
            f"[tmux] {OVERRIDE_ENV} set but contains no safe chars — override ignored" )

    _env_raw = os.environ.get(WINTITLE_ENV, "").strip()
    _env_lower = _env_raw.lower()
    env_action = None  # ("on"|"off"|"name", value)
    if _env_raw:
        if _env_lower in TRUTHY:
            env_action = ("on", "")
        elif _env_lower in FALSY:
            env_action = ("off", "")
        else:
            _env_name = _safe_title(_env_raw)
            if _env_name:
                env_action = ("name", _env_name)
            else:
                LogUtils.warn(f"[tmux] {WINTITLE_ENV} set but contains no safe chars — ignored")
    if env_action and override_active:
        LogUtils.warn(f"[tmux] {WINTITLE_ENV} ignored while {OVERRIDE_ENV} is set")
        env_action = None

    def _apply_title(name):
        """Rename window if single pane and name differs. Fully async.

        Hard rule: tmux is only ever touched with an explicit -t TMUX_PANE
        target. Without a valid pane id we do nothing — never the focused
        window (it may belong to a different project)."""
        name = _safe_title(name)
        pane = _pane_target()
        if not pane:
            return
        target = f"-t {pane}"
        # Explicit bash — /bin/sh may be dash (no <<< support)
        # Capture name and pane count separately: window names may contain
        # spaces, which breaks word-splitting in a single `read` capture.
        script = (
            f'cur_name=$(tmux display-message {target} -p "#{{window_name}}" 2>/dev/null); '
            f'cur_count=$(tmux display-message {target} -p "#{{window_panes}}" 2>/dev/null); '
            f'if [ -n "$cur_count" ] && [ "$cur_count" -le 1 ] '
            f'&& [ "$cur_name" != "{name}" ]; then '
            f'tmux rename-window {target} "{name}"; '
            f'fi'
        )
        subprocess.Popen(script, executable='/bin/bash', shell=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)

    def _read_title_file(path):
        """Read title from file, or None if missing/empty"""
        try:
            with open(path, "r") as f:
                content = f.read().strip()
            return content if content else None
        except (FileNotFoundError, IOError, OSError):
            return None

    def _write_title_file(path, name):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(name + "\n")

    def _set_wintitle_from_file():
        """Check active file, derive name, apply async. Called on startup."""
        active = _wintitle_filepath()
        name = _read_title_file(active)
        if name is None:
            # File may be empty — use dir name
            name = os.path.basename(os.path.abspath(os.getcwd()))
        _apply_title(name)

    def _apply_wintitle_env():
        """Apply AICODER_TMUX_WINTITLE once at startup: on/off/custom name."""
        active = _wintitle_filepath()
        disabled = _wintitle_filepath_disabled()
        kind, value = env_action
        if kind == "on":
            if os.path.isfile(disabled):
                os.rename(disabled, active)
            if not os.path.isfile(active):
                _write_title_file(active, os.path.basename(os.path.abspath(os.getcwd())))
            _set_wintitle_from_file()
        elif kind == "off":
            if os.path.isfile(active):
                os.rename(active, disabled)
            _apply_title(os.path.basename(os.path.abspath(os.getcwd())))
        else:
            if os.path.isfile(disabled):
                os.rename(disabled, active)
            _write_title_file(active, value)
            _apply_title(value)

    # Background-job count suffix in wintitle. The bg_jobs plugin emits
    # on_bg_jobs_changed(new_count) whenever the running-job count changes;
    # we own the title and translate events into renames here.
    _last_bg_title = None

    def _on_bg_jobs_changed(count: int) -> None:
        """Append ' (bg:N)' to the wintitle while background jobs run."""
        nonlocal _last_bg_title
        if override_active or not os.path.isfile(_wintitle_filepath()):
            _last_bg_title = None
            return
        name = _read_title_file(_wintitle_filepath())
        if name is None:
            name = os.path.basename(os.path.abspath(os.getcwd()))
        name = _safe_title(name)
        title = name if count <= 0 else f"{name} (bg:{count})"
        if title == _last_bg_title:
            return
        _last_bg_title = title
        _apply_title(title)

    def _handle_wintitle(parts):
        nonlocal _last_bg_title
        active = _wintitle_filepath()
        disabled = _wintitle_filepath_disabled()

        if not parts or parts[0] == "show":
            # Show current window name — our pane only, never the focused one
            pane = _pane_target()
            if pane:
                try:
                    r = subprocess.run(
                        ["tmux", "display-message", "-t", pane, "-p", "#W"],
                        capture_output=True, text=True, timeout=3)
                    cur = r.stdout.strip()
                except Exception:
                    cur = "(unknown)"
            else:
                cur = "(unknown: TMUX_PANE not set)"
            exists = "active" if os.path.isfile(active) else (
                "saved (off)" if os.path.isfile(disabled) else "off (no file)"
            )
            out = f"Window: {cur}\nWintitle state: {exists}"
            if override_active:
                out += (f"\nOverride: '{override_name}' via {OVERRIDE_ENV} "
                        "(subcommands disabled while set)")
            elif env_action:
                out += (f"\nEnv: '{_env_raw}' via {WINTITLE_ENV} "
                        "(applied at startup)")
            return out

        if override_active:
            return (f"Wintitle override is active: '{override_name}' "
                    f"(from {OVERRIDE_ENV}). The plugin is bound to it — unset "
                    "the env var to control the title from this command.")

        cmd = parts[0]
        # Manual wintitle change — drop suffix cache so the next bg event
        # reapplies cleanly against the new base name.
        _last_bg_title = None

        if cmd in TRUTHY:
            # Restore disabled file if exists, otherwise create
            if os.path.isfile(disabled):
                os.rename(disabled, active)
            if not os.path.isfile(active):
                name = os.path.basename(os.path.abspath(os.getcwd()))
                _write_title_file(active, name)
            _set_wintitle_from_file()
            return "Wintitle on."

        elif cmd == "reset":
            name = os.path.basename(os.path.abspath(os.getcwd()))
            _write_title_file(active, name)
            _apply_title(name)
            return f"Wintitle reset to: {name}"

        elif cmd in FALSY:
            if os.path.isfile(active):
                os.rename(active, disabled)
            _apply_title(os.path.basename(os.path.abspath(os.getcwd())))
            return "Wintitle off (name saved)."

        else:
            # Custom name (safe chars only)
            name = _safe_title(" ".join(parts))
            _write_title_file(active, name)
            # Ensure it's active (rename disabled -> active if exists)
            if os.path.isfile(disabled):
                os.rename(disabled, active)
            _apply_title(name)
            return f"Wintitle set to: {name}"

    # --- raw pty logging (opt-in per project) -------------------------------
    # pipe-pane runs on the tmux server, so capture survives this process
    # dying. It is not bounded by history-limit — that cap applies to
    # capture-pane (scrollback buffer), not to a piped pty stream.
    log_session_path = None  # set only when THIS process started a pipe

    def _log_marker_path():
        return os.path.join(os.getcwd(), LOG_MARKER_FILE)

    def _log_dir_path():
        return os.path.join(os.getcwd(), LOG_DIR)

    def _log_enabled():
        return os.path.isfile(_log_marker_path())

    def _allocate_log_path_here():
        """Exclusively create an empty log file in this project's log dir."""
        path = _allocate_log_path(_log_dir_path())
        if path is None:
            LogUtils.warn(f"[tmux] cannot allocate a log file under {LOG_DIR}")
        return path

    def _tmux_on_pane(subcmd, *args, timeout=3):
        """Run a tmux subcommand targeted at our own pane. None if no pane."""
        pane = _pane_target()
        if not pane:
            return None
        try:
            return subprocess.run(["tmux", subcmd, "-t", pane] + list(args),
                                  capture_output=True, text=True, timeout=timeout)
        except Exception:
            return None

    def _log_pipe_running():
        r = _tmux_on_pane("display-message", "-p", "#{pane_pipe}")
        return bool(r is not None and r.stdout.strip() == "1")

    def _log_pipe_close():
        _tmux_on_pane("pipe-pane")

    def _log_pipe_start():
        """Close any stale pipe, then pipe this pane into a fresh file."""
        nonlocal log_session_path
        if not _pane_target():
            LogUtils.warn("[tmux] cannot start log: TMUX_PANE not set")
            return None
        path = _allocate_log_path_here()
        if not path:
            return None
        # `pipe-pane -o` alone would keep an existing pipe and silently send
        # output to the OLD file. Close first, unconditionally.
        _log_pipe_close()
        r = _tmux_on_pane("pipe-pane", "cat >> " + shlex.quote(path))
        if r is None or r.returncode != 0:
            err = r.stderr.strip() if r is not None else "no pane target"
            LogUtils.warn(f"[tmux] pipe-pane failed: {err or 'unknown error'}")
            return None
        log_session_path = path
        return path

    def _close_owned_pipe():
        """Best-effort close at exit. Never raises."""
        if log_session_path is None:
            return
        _log_pipe_close()

    atexit.register(_close_owned_pipe)

    def _handle_log(parts):
        nonlocal log_session_path
        arg = parts[0] if parts else ""

        if not arg or arg == "show":
            running = _log_pipe_running()
            out = [f"Log: {'on' if _log_enabled() else 'off'}"]
            if log_session_path:
                try:
                    size = os.path.getsize(log_session_path)
                except OSError:
                    size = 0
                out.append(f"File: {log_session_path} ({size} bytes)")
            elif running:
                out.append("File: (pipe started by an earlier session, path unknown)")
            pane = _pane_target()
            out.append(f"Pane: {pane or '(not in tmux)'}")
            out.append(f"Pipe: {'running' if running else 'not running'}")
            if _log_enabled() and not running:
                out.append("note: enabled, but nothing is being captured on this pane")
            return "\n".join(out)

        if arg in TRUTHY:
            was_enabled = _log_enabled()
            # Already capturing from this process: keep the current file. Starting
            # again would orphan a still-open log and split the session in two.
            if log_session_path and _log_pipe_running():
                return f"Log already on: {log_session_path}"
            marker = _log_marker_path()
            try:
                os.makedirs(os.path.dirname(marker), exist_ok=True)
                with open(marker, "w") as f:
                    f.write(datetime.now().isoformat(timespec="seconds") + "\n")
            except OSError as e:
                return f"Log NOT enabled: cannot write {LOG_MARKER_FILE}: {e}"
            path = _log_pipe_start()
            if not path:
                return "Log marker written, but pipe-pane failed — see warning above."
            msg = f"Log on. Writing raw pty output to:\n  {path}"
            if not was_enabled:
                msg += ("\nnote: this is the raw terminal stream — it may capture "
                        "secrets echoed in this pane and grows without limit.")
            return msg

        if arg in FALSY:
            try:
                os.unlink(_log_marker_path())
            except FileNotFoundError:
                pass
            except OSError as e:
                return f"Log pipe closed, but marker not removed: {e}"
            _log_pipe_close()
            done = (f"Log off. Closed: {log_session_path}" if log_session_path
                    else "Log off.")
            log_session_path = None
            return done

        return ("Usage: /tmux log [on|off]\n"
                "  log      - Show state, file path, size, pane\n"
                f"  log on   - Enable capture (creates {LOG_MARKER_FILE})\n"
                "  log off  - Disable capture and close the pipe")

    def handle_tmux(args_str):
        """Handle /tmux command"""
        parts = args_str.strip().split()
        cmd = parts[0] if parts else ""

        if cmd in ("rs", "restore", "restore-session"):
            mode = None
            arg = parts[1] if len(parts) > 1 else ""
            if arg == "full":
                mode = "full"
            elif arg.isdigit() and int(arg) > 0:
                mode = int(arg)
            elif arg:
                return (
                    "Usage: /tmux rs [n|full]\n"
                    "  rs          - Recover from previous session start\n"
                    "  rs <n>      - Recover from last n sessions (e.g. rs 3)\n"
                    "  rs full     - Entire pane scrollback, no editor"
                )
            return _restore_session(ctx, mode)
        elif cmd == "wintitle":
            return _handle_wintitle(parts[1:])
        elif cmd == "log":
            return _handle_log(parts[1:])
        elif cmd in ("help", ""):
            return (
                "Usage: /tmux <subcommand>\n"
                "  rs / restore-session     - Recover context from previous session\n"
                "  rs <n>                   - Recover from last n sessions (e.g. rs 3)\n"
                "  rs full                  - Entire pane scrollback as context, no editor\n"
                "  wintitle                 - Show current window name & state\n"
                "  wintitle on              - Enable wintitle (restore saved name)\n"
                "  wintitle off             - Disable wintitle (saves name)\n"
                "  wintitle reset           - Reset to current directory name\n"
                "  wintitle <custom name>   - Set custom window title\n"
                "  note: while bg jobs run, title gains ' (bg:N)' suffix\n"
                "  log                      - Show log state, file, size, pane\n"
                "  log on                   - Capture this pane to .aicoder/logs/tmux/\n"
                "  log off                  - Stop capture, close the pipe\n"
                f"  note: log is opt-in per project via {LOG_MARKER_FILE}\n"
                f"  note: {OVERRIDE_ENV} env var, when set, overrides all of the above\n"
                f"  note: {WINTITLE_ENV}=on|off|<name> applies once at startup, then files/subcommands resume\n"
                "  help                     - Show this help"
            )
        else:
            return f"Unknown subcommand: {cmd}. Try /tmux help"

    ctx.register_command("tmux", handle_tmux,
                         "Tmux session management (restore-session, wintitle, log)")
    # bg_jobs (producer) emits the running-job count; this plugin owns the rename.
    ctx.register_hook("on_bg_jobs_changed", _on_bg_jobs_changed)

    # Apply wintitle on startup — fire-and-forget. Env override beats all files.
    if override_active:
        LogUtils.info(f"[tmux] wintitle override active: '{override_name}'")
        ctx.register_hook("after_session_initialized",
                          lambda *_: _apply_title(override_name))
    elif env_action:
        LogUtils.info(f"[tmux] wintitle env directive: '{_env_raw}' via {WINTITLE_ENV}")
        ctx.register_hook("after_session_initialized", lambda *_: _apply_wintitle_env())
    else:
        if os.path.isfile(_wintitle_filepath()) or os.path.isfile(_wintitle_filepath_disabled()):
            LogUtils.info("[tmux] wintitle file exists, will apply on session init")
        ctx.register_hook("after_session_initialized", lambda *_: _set_wintitle_from_file()
                          if os.path.isfile(_wintitle_filepath()) else None)

    # Start pty capture on session init if this project opted in. Runs after
    # the session is up so the log file exists while the session is usable.
    if _log_enabled():
        def _start_log_on_init(*_):
            path = _log_pipe_start()
            if path:
                LogUtils.info(f"[tmux] pty log: {path}")
            else:
                LogUtils.warn("[tmux] pty log enabled but capture did not start")

        ctx.register_hook("after_session_initialized", _start_log_on_init)

    return {"name": "tmux"}


def _restore_session(ctx, mode=None):
    """Capture tmux scrollback, find prev marker, open editor, inject as next prompt.

    mode: None → from previous session start (editor).
          int n → from n sessions back (editor). Falls back to earliest marker.
          "full" → entire pane scrollback, no marker trim, no editor, raw inject.
    """
    from aicoder.core.config import Config
    from aicoder.utils.log import LogUtils
    from aicoder.utils.temp_file_utils import create_temp_file
    colors = Config.colors
    reset = colors.get("reset", "")
    dim = colors.get("dim", "")

    # Capture full tmux pane scrollback — only OUR pane, explicit target.
    # Without TMUX_PANE the focused pane could be captured: refuse outright.
    pane = _pane_target()
    if not pane:
        LogUtils.error("TMUX_PANE not set — cannot identify this pane, aborting capture.")
        return
    try:
        result = subprocess.run(
            ["tmux", "capture-pane", "-t", pane, "-p", "-S", "-"],
            capture_output=True, text=True, timeout=5,
        )
        if result.returncode != 0:
            LogUtils.error(f"capture-pane failed: {result.stderr}")
            return
        pane_content = result.stdout
        if not pane_content.strip():
            LogUtils.warn("Pane is empty - nothing to recover.")
            return
    except FileNotFoundError:
        LogUtils.error("tmux not found")
        return
    except subprocess.TimeoutExpired:
        LogUtils.error("tmux capture timed out")
        return

    # full mode: raw pane content straight into next prompt, no editor
    if mode == "full":
        LogUtils.success("Full pane scrollback injected as context.")
        prefix = "[tmux pane full scrollback — user's terminal history, use as context]\n"
        ctx.app.set_next_prompt(prefix + pane_content.strip())
        return

    # Find marker lines (oldest → newest)
    lines = pane_content.splitlines()
    marker_pattern = f"{MARKER_PREFIX} {MARKER_TEXT}"
    marker_indices = [i for i, line in enumerate(lines) if marker_pattern in line]

    if isinstance(mode, int):
        need = mode + 1  # markers needed to cover current + n previous sessions
        if len(marker_indices) >= need:
            start = marker_indices[-need]
            captured = lines[start:]
            info = f"Extracting from {mode} session(s) back (line {start})."
        elif marker_indices:
            start = marker_indices[0]
            captured = lines[start:]
            info = (f"Only {len(marker_indices)} marker(s) found — "
                    f"extracting from earliest session start (line {start}).")
        else:
            captured = lines
            info = "No session markers found. Extracting full scrollback."
    elif len(marker_indices) >= 2:
        start = marker_indices[-2]
        captured = lines[start:]
        info = f"Found {len(marker_indices)} session markers. Extracting from previous session start (line {start})."
    elif len(marker_indices) == 1:
        captured = lines[marker_indices[0]:]
        info = "Found current session marker only. Extracting from this session start."
    else:
        captured = lines
        info = "No session markers found. Extracting full scrollback."

    content = "\n".join(captured).strip()
    if not content:
        LogUtils.warn("No content captured from tmux scrollback.")
        return

    # Write to temp file with header comments
    header = (
        f"# Recovered from tmux pane ({datetime.now().strftime('%Y-%m-%d %H:%M:%S')})\n"
        f"# {info}\n"
        f"# Edit below and save to send. Clear all content (or delete non-comment lines) to cancel.\n"
        f"# Lines starting with # are stripped before sending.\n"
        f"# ─────────────────────────────────────────────────\n\n"
    )
    temp_file = create_temp_file("aicoder-tmux-restore", ".md")
    with open(temp_file, "w", encoding="utf-8") as f:
        f.write(header + content)

    # Open editor in tmux window
    editor = os.environ.get("EDITOR", "nano")

    LogUtils.info(f"Opening {editor} with captured content...")
    LogUtils.dim("Save and close when done. Empty file or all-comment = cancel.")

    from aicoder.utils.tmux_edit_utils import tmux_open_editor

    if not tmux_open_editor(temp_file, window_name_prefix="tmux-rs", editor=editor):
        LogUtils.error("Editor session failed.")
        return

    # Read edited content
    try:
        with open(temp_file, "r", encoding="utf-8") as f:
            edited = f.read()
    except FileNotFoundError:
        LogUtils.error("Temp file not found")
        return
    finally:
        try:
            os.remove(temp_file)
        except Exception:
            pass

    # Strip comment lines (starting with # after optional whitespace)
    clean_lines = []
    for line in edited.split("\n"):
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            clean_lines.append(line)
    clean_content = "\n".join(clean_lines).strip()

    if not clean_content:
        LogUtils.warn("Empty content - nothing sent.")
        return

    LogUtils.success("Session content recovered.")
    ctx.app.set_next_prompt(clean_content)
