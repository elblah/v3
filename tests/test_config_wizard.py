"""Tests for the startup configuration wizard plugin."""

import builtins
import os
import stat
import urllib.request

import pytest

from aicoder.plugins import config_wizard as cw
from aicoder.utils.protected_paths import (
    clear_protected_paths,
    register_protected_path,
    registered_protected_paths,
)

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


@pytest.fixture(autouse=True)
def clean_registry():
    """Keep protected-path registrations from leaking between tests."""
    snapshot = registered_protected_paths()
    clear_protected_paths()
    yield
    clear_protected_paths()
    for entry, reason in snapshot:
        register_protected_path(entry, reason)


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
    # openai-compatible is entry 3; empty answers keep the defaults.
    # Order: base URL, API style, endpoint URL, key, model, test?
    _feed_input(monkeypatch, ["3", "https://example.test/v1", "", "", "sk-test", "gpt-x", "n"])
    updates = cw.run_wizard(cw.BUILTIN_PROVIDERS)
    assert updates == {
        "OPENAI_BASE_URL": "https://example.test/v1",
        "API_PROVIDER": "",
        "API_ENDPOINT": "https://example.test/v1/chat/completions",
        "OPENAI_API_KEY": "sk-test",
        "OPENAI_MODEL": "gpt-x",
    }


def test_run_wizard_keeps_default_when_answer_blank(monkeypatch):
    _feed_input(monkeypatch, ["2", "", "", "", "n"])  # nvidia-nim, accept defaults
    updates = cw.run_wizard(cw.BUILTIN_PROVIDERS)
    assert updates["OPENAI_BASE_URL"] == "https://integrate.api.nvidia.com/v1"
    assert "OPENAI_API_KEY" not in updates


def test_run_wizard_returns_none_when_input_ends_midway(monkeypatch):
    _feed_input(monkeypatch, ["3", "https://example.test/v1"])
    assert cw.run_wizard(cw.BUILTIN_PROVIDERS) is None


def test_run_wizard_reprompts_on_value_without_url_scheme(monkeypatch, capsys):
    # "sss" is not a URL: the same question is asked again.
    _feed_input(monkeypatch, ["3", "sss", "https://ok.test/v1", "1", "", "sk-test", "gpt-x", "n"])
    updates = cw.run_wizard(cw.BUILTIN_PROVIDERS)
    assert updates == {
        "OPENAI_BASE_URL": "https://ok.test/v1",
        "API_PROVIDER": "",
        "API_ENDPOINT": "https://ok.test/v1/chat/completions",
        "OPENAI_API_KEY": "sk-test",
        "OPENAI_MODEL": "gpt-x",
    }
    assert "Please enter a full URL" in capsys.readouterr().out


def test_run_wizard_url_check_ignores_non_url_variables(monkeypatch):
    # API_MODEL / keys are free text and must not be rejected.
    _feed_input(monkeypatch, ["4", "https://ok.test/v1", "2", "", "pk", "plain-model-name", "n"])
    updates = cw.run_wizard(cw.BUILTIN_PROVIDERS)
    assert updates["API_MODEL"] == "plain-model-name"


def test_run_wizard_asks_api_style_and_suggests_the_endpoint(monkeypatch, capsys):
    # entry 4 = custom: base URL, API style, endpoint URL, key, model, test?
    _feed_input(monkeypatch, ["4", "https://ok.test/v1", "bad", "2", "", "pk", "model-y", "n"])
    updates = cw.run_wizard(cw.BUILTIN_PROVIDERS)
    assert updates["API_PROVIDER"] == "responses"
    assert updates["API_ENDPOINT"] == "https://ok.test/v1/responses"
    out = capsys.readouterr().out
    assert "chat completions" in out and "responses" in out
    assert "Please enter a number between 1 and 2." in out


def test_run_wizard_lets_the_suggested_endpoint_be_edited(monkeypatch):
    _feed_input(monkeypatch, [
        "3", "https://ok.test/v1", "2", "https://edge.test/custom/responses",
        "sk-test", "gpt-x", "n",
    ])
    updates = cw.run_wizard(cw.BUILTIN_PROVIDERS)
    assert updates["API_ENDPOINT"] == "https://edge.test/custom/responses"
    assert updates["OPENAI_BASE_URL"] == "https://ok.test/v1"


