"""
quiet.py - minimal display: assistant chat text plus a tool counter

While quiet mode is ON this plugin owns builtins.print and decides what gets
through:

    kept     streamed assistant text   print(..., end="")
    kept     stderr output             errors and warnings
    kept     user-turn output          slash commands, notices before the prompt
    kept     the plugin's own lines    counter, the blank lines around a prompt
    dropped  everything else           tool headers/args/previews/results,
                                       context bar, AI prefix, blank lines

Tool output vanishes by construction (a whitelist, not a noise list), so no
per-tool print site can leak something by accident.  Chat text still streams
live; only the tool block is collapsed into one count line.

Blocks never touch: one empty line separates text -> count -> text -> prompt,
and one empty line follows the user's own prompt line once the message is sent.
Streamed text may already end with its own newlines (models like to emit a
trailing blank line); those newlines are counted, so a block still ends with
exactly one empty line and never with two.

Quiet mode also turns yolo ON (no approval prompts) and the "thinking..."
indicator OFF.  Both previous values come back when quiet is switched off.

Runtime (session-only):
    /quiet              status
    /quiet on|off|toggle
Env:
    QUIET=1             start with quiet display ON
    QUIET_LANG=pl       force the counter's language (default: system locale)
"""

import builtins
import os
import re
import sys

from aicoder.core.config import Config
from aicoder.utils.bool_utils import env_bool, TRUTHY, FALSY

_ORIG_PRINT = builtins.print  # the real print, captured before we patch it
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

# Count line per system language: (one tool, many tools).  Languages with hard
# plural rules use a phrasing that avoids them ("tools executed: N").
_COUNT_LABELS = {
    "en": ("1 tool executed.", "{n} tools executed."),
    "pl": ("Wykonano narzędzi: {n}", "Wykonano narzędzi: {n}"),
    "de": ("1 Werkzeug ausgeführt.", "{n} Werkzeuge ausgeführt."),
    "fr": ("1 outil exécuté.", "{n} outils exécutés."),
    "es": ("1 herramienta ejecutada.", "{n} herramientas ejecutadas."),
    "it": ("1 strumento eseguito.", "{n} strumenti eseguiti."),
    "pt": ("1 ferramenta executada.", "{n} ferramentas executadas."),
    "nl": ("1 tool uitgevoerd.", "{n} tools uitgevoerd."),
    "ru": ("Выполнено инструментов: {n}", "Выполнено инструментов: {n}"),
    "uk": ("Виконано інструментів: {n}", "Виконано інструментів: {n}"),
    "cs": ("1 nástroj spuštěn.", "{n} nástrojů spuštěno."),
    "sv": ("1 verktyg kördes.", "{n} verktyg kördes."),
    "tr": ("1 araç çalıştırıldı.", "{n} araç çalıştırıldı."),
    "zh": ("已执行 {n} 个工具", "已执行 {n} 个工具"),
    "ja": ("{n} 個のツールを実行しました", "{n} 個のツールを実行しました"),
    "ko": ("도구 {n}개 실행됨", "도구 {n}개 실행됨"),
}


def _detect_lang() -> str:
    """System language as a two-letter code; QUIET_LANG wins over the locale."""
    raw = os.environ.get("QUIET_LANG", "")
    if not raw:
        for var in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
            raw = os.environ.get(var, "")
            if raw:
                break
    raw = raw.split(":")[0].split(".")[0].split("@")[0]
    if not raw or raw in ("C", "POSIX"):
        return "en"
    lang = raw.replace("-", "_").split("_")[0].lower()
    return lang if lang in _COUNT_LABELS else "en"


def _is_noise(text: str) -> bool:
    """Interface lines dropped even while it is the user's turn."""
    plain = _ANSI_RE.sub("", text).strip()
    if plain.startswith("Ctx:"):
        return True
    return "%" in plain and ("█" in plain or "░" in plain)  # context bar


