"""Tests for the startup configuration wizard plugin."""

import builtins
import os
import stat

import pytest

from aicoder.plugins import config_wizard as cw

ENV_KEYS = [
    "API_BASE_URL",
    "OPENAI_BASE_URL",
    "API_KEY",
    "OPENAI_API_KEY",
    "API_MODEL",
    "OPENAI_MODEL",
    "API_ENDPOINT",
    "API_PROVIDER",
]


@pytest.fixture(autouse=True)
def clean_env():
    """Remove every variable the wizard can touch, restore afterwards.

    Save and restore manually: monkeypatch.delenv(raising=False) registers no
    undo for variables that are absent at setup, so direct os.environ writes
    performed by the code under test would leak into later test modules.
    """
    saved = {key: os.environ.get(key) for key in ENV_KEYS}
    for key in ENV_KEYS:
        os.environ.pop(key, None)
    yield
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


class FakeStream:
    def __init__(self, tty=True):
        self._tty = tty
        self.chunks = []

    def write(self, text):
        self.chunks.append(text)
        return len(text)

    def flush(self):
        pass

    def isatty(self):
        return self._tty

    @property
    def text(self):
        return "".join(self.chunks)


class FakePluginSystem:
    def __init__(self, results=None):
        self.results = results
        self.calls = []

    def call_hooks(self, event_name, *args, **kwargs):
        self.calls.append(event_name)
        return self.results


class FakeApp:
    def __init__(self, plugin_system=None):
        self.plugin_system = plugin_system


class FakeCtx:
    def __init__(self, app=None):
        self.app = app
        self.hooks = {}

    def register_hook(self, event, fn):
        self.hooks.setdefault(event, []).append(fn)


# ---------------------------------------------------------------------------
# env file parsing / loading
# ---------------------------------------------------------------------------

def test_parse_env_file_skips_comments_blanks_and_garbage():
    text = "\n".join([
        "# comment",
        "",
        "  API_BASE_URL = https://example.test/v1  ",
        "export API_KEY='sk-quoted'",
        'API_MODEL="my model"',
        "no-equals-here",
        "BAD KEY=value",
        "=novalue",
    ])
    values = cw.parse_env_file(text)
    assert values == {
        "API_BASE_URL": "https://example.test/v1",
        "API_KEY": "sk-quoted",
        "API_MODEL": "my model",
    }


def test_load_env_files_does_not_override_existing_variables(tmp_path, monkeypatch):
    local = tmp_path / "local.env"
    user = tmp_path / "user.env"
    local.write_text("API_BASE_URL=https://local.test/v1\nAPI_KEY=local-key\n")
    user.write_text("API_BASE_URL=https://user.test/v1\nAPI_MODEL=user-model\n")
    monkeypatch.setattr(cw, "env_file_candidates", lambda: [local, user])

    env = {"API_BASE_URL": "https://shell.test/v1"}
    loaded = cw.load_env_files(env)

    assert loaded == [local, user]
    assert env["API_BASE_URL"] == "https://shell.test/v1"
    assert env["API_KEY"] == "local-key"
    assert env["API_MODEL"] == "user-model"


def test_load_env_files_skips_missing_files(tmp_path, monkeypatch):
    monkeypatch.setattr(cw, "env_file_candidates", lambda: [tmp_path / "nope"])
    assert cw.load_env_files({}) == []


def test_write_env_file_merges_and_rewrites_in_place(tmp_path):
    path = tmp_path / "env"
    path.write_text(
        "# my settings\n"
        "API_MODEL=old-model\n"
        "OTHER_THING=keep-me\n"
        "API_MODEL=duplicate-old-model\n"
    )

    cw.write_env_file(path, {"API_MODEL": "new-model", "API_KEY": "secret"})

    text = path.read_text()
    assert text == (
        "# my settings\n"
        "API_MODEL=new-model\n"
        "OTHER_THING=keep-me\n"
        "API_KEY=secret\n"
    )
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_write_env_file_creates_missing_file_and_quotes_spaces(tmp_path):
    path = tmp_path / "sub" / "env"
    cw.write_env_file(path, {"API_MODEL": "my model", "API_KEY": ""})
    assert path.read_text() == 'API_MODEL="my model"\nAPI_KEY=""\n'
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_persist_updates_prefers_cwd_file_when_aicoder_dir_exists(tmp_path, monkeypatch):
    (tmp_path / ".aicoder").mkdir()
    local = tmp_path / ".aicoder" / "env"
    user = tmp_path / "user" / "env"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cw, "env_file_candidates", lambda: [local, user])

    written = cw.persist_updates({"API_KEY": "k"})

    assert written == local
    assert "API_KEY=k" in local.read_text()
    assert not user.exists()


