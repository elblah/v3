"""Startup configuration wizard.

Hooks into `on_config_missing` (fired by AICoder.initialize() right before
Config.validate_config() prints its error and exits) and tries to complete the
missing configuration in three steps:

1. Load KEY=VALUE env files: `.aicoder/env` in the working directory, then
   `~/.config/aicoder-v3/env`. Variables already set in the process
   environment always win (os.environ.setdefault).
2. If required variables are still missing AND both stdin and stdout are a
   terminal, show a numbered provider menu and ask for that provider's values.
   Providers come from the `config_provider_list` hook: the builtin entries of
   this plugin plus anything contributed by other plugins. Each provider is
   plain data: {"id", "label", "vars": [{"name", "prompt", "default",
   "secret"}], "test": optional callable(values) -> (ok, message),
   "protect": optional list of path rules with the provider's own credential
   files}. A var may also carry "choices" (list of (label, value) pairs, shown
   as a numbered menu) and "suggest" (callable(updates) -> str, a default
   computed from the answers given so far). The OpenAI-compatible entries use
   both: after the base URL the wizard asks for the API style (chat
   completions or the Responses dialect) and then offers the endpoint URL
   built from those two answers, editable in place. The `protect` rules go to
   the protected-paths registry, so the file_guard plugin keeps them out of
   the AI's reach.
   Before saving, the wizard asks whether to test the endpoint (default yes).
   The provider's own `test` callable runs the probe its API needs (builtins:
   one minimal Messages request, a chat/completions request, or a request in
   the Responses dialect when that style was chosen); providers
   without one get a generic GET probe where any HTTP answer counts as
   reachable. A failed test asks whether to save anyway (default no), so the
   user can go back to the provider menu and correct the values.
   Values of variables whose name ends in _URL or _ENDPOINT only need a URL
   shape (scheme plus host), anything else is asked again.
3. Persist the entered values to an env file (mode 0600, atomic replace:
   existing keys rewritten in place, comments and unrelated lines preserved)
   and export them in the current process so startup continues. Both env
   files are registered as protected paths: the file_guard plugin refuses
   AI read/write tools and blocks shell commands that name them, so the API
   tokens never reach the AI.

Non-interactive runs (pipes, redirects, EOF, Ctrl-C) never block: the wizard
prints the missing variables plus a hint and returns, so the usual validation
error follows unchanged.

Note: the API client class is chosen when aicoder.core.aicoder is imported,
which happens before this hook runs. A changed API_PROVIDER therefore only
takes full effect on the next start; the wizard prints a restart notice in
that case.
"""

import json
import os
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from aicoder.utils.protected_paths import register_protected_path

# Reason shown to the AI and in /guard for the env files this wizard writes.
_ENV_PROTECT_REASON = "API credentials written by the config wizard"


# Provider dialect in effect when this module was imported: changing it below
# does not reload the already-imported API client class.
_PROVIDER_AT_IMPORT = os.environ.get("API_PROVIDER", "").lower()

# Seconds to wait for a single probe request.
_TEST_TIMEOUT = 20.0

# Tiny request body used by the probes: one user message, one token out.
_PING_PROMPT = "ping"


def _post_json(url: str, headers: Dict[str, str], payload: Dict[str, Any]) -> Tuple[bool, str]:
    """POST a JSON body and report whether the endpoint answered with 2xx."""
    if not url:
        return False, "no URL configured"
    body = json.dumps(payload).encode("utf-8")
    # Match the API clients' User-Agent: some gateways reject Python-urllib's
    # default agent with 403/1010 before inspecting the credentials.
    request_headers = {
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0",
        **headers,
    }
    try:
        from aicoder.core.config import Config
        request_headers.update(Config.http_headers())
    except Exception:
        pass
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers=request_headers,
    )
    try:
        with urllib.request.urlopen(request, timeout=_TEST_TIMEOUT) as response:
            response.read(200)
            return True, f"HTTP {response.status}"
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read(300).decode("utf-8", "replace").strip()
        except Exception:
            detail = ""
        message = f"HTTP {exc.code} {exc.reason}"
        return False, f"{message}: {detail}" if detail else message
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def _probe_anthropic(values: Dict[str, str]) -> Tuple[bool, str]:
    """Messages API probe: one minimal message request."""
    headers = {
        "x-api-key": values.get("API_KEY", ""),
        "anthropic-version": "2023-06-01",
    }
    payload = {
        "model": values.get("API_MODEL", ""),
        "max_tokens": 1,
        "messages": [{"role": "user", "content": _PING_PROMPT}],
    }
    return _post_json(values.get("API_ENDPOINT", ""), headers, payload)