def test_run_wizard_returns_none_when_input_ends_at_the_style_prompt(monkeypatch):
    _feed_input(monkeypatch, ["3", "https://example.test/v1", ""])
    assert cw.run_wizard(cw.BUILTIN_PROVIDERS) is None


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
    _feed_input(monkeypatch, ["3", "https://api.example.test/v1", "2", "", "sk-abc", "model-x", "n"])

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
    _feed_input(monkeypatch, ["1", "anthropic", "https://api.anthropic.com/v1/messages", "sk-ant", "claude", "n"])
    ctx = FakeCtx()
    cw.create_plugin(ctx)

    ctx.hooks["on_config_missing"][0](["API_ENDPOINT"])

    assert "Restart aicoder to apply the provider dialect change." in capsys.readouterr().out


# ---------------------------------------------------------------------------
# endpoint test before saving
# ---------------------------------------------------------------------------

def test_builtin_providers_carry_their_own_probe():
    by_id = {p["id"]: p for p in cw.BUILTIN_PROVIDERS}
    assert by_id["anthropic"]["test"] is cw._probe_anthropic
    assert by_id["nvidia-nim"]["test"] is cw._probe_chat_completions
    for provider_id in ("openai-compatible", "custom"):
        assert by_id[provider_id]["test"] is cw._probe_openai_style


def test_normalize_provider_keeps_callable_test_and_drops_others():
    def probe(values):
        return True, "fine"

    provider = cw._normalize_provider({
        "id": "x",
        "label": "X",
        "vars": [{"name": "API_KEY"}],
        "test": probe,
    })
    assert provider["test"] is probe

    junk = cw._normalize_provider({
        "id": "y",
        "label": "Y",
        "vars": [{"name": "API_KEY"}],
        "test": "not a function",
    })
    assert "test" not in junk


def test_probe_anthropic_posts_a_minimal_messages_request(monkeypatch):
    calls = []

    def fake_post(url, headers, payload):
        calls.append((url, headers, payload))
        return True, "HTTP 200"

    monkeypatch.setattr(cw, "_post_json", fake_post)
    ok, message = cw._probe_anthropic({
        "API_ENDPOINT": "https://api.example.test/v1/messages",
        "API_KEY": "sk-ant",
        "API_MODEL": "claude-x",
    })
    assert (ok, message) == (True, "HTTP 200")
    url, headers, payload = calls[0]
    assert url == "https://api.example.test/v1/messages"
    assert headers["x-api-key"] == "sk-ant"
    assert headers["anthropic-version"] == "2023-06-01"
    assert payload["model"] == "claude-x"
    assert payload["max_tokens"] == 1
    assert payload["messages"] == [{"role": "user", "content": cw._PING_PROMPT}]


def test_probe_chat_completions_appends_the_chat_path(monkeypatch):
    calls = []

    def fake_post(url, headers, payload):
        calls.append((url, headers, payload))
        return False, "HTTP 401 Unauthorized"

    monkeypatch.setattr(cw, "_post_json", fake_post)
    ok, message = cw._probe_chat_completions({
        "OPENAI_BASE_URL": "https://api.example.test/v1/",
        "OPENAI_API_KEY": "sk-test",
        "OPENAI_MODEL": "gpt-x",
    })
    assert ok is False
    assert "401" in message
    url, headers, payload = calls[0]
    assert url == "https://api.example.test/v1/chat/completions"
    assert headers["Authorization"] == "Bearer sk-test"
    assert payload["model"] == "gpt-x"
    assert payload["messages"] == [{"role": "user", "content": cw._PING_PROMPT}]


def test_probe_openai_style_speaks_the_responses_dialect(monkeypatch):
    calls = []

    def fake_post(url, headers, payload):
        calls.append((url, headers, payload))
        return True, "HTTP 200"

    monkeypatch.setattr(cw, "_post_json", fake_post)
    ok, message = cw._probe_openai_style({
        "API_PROVIDER": "responses",
        "API_ENDPOINT": "https://api.example.test/v1/responses",
        "OPENAI_API_KEY": "sk-test",
        "OPENAI_MODEL": "gpt-x",
    })
    assert (ok, message) == (True, "HTTP 200")
    url, headers, payload = calls[0]
    assert url == "https://api.example.test/v1/responses"
    assert headers["Authorization"] == "Bearer sk-test"
    assert payload["model"] == "gpt-x"
    assert payload["input"] == cw._PING_PROMPT
    assert payload["max_output_tokens"] == 16
    assert "messages" not in payload