def create_plugin(ctx):
    state = {
        "enabled": env_bool("QUIET"),
        "total": 0,          # tool calls not reported on screen yet
        "painted": False,    # the live counter owns the current line
        "midline": False,    # cursor sits mid-line (streamed text or counter)
        "text_open": False,  # a streamed text block is on screen, unseparated
        "text_nl": 0,        # newlines the streamed text already ended with
        "user_turn": True,   # True while the prompt waits for the user
        "prompt_shown": False,  # the prompt line is on screen, answer not sent
        "prev_yolo": None,
        "prev_thinking": None,
    }

    def _write(text: str) -> None:
        try:
            sys.stdout.write(text)
            sys.stdout.flush()
        except Exception:
            pass

    def _own(text: str, color: str = None) -> None:
        """Print one of our own lines with the real print."""
        if color:
            _ORIG_PRINT(f"{Config.colors[color]}{text}{Config.colors['reset']}", flush=True)
        else:
            _ORIG_PRINT(text, flush=True)

    def _end_text() -> None:
        """Close a streamed text block and leave one empty line behind it."""
        if not state["text_open"]:
            return
        # The text itself may have ended with newlines already (one blank line
        # is two newlines); only the missing part of the separator is added.
        missing = 2 - state["text_nl"]
        if missing > 0:
            _write("\n" * missing)
        state["midline"] = False
        state["text_open"] = False
        state["text_nl"] = 0

    def _streamed(text: str) -> None:
        """Assistant text is about to stream: close the counter line first."""
        if state["painted"]:
            state["total"] = 0   # the count is already on screen
            state["painted"] = False
            _write("\n\n")       # end the count line + one empty line
            state["text_nl"] = 0
        stripped = text.rstrip("\n")
        if stripped:
            state["text_nl"] = len(text) - len(stripped)
        else:
            state["text_nl"] += len(text)   # chunk is pure newlines
        state["midline"] = not text.endswith("\n")
        state["text_open"] = True

    def _quiet_print(*args, **kwargs):
        """builtins.print replacement: keep the whitelist, drop the rest."""
        if not state["enabled"] or kwargs.get("file") not in (None, sys.stdout):
            return _ORIG_PRINT(*args, **kwargs)
        text = " ".join(str(a) for a in args)
        if kwargs.get("end", "\n") == "":
            _streamed(text)
            return _ORIG_PRINT(*args, **kwargs)   # streamed chat text
        if state["user_turn"] and not _is_noise(text):
            return _ORIG_PRINT(*args, **kwargs)   # slash commands, notices
        return None

    builtins.print = _quiet_print

    def _label(total: int) -> str:
        one, many = _COUNT_LABELS[_detect_lang()]
        template = one if total == 1 else many
        return template.format(n=total)

    def _paint() -> None:
        """Repaint the live counter in place (terminal only)."""
        total = state["total"]
        out = sys.stdout
        if total <= 0:
            return
        try:
            if not out.isatty():
                return
        except Exception:
            return
        if state["painted"]:
            prefix = "\r\x1b[K"      # erase the old count, write the new one
        else:
            _end_text()              # text above the count needs its blank line
            prefix = ""
        out.write(f"{prefix}{Config.colors['yellow']}{_label(total)}{Config.colors['reset']}")
        out.flush()
        state["painted"] = True
        state["midline"] = True

    def _close() -> None:
        state["painted"] = False
        state["midline"] = False
        _write("\n")

    def _flush() -> None:
        """Tool block ended: leave exactly one count line on screen."""
        total = state["total"]
        state["total"] = 0
        if state["painted"]:
            _close()                 # the count is already on screen
        elif total > 0:
            _end_text()              # blank line between text and the count
            _own(_label(total), color="yellow")

    def _overrides(on: bool) -> None:
        """Quiet implies: no approval prompts, no "thinking..." indicator."""
        if on:
            if state["prev_yolo"] is None:
                state["prev_yolo"] = Config.yolo_mode()
            if state["prev_thinking"] is None:
                state["prev_thinking"] = Config.show_thinking()
            Config.set_yolo_mode(True)
            Config.set_show_thinking(False)
        else:
            if state["prev_yolo"] is not None:
                Config.set_yolo_mode(state["prev_yolo"])
                state["prev_yolo"] = None
            if state["prev_thinking"] is not None:
                Config.set_show_thinking(state["prev_thinking"])
                state["prev_thinking"] = None

    def _set_enabled(on: bool) -> None:
        on = bool(on)
        if on == state["enabled"]:
            return
        state["enabled"] = on
        _flush()
        if state["midline"]:
            _write("\n")
            state["midline"] = False
        state["text_open"] = False
        state["text_nl"] = 0
        _overrides(on)

    def _on_tool_end(tool_name, arguments, result):
        """Count the call: failed calls count like any other, silently."""
        if not state["enabled"]:
            return None
        state["total"] += 1
        _paint()
        return None

    def _on_after_ai(has_tool_calls=None):
        if not state["enabled"]:
            return None
        if not has_tool_calls:
            _flush()
            if state["midline"]:
                _write("\n")
                state["midline"] = False
            state["text_open"] = False   # the answer ended; prompt adds the blank
            state["text_nl"] = 0
        return None

    def _on_before_user_prompt():
        state["user_turn"] = True
        if state["enabled"]:
            _flush()
            if state["midline"]:
                _write("\n")
                state["midline"] = False
            state["text_open"] = False
            state["text_nl"] = 0
        return None

    def _on_prompt_available():
        state["user_turn"] = True
        if state["enabled"] and state["midline"]:
            _write("\n")       # close the line before the blank separator
            state["midline"] = False
        state["text_open"] = False
        state["text_nl"] = 0
        if state["enabled"]:
            _own("")           # always an empty line before the user prompt
        state["prompt_shown"] = True
        return None

    def _on_before_ai_processing():
        state["user_turn"] = False
        return None

    def _on_user_message_added(message=None):
        """The user's turn ends when the message enters history.

        Fires before the AI turn's first hook, so lines printed by plugins
        hooked on before_ai_processing (cache_monitor and friends) are already
        filtered, whatever the plugin load order happens to be.
        """
        state["user_turn"] = False
        if state["enabled"] and state["prompt_shown"]:
            _write("\n")       # empty line after the typed prompt line
        state["prompt_shown"] = False
        return None

    def _status() -> str:
        return f"[quiet] {'ON' if state['enabled'] else 'OFF'} (session-only)"

    def _on_quiet_command(args_str: str) -> str:
        parts = args_str.strip().split()
        if not parts:
            return _status()
        cmd = parts[0].lower()
        if cmd == "toggle":
            _set_enabled(not state["enabled"])
        elif cmd in TRUTHY:
            _set_enabled(True)
        elif cmd in FALSY:
            _set_enabled(False)
        else:
            return "[quiet] usage: /quiet [on|off|toggle]"
        return _status()

    if state["enabled"]:
        _overrides(True)

    ctx.register_hook("after_single_tool_execution", _on_tool_end)
    ctx.register_hook("after_ai_processing", _on_after_ai)
    ctx.register_hook("before_user_prompt", _on_before_user_prompt)
    ctx.register_hook("on_prompt_available", _on_prompt_available)
    ctx.register_hook("before_ai_processing", _on_before_ai_processing)
    ctx.register_hook("after_user_message_added", _on_user_message_added)
    ctx.register_command(
        "quiet",
        _on_quiet_command,
        "quiet display: chat text plus a tool counter (session-only)",
    )
    return {}