def test_persist_updates_uses_user_file_without_aicoder_dir(tmp_path, monkeypatch):
    local = tmp_path / ".aicoder" / "env"
    user = tmp_path / "user" / "env"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cw, "env_file_candidates", lambda: [local, user])

    written = cw.persist_updates({"API_KEY": "k"})

    assert written == user
    assert not local.exists()


def test_persist_updates_falls_back_when_first_target_fails(tmp_path, monkeypatch):
    local = tmp_path / "local-env"
    user = tmp_path / "user-env"
    monkeypatch.setattr(cw, "env_file_candidates", lambda: [local, user])

    real_write = cw.write_env_file

    def flaky_write(path, updates):
        if path == local:
            raise PermissionError("read-only")
        return real_write(path, updates)

    monkeypatch.setattr(cw, "write_env_file", flaky_write)

    assert cw.persist_updates({"API_KEY": "k"}) == user
    assert "API_KEY=k" in user.read_text()


def test_persist_updates_returns_none_when_nothing_writable(tmp_path, monkeypatch):
    monkeypatch.setattr(cw, "env_file_candidates", lambda: [tmp_path / "a", tmp_path / "b"])

    def always_fail(path, updates):
        raise PermissionError("read-only")

    monkeypatch.setattr(cw, "write_env_file", always_fail)
    assert cw.persist_updates({"API_KEY": "k"}) is None


# ---------------------------------------------------------------------------
# providers
# ---------------------------------------------------------------------------

def test_collect_providers_has_builtins_without_plugin_system():
    providers = cw.collect_providers(None)
    ids = [p["id"] for p in providers]
    assert ids == ["anthropic", "nvidia-nim", "openai-compatible", "custom"]
    for provider in providers:
        assert provider["label"]
        for var in provider["vars"]:
            assert var["name"] and var["prompt"]


def test_collect_providers_flattens_and_dedupes_external_hooks():
    external = [
        {"id": "anthropic", "label": "dup", "vars": [{"name": "API_KEY"}]},
        [
            {
                "id": "my-llm",
                "label": "My LLM",
                "vars": [{"name": "MY_LLM_URL", "prompt": "URL"}],
            },
            "garbage",
            {"label": "no vars"},
        ],
    ]
    app = FakeApp(FakePluginSystem(results=external))

    providers = cw.collect_providers(app)

    ids = [p["id"] for p in providers]
    assert ids == ["anthropic", "nvidia-nim", "openai-compatible", "custom", "my-llm"]
    mine = providers[-1]
    assert mine["vars"] == [
        {"name": "MY_LLM_URL", "prompt": "URL", "default": "", "secret": False}
    ]


def test_collect_providers_survives_hook_exceptions():
    class BrokenSystem:
        def call_hooks(self, event_name, *args, **kwargs):
            raise RuntimeError("boom")

    providers = cw.collect_providers(FakeApp(BrokenSystem()))
    assert len(providers) == len(cw.BUILTIN_PROVIDERS)


# ---------------------------------------------------------------------------
# interactivity + menu
# ---------------------------------------------------------------------------

def test_is_interactive_requires_both_streams_to_be_tty():
    assert cw._is_interactive(FakeStream(True), FakeStream(True)) is True
    assert cw._is_interactive(FakeStream(False), FakeStream(True)) is False
    assert cw._is_interactive(FakeStream(True), FakeStream(False)) is False


