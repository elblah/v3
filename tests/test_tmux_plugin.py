"""Test tmux plugin _restore_session mode logic (rs / rs n / rs full)"""

import os
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).parent.parent))

from aicoder.plugins import tmux


def _fake_run(stdout_text):
    """Return a subprocess.run replacement returning fake capture output."""
    def fake_run(cmd, **kwargs):
        assert cmd[0] == "tmux" and cmd[1] == "capture-pane"
        return types.SimpleNamespace(
            returncode=0, stdout=stdout_text, stderr=""
        )
    return fake_run


def _mkpane(marker_count, junk_between=3):
    """Build pane text with marker_count markers at known line offsets."""
    lines = [f"top-junk-{j}" for j in range(junk_between)]
    marker = f"{tmux.MARKER_PREFIX} {tmux.MARKER_TEXT} SESSION"
    for i in range(marker_count):
        lines.extend(f"junk-before-{i}-{j}" for j in range(junk_between))
        lines.append(f"{marker} {i}")
    lines.append("final-content-line")
    return "\n".join(lines) + "\n"


class FakeApp:
    def __init__(self):
        self.prompts = []

    def set_next_prompt(self, content):
        self.prompts.append(content)


class FakeCtx:
    def __init__(self):
        self.app = FakeApp()


def _run(mode, pane_text):
    """Run _restore_session with mocked capture/editor; return (ctx, editor_calls)."""
    ctx = FakeCtx()
    editor_mock = MagicMock(return_value=True)
    with patch.dict(os.environ, {"TMUX_PANE": "%7"}), \
         patch.object(tmux.subprocess, "run", _fake_run(pane_text)), \
         patch("aicoder.utils.tmux_edit_utils.tmux_open_editor", editor_mock):
        tmux._restore_session(ctx, mode)
    return ctx, editor_mock


def _run_full(pane_text):
    """mode='full' path: no editor; capture injected prompt and editor calls."""
    ctx = FakeCtx()
    editor_mock = MagicMock(return_value=True)
    with patch.dict(os.environ, {"TMUX_PANE": "%7"}), \
         patch.object(tmux.subprocess, "run", _fake_run(pane_text)):
        tmux._restore_session(ctx, "full")
    return ctx, editor_mock


def _marker_line(idx):
    return f"{tmux.MARKER_PREFIX} {tmux.MARKER_TEXT} SESSION {idx}"


def test_rs_n_uses_nth_previous_marker():
    """5 markers, rs 3 → content starts at markers[-4] (2 sessions before current)."""
    pane = _mkpane(5)
    ctx, _ = _run(3, pane)
    assert ctx.app.prompts, "expected injected prompt"
    assert ctx.app.prompts[0].startswith(_marker_line(1)), \
        f"expected start at marker 1, got: {ctx.app.prompts[0][:60]!r}"
    # end of capture: content was trimmed from marker 1 onward
    assert ctx.app.prompts[0].endswith("final-content-line")


def test_rs_n_falls_back_to_earliest_marker():
    """2 markers, rs 5 → not enough markers; content starts at earliest marker."""
    pane = _mkpane(2)
    ctx, _ = _run(5, pane)
    assert ctx.app.prompts[0].startswith(_marker_line(0))


def test_rs_n_no_markers_uses_full_scrollback():
    """0 markers, rs 2 → full scrollback content."""
    pane = _mkpane(0)
    ctx, _ = _run(2, pane)
    assert ctx.app.prompts[0].startswith("top-junk-0")
    assert ctx.app.prompts[0].endswith("final-content-line")


def test_rs_default_previous_session():
    """3 markers, rs (None) → content starts at second-to-last marker."""
    pane = _mkpane(3)
    ctx, _ = _run(None, pane)
    assert ctx.app.prompts[0].startswith(_marker_line(1))


def test_rs_default_single_marker_current_session():
    """1 marker, rs (None) → content starts at the single marker."""
    pane = _mkpane(1)
    ctx, _ = _run(None, pane)
    assert ctx.app.prompts[0].startswith(_marker_line(0))


def test_rs_default_no_markers_full():
    """0 markers, rs (None) → full scrollback."""
    pane = _mkpane(0)
    ctx, _ = _run(None, pane)
    assert ctx.app.prompts[0].startswith("top-junk-0")


def test_rs_full_raw_no_editor():
    """rs full → raw pane content with context line injected, editor never opened."""
    pane = _mkpane(2)
    ctx, editor_mock = _run_full(pane)
    assert ctx.app.prompts, "expected injected prompt"
    assert ctx.app.prompts[0].startswith("[tmux pane full scrollback")
    assert ctx.app.prompts[0].endswith(pane.strip())
    editor_mock.assert_not_called()


