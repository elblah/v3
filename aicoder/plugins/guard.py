"""
Guard Plugin - hold a turn while an external condition says so.

Runs a user command at a checkpoint. Exit 0 lets the turn proceed; exit 1 holds
the turn before the request is sent, re-running the command every
GUARD_INTERVAL seconds until it clears. ^C drops the held turn and returns the
prompt, the plugin stays armed. Any other exit code, a timeout or a crash is a
failure: GUARD_FAIL=open passes through (warning printed once), GUARD_FAIL=closed
holds like a tripped condition.

The plugin never interprets the condition itself: the command decides, and the
first line of its stdout is the reason shown to the user.

Config (env):
  GUARD_CMD       command to run (unset/empty = plugin inert)
  GUARD_TIMEOUT   seconds before the command is killed (default 5)
  GUARD_INTERVAL  seconds between runs, also the re-check period while held (60)
  GUARD_FAIL      open|closed behavior on failure (default open)
  GUARD_MAXWAIT   max seconds to stay held, 0 = infinite (default 0)
  GUARD_SHELL     sh|bash|none, none runs the command without a shell (default sh)
  GUARD_VERBOSE   1 shows clear/pass-through lines, 0 keeps only the hold (default 1)

Command: /guard [on|off|check|status] [flags]

Flags override the env for the rest of the session:
  --cmd CMD      command to run (quote it: --cmd 'my-check --strict')
  --timeout N    seconds before the command is killed
  --interval N   seconds between runs / re-check period
  --maxwait N    max seconds to stay held, 0 = infinite
  --fail MODE    open|closed
  --shell SH     sh|bash|none
  --verbose 0|1  clear/pass-through lines on or off
  --reset        drop all flags and fall back to the env
"""

import os
import re
import shlex
import subprocess
import time

from aicoder.core.config import Config
from aicoder.utils.bool_utils import env_bool
from aicoder.utils.log import LogUtils

PREFIX = "[guard]"
MAX_REASON = 60
FAIL_REPEAT_AFTER = 600.0

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

CLEAR = "clear"
HELD = "held"
FAILED = "failed"


def _env_float(name: str, default: float) -> float:
    """Read a non-negative float from env, falling back on junk."""
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value >= 0 else default


def _fmt_secs(secs: float) -> str:
    """Seconds for humans: 60 stays 60, 0.5 stays 0.5."""
    return f"{int(secs)}" if float(secs).is_integer() else f"{secs:g}"


_FLAG_KEYS = {
    "--cmd": "cmd",
    "--timeout": "timeout",
    "--interval": "interval",
    "--maxwait": "maxwait",
    "--fail": "fail",
    "--shell": "shell",
    "--verbose": "verbose",
}

def _parse_flags(tokens, overrides):
    """Apply --flag VALUE pairs into overrides. Returns (lines, error)."""
    lines = []
    last_key = ""
    i = 0
    while i < len(tokens):
        raw = tokens[i]
        key, _, inline = raw.partition("=")
        key = key.lower()

        if key == "--reset":
            overrides.clear()
            lines.append("overrides cleared")
            i += 1
            continue

        if key not in _FLAG_KEYS:
            # Unquoted words after --cmd belong to the command, not to the CLI.
            if last_key == "cmd" and not raw.startswith("-"):
                overrides["cmd"] = f"{overrides.get('cmd', '')} {raw}".strip()
                lines[-1] = f"{last_key} = {overrides['cmd']}"
                i += 1
                continue
            return lines, f"unknown flag: {raw}"

        if inline:
            value = inline
            i += 1
        else:
            if i + 1 >= len(tokens):
                if key == "--verbose":
                    value = "1"
                    i += 1
                else:
                    return lines, f"{key} needs a value"
            else:
                value = tokens[i + 1]
                i += 2

        name = _FLAG_KEYS[key]

        if name in ("timeout", "interval", "maxwait"):
            try:
                number = float(value)
            except ValueError:
                return lines, f"{key} wants a number, got: {value}"
            if number < 0:
                return lines, f"{key} cannot be negative"
            if name != "maxwait" and number == 0:
                return lines, f"{key} must be greater than 0"
            overrides[name] = number

        elif name in ("fail", "shell"):
            lowered = value.strip().lower()
            allowed = ("open", "closed") if name == "fail" else ("sh", "bash", "none")
            if lowered not in allowed:
                return lines, f"{key} must be one of: {'|'.join(allowed)}"
            overrides[name] = lowered

        elif name == "verbose":
            lowered = value.strip().lower()
            if lowered in ("1", "true", "yes", "on"):
                overrides["verbose"] = True
            elif lowered in ("0", "false", "no", "off"):
                overrides["verbose"] = False
            else:
                return lines, f"{key} wants 0 or 1, got: {value}"

        else:  # cmd
            overrides["cmd"] = value.strip()

        last_key = "cmd" if name == "cmd" else ""
        shown = overrides.get(name)
        if isinstance(shown, float):
            shown = _fmt_secs(shown)
        lines.append(f"{name} = {shown}")

    return lines, ""


