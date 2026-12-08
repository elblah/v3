"""Tests for the peak-wait gate and /retry at HH:MM.

Two independent features:
  * /peak-wait (ai_cost plugin, before_ai_processing hook) - waits out the
    configured peak-price windows.
  * /retry at HH:MM (core/commands/retry.py) - a plain one-shot scheduler that
    does its own countdown; it never touches the plugin system.
"""

import datetime as _dt
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from aicoder.plugins import ai_cost as ac
from aicoder.core.commands import retry as retry_mod


UTC = _dt.timezone.utc


class FakeDatetime(_dt.datetime):
    """datetime with a fixed now(); everything else delegates to the real one."""

    fixed = None

    @classmethod
    def now(cls, tz=None):
        if tz is not None:
            return cls.fixed.astimezone(tz)
        return cls.fixed


def _patch_now(monkeypatch, module, when):
    FakeDatetime.fixed = when
    monkeypatch.setattr(module, "datetime", FakeDatetime)


class FakeCtx:
    def __init__(self):
        self.hooks = {}
        self.commands = {}

    def register_hook(self, name, fn):
        self.hooks.setdefault(name, []).append(fn)

    def register_command(self, name, fn, desc=None):
        self.commands[name] = fn


def _load(monkeypatch, peak_hours, mult=1.5):
    monkeypatch.setenv("PEAK_MULT", str(mult))
    monkeypatch.setenv("PEAK_HOURS", peak_hours)
    monkeypatch.delenv("PRICE_INPUT", raising=False)
    monkeypatch.delenv("PRICE_OUTPUT", raising=False)
    ctx = FakeCtx()
    ac.create_plugin(ctx)
    return ctx


class FakeStdout:
    def __init__(self, tty=True):
        self.chunks = []
        self.isatty = lambda: tty

    def write(self, text):
        self.chunks.append(text)

    def flush(self):
        pass


# --- peak window math -------------------------------------------------------

def test_in_peak_simple_window(monkeypatch):
    _load(monkeypatch, "01:00-04:00")
    assert ac._in_peak(_dt.datetime(2026, 1, 5, 2, 0, tzinfo=UTC))   # Monday
    assert not ac._in_peak(_dt.datetime(2026, 1, 5, 4, 0, tzinfo=UTC))
    assert not ac._in_peak(_dt.datetime(2026, 1, 5, 0, 59, tzinfo=UTC))


def test_in_peak_wrap_around(monkeypatch):
    _load(monkeypatch, "22:00-01:00")
    assert ac._in_peak(_dt.datetime(2026, 1, 5, 23, 0, tzinfo=UTC))
    assert ac._in_peak(_dt.datetime(2026, 1, 5, 0, 30, tzinfo=UTC))
    assert not ac._in_peak(_dt.datetime(2026, 1, 5, 12, 0, tzinfo=UTC))


def test_in_peak_day_prefix(monkeypatch):
    _load(monkeypatch, "@Sat 08:00-10:00")
    assert ac._in_peak(_dt.datetime(2026, 1, 3, 9, 0, tzinfo=UTC))    # Saturday
    assert not ac._in_peak(_dt.datetime(2026, 1, 2, 9, 0, tzinfo=UTC))  # Friday


def test_peak_end_epoch(monkeypatch):
    _load(monkeypatch, "01:00-04:00")
    _patch_now(monkeypatch, ac, _dt.datetime(2026, 1, 5, 2, 30, 15, tzinfo=UTC))
    end = ac._peak_end_epoch()
    assert end == _dt.datetime(2026, 1, 5, 4, 0, tzinfo=UTC).timestamp()


def test_peak_end_epoch_multiple_windows(monkeypatch):
    _load(monkeypatch, "01:00-03:00,02:00-05:00")
    _patch_now(monkeypatch, ac, _dt.datetime(2026, 1, 5, 2, 30, tzinfo=UTC))
    end = ac._peak_end_epoch()
    assert end == _dt.datetime(2026, 1, 5, 5, 0, tzinfo=UTC).timestamp()


def test_peak_end_epoch_none_when_all_day(monkeypatch):
    _load(monkeypatch, "00:00-12:00,12:00-00:00")  # covers all time
    _patch_now(monkeypatch, ac, _dt.datetime(2026, 1, 5, 2, 30, tzinfo=UTC))
    assert ac._peak_end_epoch() is None


def test_fmt_dur():
    assert ac._fmt_dur(0) == "00:00:00"
    assert ac._fmt_dur(3725) == "01:02:05"
    assert ac._fmt_dur(90061) == "1d 01:01:01"


# --- peak-wait gate ---------------------------------------------------------

