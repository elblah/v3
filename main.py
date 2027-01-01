#!/usr/bin/env python3
"""
AI Coder - Fast, lightweight AI-assisted development that runs anywhere
Main entry point - synchronous version
"""

import sys
import os
import time


def _start_ticks_from_stat(stat_text: str) -> int:
    """Return field 22 (starttime, clock ticks since boot) of a /proc/<pid>/stat line.

    The comm field (field 2) may hold spaces and parens, so the split starts
    after its last ')': the remaining text begins at field 3, making the
    starttime field index 22 - 3 = 19.
    """
    return int(stat_text[stat_text.rindex(")") + 2:].split()[19])


def _seconds_since_process_start():
    """Seconds between process exec and this call, or None if unmeasurable.

    This is the only way to see interpreter start: everything before main.py
    (python binary, site, bytecode loading) runs before any of our code.
    """
    try:
        with open("/proc/self/stat", "rb") as handle:
            stat_text = handle.read().decode("ascii", "replace")
        started = _start_ticks_from_stat(stat_text) / os.sysconf("SC_CLK_TCK")
        elapsed = time.clock_gettime(time.CLOCK_BOOTTIME) - started
    except (OSError, ValueError, IndexError, AttributeError):
        return None
    # A value outside this range means /proc and CLOCK_BOOTTIME disagree
    # (suspend accounting, exotic kernel): prefer silence over a wrong number.
    return elapsed if 0.0 <= elapsed <= 30.0 else None


# Stamp taken before any project import so the report can show the three phases.
_PYTHON_START = _seconds_since_process_start()

# Earliest moment before project code: set AICODER_START_TIME if shell didn't
_AICODER_START_SET_BY_SHELL = "AICODER_START_TIME" in os.environ
if not _AICODER_START_SET_BY_SHELL:
    os.environ["AICODER_START_TIME"] = str(time.time())

# Env files must be in the process environment before the API client class is
# bound: `aicoder.core.aicoder` picks it from API_PROVIDER at import time, and
# the config wizard writes that variable into `.aicoder/env`.
from aicoder.core.env_files import load_env_files  # noqa: E402

load_env_files()

from aicoder.core.aicoder import AICoder  # noqa: E402
from aicoder.core.config import Config  # noqa: E402
from aicoder.utils.log import LogUtils, LogOptions  # noqa: E402


def main():
    """Main entry point"""

    # Show startup info
    if Config.debug():
        LogUtils.success("AI Coder starting in debug mode")

    # Create and run AI Coder
    app = AICoder()

    try:
        app.initialize()

        # Calculate and display startup time (only in TTY)
        start_time_str = os.environ.get("AICODER_START_TIME")
        if start_time_str and sys.stderr.isatty():
            try:
                start_time = float(start_time_str)
                current_time = time.time()
                startup_time = current_time - start_time
                label = "total" if _AICODER_START_SET_BY_SHELL else "app loading"
                # How long the interpreter itself took before main.py ran
                # (python binary + site + bytecode): invisible until now.
                if _PYTHON_START is not None:
                    LogUtils.printc(
                        f"Startup time (python start): {_PYTHON_START:.2f}s",
                        color="brightCyan", stderr=True)
                LogUtils.printc(f"Startup time ({label}): {startup_time:.2f}s", color="brightCyan", stderr=True)
            except ValueError:
                pass

        app.run()
    except KeyboardInterrupt:
        LogUtils.print("\n👋 Goodbye!")
        sys.exit(0)
    except Exception as e:
        LogUtils.error(f"Fatal error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
