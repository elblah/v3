"""Tests for the cache_hit plugin: usage extraction, accumulators, bar segment
and the /cache-hit runtime toggle."""

import importlib
import re

import pytest

from aicoder.core.config import Config
from aicoder.plugins import cache_hit as ch

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def plain(text: str) -> str:
    """Strip ANSI colors so assertions do not depend on styling."""
    return _ANSI.sub("", text or "")


def uses_color(text: str, color_name: str) -> bool:
    """True when `text` contains the current escape for color_name.

    Colors are read at call time: other tests may neutralize Config.colors,
    so hardcoded escape codes would be flaky in a full-suite run.
    """
    esc = Config.colors.get(color_name, "")
    return bool(esc) and esc in (text or "")


class FakeCtx:
    def __init__(self):
        self.hooks = {}
        self.commands = {}

    def register_hook(self, name, fn):
        self.hooks.setdefault(name, []).append(fn)

    def register_command(self, name, fn, desc=""):
        self.commands[name] = fn


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    ch._on_session_change()
    ch._bar_enabled = True
    ch._bar_format = "full"
    monkeypatch.delenv("CACHE_HIT_BAR", raising=False)
    monkeypatch.delenv("CACHE_HIT_BAR_FORMAT", raising=False)
    yield
    ch._on_session_change()
    ch._bar_enabled = True
    ch._bar_format = "full"


@pytest.fixture
def ctx():
    c = FakeCtx()
    ch.create_plugin(c)
    return c


def _usage(hit, total, style="openai"):
    if style == "openai":
        return {"prompt_tokens": total, "completion_tokens": 1,
                "prompt_tokens_details": {"cached_tokens": hit}}
    return {"input_tokens": total - hit, "cache_read_input_tokens": hit,
            "output_tokens": 1}


# --- usage extraction -------------------------------------------------------

def test_openai_hit_extracted():
    assert ch._extract_cache_totals(_usage(600, 1000)) == (600, 1000)


def test_openai_zero_hit_counted_as_full_miss():
    assert ch._extract_cache_totals(_usage(0, 100)) == (0, 100)


def test_openai_missing_cache_fields_skipped():
    assert ch._extract_cache_totals({"prompt_tokens": 100}) == (None, 0)


def test_anthropic_extraction_sums_miss_hit_creation():
    u = {"input_tokens": 50, "cache_read_input_tokens": 700,
         "cache_creation_input_tokens": 250, "output_tokens": 1}
    assert ch._extract_cache_totals(u) == (700, 1000)


def test_anthropic_zero_hit_counted():
    u = {"input_tokens": 50, "cache_read_input_tokens": 0, "output_tokens": 1}
    assert ch._extract_cache_totals(u) == (0, 50)


def test_zero_total_and_non_dict_skipped():
    assert ch._extract_cache_totals(
        {"prompt_tokens": 0, "prompt_tokens_details": {"cached_tokens": 0}}
    ) == (None, 0)
    assert ch._extract_cache_totals("nope") == (None, 0)
    assert ch._extract_cache_totals(None) == (None, 0)


# --- accumulators -----------------------------------------------------------

def test_session_last_and_compaction_views(ctx):
    emit = ctx.hooks["after_usage_data"][0]
    emit(_usage(600, 1000))            # r1: 60%
    emit(_usage(700, 1200, "anthropic"))  # r2: 58.3%

    assert (ch._session_hit, ch._session_total, ch._session_reqs) == (1300, 2200, 2)
    assert (ch._last_hit, ch._last_total) == (700, 1200)
    assert (ch._compact_hit, ch._compact_total) == (1300, 2200)


def test_no_cache_fields_does_not_change_any_view(ctx):
    emit = ctx.hooks["after_usage_data"][0]
    emit(_usage(500, 1000))
    emit({"prompt_tokens": 900})
    assert (ch._session_total, ch._session_reqs) == (1000, 1)
    assert (ch._last_hit, ch._last_total) == (500, 1000)