def test_rs_full_ignores_markers_in_output():
    """rs full keeps marker lines inside content (no trimming)."""
    pane = _mkpane(2)
    ctx, _ = _run_full(pane)
    assert _marker_line(0) in ctx.app.prompts[0]


def test_rs_n_one_marker_available():
    """1 marker, rs 2 → falls back to that single marker."""
    pane = _mkpane(1)
    ctx, _ = _run(2, pane)
    assert ctx.app.prompts[0].startswith(_marker_line(0))


def test_editor_used_for_int_and_default_modes():
    """rs n and rs default go through the editor; rs full does not."""
    pane = _mkpane(3)
    _, editor_rs = _run(2, pane)
    editor_rs.assert_called_once()
    _, editor_default = _run(None, pane)
    editor_default.assert_called_once()
    _, editor_full = _run_full(pane)
    editor_full.assert_not_called()


# ---- wintitle: AICODER_TMUX_WINTITLE_OVERRIDE ----


class LoadCtx(FakeCtx):
    """ctx capturing register_command / register_hook from create_plugin."""

    def __init__(self):
        super().__init__()
        self.commands = {}
        self.hooks = {}

    def register_command(self, name, handler, description=None):
        self.commands[name] = handler

    def register_hook(self, event, handler):
        self.hooks.setdefault(event, []).append(handler)