def test_probe_openai_style_defaults_to_chat_completions(monkeypatch):
    calls = []

    def fake_post(url, headers, payload):
        calls.append((url, headers, payload))
        return True, "HTTP 200"

    monkeypatch.setattr(cw, "_post_json", fake_post)
    cw._probe_openai_style({
        "API_PROVIDER": "",
        "OPENAI_BASE_URL": "https://api.example.test/v1/",
        "OPENAI_API_KEY": "sk-test",
        "OPENAI_MODEL": "gpt-x",
    })
    url, _headers, payload = calls[0]
    assert url == "https://api.example.test/v1/chat/completions"
    assert payload["messages"] == [{"role": "user", "content": cw._PING_PROMPT}]
    assert payload["max_tokens"] == 1
    assert "input" not in payload


def test_suggest_endpoint_follows_the_chosen_style():
    assert cw._suggest_endpoint({
        "OPENAI_BASE_URL": "https://api.example.test/v1/",
        "API_PROVIDER": "",
    }) == "https://api.example.test/v1/chat/completions"
    assert cw._suggest_endpoint({
        "API_BASE_URL": "https://api.example.test/v1",
        "API_PROVIDER": "responses",
    }) == "https://api.example.test/v1/responses"
    assert cw._suggest_endpoint({"API_PROVIDER": "responses"}) == ""


def test_normalize_provider_keeps_choices_and_suggest():
    def suggest(updates):
        return "https://x.test"

    provider = cw._normalize_provider({
        "id": "x",
        "label": "X",
        "vars": [
            {"name": "API_PROVIDER", "choices": [("chat completions", ""), "responses"]},
            {"name": "API_ENDPOINT", "suggest": suggest},
            {"name": "API_KEY", "choices": "not a list", "suggest": "nope"},
        ],
    })
    choices_vars = provider["vars"][0]["choices"]
    assert choices_vars == [("chat completions", ""), ("responses", "responses")]
    assert provider["vars"][1]["suggest"] is suggest
    assert "choices" not in provider["vars"][2]
    assert "suggest" not in provider["vars"][2]


def test_post_json_uses_client_user_agent_and_custom_headers(monkeypatch):
    captured = {}

    def fake_urlopen(request, timeout):
        captured["headers"] = request.header_items()
        return _FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("AICODER_HTTP_HEADERS", "X-Custom: yes\nUser-Agent: custom-agent")
    ok, message = cw._post_json("https://example.test/v1", {"Authorization": "Bearer sk"}, {})
    assert (ok, message) == (True, "HTTP 200")
    headers = {key.lower(): value for key, value in captured["headers"]}
    assert headers["authorization"] == "Bearer sk"
    assert headers["user-agent"] == "custom-agent"
    assert headers["x-custom"] == "yes"


def test_post_json_default_user_agent(monkeypatch):
    captured = {}

    def fake_urlopen(request, timeout):
        captured["headers"] = {key.lower(): value for key, value in request.header_items()}
        return _FakeResponse()

    monkeypatch.delenv("AICODER_HTTP_HEADERS", raising=False)
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    ok, _ = cw._post_json("https://example.test/v1", {}, {})
    assert ok is True
    assert captured["headers"]["user-agent"] == "Mozilla/5.0"


class _FakeResponse:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, n):
        return b"{}"


def test_post_json_reports_network_errors(monkeypatch):
    def boom(*args, **kwargs):
        raise OSError("network unreachable")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    ok, message = cw._post_json("https://example.test/v1", {}, {})
    assert ok is False
    assert "OSError: network unreachable" in message


def test_post_json_without_url_fails_fast():
    ok, message = cw._post_json("", {}, {})
    assert ok is False
    assert "no URL" in message


def test_test_provider_uses_own_probe_and_coerces_results():
    assert cw.test_provider({"test": lambda v: True}, {}) == (True, "")
    assert cw.test_provider({"test": lambda v: (False, "nope")}, {}) == (False, "nope")
    assert cw.test_provider({"test": lambda v: {"ok": True, "message": "yay"}}, {}) == (True, "yay")
    assert cw.test_provider({"test": lambda v: "boom"}, {}) == (False, "boom")


