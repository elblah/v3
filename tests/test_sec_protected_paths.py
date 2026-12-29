"""Tests for sec masking protected paths inside the seal.

sec must never expose a protected path (API credentials, usage logs, user
list) to the sealed shell: after every bind it mounts an empty read-only
/dev/null over protected files and an empty tmpfs over protected dirs.

Rule discovery is patched in the unit tests so host state (the user's
AICODER_PROTECT_FILES, existing ~/.aicoder logs) cannot leak in.
"""

import os
import sys

import pytest

from aicoder.plugins import sec
from aicoder.utils.protected_paths import clear_protected_paths

REAL_MASK_RULES = sec._mask_rules


@pytest.fixture(autouse=True)
def no_rules(monkeypatch):
    """No masked paths unless the test asks for them."""
    monkeypatch.setattr(sec, "_mask_rules", lambda: [])


@pytest.fixture(autouse=True)
def clean_registry():
    """Isolate from plugin registrations made by other tests."""
    clear_protected_paths()
    yield
    clear_protected_paths()


def test_masks_file_as_empty_ro_bind(tmp_path, monkeypatch):
    """A protected file becomes an empty read-only /dev/null bind."""
    monkeypatch.chdir(tmp_path)
    secret = tmp_path / ".aicoder" / "env"
    secret.parent.mkdir()
    secret.write_text("API_KEY=secret\n")
    monkeypatch.setattr(sec, "_mask_rules", lambda: [".aicoder/env"])

    assert sec._hidden_mounts() == ["--ro-bind", "/dev/null", str(secret)]


def test_masks_directory_with_tmpfs(tmp_path, monkeypatch):
    """A protected directory becomes an empty tmpfs inside the seal."""
    monkeypatch.chdir(tmp_path)
    keys = tmp_path / "keys"
    keys.mkdir()
    (keys / "id_rsa").write_text("private\n")
    monkeypatch.setattr(sec, "_mask_rules", lambda: [str(keys)])

    assert sec._hidden_mounts() == ["--tmpfs", str(keys)]


def test_skips_missing_paths_and_globs(tmp_path, monkeypatch):
    """Nonexistent paths (a bind would create them) and globs are skipped."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "present.txt").write_text("x\n")
    rules = [
        str(tmp_path / "gone.txt"),
        str(tmp_path / "*.env"),
    ]
    monkeypatch.setattr(sec, "_mask_rules", lambda: rules)

    assert sec._hidden_paths() == []


def test_mask_is_the_last_mount(tmp_path, monkeypatch):
    """The mask must come after every bind, or a bind wins and exposes it."""
    monkeypatch.chdir(tmp_path)
    secret = tmp_path / ".aicoder" / "env"
    secret.parent.mkdir()
    secret.write_text("API_KEY=secret\n")
    monkeypatch.setattr(sec, "_mask_rules", lambda: [".aicoder/env"])

    argv = sec._build_argv("cat .aicoder/env")
    # The shell command is the last "/bin/bash" (SHELL is also re-exported).
    shell_at = len(argv) - 1 - argv[::-1].index("/bin/bash")

    assert argv[shell_at - 3:shell_at] == [
        "--ro-bind", "/dev/null", str(secret)
    ]


def test_wizard_env_registration_reaches_the_rules(tmp_path, monkeypatch):
    """The config wizard's registration shows up in sec's rule list."""
    from aicoder.plugins import config_wizard

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sec, "_mask_rules", REAL_MASK_RULES)
    config_wizard.register_env_protection()

    assert ".aicoder/env" in sec._mask_rules()


def test_user_list_reaches_the_rules(tmp_path, monkeypatch):
    """AICODER_PROTECT_FILES entries show up in sec's rule list."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AICODER_PROTECT_FILES", raising=False)
    monkeypatch.setattr(sec, "_mask_rules", REAL_MASK_RULES)
    monkeypatch.setenv("AICODER_PROTECT_FILES", str(tmp_path / "x"))

    assert str(tmp_path / "x") in sec._mask_rules()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