def _load(tmp_path, monkeypatch, override=None, wintitle_env=None):
    """Load plugin in isolated cwd with (optionally) the override env set."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TMUX", "/tmp/tmux-sock,1,1")
    monkeypatch.setenv("TMUX_PANE", "%7")
    if override is None:
        monkeypatch.delenv(tmux.OVERRIDE_ENV, raising=False)
    else:
        monkeypatch.setenv(tmux.OVERRIDE_ENV, override)
    if wintitle_env is None:
        monkeypatch.delenv(tmux.WINTITLE_ENV, raising=False)
    else:
        monkeypatch.setenv(tmux.WINTITLE_ENV, wintitle_env)
    monkeypatch.setattr(tmux, "_MARKER_LOADED", False)
    ctx = LoadCtx()
    assert tmux.create_plugin(ctx) == {"name": "tmux"}
    return ctx


def _startup(ctx):
    """Fire registered after_session_initialized hooks."""
    for hook in ctx.hooks.get("after_session_initialized", []):
        hook()


def test_override_applies_at_startup_without_file(tmp_path, monkeypatch):
    """Override set, no files: startup applies override title (auto-enabled)."""
    ctx = _load(tmp_path, monkeypatch, override="ovr title")
    popen = MagicMock()
    with patch.object(tmux.subprocess, "Popen", popen):
        _startup(ctx)
    assert popen.called, "expected override title applied at startup"
    assert 'rename-window -t %7 "ovr title"' in popen.call_args[0][0]


def test_override_beats_active_and_disabled_files(tmp_path, monkeypatch):
    """Override wins even when a wintitle file exists; file name not applied."""
    aic = tmp_path / ".aicoder"
    aic.mkdir()
    (aic / "tmux-wintitle").write_text("file name\n")
    (aic / "_tmux-wintitle").write_text("stale\n")
    ctx = _load(tmp_path, monkeypatch, override="ovr")
    popen = MagicMock()
    with patch.object(tmux.subprocess, "Popen", popen):
        _startup(ctx)
    script = popen.call_args[0][0]
    assert 'rename-window -t %7 "ovr"' in script
    assert "file name" not in script


def test_override_disables_subcommands(tmp_path, monkeypatch):
    """While override set: mutation subcommands refused, no files written."""
    ctx = _load(tmp_path, monkeypatch, override="ovr")
    handler = ctx.commands["tmux"]
    for args_str in ("wintitle on", "wintitle myname", "wintitle reset",
                     "wintitle off"):
        out = handler(args_str)
        assert "override" in out.lower(), args_str
    assert not (tmp_path / ".aicoder").exists(), "no state files should be written"


def test_override_show_still_works(tmp_path, monkeypatch):
    """show reports window, file state, and the active override."""
    ctx = _load(tmp_path, monkeypatch, override="ovr")
    r = types.SimpleNamespace(returncode=0, stdout="curwin\n", stderr="")
    with patch.object(tmux.subprocess, "run", lambda *a, **k: r):
        out = ctx.commands["tmux"]("wintitle show")
    assert "curwin" in out
    assert "Override" in out and "ovr" in out


def test_no_override_keeps_file_control(tmp_path, monkeypatch):
    """Unset override: subcommands work, startup applies from active file."""
    ctx = _load(tmp_path, monkeypatch, override=None)
    with patch.object(tmux.subprocess, "Popen"):
        out = ctx.commands["tmux"]("wintitle myname")
    assert "myname" in out
    assert (tmp_path / ".aicoder" / "tmux-wintitle").read_text().strip() == "myname"
    popen = MagicMock()
    with patch.object(tmux.subprocess, "Popen", popen):
        _startup(ctx)
    assert 'rename-window -t %7 "myname"' in popen.call_args[0][0]


def test_invalid_override_value_falls_back(tmp_path, monkeypatch):
    """Override with only unsafe chars: warned, ignored; file control intact."""
    ctx = _load(tmp_path, monkeypatch, override="!!!")
    popen = MagicMock()
    with patch.object(tmux.subprocess, "Popen", popen):
        _startup(ctx)
    popen.assert_not_called()
    with patch.object(tmux.subprocess, "Popen"):
        out = ctx.commands["tmux"]("wintitle myname")
    assert "myname" in out


# ---- wintitle: AICODER_TMUX_WINTITLE (startup directive) ----


def test_wintitle_env_on_restores_disabled(tmp_path, monkeypatch):
    aic = tmp_path / ".aicoder"; aic.mkdir()
    (aic / "_tmux-wintitle").write_text("saved name\n")
    ctx = _load(tmp_path, monkeypatch, wintitle_env="on")
    popen = MagicMock()
    with patch.object(tmux.subprocess, "Popen", popen):
        _startup(ctx)
    assert (aic / "tmux-wintitle").read_text().strip() == "saved name"
    assert not (aic / "_tmux-wintitle").exists()
    assert 'rename-window -t %7 "saved name"' in popen.call_args[0][0]


def test_wintitle_env_on_no_files_creates_basename(tmp_path, monkeypatch):
    ctx = _load(tmp_path, monkeypatch, wintitle_env="on")
    popen = MagicMock()
    with patch.object(tmux.subprocess, "Popen", popen):
        _startup(ctx)
    assert (tmp_path / ".aicoder" / "tmux-wintitle").read_text().strip() == tmp_path.name
    assert f'rename-window -t %7 "{tmp_path.name}"' in popen.call_args[0][0]


def test_wintitle_env_off_disables(tmp_path, monkeypatch):
    aic = tmp_path / ".aicoder"; aic.mkdir()
    (aic / "tmux-wintitle").write_text("old\n")
    ctx = _load(tmp_path, monkeypatch, wintitle_env="off")
    popen = MagicMock()
    with patch.object(tmux.subprocess, "Popen", popen):
        _startup(ctx)
    assert (aic / "_tmux-wintitle").read_text().strip() == "old"
    assert not (aic / "tmux-wintitle").exists()
    assert f'rename-window -t %7 "{tmp_path.name}"' in popen.call_args[0][0]


def test_wintitle_env_name_and_subcommands_still_work(tmp_path, monkeypatch):
    ctx = _load(tmp_path, monkeypatch, wintitle_env="ipcam")
    popen = MagicMock()
    with patch.object(tmux.subprocess, "Popen", popen):
        _startup(ctx)
    assert (tmp_path / ".aicoder" / "tmux-wintitle").read_text().strip() == "ipcam"
    assert 'rename-window -t %7 "ipcam"' in popen.call_args[0][0]
    with patch.object(tmux.subprocess, "Popen"):
        out = ctx.commands["tmux"]("wintitle other")
    assert "other" in out


def test_wintitle_env_ignored_when_override_set(tmp_path, monkeypatch):
    ctx = _load(tmp_path, monkeypatch, override="ovr", wintitle_env="ipcam")
    popen = MagicMock()
    with patch.object(tmux.subprocess, "Popen", popen):
        _startup(ctx)
    assert 'rename-window -t %7 "ovr"' in popen.call_args[0][0]
    assert not (tmp_path / ".aicoder" / "tmux-wintitle").exists()


def test_wintitle_env_invalid_ignored(tmp_path, monkeypatch):
    ctx = _load(tmp_path, monkeypatch, wintitle_env="!!!")
    popen = MagicMock()
    with patch.object(tmux.subprocess, "Popen", popen):
        _startup(ctx)
    popen.assert_not_called()
    with patch.object(tmux.subprocess, "Popen"):
        out = ctx.commands["tmux"]("wintitle myname")
    assert "myname" in out
