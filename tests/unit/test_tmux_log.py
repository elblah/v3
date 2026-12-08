"""Tests for the tmux plugin's opt-in pty logging helpers.

Only the pure filesystem side is covered here: allocating a uniquely named
log file. Starting/stopping the pipe needs a live tmux server and is not
exercised.
"""

import os
import stat

import pytest

from aicoder.plugins import tmux


@pytest.fixture(autouse=True)
def isolated_cwd(tmp_path, monkeypatch):
    """Never let these tests touch the real project directory."""
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_allocates_file_with_timestamp_name(tmp_path):
    log_dir = tmp_path / ".aicoder" / "logs" / "tmux"
    path = tmux._allocate_log_path(str(log_dir))

    assert path is not None
    assert os.path.isfile(path)
    assert os.path.getsize(path) == 0
    name = os.path.basename(path)
    assert name.endswith(".log")
    # YYYY-MM-DD_HHMMSS
    stamp = name[: -len(".log")]
    assert len(stamp) == 17
    assert stamp[4] == "-" and stamp[7] == "-" and stamp[10] == "_"
    assert stamp[11:].isdigit()  # HHMMSS
    assert stamp[:4].isdigit() and stamp[5:7].isdigit() and stamp[8:10].isdigit()


def test_creates_log_dir_if_missing(tmp_path):
    log_dir = tmp_path / "deep" / "nested" / "logs"
    assert not log_dir.exists()

    path = tmux._allocate_log_path(str(log_dir))

    assert path is not None
    assert log_dir.is_dir()


def test_same_second_collisions_get_distinct_files(tmp_path):
    log_dir = tmp_path / "logs"
    paths = [tmux._allocate_log_path(str(log_dir)) for _ in range(5)]

    assert all(p is not None for p in paths)
    assert len(set(paths)) == 5  # all unique
    assert len(list(log_dir.iterdir())) == 5


def test_collision_suffix_is_numeric(tmp_path):
    log_dir = tmp_path / "logs"
    first = tmux._allocate_log_path(str(log_dir))
    second = tmux._allocate_log_path(str(log_dir))

    assert second.endswith("-1.log")
    assert os.path.dirname(first) == os.path.dirname(second)


def test_file_is_not_world_readable(tmp_path):
    """Raw pty output may contain secrets."""
    log_dir = tmp_path / "logs"
    path = tmux._allocate_log_path(str(log_dir))

    mode = stat.S_IMODE(os.stat(path).st_mode)
    assert mode & stat.S_IRGRP == 0
    assert mode & stat.S_IROTH == 0


def test_unwritable_parent_returns_none(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory\n")

    assert tmux._allocate_log_path(str(blocker / "logs")) is None