def _probe_chat_completions(values: Dict[str, str]) -> Tuple[bool, str]:
    """OpenAI-style probe: POST <base>/chat/completions."""
    base = values.get("OPENAI_BASE_URL") or values.get("API_BASE_URL") or ""
    key = values.get("OPENAI_API_KEY") or values.get("API_KEY") or ""
    model = values.get("OPENAI_MODEL") or values.get("API_MODEL") or ""
    url = base.rstrip("/") + "/chat/completions" if base else ""
    payload = {
        "model": model,
        "max_tokens": 1,
        "messages": [{"role": "user", "content": _PING_PROMPT}],
    }
    return _post_json(url, {"Authorization": f"Bearer {key}"}, payload)


def _suggest_endpoint(updates: Dict[str, str]) -> str:
    """Endpoint URL suggested from the answers given so far.

    Built from the base URL plus the chosen API style, so an explicitly
    stored endpoint can never survive a style change by accident.
    """
    base = updates.get("OPENAI_BASE_URL") or updates.get("API_BASE_URL") or ""
    if not base:
        return ""
    style = (updates.get("API_PROVIDER") or "").lower()
    path = "/responses" if style == "responses" else "/chat/completions"
    return base.rstrip("/") + path


def _probe_openai_style(values: Dict[str, str]) -> Tuple[bool, str]:
    """OpenAI-style probe that speaks the dialect chosen in the wizard."""
    style = (values.get("API_PROVIDER") or "").lower()
    url = values.get("API_ENDPOINT") or ""
    if not url:
        url = _suggest_endpoint(values)
    key = values.get("OPENAI_API_KEY") or values.get("API_KEY") or ""
    model = values.get("OPENAI_MODEL") or values.get("API_MODEL") or ""
    headers = {"Authorization": f"Bearer {key}"}
    if style == "responses":
        payload: Dict[str, Any] = {
            "model": model,
            "input": _PING_PROMPT,
            "max_output_tokens": 16,
        }
    else:
        payload = {
            "model": model,
            "max_tokens": 1,
            "messages": [{"role": "user", "content": _PING_PROMPT}],
        }
    return _post_json(url, headers, payload)


def _default_probe(values: Dict[str, str]) -> Tuple[bool, str]:
    """Fallback for providers without their own probe: any HTTP answer counts
    as reachable (a 401/404 still proves the host is there)."""
    url = next((value for value in values.values() if "://" in value), "")
    if not url:
        return False, "no URL configured"
    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=_TEST_TIMEOUT) as response:
            response.read(200)
            return True, f"HTTP {response.status}"
    except urllib.error.HTTPError as exc:
        return True, f"HTTP {exc.code} (endpoint reachable)"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"



