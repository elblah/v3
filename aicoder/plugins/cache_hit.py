"""
Cache Hit Plugin

Tracks cache hit percentage from usage objects across three views:

- Session:          rolling token-weighted hit rate since /new or /load
- Last req:         hit rate of the most recent request
- Since compaction: rolling rate reset on after_compaction — shows provider
                    cache health on the current conversation

Shows these in /stats output (on_stats hook), active by default.

The context bar shows one segment, on by default. The leading number is the
CURRENT value (the last request, like a live gauge); the session rate sits in
parens. Two formats:

    full     hit 92% (87%)   labelled with 'hit'
    compact  92% (87%)       numbers only

The leading (last-request) number is colored by range: green at 85% and up,
yellow down to 50%, red below. It turns bright red when it drops hard below
the session rate (cache break: compaction, prompt rebuild, edit), which
overrides the range color. The session rate in parens is dim, never colored:
only the leading number carries the signal.

Runtime control (in-memory, no cache break — never touches the system prompt):
    /cache-hit bar on|off
    /cache-hit bar format full|compact
    /cache-hit bar status

Token semantics (per provider, mirrors ai_cost.py):
- OpenAI:  prompt_tokens = TOTAL input; cached = prompt_tokens_details.cached_tokens
- Anthropic: input_tokens = miss only; cache_read_input_tokens; cache_creation_input_tokens

Env:
    CACHE_HIT_BAR=0            hide the context bar segment (default: on)
    CACHE_HIT_BAR_FORMAT=...   full (default) | compact
"""

import os

from aicoder.core.config import Config
from aicoder.utils.bool_utils import env_bool

# Points below the session rate that count as a hard drop (cache break).
HARD_DROP_POINTS = 15

# Range colors for a hit rate: >= GOOD_POINTS is green, >= OK_POINTS yellow,
# below that red. High is good here, the opposite of context usage.
GOOD_POINTS = 85
OK_POINTS = 50

# Bar segment on/off, toggled at runtime by /cache-hit bar on|off.
_bar_enabled = env_bool("CACHE_HIT_BAR", True)

# Bar formats: 'full' = 'hit 92% (87%)', 'compact' = '92% (87%)'.
# Leading number = last request (current), parens = session rate.
BAR_FORMATS = ("full", "compact")

# Format templates shown by /cache-hit bar status.
_FORMAT_HINTS = {
    "full": "hit 46% (64%)",
    "compact": "46% (64%)",
}


def _initial_format():
    raw = (os.environ.get("CACHE_HIT_BAR_FORMAT") or "").strip().lower()
    return raw if raw in BAR_FORMATS else "full"


_bar_format = _initial_format()

_session_hit = 0
_session_total = 0
_session_reqs = 0
_last_hit = 0
_last_total = 0
_compact_hit = 0
_compact_total = 0


def _extract_cache_totals(usage):
    """Return (hit_tokens, total_input_tokens) for one usage dict.

    Returns (None, 0) if cache data is missing or unusable — i.e. provider
    never reported cache fields, or total is 0. A request that reports
    cache fields with 0 cached tokens is a real full-miss and counts as
    (0, total) — skipping it would inflate the rate.
    Total counts only input tokens; hit rate = hit / total.
    """
    if not isinstance(usage, dict):
        return None, 0

    if "cache_read_input_tokens" in usage or "cache_creation_input_tokens" in usage:
        # Anthropic-style: input_tokens = miss only
        hit = usage.get("cache_read_input_tokens") or 0
        miss = usage.get("input_tokens") or 0
        creation = usage.get("cache_creation_input_tokens") or 0
        total = miss + hit + creation
    else:
        # OpenAI-style: prompt_tokens includes cached
        if ("prompt_tokens_details" not in usage
                and "prompt_cache_hit_tokens" not in usage):
            return None, 0
        ptd = usage.get("prompt_tokens_details") or {}
        hit = ptd.get("cached_tokens") or usage.get("prompt_cache_hit_tokens") or 0
        total = usage.get("prompt_tokens") or 0

    if total <= 0:
        return None, 0
    return int(hit), int(total)


def _on_usage_data(usage) -> None:
    global _session_hit, _session_total, _session_reqs, _last_hit, _last_total
    global _compact_hit, _compact_total
    hit, total = _extract_cache_totals(usage)
    if hit is None:
        return
    _session_hit += hit
    _session_total += total
    _session_reqs += 1
    _last_hit, _last_total = hit, total
    _compact_hit += hit
    _compact_total += total


def _on_session_change(*_args, **_kwargs) -> None:
    global _session_hit, _session_total, _session_reqs, _last_hit, _last_total
    global _compact_hit, _compact_total
    _session_hit = _session_total = _session_reqs = 0
    _last_hit = _last_total = 0
    _compact_hit = _compact_total = 0


def _on_after_compaction(*_args, **_kwargs) -> None:
    global _compact_hit, _compact_total
    _compact_hit = 0
    _compact_total = 0


