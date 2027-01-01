"""Interpreter-start measurement used by main.py's startup report.

The number printed as "Startup time (python start)" comes from /proc/self/stat
(starttime field) compared against CLOCK_BOOTTIME, because nothing of our code
runs before the interpreter finished loading.
"""

import time

import main


def _stat_line(comm: str, starttime_ticks: int) -> str:
    """Build a /proc/<pid>/stat line with the given comm and starttime field.

    Field 22 is starttime; fields 3..21 are filled with zeros, field 1 (pid) too.
    """
    head = f"1234 ({comm}) "
    middle = ["0"] * 19  # fields 3..21
    return head + " ".join(middle) + f" {starttime_ticks} " + "0" * 10


def test_start_ticks_parses_the_starttime_field():
    assert main._start_ticks_from_stat(_stat_line("python3", 4242)) == 4242


def test_start_ticks_survives_spaces_and_parens_in_comm():
    line = _stat_line("my (odd) prog", 77)
    assert main._start_ticks_from_stat(line) == 77


def test_seconds_since_process_start_uses_boottime(monkeypatch):
    ticks = 500 * main.os.sysconf("SC_CLK_TCK")
    line = _stat_line("python3", ticks).encode()

    class _FakeProc:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return line

    monkeypatch.setattr(main, "open", lambda *a, **k: _FakeProc(), raising=False)
    monkeypatch.setattr(time, "clock_gettime",
                        lambda clock: ticks / main.os.sysconf("SC_CLK_TCK") + 2.5)

    elapsed = main._seconds_since_process_start()
    assert elapsed is not None
    assert abs(elapsed - 2.5) < 0.01


def test_seconds_since_process_start_is_none_without_proc(monkeypatch):
    def _boom(*args, **kwargs):
        raise OSError("/proc not mounted")

    monkeypatch.setattr(main, "open", _boom, raising=False)
    assert main._seconds_since_process_start() is None


def test_absurd_elapsed_is_reported_as_none(monkeypatch):
    """A negative or huge value means /proc and boottime disagree: stay silent."""
    ticks = 5000 * main.os.sysconf("SC_CLK_TCK")
    line = _stat_line("python3", ticks).encode()

    class _FakeProc:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return line

    monkeypatch.setattr(main, "open", lambda *a, **k: _FakeProc(), raising=False)
    monkeypatch.setattr(time, "clock_gettime", lambda clock: 0.0)
    assert main._seconds_since_process_start() is None