def test_compaction_resets_only_compaction_view(ctx):
    emit = ctx.hooks["after_usage_data"][0]
    emit(_usage(500, 1000))
    ctx.hooks["after_compaction"][0]()
    assert (ch._compact_hit, ch._compact_total) == (0, 0)
    assert (ch._session_hit, ch._session_total) == (500, 1000)


def test_session_change_resets_everything(ctx):
    emit = ctx.hooks["after_usage_data"][0]
    emit(_usage(500, 1000))
    ctx.hooks["on_session_change"][0]()
    assert ch._session_hit == ch._session_total == ch._session_reqs == 0
    assert ch._last_hit == ch._last_total == 0
    assert ch._compact_hit == ch._compact_total == 0


# --- /stats -----------------------------------------------------------------

def test_stats_reports_all_three_views(ctx):
    emit = ctx.hooks["after_usage_data"][0]
    emit(_usage(500, 1000))
    ctx.hooks["after_compaction"][0]()
    emit(_usage(100, 200))

    lines = "\n".join(ctx.hooks["on_stats"][0](None))
    assert "Session:" in lines and "50.0% (600 / 1,200 tok, 2 reqs)" in lines
    assert "Last req:" in lines and "50.0% (100 / 200 tok)" in lines
    assert "Since compaction:" in lines and "50.0% (100 / 200 tok)" in lines


def test_stats_silent_before_any_cache_data(ctx):
    assert ctx.hooks["on_stats"][0](None) is None


# --- context bar segment ----------------------------------------------------

def test_bar_hidden_before_any_data(ctx):
    assert ctx.hooks["on_context_bar"][0]() is None


def test_bar_shows_session_and_last(ctx):
    emit = ctx.hooks["after_usage_data"][0]
    emit(_usage(800, 1000))
    emit(_usage(900, 1000))

    out = ctx.hooks["on_context_bar"][0]()
    assert "hit 90% (85%)" in plain(out)
    assert not uses_color(out, "brightRed")  # drop is only 5 points


def test_bar_last_only_when_last_request_known(ctx):
    ch._session_hit, ch._session_total = 800, 1000
    ch._last_hit = ch._last_total = 0
    out = ctx.hooks["on_context_bar"][0]()
    assert "hit 80%" in plain(out) and "(" not in plain(out)


def test_bar_last_turns_red_on_hard_drop(ctx):
    emit = ctx.hooks["after_usage_data"][0]
    emit(_usage(900, 1000))
    emit(_usage(0, 1000))          # cache break: full miss

    out = ctx.hooks["on_context_bar"][0]()
    assert f"{Config.colors['brightRed']}0%" in out
    assert plain(out).strip() == "hit 0% (45%)", plain(out)


def test_bar_no_red_when_drop_is_small(ctx):
    emit = ctx.hooks["after_usage_data"][0]
    emit(_usage(900, 1000))
    emit(_usage(800, 1000))        # 85% vs 80%: within threshold

    out = ctx.hooks["on_context_bar"][0]()
    assert "hit 80% (85%)" in plain(out)
    assert not uses_color(out, "brightRed")


def test_bar_no_red_during_early_warmup(ctx):
    emit = ctx.hooks["after_usage_data"][0]
    emit(_usage(0, 1000))
    emit(_usage(0, 1000))
    out = ctx.hooks["on_context_bar"][0]()
    assert plain(out).strip() == "hit 0% (0%)", plain(out)
    assert not uses_color(out, "brightRed")


def test_hard_drop_threshold():
    assert ch._is_hard_drop(87, 72) is True
    assert ch._is_hard_drop(87, 73) is False
    assert ch._is_hard_drop(0, 0) is False


# --- bar formats ------------------------------------------------------------