BUILTIN_PROVIDERS: List[Dict[str, Any]] = [
    {
        "id": "anthropic",
        "label": "Anthropic Messages API",
        "test": _probe_anthropic,
        "vars": [
            {
                "name": "API_PROVIDER",
                "prompt": "Provider dialect",
                "default": "anthropic",
                "secret": False,
            },
            {
                "name": "API_ENDPOINT",
                "prompt": "Messages endpoint URL",
                "default": "https://api.anthropic.com/v1/messages",
                "secret": False,
            },
            {
                "name": "API_KEY",
                "prompt": "API key",
                "default": "",
                "secret": True,
            },
            {
                "name": "API_MODEL",
                "prompt": "Model name",
                "default": "",
                "secret": False,
            },
        ],
    },
    {
        "id": "nvidia-nim",
        "label": "NVIDIA NIM (OpenAI-compatible endpoint)",
        "test": _probe_chat_completions,
        "vars": [
            {
                "name": "OPENAI_BASE_URL",
                "prompt": "Base URL",
                "default": "https://integrate.api.nvidia.com/v1",
                "secret": False,
            },
            {
                "name": "OPENAI_API_KEY",
                "prompt": "API key",
                "default": "",
                "secret": True,
            },
            {
                "name": "OPENAI_MODEL",
                "prompt": "Model name",
                "default": "",
                "secret": False,
            },
        ],
    },
    {
        "id": "openai-compatible",
        "label": "OpenAI-compatible endpoint",
        "test": _probe_openai_style,
        "vars": [
            {
                "name": "OPENAI_BASE_URL",
                "prompt": "Base URL",
                "default": "https://api.openai.com/v1",
                "secret": False,
            },
            {
                "name": "API_PROVIDER",
                "prompt": "API style",
                "default": "",
                "secret": False,
                "choices": [
                    ("chat completions", ""),
                    ("responses", "responses"),
                ],
            },
            {
                "name": "API_ENDPOINT",
                "prompt": "Endpoint URL",
                "default": "",
                "secret": False,
                "suggest": _suggest_endpoint,
            },
            {
                "name": "OPENAI_API_KEY",
                "prompt": "API key",
                "default": "",
                "secret": True,
            },
            {
                "name": "OPENAI_MODEL",
                "prompt": "Model name",
                "default": "",
                "secret": False,
            },
        ],
    },
    {
        "id": "custom",
        "label": "Custom / generic endpoint",
        "test": _probe_openai_style,
        "vars": [
            {
                "name": "API_BASE_URL",
                "prompt": "Base URL",
                "default": "",
                "secret": False,
            },
            {
                "name": "API_PROVIDER",
                "prompt": "API style",
                "default": "",
                "secret": False,
                "choices": [
                    ("chat completions", ""),
                    ("responses", "responses"),
                ],
            },
            {
                "name": "API_ENDPOINT",
                "prompt": "Endpoint URL",
                "default": "",
                "secret": False,
                "suggest": _suggest_endpoint,
            },
            {
                "name": "API_KEY",
                "prompt": "API key",
                "default": "",
                "secret": True,
            },
            {
                "name": "API_MODEL",
                "prompt": "Model name",
                "default": "",
                "secret": False,
            },
        ],
    },
]


# ---------------------------------------------------------------------------
# Env files
# ---------------------------------------------------------------------------

def env_file_candidates() -> List[Path]:
    """Env files that are read at startup, in priority order."""
    return [
        Path.cwd() / ".aicoder" / "env",
        Path.home() / ".config" / "aicoder-v3" / "env",
    ]