def _no_wait(monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("must not wait")
    monkeypatch.setattr(ac, "_wait_until", boom)


def test_gate_noop_when_disarmed(monkeypatch):
    ctx = _load(monkeypatch, "01:00-04:00")
    _no_wait(monkeypatch)
    assert ac._wait_peak is False
    ctx.hooks["before_ai_processing"][0]()  # must be a silent no-op


def test_gate_noop_when_peak_not_configured(monkeypatch):
    monkeypatch.delenv("PEAK_MULT", raising=False)
    monkeypatch.delenv("PEAK_HOURS", raising=False)
    monkeypatch.delenv("PRICE_INPUT", raising=False)
    monkeypatch.delenv("PRICE_OUTPUT", raising=False)
    ctx = FakeCtx()
    ac.create_plugin(ctx)
    _no_wait(monkeypatch)
    ac._set_wait_peak(True)
    ctx.hooks["before_ai_processing"][0]()


def test_gate_off_peak_does_nothing(monkeypatch):
    ctx = _load(monkeypatch, "01:00-04:00")
    _no_wait(monkeypatch)
    ctx.commands["peak-wait"]("on")
    _patch_now(monkeypatch, ac, _dt.datetime(2026, 1, 5, 12, 0, tzinfo=UTC))
    ctx.hooks["before_ai_processing"][0]()
    assert ac._wait_peak is True  # stays armed


def test_gate_waits_to_boundary_and_stays_armed(monkeypatch):
    ctx = _load(monkeypatch, "01:00-04:00")
    ctx.commands["peak-wait"]("on")
    _patch_now(monkeypatch, ac, _dt.datetime(2026, 1, 5, 2, 30, tzinfo=UTC))
    seen = {}
    monkeypatch.setattr(ac, "_wait_until", lambda target, label: seen.update(
        target=target, label=label))
    ctx.hooks["before_ai_processing"][0]()
    assert seen["target"] == _dt.datetime(2026, 1, 5, 4, 0, tzinfo=UTC).timestamp()
    assert ac._wait_peak is True


def test_gate_ctrl_c_cancels_and_disarms(monkeypatch):
    ctx = _load(monkeypatch, "01:00-04:00")
    ctx.commands["peak-wait"]("on")

    def interrupt(*_a, **_k):
        raise KeyboardInterrupt

    _patch_now(monkeypatch, ac, _dt.datetime(2026, 1, 5, 2, 30, tzinfo=UTC))
    monkeypatch.setattr(ac, "_wait_until", interrupt)
    with pytest.raises(KeyboardInterrupt):
        ctx.hooks["before_ai_processing"][0]()
    assert ac._wait_peak is False


def test_peak_wait_on_requires_config(monkeypatch):
    monkeypatch.delenv("PEAK_MULT", raising=False)
    monkeypatch.delenv("PEAK_HOURS", raising=False)
    monkeypatch.delenv("PRICE_INPUT", raising=False)
    monkeypatch.delenv("PRICE_OUTPUT", raising=False)
    ctx = FakeCtx()
    ac.create_plugin(ctx)
    ctx.commands["peak-wait"]("on")
    assert ac._wait_peak is False
    ctx.commands["peak-wait"]("status")  # must not raise


def test_peak_wait_off_disarms(monkeypatch):
    ctx = _load(monkeypatch, "01:00-04:00")
    ctx.commands["peak-wait"]("on")
    assert ac._wait_peak is True
    ctx.commands["peak-wait"]("off")
    assert ac._wait_peak is False


def test_peak_wait_plugin_has_no_retry_hook(monkeypatch):
    """The peak gate must not be wired into /retry at in any way."""
    ctx = _load(monkeypatch, "01:00-04:00")
    assert "arm_defer" not in ctx.hooks
    assert list(ctx.hooks) == ["before_ai_processing"]


# --- peak-wait countdown ----------------------------------------------------

def test_wait_until_non_tty_prints_one_line(monkeypatch, capsys):
    monkeypatch.setattr(ac.sys.stdout, "isatty", lambda: False, raising=False)
    monkeypatch.setattr(ac.time, "time", lambda: 1000.0)
    monkeypatch.setattr(ac.time, "sleep", lambda s: None)
    ac._wait_until(999.0, "07:00 CET")
    out = capsys.readouterr().out
    assert out.count("\n") == 1
    assert "07:00 CET" in out


def test_wait_until_tty_counts_down_in_place(monkeypatch):
    clock = {"t": 1000.0}
    fake = FakeStdout()
    monkeypatch.setattr(ac.sys, "stdout", fake)
    monkeypatch.setattr(ac.time, "time", lambda: clock["t"])
    monkeypatch.setattr(ac.time, "sleep", lambda s: clock.update(t=clock["t"] + s))
    ac._wait_until(1003.0, "07:00 CET")
    ticks = [c for c in fake.chunks if c.startswith("\r\033[2K[peak-wait]")]
    assert len(ticks) == 3
    assert "\n" not in "".join(fake.chunks)
    assert fake.chunks[-1] == "\r\033[2K"


def test_wait_until_tty_ctrl_c_clears_line(monkeypatch):
    fake = FakeStdout()

    def interrupt(_s):
        raise KeyboardInterrupt

    monkeypatch.setattr(ac.sys, "stdout", fake)
    monkeypatch.setattr(ac.time, "time", lambda: 1000.0)
    monkeypatch.setattr(ac.time, "sleep", interrupt)
    with pytest.raises(KeyboardInterrupt):
        ac._wait_until(2000.0, "07:00 CET")
    assert fake.chunks[-1] == "\r\033[2K"


# --- /retry at HH:MM (independent scheduler) --------------------------------

class FakeMessageHistory:
    def get_messages(self):
        return [{"role": "user", "content": "hi"}]


class FakeCommandContext:
    def __init__(self):
        self.message_history = FakeMessageHistory()
        self.input_handler = None
        self.stats = None
        self.command_handler = None
        self.app = None


def _retry_cmd(monkeypatch):
    """RetryCommand whose countdown is captured instead of actually sleeping."""
    seen = {}

    def fake_countdown(target, label):
        seen["target"] = target
        seen["label"] = label

    monkeypatch.setattr(retry_mod, "_countdown", fake_countdown)
    return retry_mod.RetryCommand(FakeCommandContext()), seen


def test_retry_at_today(monkeypatch):
    cmd, seen = _retry_cmd(monkeypatch)
    _patch_now(monkeypatch, retry_mod, _dt.datetime(2026, 1, 5, 6, 0))
    result = cmd.execute(["at", "07:30"])
    assert result.run_api_call is True
    assert seen["target"] == _dt.datetime(2026, 1, 5, 7, 30).timestamp()
    assert "07:30" in seen["label"]


def test_retry_at_rolls_to_tomorrow(monkeypatch):
    cmd, seen = _retry_cmd(monkeypatch)
    _patch_now(monkeypatch, retry_mod, _dt.datetime(2026, 1, 5, 8, 0))
    result = cmd.execute(["at", "07:30"])
    assert result.run_api_call is True
    assert seen["target"] == _dt.datetime(2026, 1, 6, 7, 30).timestamp()
    assert "tomorrow" in seen["label"]


def test_retry_at_bad_time(monkeypatch):
    cmd, seen = _retry_cmd(monkeypatch)
    _patch_now(monkeypatch, retry_mod, _dt.datetime(2026, 1, 5, 6, 0))
    for bad in ["25:00", "07:60", "seven", "07"]:
        result = cmd.execute(["at", bad])
        assert result.run_api_call is False
    assert seen == {}


def test_retry_at_ctrl_c_aborts_without_retrying(monkeypatch):
    cmd, _seen = _retry_cmd(monkeypatch)

    def interrupt(_target, _label):
        raise KeyboardInterrupt

    _patch_now(monkeypatch, retry_mod, _dt.datetime(2026, 1, 5, 6, 0))
    monkeypatch.setattr(retry_mod, "_countdown", interrupt)
    result = cmd.execute(["at", "07:30"])
    assert result.run_api_call is False


def test_retry_at_needs_no_plugin_system(monkeypatch):
    """No context plugin/app attributes exist above - and none are needed."""
    cmd, _seen = _retry_cmd(monkeypatch)
    _patch_now(monkeypatch, retry_mod, _dt.datetime(2026, 1, 5, 6, 0))
    assert cmd.execute(["at", "07:30"]).run_api_call is True


def test_retry_countdown_tty_ticks(monkeypatch):
    clock = {"t": 1000.0}
    fake = FakeStdout()
    monkeypatch.setattr(retry_mod.sys, "stdout", fake)
    monkeypatch.setattr(retry_mod.time, "time", lambda: clock["t"])
    monkeypatch.setattr(retry_mod.time, "sleep",
                        lambda s: clock.update(t=clock["t"] + s))
    retry_mod._countdown(1002.0, "07:30 CET")
    ticks = [c for c in fake.chunks if c.startswith("\r\033[2K[retry]")]
    assert len(ticks) == 2
    assert all("07:30 CET" in c for c in ticks)
    assert fake.chunks[-1] == "\r\033[2K"


def test_retry_countdown_non_tty_prints_one_line(monkeypatch, capsys):
    monkeypatch.setattr(retry_mod.sys.stdout, "isatty", lambda: False,
                        raising=False)
    monkeypatch.setattr(retry_mod.time, "time", lambda: 1000.0)
    monkeypatch.setattr(retry_mod.time, "sleep", lambda s: None)
    retry_mod._countdown(999.0, "07:30 CET")
    out = capsys.readouterr().out
    assert out.count("\n") == 1
    assert "07:30 CET" in out