def test_compact_format_drops_the_hit_label(ctx):
    emit = ctx.hooks["after_usage_data"][0]
    emit(_usage(800, 1000))
    emit(_usage(900, 1000))

    full = plain(ctx.hooks["on_context_bar"][0]()).strip()
    ctx.commands["cache-hit"]("bar format compact")
    out = plain(ctx.hooks["on_context_bar"][0]()).strip()
    assert out == "90% (85%)", out
    assert full == "hit 90% (85%)", full
    assert len(out) < len(full)


def test_compact_format_turns_red_on_hard_drop(ctx):
    emit = ctx.hooks["after_usage_data"][0]
    emit(_usage(900, 1000))
    emit(_usage(0, 1000))
    ctx.commands["cache-hit"]("bar format compact")

    out = ctx.hooks["on_context_bar"][0]()
    assert plain(out).strip() == "0% (45%)"
    assert f"{Config.colors['brightRed']}0%" in out


def test_compact_format_never_red_when_drop_small(ctx):
    emit = ctx.hooks["after_usage_data"][0]
    emit(_usage(900, 1000))
    emit(_usage(800, 1000))
    ctx.commands["cache-hit"]("bar format compact")

    out = ctx.hooks["on_context_bar"][0]()
    assert plain(out).strip() == "80% (85%)"
    assert not uses_color(out, "brightRed")


def test_format_full_is_the_default(ctx):
    emit = ctx.hooks["after_usage_data"][0]
    emit(_usage(800, 1000))
    emit(_usage(900, 1000))
    out = ctx.hooks["on_context_bar"][0]()
    assert plain(out).strip() == "hit 90% (85%)"


# --- range colors -----------------------------------------------------------

def test_rate_color_bands():
    c = Config.colors
    assert ch._rate_color(100) == c["green"]
    assert ch._rate_color(85) == c["green"]
    assert ch._rate_color(84.9) == c["yellow"]
    assert ch._rate_color(50) == c["yellow"]
    assert ch._rate_color(49.9) == c["red"]
    assert ch._rate_color(0) == c["red"]


def test_bar_leading_green_when_high_and_parens_dim(ctx):
    emit = ctx.hooks["after_usage_data"][0]
    emit(_usage(800, 1000))
    emit(_usage(900, 1000))

    out = ctx.hooks["on_context_bar"][0]()
    assert f"{Config.colors['green']}90%" in out
    assert f"{Config.colors['dim']} (85%)" in out
    assert not uses_color(out, "yellow") and not uses_color(out, "red")


def test_bar_red_when_hit_rate_is_low(ctx):
    emit = ctx.hooks["after_usage_data"][0]
    emit(_usage(0, 1000))
    emit(_usage(0, 1000))

    out = ctx.hooks["on_context_bar"][0]()
    assert f"{Config.colors['red']}0%" in out
    assert not uses_color(out, "green") and not uses_color(out, "yellow")


def test_bar_leading_colored_by_its_own_range_parens_dim(ctx):
    emit = ctx.hooks["after_usage_data"][0]
    emit(_usage(9000, 10000))
    emit(_usage(750, 1000))        # session 89%, last 75% -> leading yellow

    out = ctx.hooks["on_context_bar"][0]()
    assert f"{Config.colors['yellow']}75%" in out
    assert f"{Config.colors['dim']} (89%)" in out
    assert f"{Config.colors['green']}89%" not in out
    assert not uses_color(out, "brightRed")  # drop under HARD_DROP_POINTS


def test_hard_drop_overrides_the_range_color(ctx):
    emit = ctx.hooks["after_usage_data"][0]
    emit(_usage(9500, 10000))
    emit(_usage(750, 1000))        # 17 point drop

    out = ctx.hooks["on_context_bar"][0]()
    assert f"{Config.colors['brightRed']}75%" in out
    assert f"{Config.colors['yellow']}75%" not in out