def parse_env_file(text: str) -> Dict[str, str]:
    """Parse KEY=VALUE lines. Comments, blanks and malformed lines are skipped."""
    values: Dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or not all(c.isalnum() or c == "_" for c in key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        values[key] = value
    return values


def load_env_files(env: Optional[Dict[str, str]] = None) -> List[Path]:
    """Export env files into the process environment without overriding
    variables that are already set. Returns the paths that were read."""
    env = os.environ if env is None else env
    loaded: List[Path] = []
    for path in env_file_candidates():
        try:
            if not path.is_file():
                continue
            values = parse_env_file(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        for key, value in values.items():
            env.setdefault(key, value)
        loaded.append(path)
    return loaded


def register_env_protection() -> None:
    """Keep the env files this wizard writes out of the AI's hands.

    The rules are the cwd-relative and the home-relative spelling of the
    files, so the file_guard plugin resolves them in whatever directory the
    session runs from (they hold the API tokens the wizard collected).
    """
    register_protected_path(".aicoder/env", _ENV_PROTECT_REASON)
    register_protected_path("~/.config/aicoder-v3/env", _ENV_PROTECT_REASON)


def _quote_if_needed(value: str) -> str:
    """Quote a value only when a bare KEY=VALUE line would be ambiguous."""
    if value == "" or any(ch.isspace() or ch in "#\"'" for ch in value):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return value


def write_env_file(path: Path, updates: Dict[str, str]) -> None:
    """Merge updates into an env file, mode 0600, written atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []

    out: List[str] = []
    written = set()
    for raw_line in lines:
        stripped = raw_line.strip()
        key = None
        if stripped and not stripped.startswith("#") and "=" in stripped:
            candidate = stripped[len("export "):].strip() if stripped.startswith("export ") else stripped
            if "=" in candidate:
                key = candidate.split("=", 1)[0].strip()
        if key is not None and key in updates:
            if key in written:
                continue  # drop duplicate definitions of a rewritten key
            out.append(f"{key}={_quote_if_needed(updates[key])}")
            written.add(key)
            continue
        out.append(raw_line)

    for key, value in updates.items():
        if key not in written:
            out.append(f"{key}={_quote_if_needed(value)}")

    content = "\n".join(out) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".env.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, str(path))
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def persist_updates(updates: Dict[str, str]) -> Optional[Path]:
    """Write updates to the preferred env file; fall back to the other one.

    Preferred target: `.aicoder/env` in the working directory when the
    `.aicoder` directory already exists, otherwise the user config file.
    Returns the path written, or None when both targets failed.
    """
    candidates = env_file_candidates()
    if (Path.cwd() / ".aicoder").is_dir():
        # The project already keeps a local config dir: write there first.
        targets = candidates
    else:
        # Do not create a project config dir on a whim: prefer the user file.
        targets = list(reversed(candidates))
    for path in targets:
        try:
            write_env_file(path, updates)
            return path
        except OSError:
            continue
    return None


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------

def _flatten_provider_results(results: Any) -> List[Any]:
    """Flatten hook results: call_hooks() returns a list, hooks may return a
    single provider dict or a list of them."""
    if results is None:
        return []
    if isinstance(results, dict):
        return [results]
    if isinstance(results, (list, tuple)):
        out: List[Any] = []
        for item in results:
            out.extend(_flatten_provider_results(item))
        return out
    return []


def _normalize_provider(item: Any) -> Optional[Dict[str, Any]]:
    """Validate a provider descriptor and fill in optional fields."""
    if not isinstance(item, dict):
        return None
    label = item.get("label") or item.get("id")
    vars_raw = item.get("vars")
    if not label or not isinstance(vars_raw, (list, tuple)):
        return None
    variables: List[Dict[str, Any]] = []
    for var in vars_raw:
        if not isinstance(var, dict):
            continue
        name = var.get("name")
        if not name or not isinstance(name, str):
            continue
        entry: Dict[str, Any] = {
            "name": name,
            "prompt": var.get("prompt") or name,
            "default": var.get("default") or "",
            "secret": bool(var.get("secret")),
        }
        choices_raw = var.get("choices")
        if isinstance(choices_raw, (list, tuple)):
            choices: List[Tuple[str, str]] = []
            for choice in choices_raw:
                if isinstance(choice, (list, tuple)) and len(choice) == 2:
                    choices.append((str(choice[0]), str(choice[1])))
                elif isinstance(choice, str):
                    choices.append((choice, choice))
            if choices:
                entry["choices"] = choices
        if callable(var.get("suggest")):
            entry["suggest"] = var["suggest"]
        variables.append(entry)
    if not variables:
        return None
    provider_id = item.get("id") or str(label).strip().lower().replace(" ", "-")
    provider: Dict[str, Any] = {
        "id": str(provider_id),
        "label": str(label),
        "vars": variables,
    }
    if callable(item.get("test")):
        provider["test"] = item["test"]
    protect_raw = item.get("protect")
    if isinstance(protect_raw, (list, tuple)):
        entries = [
            entry.strip()
            for entry in protect_raw
            if isinstance(entry, str) and entry.strip()
        ]
        if entries:
            provider["protect"] = entries
    return provider


def _register_provider_protections(providers: Iterable[Dict[str, Any]]) -> None:
    """Reserve the extra files a provider declares with its `protect` list."""
    for provider in providers:
        reason = f"credentials of provider {provider['label']}"
        for entry in provider.get("protect", ()):
            register_protected_path(entry, reason)


def collect_providers(app: Any = None) -> List[Dict[str, Any]]:
    """Builtin providers plus contributions from the config_provider_list hook.

    Every `protect` entry a provider carries is registered with the
    protected-paths registry so file_guard keeps those files from the AI.
    """
    providers: List[Dict[str, Any]] = []
    seen = set()

    for item in BUILTIN_PROVIDERS:
        provider = _normalize_provider(item)
        if provider and provider["id"] not in seen:
            seen.add(provider["id"])
            providers.append(provider)

    plugin_system = getattr(app, "plugin_system", None)
    if plugin_system is not None:
        try:
            results = plugin_system.call_hooks("config_provider_list")
        except Exception:
            results = None
        for item in _flatten_provider_results(results):
            provider = _normalize_provider(item)
            if provider and provider["id"] not in seen:
                seen.add(provider["id"])
                providers.append(provider)
    _register_provider_protections(providers)
    return providers


# ---------------------------------------------------------------------------
# Wizard
# ---------------------------------------------------------------------------

def _is_interactive(stdin: Any = None, stdout: Any = None) -> bool:
    """True only when both streams are terminals."""
    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    try:
        return bool(stdin.isatty()) and bool(stdout.isatty())
    except Exception:
        return False


def _read_input(prompt_text: str) -> Optional[str]:
    """input() that maps EOF / Ctrl-C to None instead of raising."""
    try:
        return input(prompt_text)
    except (EOFError, KeyboardInterrupt):
        print("")
        return None


def _needs_url(name: str) -> bool:
    """True for variables whose value has to be a full URL."""
    return name.endswith("_URL") or name.endswith("_ENDPOINT")


def _is_url(value: str) -> bool:
    """Loose URL check: scheme separator plus something after it."""
    scheme, sep, rest = value.partition("://")
    return bool(sep) and bool(scheme) and bool(rest)


def _confirm(prompt_text: str, default: bool) -> Optional[bool]:
    """Yes/no question; an empty answer takes the default. None on EOF."""
    hint = "[Y/n]" if default else "[y/N]"
    while True:
        answer = _read_input(f"{prompt_text} {hint}: ")
        if answer is None:
            return None
        answer = answer.strip().lower()
        if not answer:
            return default
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False
        print("Please answer yes or no.")


def _ask_choice(var: Dict[str, Any], choices: List[Tuple[str, str]]) -> Optional[str]:
    """Numbered choice prompt; an empty answer takes the first entry. None on EOF."""
    title = var.get("prompt") or var["name"]
    print(f"{title}:")
    for index, (label, _value) in enumerate(choices, 1):
        print(f"  {index}. {label}")
    while True:
        raw = _read_input(f"Select [1-{len(choices)}] (1): ")
        if raw is None:
            return None
        raw = raw.strip()
        if not raw:
            return choices[0][1]
        try:
            picked = int(raw)
        except ValueError:
            print(f"Please enter a number between 1 and {len(choices)}.")
            continue
        if picked < 1 or picked > len(choices):
            print(f"Please enter a number between 1 and {len(choices)}.")
            continue
        return choices[picked - 1][1]


def _effective_values(provider: Dict[str, Any], updates: Dict[str, str]) -> Dict[str, str]:
    """Values as they would be after saving: new input, then env, then default."""
    values: Dict[str, str] = {}
    for var in provider.get("vars", []):
        name = var["name"]
        # A key present in updates wins even when it is empty: the empty value
        # is a real answer (default dialect), not a missing one.
        if name in updates:
            values[name] = updates[name]
        else:
            values[name] = os.environ.get(name) or var.get("default", "")
    for name, value in updates.items():
        values.setdefault(name, value)
    return values


def _coerce_test_result(result: Any) -> Tuple[bool, str]:
    """Accept the shapes a provider test callable may return."""
    if isinstance(result, (tuple, list)) and len(result) == 2:
        return bool(result[0]), str(result[1])
    if isinstance(result, dict):
        return bool(result.get("ok")), str(result.get("message") or result.get("detail") or "")
    if isinstance(result, str):
        return False, result
    return bool(result), ""


def test_provider(provider: Dict[str, Any], values: Dict[str, str]) -> Tuple[bool, str]:
    """Run the provider's own probe, or the generic reachability probe."""
    probe = provider.get("test")
    if callable(probe):
        try:
            return _coerce_test_result(probe(values))
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"
    return _default_probe(values)


def run_wizard(providers: Iterable[Dict[str, Any]]) -> Optional[Dict[str, str]]:
    """Show the provider menu and collect values.

    Returns the collected KEY -> VALUE mapping, or None when the user skipped
    the menu or input ended (EOF / Ctrl-C).
    """
    providers = list(providers)
    if not providers:
        return None
    while True:
        print("")
        print("Configuration wizard - choose a provider:")
        for index, provider in enumerate(providers, 1):
            print(f"  {index}. {provider['label']}")
        print("  0. Skip (show the configuration error)")
        raw = _read_input(f"Select [0-{len(providers)}]: ")
        if raw is None:
            return None
        raw = raw.strip()
        if raw == "0":
            return None
        try:
            choice = int(raw)
        except ValueError:
            print("Please enter a number.")
            continue
        if choice < 1 or choice > len(providers):
            print(f"Please enter a number between 0 and {len(providers)}.")
            continue
        provider = providers[choice - 1]
        updates: Dict[str, str] = {}
        for var in provider["vars"]:
            name = var["name"]
            choices = var.get("choices")
            if choices:
                picked = _ask_choice(var, choices)
                if picked is None:
                    return None
                # Stored even when empty: the empty value IS the default dialect.
                updates[name] = picked
                continue
            current = os.environ.get(name) or var.get("default", "")
            suggest = var.get("suggest")
            if callable(suggest):
                # A suggestion derived from the previous answers replaces any
                # value left over from an earlier configuration.
                try:
                    current = suggest(updates) or current
                except Exception:
                    pass
            suffix = f" [{current}]" if current else ""
            prompt_text = f"{var.get('prompt') or name}{suffix}: "
            while True:
                answer = _read_input(prompt_text)
                if answer is None:
                    return None
                answer = answer.strip()
                if not answer:
                    answer = current
                if answer and _needs_url(name) and not _is_url(answer):
                    print("Please enter a full URL, e.g. https://host/v1.")
                    continue
                break
            if answer:
                updates[name] = answer

        wants_test = _confirm("Test the endpoint before saving?", default=True)
        if wants_test is None:
            return None
        if not wants_test:
            return updates

        ok, message = test_provider(provider, _effective_values(provider, updates))
        print(f"Endpoint test: {'OK' if ok else 'FAILED'} - {message}")
        if not ok:
            save_anyway = _confirm("Save the values anyway?", default=False)
            if save_anyway is None:
                return None
            if not save_anyway:
                continue
        return updates


def missing_names() -> List[str]:
    """Still-required variables, asked from Config when it is importable."""
    try:
        from aicoder.core.config import Config
        return list(Config.missing_config())
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Plugin registration
# ---------------------------------------------------------------------------

def create_plugin(ctx) -> None:
    """Register the config wizard hooks."""
    register_env_protection()

    def config_provider_list() -> List[Dict[str, Any]]:
        return BUILTIN_PROVIDERS

    def on_config_missing(missing: Iterable[str]) -> None:
        load_env_files()
        remaining = missing_names()
        if not remaining:
            return

        if not _is_interactive():
            print("")
            print("Missing configuration: " + ", ".join(remaining))
            print("Set it in .aicoder/env or ~/.config/aicoder-v3/env,")
            print("or export it in your shell before starting aicoder.")
            return

        providers = collect_providers(getattr(ctx, "app", None))
        updates = run_wizard(providers)
        if not updates:
            return

        for name, value in updates.items():
            os.environ[name] = value

        saved_to = persist_updates(updates)
        if saved_to is not None:
            print(f"Saved configuration to {saved_to}")
            print("Variables already exported in your shell still take precedence.")
        else:
            print("Could not write an env file; the values apply to this run only.")

        provider_changed = (
            "API_PROVIDER" in updates
            and updates["API_PROVIDER"].lower() != _PROVIDER_AT_IMPORT
        )
        if provider_changed:
            print("Restart aicoder to apply the provider dialect change.")

        still_missing = missing_names()
        if still_missing:
            print("Configuration still incomplete: " + ", ".join(still_missing))
        else:
            print("Configuration complete.")

    ctx.register_hook("config_provider_list", config_provider_list)
    ctx.register_hook("on_config_missing", on_config_missing)