def test_test_provider_catches_probe_exceptions():
    def exploding(values):
        raise RuntimeError("kaboom")

    ok, message = cw.test_provider({"test": exploding}, {})
    assert ok is False
    assert "kaboom" in message


def test_test_provider_falls_back_to_default_probe(monkeypatch):
    seen = {}

    def fake_default(values):
        seen.update(values)
        return True, "HTTP 200 (endpoint reachable)"

    monkeypatch.setattr(cw, "_default_probe", fake_default)
    ok, message = cw.test_provider({"vars": []}, {"API_BASE_URL": "https://x.test"})
    assert ok is True
    assert seen == {"API_BASE_URL": "https://x.test"}


def test_confirm_defaults_and_reprompt(monkeypatch, capsys):
    prompts = []
    answers = iter(["", "maybe", "y"])

    def fake_input(prompt=""):
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr(builtins, "input", fake_input)
    assert cw._confirm("Test?", default=True) is True     # blank takes default
    assert cw._confirm("Save anyway?", default=False) is True  # reprompt, then y
    out = capsys.readouterr().out
    assert "Please answer yes or no" in out
    assert "[Y/n]" in prompts[0]
    assert "[y/N]" in prompts[1]


def test_confirm_returns_none_on_eof(monkeypatch):
    _feed_input(monkeypatch, [])
    assert cw._confirm("Test?", default=True) is None


def test_wizard_offers_endpoint_test_defaulting_to_yes(monkeypatch, capsys):
    tested = []

    def probe(values):
        tested.append(values)
        return True, "HTTP 200"

    providers = [{
        "id": "p",
        "label": "P",
        "vars": [{"name": "API_BASE_URL", "prompt": "URL", "default": "", "secret": False}],
        "test": probe,
    }]
    # entries: choice, url, answer to the test question (blank = default yes)
    _feed_input(monkeypatch, ["1", "https://ok.test/v1", ""])
    updates = cw.run_wizard(providers)
    assert updates == {"API_BASE_URL": "https://ok.test/v1"}
    assert tested and tested[0]["API_BASE_URL"] == "https://ok.test/v1"
    assert "Endpoint test: OK" in capsys.readouterr().out


def test_wizard_failed_test_lets_user_go_back_to_the_menu(monkeypatch, capsys):
    attempts = []

    def probe(values):
        attempts.append(values["API_BASE_URL"])
        if len(attempts) == 1:
            return False, "HTTP 401 Unauthorized"
        return True, "HTTP 200"

    providers = [{
        "id": "p",
        "label": "P",
        "vars": [{"name": "API_BASE_URL", "prompt": "URL", "default": "", "secret": False}],
        "test": probe,
    }]
    # first round: bad URL, test fails, decline saving; second round: fixed URL
    _feed_input(monkeypatch, [
        "1", "https://bad.test/v1", "",
        "n",                       # save anyway? -> no, back to the menu
        "1", "https://good.test/v1", "",
    ])
    updates = cw.run_wizard(providers)
    assert updates == {"API_BASE_URL": "https://good.test/v1"}
    assert attempts == ["https://bad.test/v1", "https://good.test/v1"]
    out = capsys.readouterr().out
    assert "Endpoint test: FAILED" in out
    assert "Endpoint test: OK" in out


def test_wizard_failed_test_can_be_saved_anyway(monkeypatch, capsys):
    providers = [{
        "id": "p",
        "label": "P",
        "vars": [{"name": "API_BASE_URL", "prompt": "URL", "default": "", "secret": False}],
        "test": lambda values: (False, "HTTP 500"),
    }]
    # blank = test (default yes), then y = save anyway (default is no)
    _feed_input(monkeypatch, ["1", "https://bad.test/v1", "", "y"])
    updates = cw.run_wizard(providers)
    assert updates == {"API_BASE_URL": "https://bad.test/v1"}
    assert "Endpoint test: FAILED" in capsys.readouterr().out


