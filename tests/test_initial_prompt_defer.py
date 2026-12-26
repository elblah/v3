"""Regression: initial_prompt must not clobber a prompt queued by autoexec.

Both plugins register on before_user_prompt and next_prompt is a single
slot in AICoder. autoexec queues its first line (/thinking effort -), then
initial_prompt (loaded later, same dispatch) unconditionally overwrote it.
The autoexec command was silently dropped, so the effort change never
happened. initial_prompt now defers while a prompt is already queued.
"""

import importlib.util
from pathlib import Path

import pytest

PLUGINS = Path(__file__).parent.parent / "aicoder" / "plugins"


class FakeApp:
    """Minimal stand-in with AICoder's single-slot next_prompt semantics."""

    def __init__(self):
        self.next_prompt = None

    def set_next_prompt(self, prompt):
        self.next_prompt = prompt

    def get_next_prompt(self):
        prompt = self.next_prompt
        self.next_prompt = None
        return prompt

    def has_next_prompt(self):
        return self.next_prompt is not None


class FakeCtx:
    def __init__(self, app):
        self.app = app
        self.hooks = {}

    def register_hook(self, name, fn):
        self.hooks.setdefault(name, []).append(fn)

    def register_command(self, name, handler, description=None):
        pass


def _load(name):
    spec = importlib.util.spec_from_file_location(
        f"test_plugin_{name}", PLUGINS / f"{name}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fire(ctx):
    for hook in ctx.hooks.get("before_user_prompt", []):
        hook()


@pytest.fixture
def harness(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # no project .aicoder/autoexec file
    monkeypatch.setenv("AICODER_AUTOEXEC", "/thinking effort -")
    monkeypatch.setenv("AICODER_AUTOEXEC_SILENT", "1")
    monkeypatch.setenv("AICODER_INITIAL_PROMPT", "hello first message")
    monkeypatch.setenv("AICODER_INITIAL_PROMPT_QUIET", "1")

    app = FakeApp()
    ctx = FakeCtx(app)

    # Loader order: bundled plugins load alphabetically -> autoexec first.
    _load("autoexec").create_plugin(ctx)
    _load("initial_prompt").create_plugin(ctx)
    return app, ctx


def test_autoexec_line_survives_initial_prompt_hook(harness):
    app, ctx = harness
    _fire(ctx)
    assert app.next_prompt == "/thinking effort -"


def test_initial_prompt_fires_once_slot_is_free(harness):
    app, ctx = harness
    _fire(ctx)
    assert app.get_next_prompt() == "/thinking effort -"
    _fire(ctx)
    assert app.next_prompt == "hello first message"
    # And it must not fire twice.
    app.get_next_prompt()
    _fire(ctx)
    assert app.next_prompt is None


def test_initial_prompt_fires_without_autoexec(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AICODER_AUTOEXEC", raising=False)
    monkeypatch.setenv("AICODER_INITIAL_PROMPT", "hello first message")
    monkeypatch.setenv("AICODER_INITIAL_PROMPT_QUIET", "1")

    app = FakeApp()
    ctx = FakeCtx(app)
    _load("initial_prompt").create_plugin(ctx)
    _fire(ctx)
    assert app.next_prompt == "hello first message"


def test_no_initial_prompt_means_slot_untouched(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AICODER_AUTOEXEC", "/thinking effort -")
    monkeypatch.setenv("AICODER_AUTOEXEC_SILENT", "1")
    monkeypatch.delenv("AICODER_INITIAL_PROMPT", raising=False)
    monkeypatch.delenv("AICODER_INITIAL_PROMPT_FILE", raising=False)

    app = FakeApp()
    ctx = FakeCtx(app)
    _load("autoexec").create_plugin(ctx)
    _load("initial_prompt").create_plugin(ctx)
    _fire(ctx)
    assert app.next_prompt == "/thinking effort -"