def _one_line(text: str) -> str:
    """First non-empty line, ANSI stripped, trimmed to MAX_REASON characters."""
    if not text:
        return ""
    for raw in _ANSI.sub("", text).splitlines():
        line = " ".join(raw.split())
        if line:
            if len(line) > MAX_REASON:
                line = line[:MAX_REASON - 3] + "..."
            return line
    return ""


class Check:
    """One command run: kind plus the text that explains it."""

    def __init__(self, kind: str, code: int, reason: str, detail: str):
        self.kind = kind
        self.code = code
        self.reason = reason
        self.detail = detail

    def signature(self) -> str:
        return f"{self.code}:{self.detail}"


class GuardConfig:
    """Resolved env configuration."""

    def __init__(self, overrides=None):
        self.cmd = (os.environ.get("GUARD_CMD") or "").strip()
        self.timeout = _env_float("GUARD_TIMEOUT", 5.0)
        self.interval = _env_float("GUARD_INTERVAL", 60.0)
        self.maxwait = _env_float("GUARD_MAXWAIT", 0.0)
        self.fail = (os.environ.get("GUARD_FAIL") or "open").strip().lower()
        self.shell = (os.environ.get("GUARD_SHELL") or "sh").strip().lower()
        self.verbose = env_bool("GUARD_VERBOSE", True)
        self.overridden = set()

        for key, value in (overrides or {}).items():
            setattr(self, key, value)
            self.overridden.add(key)

        if self.fail not in ("open", "closed"):
            self.fail = "open"
        if self.shell not in ("sh", "bash", "none"):
            self.shell = "sh"
        if self.interval <= 0:
            self.interval = 60.0
        if self.timeout <= 0:
            self.timeout = 5.0

    def active(self) -> bool:
        return bool(self.cmd)


def _run_check(cfg: GuardConfig) -> Check:
    """Execute the command once and classify the outcome."""
    if cfg.shell == "none":
        argv = shlex.split(cfg.cmd)
        if not argv:
            return Check(FAILED, -1, "", "empty command")
    else:
        argv = [cfg.shell, "-c", cfg.cmd]

    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=cfg.timeout,
        )
    except subprocess.TimeoutExpired:
        return Check(FAILED, -1, "", f"timeout after {_fmt_secs(cfg.timeout)}s")
    except (OSError, ValueError) as exc:
        return Check(FAILED, -1, "", str(exc))

    reason = _one_line(proc.stdout)
    if proc.returncode == 0:
        return Check(CLEAR, 0, reason, "")
    if proc.returncode == 1:
        return Check(HELD, 1, reason, "")
    return Check(
        FAILED,
        proc.returncode,
        reason,
        _one_line(proc.stderr) or f"exit {proc.returncode}",
    )


def _green(text: str) -> str:
    colors = getattr(Config, "colors", {}) or {}
    return f"{colors.get('green', '')}{text}{colors.get('reset', '')}"


def _wait_until(deadline: float, reason: str, every: float = 0.0) -> None:
    """Sleep until deadline, printing one hold line per wait period.

    A plain newline-terminated line, not a \\r redraw: the REPL repaints its
    context bar while a turn is held, which erases a redrawn line. One line per
    period always survives in the scrollback, and ^C lands within a second
    because the sleep is sliced.
    """
    interval = round(every or max(1.0, deadline - time.monotonic()), 1)

    print(f"{PREFIX} held: {reason} - next check in "
          f"{_fmt_secs(interval)}s - ^C cancels", flush=True)

    while True:
        rem = deadline - time.monotonic()
        if rem <= 0:
            return
        time.sleep(min(1.0, rem))


def _report_failure(check: Check) -> None:
    if check.code == -1:
        print(f"{PREFIX} check failed ({check.detail}) - passing through", flush=True)
    else:
        print(f"{PREFIX} check failed (exit {check.code}): {check.detail} - passing through",
              flush=True)