def _on_stats(stats):
    """Contribute lines to /stats output."""
    if _session_total <= 0:
        return None
    lines = [
        "--- Cache Hit ---",
        f"  {'Session:':<17}{_session_hit / _session_total * 100:.1f}%"
        f" ({_session_hit:,} / {_session_total:,} tok, {_session_reqs} reqs)",
    ]
    if _last_total > 0:
        lines.append(
            f"  {'Last req:':<17}{_last_hit / _last_total * 100:.1f}%"
            f" ({_last_hit:,} / {_last_total:,} tok)"
        )
    if _compact_total > 0:
        lines.append(
            f"  {'Since compaction:':<17}{_compact_hit / _compact_total * 100:.1f}%"
            f" ({_compact_hit:,} / {_compact_total:,} tok)"
        )
    return lines


def _is_hard_drop(session_pct: float, last_pct: float) -> bool:
    """True when the last request fell well below the session rate."""
    return session_pct - last_pct >= HARD_DROP_POINTS


def _rate_color(pct: float) -> str:
    """Range color for a cache hit rate: high is good, low is bad.

    Inverted against the context bar (where a big number is a warning):
    for cache hit, green sits at the top.
    """
    if pct >= GOOD_POINTS:
        return Config.colors["green"]
    if pct >= OK_POINTS:
        return Config.colors["yellow"]
    return Config.colors["red"]


def _on_context_bar():
    """Context bar segment, hidden until first data.

    The leading number is the current (last request) hit rate, the session
    rate goes in parens:
        full:    'hit 92% (87%)'
        compact: '92% (87%)'

    The leading number is colored by range (green >= GOOD_POINTS, yellow down
    to OK_POINTS, red below). A hard drop overrides it with bright red: a
    break is worth flagging even when the rate is still high. The session
    rate in parens is dim, never range-colored.
    """
    if not _bar_enabled or _session_total <= 0:
        return None
    c = Config.colors
    pct = _session_hit / _session_total * 100
    label = "hit " if _bar_format == "full" else ""
    if _last_total <= 0:
        # Defensive: a counted request always fills both views.
        return f"{c['dim']}{label}{_rate_color(pct)}{pct:.0f}%{c['reset']}"
    last_pct = _last_hit / _last_total * 100
    if _is_hard_drop(pct, last_pct):
        lead_color = c["brightRed"]
    else:
        lead_color = _rate_color(last_pct)
    return (
        f"{c['dim']}{label}"
        f"{lead_color}{last_pct:.0f}%"
        f"{c['dim']} ({pct:.0f}%){c['reset']}"
    )



def _on_cache_hit_command(args: str) -> str:
    """Runtime control: /cache-hit bar on|off|format <full|compact>|status."""
    global _bar_enabled, _bar_format
    c = Config.colors
    parts = (args or "").strip().lower().split()
    usage = "Usage: /cache-hit bar on|off|format full|compact|status"

    def _state() -> str:
        if _bar_enabled:
            return (
                f"{c['brightCyan']}on{c['reset']} "
                f"[{_bar_format}: {_FORMAT_HINTS[_bar_format]}]"
            )
        return f"{c['dim']}off (bar segment hidden){c['reset']}"

    header = f"{c['bold']}[cache-hit]{c['reset']} bar: "

    if parts and parts[0] == "bar":
        parts = parts[1:]
        # '/cache-hit bar' alone: state only, no usage banner.
        if not parts:
            return f"{header}{_state()}"

    sub = parts[0] if parts else "status"
    if sub in ("status", "help"):
        return f"{header}{_state()}\n{usage}"

    if sub in ("on", "1", "true", "yes"):
        _bar_enabled = True
    elif sub in ("off", "0", "false", "no"):
        _bar_enabled = False
    elif sub in ("format", "fmt"):
        if len(parts) < 2:
            return (
                f"{c['bold']}[cache-hit]{c['reset']} bar: {_state()}\n"
                f"Formats: {' | '.join(BAR_FORMATS)}\n{usage}"
            )
        wanted = parts[1]
        if wanted not in BAR_FORMATS:
            return f"Unknown format: {wanted}\nFormats: {' | '.join(BAR_FORMATS)}"
        _bar_format = wanted
    else:
        return f"Unknown command: {args.strip()}\n{usage}"
    return f"{c['bold']}[cache-hit]{c['reset']} bar: {_state()}"


def create_plugin(ctx):
    def _reset(*_args, **_kwargs):
        _on_session_change()

    ctx.register_hook("after_usage_data", _on_usage_data)
    ctx.register_hook("on_session_change", _reset)
    ctx.register_hook("after_compaction", _on_after_compaction)
    ctx.register_hook("on_stats", _on_stats)
    ctx.register_hook("on_context_bar", _on_context_bar)
    ctx.register_command(
        "cache-hit",
        _on_cache_hit_command,
        "Cache hit bar segment: bar on|off|format full|compact|status",
    )
    return {}