def test_command_format_switch_and_status(ctx):
    out = plain(ctx.commands["cache-hit"]("bar format compact"))
    assert "bar: on" in out and "compact" in out, out
    out = plain(ctx.commands["cache-hit"]("bar status"))
    assert "compact" in out and "46% (64%)" in out, out
    out = plain(ctx.commands["cache-hit"]("bar format full"))
    assert "full" in out, out
    out = plain(ctx.commands["cache-hit"]("bar format"))
    assert "Formats: full | compact" in out, out


def test_command_format_rejects_unknown(ctx):
    out = plain(ctx.commands["cache-hit"]("bar format tiny"))
    assert "Unknown format: tiny" in out
    assert ch._bar_format == "full"


def test_env_sets_compact_format(monkeypatch):
    monkeypatch.setenv("CACHE_HIT_BAR_FORMAT", "compact")
    importlib.reload(ch)
    assert ch._bar_format == "compact"


def test_env_unknown_format_falls_back_to_full(monkeypatch):
    monkeypatch.setenv("CACHE_HIT_BAR_FORMAT", "nonsense")
    importlib.reload(ch)
    assert ch._bar_format == "full"


# --- /cache-hit command -----------------------------------------------------

def test_command_registered(ctx):
    assert "cache-hit" in ctx.commands


def test_command_status_reports_on(ctx):
    out = plain(ctx.commands["cache-hit"]("status"))
    assert out.startswith("[cache-hit] bar: on"), out


def test_command_bar_off_hides_bar_and_on_shows_it(ctx):
    emit = ctx.hooks["after_usage_data"][0]
    emit(_usage(800, 1000))

    out = plain(ctx.commands["cache-hit"]("bar off"))
    assert "bar: off" in out
    assert ctx.hooks["on_context_bar"][0]() is None

    out = plain(ctx.commands["cache-hit"]("bar on"))
    assert "bar: on" in out
    assert plain(ctx.hooks["on_context_bar"][0]()) == "hit 80% (80%)"


def test_command_bare_and_bar_alone_show_status(ctx):
    bare = plain(ctx.commands["cache-hit"](""))
    assert bare.startswith("[cache-hit] bar: on"), bare
    assert "Usage: /cache-hit bar on|off|format full|compact|status" in bare
    assert plain(ctx.commands["cache-hit"]("status")).startswith("[cache-hit] bar:")
    assert plain(ctx.commands["cache-hit"]("bar")).startswith("[cache-hit] bar:")


def test_command_off_keeps_stats_working(ctx):
    emit = ctx.hooks["after_usage_data"][0]
    emit(_usage(800, 1000))
    ctx.commands["cache-hit"]("off")
    assert ctx.hooks["on_stats"][0](None) is not None


def test_command_rejects_unknown_subcommand(ctx):
    out = plain(ctx.commands["cache-hit"]("nonsense"))
    assert "Unknown command" in out
    assert ch._bar_enabled is True


# --- env default ------------------------------------------------------------

def test_bar_enabled_by_default(monkeypatch):
    monkeypatch.delenv("CACHE_HIT_BAR", raising=False)
    importlib.reload(ch)
    assert ch._bar_enabled is True


def test_env_can_disable_bar_by_default(monkeypatch):
    monkeypatch.setenv("CACHE_HIT_BAR", "0")
    importlib.reload(ch)
    assert ch._bar_enabled is False


# --- parens stay dim --------------------------------------------------------

def test_session_rate_in_parens_is_dim_not_range_colored(ctx):
    emit = ctx.hooks["after_usage_data"][0]
    emit(_usage(0, 1000))          # big miss pulls the session rate down
    emit(_usage(90, 100))          # last request back at 90%

    out = ctx.hooks["on_context_bar"][0]()
    assert plain(out).strip() == "hit 90% (8%)", plain(out)
    for name in ("red", "yellow", "green"):
        assert f"{Config.colors[name]}8%" not in out
    assert f"{Config.colors['dim']} (8%)" in out
