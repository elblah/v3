"""Tests for the file_guard plugin (on_file_access vetoes)."""

import os

import pytest

from aicoder.plugins import file_guard
from aicoder.utils.protected_paths import (
    clear_protected_paths,
    register_protected_path,
    registered_protected_paths,
)


@pytest.fixture(autouse=True)
def clean_registry():
    """Every test starts with an empty registry and leaves it as it found it."""
    snapshot = registered_protected_paths()
    clear_protected_paths()
    yield
    clear_protected_paths()
    for entry, reason in snapshot:
        register_protected_path(entry, reason)


class FakeContext:
    def __init__(self):
        self.hooks = {}
        self.commands = {}

    def register_hook(self, name, fn):
        self.hooks[name] = fn

    def register_command(self, name, fn, description=""):
        self.commands[name] = fn


@pytest.fixture
def plugin(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AICODER_PROTECT_FILES", raising=False)
    monkeypatch.delenv("AICODER_FILE_GUARD", raising=False)
    ctx = FakeContext()
    file_guard.create_plugin(ctx)
    return ctx


def test_default_stats_logs_blocked(plugin, tmp_path):
    hook = plugin.hooks["on_file_access"]
    local = os.path.realpath(str(tmp_path / ".aicoder/stats.log"))
    assert "AI usage log" in hook(local, False, "read_file")
    assert "AI usage log" in hook(local, True, "write_file")
    central = os.path.realpath(
        os.path.expanduser("~/.aicoder/central_stats.log")
    )
    assert "AI usage log" in hook(central, False, "read_file")


def test_neighbour_files_stay_reachable(plugin, tmp_path):
    hook = plugin.hooks["on_file_access"]
    assert hook(str(tmp_path / ".aicoder/memory/index.md"), False, "read_file") is None
    # prefix must not match a longer name
    assert hook(os.path.realpath(str(tmp_path / ".aicoder/stats.log.bak")), False, "x") is None


def test_env_extra_paths_and_dirs(plugin, monkeypatch, tmp_path):
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    monkeypatch.setenv("AICODER_PROTECT_FILES", str(secrets))
    hook = plugin.hooks["on_file_access"]
    assert "AICODER_PROTECT_FILES" in hook(str(secrets / "key.pem"), False, "read_file")
    assert hook(str(tmp_path / "other.txt"), False, "read_file") is None


def test_env_glob_rule(plugin, monkeypatch, tmp_path):
    monkeypatch.setenv("AICODER_PROTECT_FILES", str(tmp_path / "*.env"))
    hook = plugin.hooks["on_file_access"]
    assert hook(str(tmp_path / "prod.env"), False, "read_file")
    assert hook(str(tmp_path / "prod.txt"), False, "read_file") is None


def test_tilde_and_relative_entries(plugin, monkeypatch):
    monkeypatch.setenv("AICODER_PROTECT_FILES", "docs/private" + os.pathsep + "~/.ssh")
    hook = plugin.hooks["on_file_access"]
    assert hook(os.path.realpath("docs/private/notes.md"), False, "read_file")
    assert hook(os.path.realpath(os.path.expanduser("~/.ssh/id_rsa")), False, "r")


def test_disable_env(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AICODER_FILE_GUARD", "0")
    ctx = FakeContext()
    file_guard.create_plugin(ctx)
    assert "on_file_access" not in ctx.hooks


def test_shell_command_rewritten(plugin):
    hook = plugin.hooks["on_before_run_shell_command"]
    rewritten = hook("cat .aicoder/stats.log")
    assert rewritten and "file_guard" in rewritten
    assert "cat" not in rewritten.split("blocked")[0]
    assert hook("ls -la") is None


def test_guard_command_lists_rules(plugin):
    handler = plugin.commands["/guard"]
    handler([])  # must not raise


def test_registered_path_blocked_for_read_and_write(plugin, tmp_path):
    secret = tmp_path / "creds" / "api.env"
    secret.parent.mkdir()
    register_protected_path(str(secret), "API credentials (config wizard)")
    hook = plugin.hooks["on_file_access"]
    assert "API credentials (config wizard)" in hook(str(secret), False, "read_file")
    assert "API credentials (config wizard)" in hook(str(secret), True, "write_file")
    # neighbour in the same directory stays reachable
    assert hook(str(tmp_path / "creds" / "other.env"), False, "read_file") is None


def test_registered_directory_rule_covers_children(plugin, tmp_path):
    register_protected_path("~/.config/aicoder-v3/env", "API credentials")
    secret = os.path.expanduser("~/.config/aicoder-v3/env/keys.txt")
    hook = plugin.hooks["on_file_access"]
    assert "API credentials" in hook(os.path.realpath(secret), False, "read_file")


def test_registered_glob_rule(plugin, tmp_path):
    register_protected_path(str(tmp_path / "*.secret"), "credential files")
    hook = plugin.hooks["on_file_access"]
    assert "credential files" in hook(str(tmp_path / "prod.secret"), False, "r")
    assert hook(str(tmp_path / "prod.txt"), False, "r") is None


def test_registered_path_without_reason_says_so(plugin, tmp_path):
    target = tmp_path / "plugin-owned.txt"
    register_protected_path(str(target))
    hook = plugin.hooks["on_file_access"]
    message = hook(str(target), False, "read_file")
    assert message and "protected by a plugin" in message


def test_registered_path_appears_in_protected_entries(plugin, tmp_path):
    entry = str(tmp_path / "wizard.env")
    register_protected_path(entry, "API credentials")
    assert entry in file_guard._protected_entries()


def test_registered_path_blocks_shell_command(plugin, tmp_path):
    register_protected_path(str(tmp_path / "creds" / "api.env"), "API credentials")
    hook = plugin.hooks["on_before_run_shell_command"]
    rewritten = hook(f"cat {tmp_path / 'creds' / 'api.env'}")
    assert rewritten and "API credentials" in rewritten
    assert hook("ls -la") is None


def test_guard_command_marks_plugin_rules(plugin, tmp_path, capsys):
    register_protected_path(str(tmp_path / "wizard.env"), "API credentials")
    register_protected_path(str(tmp_path / "anonymous.env"))
    handler = plugin.commands["/guard"]
    handler([])
    out = capsys.readouterr().out
    assert "plugin: API credentials" in out
    assert "plugin: no reason given" in out


def test_duplicate_registration_keeps_one_entry_and_new_reason(plugin, tmp_path):
    entry = str(tmp_path / "dup.env")
    register_protected_path(entry, "first reason")
    register_protected_path(entry, "second reason")
    pairs = registered_protected_paths()
    assert pairs.count((entry, "second reason")) == 1
    assert all(reason != "first reason" for e, reason in pairs if e == entry)
    hook = plugin.hooks["on_file_access"]
    assert "second reason" in hook(str(tmp_path / "dup.env"), False, "read_file")