def test_is_interactive_handles_broken_streams():
    class Broken:
        def isatty(self):
            raise ValueError("closed")

    assert cw._is_interactive(Broken(), FakeStream(True)) is False


def _feed_input(monkeypatch, answers):
    feed = iter(answers)

    def fake_input(prompt=""):
        try:
            return next(feed)
        except StopIteration:
            raise EOFError

    monkeypatch.setattr(builtins, "input", fake_input)


def test_run_wizard_skip_returns_none(monkeypatch, capsys):
    _feed_input(monkeypatch, ["0"])
    assert cw.run_wizard(cw.BUILTIN_PROVIDERS) is None
    assert "Configuration wizard" in capsys.readouterr().out


def test_run_wizard_eof_returns_none(monkeypatch, capsys):
    _feed_input(monkeypatch, [])
    assert cw.run_wizard(cw.BUILTIN_PROVIDERS) is None


def test_run_wizard_reprompts_on_invalid_choice(monkeypatch, capsys):
    _feed_input(monkeypatch, ["abc", "99", "0"])
    assert cw.run_wizard(cw.BUILTIN_PROVIDERS) is None
    out = capsys.readouterr().out
    assert out.count("Please enter a number") == 2


def test_run_wizard_collects_values_using_defaults(monkeypatch):
    # openai-compatible is entry 3; empty answers keep the defaults
    _feed_input(monkeypatch, ["3", "https://example.test/v1", "sk-test", "gpt-x"])
    updates = cw.run_wizard(cw.BUILTIN_PROVIDERS)
    assert updates == {
        "OPENAI_BASE_URL": "https://example.test/v1",
        "OPENAI_API_KEY": "sk-test",
        "OPENAI_MODEL": "gpt-x",
    }


def test_run_wizard_keeps_default_when_answer_blank(monkeypatch):
    _feed_input(monkeypatch, ["2", "", "", ""])  # nvidia-nim, accept defaults
    updates = cw.run_wizard(cw.BUILTIN_PROVIDERS)
    assert updates["OPENAI_BASE_URL"] == "https://integrate.api.nvidia.com/v1"
    assert "OPENAI_API_KEY" not in updates


def test_run_wizard_returns_none_when_input_ends_midway(monkeypatch):
    _feed_input(monkeypatch, ["3", "https://example.test/v1"])
    assert cw.run_wizard(cw.BUILTIN_PROVIDERS) is None


def test_run_wizard_reprompts_on_value_without_url_scheme(monkeypatch, capsys):
    # "sss" is not a URL: the same question is asked again.
    _feed_input(monkeypatch, ["3", "sss", "https://ok.test/v1", "sk-test", "gpt-x"])
    updates = cw.run_wizard(cw.BUILTIN_PROVIDERS)
    assert updates == {
        "OPENAI_BASE_URL": "https://ok.test/v1",
        "OPENAI_API_KEY": "sk-test",
        "OPENAI_MODEL": "gpt-x",
    }
    assert "Please enter a full URL" in capsys.readouterr().out


def test_run_wizard_url_check_ignores_non_url_variables(monkeypatch):
    # API_MODEL / keys are free text and must not be rejected.
    _feed_input(monkeypatch, ["4", "https://ok.test/v1", "pk", "plain-model-name"])
    updates = cw.run_wizard(cw.BUILTIN_PROVIDERS)
    assert updates["API_MODEL"] == "plain-model-name"


def test_is_url_accepts_scheme_and_host_only():
    assert cw._is_url("https://example.test/v1") is True
    assert cw._is_url("http://localhost:8000") is True
    assert cw._is_url("sss") is False
    assert cw._is_url("https://") is False
    assert cw._is_url("://host") is False
    assert cw._is_url("") is False


def test_needs_url_matches_endpoint_and_base_url_names():
    assert cw._needs_url("API_BASE_URL") is True
    assert cw._needs_url("OPENAI_BASE_URL") is True
    assert cw._needs_url("API_ENDPOINT") is True
    assert cw._needs_url("API_KEY") is False
    assert cw._needs_url("API_MODEL") is False


# ---------------------------------------------------------------------------
# hook wiring
# ---------------------------------------------------------------------------