def create_plugin(ctx, name="Guard", description="Hold a turn until an external check passes"):
    """External-condition gate for the request loop."""
    state = {
        "armed": True,
        "last": None,          # Check
        "last_ts": 0.0,        # monotonic time of the last command run
        "fail_sig": "",
        "fail_ts": 0.0,
        "overrides": {},       # session-only /guard flag values
    }

    def _remember(check: Check) -> Check:
        state["last"] = check
        state["last_ts"] = time.monotonic()
        return check

    def _report_failure_once(check: Check) -> None:
        sig = check.signature()
        now = time.monotonic()
        if sig == state["fail_sig"] and now - state["fail_ts"] < FAIL_REPEAT_AFTER:
            return
        state["fail_sig"] = sig
        state["fail_ts"] = now
        _report_failure(check)

    def _hold(check: Check, cfg: GuardConfig) -> None:
        """Display the hold, re-check every interval until clear or maxwait."""
        if check.kind == FAILED:
            reason = f"check failed ({check.detail})"
        else:
            reason = check.reason or f"exit {check.code}"
        held_since = time.monotonic()

        try:
            while True:
                if cfg.maxwait and time.monotonic() - held_since >= cfg.maxwait:
                    print(f"{PREFIX} max wait reached ({_fmt_secs(cfg.maxwait)}s) - passing through",
                      flush=True)
                    return

                now = time.monotonic()
                deadline = now + cfg.interval
                if cfg.maxwait:
                    deadline = min(deadline, held_since + cfg.maxwait)
                _wait_until(deadline, reason, every=min(cfg.interval, deadline - now))
                check = _remember(_run_check(cfg))

                if check.kind == CLEAR:
                    if cfg.verbose:
                        print(_green(f"{PREFIX} clear - resuming"), flush=True)
                    return

                if check.kind == HELD:
                    reason = check.reason or "exit 1"
                    continue

                if cfg.fail == "closed":
                    reason = f"check failed ({check.detail})"
                    continue

                _report_failure_once(check)
                return
        except KeyboardInterrupt:
            print(f"{PREFIX} released - held request dropped", flush=True)
            raise

    def _verdict(cfg: GuardConfig) -> Check:
        """Cached verdict, so one interval covers a whole tool loop."""
        last = state["last"]
        if last is not None and time.monotonic() - state["last_ts"] < cfg.interval:
            return last
        return _remember(_run_check(cfg))

    def on_before_ai_processing() -> None:
        cfg = GuardConfig(state["overrides"])
        if not cfg.active() or not state["armed"]:
            return

        check = _verdict(cfg)

        if check.kind == CLEAR:
            state["fail_sig"] = ""
            return

        if check.kind == HELD:
            _hold(check, cfg)
            return

        if cfg.fail == "closed":
            _hold(check, cfg)
            return

        _report_failure_once(check)

    def _status() -> str:
        cfg = GuardConfig(state["overrides"])
        if not cfg.active():
            return (
                f"Guard: inert (GUARD_CMD not set)\n"
                f"Set it, e.g.: export GUARD_CMD='my-check.sh'"
            )

        last = state["last"]
        if last is None:
            last_line = "never run"
        else:
            age = int(time.monotonic() - state["last_ts"])
            what = {
                CLEAR: "clear (0)",
                HELD: f"held (1){': ' + last.reason if last.reason else ''}",
                FAILED: f"failed ({last.detail})",
            }[last.kind]
            last_line = f"{what}, {age}s ago"

        armed = "on" if state["armed"] else "off"
        maxwait = "infinite" if not cfg.maxwait else f"{_fmt_secs(cfg.maxwait)}s"
        mark = lambda key, text: text + (" (session)" if key in cfg.overridden else "")
        return (
            f"Guard status:\n"
            f"- armed: {armed}\n"
            f"- cmd ({mark('shell', cfg.shell)}): {mark('cmd', cfg.cmd) or '(not set)'}\n"
            f"- timeout: {mark('timeout', _fmt_secs(cfg.timeout) + 's')}"
            f"  interval: {mark('interval', _fmt_secs(cfg.interval) + 's')}\n"
            f"- on failure: {mark('fail', cfg.fail)}  max wait: {mark('maxwait', maxwait)}\n"
            f"- last check: {last_line}"
        )

    def handle_guard(args_str: str) -> str:
        try:
            tokens = shlex.split(args_str or "")
        except ValueError as exc:
            return f"Guard: cannot parse arguments ({exc})"

        sub = ""
        rest = tokens
        if tokens and not tokens[0].startswith("-"):
            sub = tokens[0].lower()
            rest = tokens[1:]

        if sub in ("on", "off"):
            state["armed"] = sub == "on"
            state["last"] = None
            return f"Guard {'armed' if state['armed'] else 'disarmed for this session'}"

        if sub not in ("", "status", "check", "set"):
            return f"Guard: unknown subcommand '{sub}'. Try: on, off, check, status"

        lines, error = _parse_flags(rest, state["overrides"])
        if error:
            return f"Guard: {error}"

        if sub == "check":
            cfg = GuardConfig(state["overrides"])
            if not cfg.active():
                return "Guard: inert (no command set)"
            check = _remember(_run_check(cfg))
            if check.kind == CLEAR:
                return f"Guard check: clear (exit 0){' - ' + check.reason if check.reason else ''}"
            if check.kind == HELD:
                return f"Guard check: held (exit 1){' - ' + check.reason if check.reason else ''}"
            return f"Guard check: failed ({check.detail})"

        if lines:
            state["last"] = None
            head = "Guard settings updated (this session):\n" + "\n".join(f"- {l}" for l in lines)
            return head + "\n\n" + _status()

        return _status()

    ctx.register_hook("before_ai_processing", on_before_ai_processing)
    ctx.register_command(
        "/guard", handle_guard,
        description="Hold a turn until an external check passes",
    )

    if Config.debug():
        LogUtils.print("  - before_ai_processing hook")
        LogUtils.print("  - /guard command")