def test_wizard_can_skip_the_test(monkeypatch):
    tested = []
    providers = [{
        "id": "p",
        "label": "P",
        "vars": [{"name": "API_BASE_URL", "prompt": "URL", "default": "", "secret": False}],
        "test": lambda values: tested.append(values) or (True, "HTTP 200"),
    }]
    _feed_input(monkeypatch, ["1", "https://ok.test/v1", "n"])
    updates = cw.run_wizard(providers)
    assert updates == {"API_BASE_URL": "https://ok.test/v1"}
    assert tested == []


def test_wizard_eof_at_the_test_question_returns_none(monkeypatch):
    providers = [{
        "id": "p",
        "label": "P",
        "vars": [{"name": "API_BASE_URL", "prompt": "URL", "default": "", "secret": False}],
        "test": lambda values: (True, "HTTP 200"),
    }]
    _feed_input(monkeypatch, ["1", "https://ok.test/v1"])
    assert cw.run_wizard(providers) is None


def test_effective_values_prefers_new_input_then_env_then_default(monkeypatch):
    monkeypatch.setenv("API_MODEL", "from-env")
    provider = {
        "vars": [
            {"name": "API_BASE_URL", "default": "https://default.test/v1"},
            {"name": "API_MODEL", "default": "default-model"},
            {"name": "API_KEY", "default": ""},
        ],
    }
    values = cw._effective_values(provider, {"API_BASE_URL": "https://typed.test/v1"})
    assert values["API_BASE_URL"] == "https://typed.test/v1"
    assert values["API_MODEL"] == "from-env"
    assert values["API_KEY"] == ""


def test_effective_values_keeps_an_explicit_empty_choice(monkeypatch):
    """An empty answer (default dialect) must not fall back to a stale env value."""
    monkeypatch.setenv("API_PROVIDER", "responses")
    provider = {
        "vars": [
            {"name": "API_PROVIDER", "default": "", "choices": [("chat completions", "")]},
        ],
    }
    values = cw._effective_values(provider, {"API_PROVIDER": ""})
    assert values["API_PROVIDER"] == ""


# ---------------------------------------------------------------------------
# protected paths: the wizard's env files never reach the AI
# ---------------------------------------------------------------------------

def test_register_env_protection_reserves_both_env_files():
    cw.register_env_protection()
    entries = dict(registered_protected_paths())
    for rule in (".aicoder/env", "~/.config/aicoder-v3/env"):
        assert rule in entries
        assert "API credentials" in entries[rule]


def test_create_plugin_registers_env_protection():
    ctx = FakeCtx(FakeApp())
    cw.create_plugin(ctx)
    entries = dict(registered_protected_paths())
    assert ".aicoder/env" in entries
    assert "~/.config/aicoder-v3/env" in entries
    assert "config_provider_list" in ctx.hooks
    assert "on_config_missing" in ctx.hooks


def test_normalize_provider_keeps_protect_entries():
    provider = cw._normalize_provider({
        "id": "p",
        "label": "P",
        "vars": [{"name": "API_KEY", "prompt": "Key", "default": "", "secret": True}],
        "protect": [" ~/.p/creds ", "", 42, ".p/token"],
    })
    assert provider["protect"] == ["~/.p/creds", ".p/token"]


def test_normalize_provider_drops_empty_protect_list():
    provider = cw._normalize_provider({
        "id": "p",
        "label": "P",
        "vars": [{"name": "API_KEY", "prompt": "Key", "default": "", "secret": True}],
        "protect": ["", "   ", None],
    })
    assert "protect" not in provider


def test_collect_providers_registers_provider_protections():
    hooks = FakePluginSystem(results=[[{
        "id": "my-provider",
        "label": "My Provider",
        "vars": [{"name": "MY_KEY", "prompt": "Key", "default": "", "secret": True}],
        "protect": ["~/.my-provider/creds", ".my-provider/token"],
    }]])
    providers = cw.collect_providers(FakeApp(hooks))
    assert any(p["id"] == "my-provider" for p in providers)
    entries = dict(registered_protected_paths())
    assert entries["~/.my-provider/creds"] == "credentials of provider My Provider"
    assert entries[".my-provider/token"] == "credentials of provider My Provider"


def test_collect_providers_without_protect_leaves_registry_clean():
    providers = cw.collect_providers(FakeApp(FakePluginSystem(results=None)))
    assert providers  # builtins are still there
    assert registered_protected_paths() == []