def test_create_plugin_registers_both_hooks():
    ctx = FakeCtx()
    cw.create_plugin(ctx)
    assert "config_provider_list" in ctx.hooks
    assert "on_config_missing" in ctx.hooks
    assert ctx.hooks["config_provider_list"][0]() == cw.BUILTIN_PROVIDERS


def test_non_interactive_path_prints_hint_and_returns(monkeypatch, capsys):
    monkeypatch.setattr(cw, "env_file_candidates", lambda: [])
    monkeypatch.setattr(cw, "_is_interactive", lambda *a, **k: False)
    ctx = FakeCtx()
    cw.create_plugin(ctx)
    handler = ctx.hooks["on_config_missing"][0]

    handler(["API_BASE_URL"])

    out = capsys.readouterr().out
    assert "Missing configuration: API_BASE_URL" in out
    assert ".aicoder/env" in out
    assert "API_BASE_URL" not in os.environ


def test_missing_hook_silent_when_env_file_completes_config(tmp_path, monkeypatch, capsys):
    local = tmp_path / "env"
    local.write_text("OPENAI_BASE_URL=https://from-file.test/v1\n")
    monkeypatch.setattr(cw, "env_file_candidates", lambda: [local])
    monkeypatch.setattr(cw, "_is_interactive", lambda *a, **k: False)
    ctx = FakeCtx()
    cw.create_plugin(ctx)

    ctx.hooks["on_config_missing"][0](["API_BASE_URL"])

    assert os.environ["OPENAI_BASE_URL"] == "https://from-file.test/v1"
    assert capsys.readouterr().out == ""


def test_interactive_hook_applies_and_persists_values(tmp_path, monkeypatch, capsys):
    (tmp_path / ".aicoder").mkdir()
    local = tmp_path / ".aicoder" / "env"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cw, "env_file_candidates", lambda: [local, tmp_path / "user-env"])
    monkeypatch.setattr(cw, "_is_interactive", lambda *a, **k: True)
    _feed_input(monkeypatch, ["3", "https://api.example.test/v1", "sk-abc", "model-x"])

    ctx = FakeCtx()
    cw.create_plugin(ctx)
    ctx.hooks["on_config_missing"][0](["API_BASE_URL"])

    out = capsys.readouterr().out
    assert os.environ["OPENAI_BASE_URL"] == "https://api.example.test/v1"
    assert os.environ["OPENAI_API_KEY"] == "sk-abc"
    assert os.environ["OPENAI_MODEL"] == "model-x"
    content = local.read_text()
    assert "OPENAI_BASE_URL=https://api.example.test/v1" in content
    assert "OPENAI_API_KEY=sk-abc" in content
    assert f"Saved configuration to {local}" in out
    assert "Configuration complete." in out


def test_interactive_hook_skip_leaves_environment_untouched(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cw, "env_file_candidates", lambda: [tmp_path / "env"])
    monkeypatch.setattr(cw, "_is_interactive", lambda *a, **k: True)
    _feed_input(monkeypatch, ["0"])
    ctx = FakeCtx()
    cw.create_plugin(ctx)

    ctx.hooks["on_config_missing"][0](["API_BASE_URL"])

    assert "OPENAI_BASE_URL" not in os.environ
    assert not (tmp_path / "env").exists()


def test_interactive_hook_warns_when_provider_dialect_changes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cw, "env_file_candidates", lambda: [tmp_path / "env"])
    monkeypatch.setattr(cw, "_is_interactive", lambda *a, **k: True)
    monkeypatch.setattr(cw, "_PROVIDER_AT_IMPORT", "")
    monkeypatch.setenv("API_PROVIDER", "anthropic")
    _feed_input(monkeypatch, ["1", "anthropic", "https://api.anthropic.com/v1/messages", "sk-ant", "claude"])
    ctx = FakeCtx()
    cw.create_plugin(ctx)

    ctx.hooks["on_config_missing"][0](["API_ENDPOINT"])

    assert "Restart aicoder to apply the provider dialect change." in capsys.readouterr().out
