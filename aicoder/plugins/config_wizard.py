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
   "secret"}]}. No network check is done when a value is entered; values of
   variables whose name ends in _URL or _ENDPOINT only need a URL shape
   (scheme plus host), anything else is asked again.
3. Persist the entered values to an env file (mode 0600, atomic replace:
   existing keys rewritten in place, comments and unrelated lines preserved)
   and export them in the current process so startup continues.

Non-interactive runs (pipes, redirects, EOF, Ctrl-C) never block: the wizard
prints the missing variables plus a hint and returns, so the usual validation
error follows unchanged.

Note: the API client class is chosen when aicoder.core.aicoder is imported,
which happens before this hook runs. A changed API_PROVIDER therefore only
takes full effect on the next start; the wizard prints a restart notice in
that case.
"""

import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional


# Provider dialect in effect when this module was imported: changing it below
# does not reload the already-imported API client class.
_PROVIDER_AT_IMPORT = os.environ.get("API_PROVIDER", "").lower()


BUILTIN_PROVIDERS: List[Dict[str, Any]] = [
    {
        "id": "anthropic",
        "label": "Anthropic Messages API",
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
        "vars": [
            {
                "name": "OPENAI_BASE_URL",
                "prompt": "Base URL",
                "default": "https://api.openai.com/v1",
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
        "id": "custom",
        "label": "Custom / generic endpoint",
        "vars": [
            {
                "name": "API_BASE_URL",
                "prompt": "Base URL",
                "default": "",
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
        variables.append({
            "name": name,
            "prompt": var.get("prompt") or name,
            "default": var.get("default") or "",
            "secret": bool(var.get("secret")),
        })
    if not variables:
        return None
    provider_id = item.get("id") or str(label).strip().lower().replace(" ", "-")
    return {"id": str(provider_id), "label": str(label), "vars": variables}


def collect_providers(app: Any = None) -> List[Dict[str, Any]]:
    """Builtin providers plus contributions from the config_provider_list hook."""
    providers: List[Dict[str, Any]] = []
    seen = set()

    for item in BUILTIN_PROVIDERS:
        provider = _normalize_provider(item)
        if provider and provider["id"] not in seen:
            seen.add(provider["id"])
            providers.append(provider)

    plugin_system = getattr(app, "plugin_system", None)
    if plugin_system is None:
        return providers
    try:
        results = plugin_system.call_hooks("config_provider_list")
    except Exception:
        results = None
    for item in _flatten_provider_results(results):
        provider = _normalize_provider(item)
        if provider and provider["id"] not in seen:
            seen.add(provider["id"])
            providers.append(provider)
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
            current = os.environ.get(name) or var.get("default", "")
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
