"""remote_browser - drive a real browser running on another device.

Three tools, all talking to the box's remote browser hub over loopback:

  remote_browser_help()      the hub's own manual: what a worker is, every
                             command a device declares, its arguments and the
                             reply shape. The model reads this instead of
                             guessing, because the command list is the device's
                             business and changes without this file changing.
  remote_browser_workers()   the workers connected right now, each with the
                             caps it declares. An alias exists only while its
                             device is online.
  remote_browser_call(...)   run one command on one worker and return its
                             reply as JSON text. Pictures inside the reply
                             (screenshots) are never dumped as base64: they
                             are attached to the conversation through the
                             vision plugin's "inject_image" hook, and the text
                             keeps only a placeholder. Optionally the model
                             asks for the picture to be kept as a file.

Env, both required or the plugin registers nothing at all:
  REMOTE_BROWSER_URL=<hub base address, e.g. http://127.0.0.1:17500>
                     box-wide, set by cockpit-run.sh; the address is never
                     printed to the model and never carried in an error
  REMOTE_BROWSER_TOKEN=<account token>
                     per person, from the user store, filled on the settings
                     page. Without a token the tools do not exist for that
                     turn, so the model never learns the service is there.

Runtime toggle, only when the env pair above is set at startup:
  /remote-browser on|off|status   (alias /rb)
off removes the three tools from the model's schema for the rest of the
session, on puts them back (refused when the env pair is gone). Nothing is
persisted: a restart re-reads the env vars.

Nothing here runs a shell or reads a file: the jail has no shell and no /proc
of its own, so the URL and the token stay out of the model's reach. Error text
from urllib is dropped on purpose - it carries the host and the port.
"""

import base64
import fnmatch
import json
import os
import socket

from aicoder.core.config import Config
from aicoder.utils.bool_utils import FALSY, TRUTHY
from aicoder.utils.log import LogUtils

# urllib (ssl/http.client/email/ipaddress) and tempfile (shutil) cost ~1s on a
# slow box. Neither is touched unless the hub is configured and a request is
# actually made, so both are imported at that point.
_urllib_modules = None


def _get_urllib():
    """Return (urllib.request, urllib.error, urllib.parse), imported on use."""
    global _urllib_modules
    if _urllib_modules is None:
        import urllib.error
        import urllib.parse
        import urllib.request
        _urllib_modules = (urllib.request, urllib.error, urllib.parse)
    return _urllib_modules

# How much of one hub reply we are willing to put in the prompt. A screenshot
# is a base64 picture and a page can be a whole dashboard; past this point the
# result is clipped, with a note saying how much was left out.
_RESULT_CAP = 120000
# The manual is long but never that long.
_DOC_CAP = 120000
# Bytes read from the socket before giving up on the reply: the hub allows
# results up to 64 MB, we never want that much in memory or in a prompt.
_READ_CAP = 8 << 20
# Default and ceiling for one command, in seconds, matching the hub.
_TIMEOUT_DEFAULT = 120
_TIMEOUT_MAX = 600
# Slack added to the HTTP timeout so the hub's own timeout fires first and its
# error message (which is useful) beats our socket timeout (which is not).
_HTTP_SLACK = 15

_TOOL_HELP = "remote_browser_help"
_TOOL_WORKERS = "remote_browser_workers"
_TOOL_CALL = "remote_browser_call"


def _cfg():
    """(base, token) for the hub, or None when this turn cannot use it.

    Both halves must be there: the address is the box's, the token is the
    person's. A turn with no token must not see the tools at all.
    """
    base = os.environ.get("REMOTE_BROWSER_URL", "").strip().rstrip("/")
    token = os.environ.get("REMOTE_BROWSER_TOKEN", "").strip()
    if not base or not token:
        return None
    if not _valid_base(base):
        return None
    return base, token


def _valid_base(base: str) -> bool:
    """True for an http(s) URL with a host part.

    Checked by hand: pulling in urllib just to parse the scheme would cost
    a fifth of a second at plugin load on a slow box.
    """
    scheme, sep, rest = base.partition("://")
    if not sep or scheme.lower() not in ("http", "https"):
        return False
    return bool(rest.split("/", 1)[0])


def _fail(tool, msg):
    """The shape every tool answers with, carrying one readable sentence."""
    return {
        "tool": tool,
        "friendly": f"{tool}: {msg}",
        "detailed": f"{tool} failed: {msg}",
    }


def _call(method, path, payload=None, timeout=_TIMEOUT_DEFAULT + _HTTP_SLACK):
    """(status, decoded, err) for one hub request; err is safe to show.

    Error sentences are written here, never copied from the exception: the
    exception text names the host and the port, and the address is exactly
    what this plugin keeps out of the model's context.
    """
    cfg = _cfg()
    if cfg is None:
        return None, None, "remote browser is not configured for this turn"
    base, token = cfg
    headers = {
        "Authorization": "Bearer " + token,
        "Accept": "application/json",
        # A named agent keeps the public hub reachable: a cloudflare-fronted
        # host rejects urllib's default User-Agent with HTTP 403 (error 1010).
        "User-Agent": "aicoder-remote-browser/1.0",
    }
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    urllib_request, urllib_error, _parse = _get_urllib()
    req = urllib_request.Request(base + path, data=data, headers=headers, method=method)
    status = None
    raw = b""
    try:
        with urllib_request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            raw = resp.read(_READ_CAP)
    except urllib_error.HTTPError as exc:
        # A refusal is a normal answer from the hub: it explains itself in the
        # body, and that sentence is worth passing on.
        status = exc.code
        try:
            raw = exc.read(_READ_CAP)
        except Exception:
            raw = b""
    except (urllib_error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return None, None, f"the remote browser hub did not answer in {timeout}s"
        return None, None, "the remote browser hub did not answer (connection failed)"
    doc = None
    try:
        doc = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        doc = None
    if status is not None and status >= 400:
        msg = ""
        if isinstance(doc, dict):
            msg = str(doc.get("error") or "").strip()
        if not msg:
            msg = f"the hub answered HTTP {status}"
        return status, None, msg
    if doc is None:
        return status, None, "the hub answered something that is not JSON"
    return status, doc, ""


def _clip(text, cap, what):
    """Cut one reply down to what the prompt can afford, saying so."""
    if len(text) <= cap:
        return text
    return f"{text[:cap]}\n[{what} clipped at {cap} of {len(text)} characters]"


def remote_browser_help(args=None) -> dict:
    """The hub's own manual, as markdown."""
    _status, doc, err = _call("GET", "/help")
    if err:
        return _fail(_TOOL_HELP, err)
    md = doc.get("markdown") if isinstance(doc, dict) else ""
    if not isinstance(md, str) or not md.strip():
        return _fail(_TOOL_HELP, "the hub sent no manual")
    return {
        "tool": _TOOL_HELP,
        "friendly": "remote_browser_help: manual for the remote browser hub",
        "detailed": _clip(md, _DOC_CAP, "manual"),
    }


def remote_browser_workers(args=None) -> dict:
    """One line per connected worker: alias, state, caps."""
    _status, doc, err = _call("GET", "/api/workers")
    if err:
        return _fail(_TOOL_WORKERS, err)
    workers = doc.get("workers") if isinstance(doc, dict) else None
    if not isinstance(workers, list):
        return _fail(_TOOL_WORKERS, "the hub sent no worker list")
    if not workers:
        return {
            "tool": _TOOL_WORKERS,
            "friendly": "remote_browser_workers: no workers are connected right now",
            "detailed": (
                "remote_browser_workers: no remote browser worker is connected "
                "right now, so there is no alias to call. A worker's alias "
                "exists only while its device is online; tell the person that "
                "the device has to be connected before this can be used."
            ),
        }
    lines = []
    for w in workers:
        if not isinstance(w, dict):
            continue
        alias = str(w.get("alias") or "").strip()
        if not alias:
            continue
        caps = ", ".join(str(c) for c in (w.get("caps") or []))
        online = bool(w.get("online"))
        connected = str(w.get("connected") or "").strip()
        line = f"{alias}  online={online}"
        if connected:
            line += f"  connected={connected}"
        line += f"  caps: {caps or '(none)'}"
        lines.append(line)
    if not lines:
        return _fail(_TOOL_WORKERS, "the hub sent no usable worker")
    return {
        "tool": _TOOL_WORKERS,
        "friendly": f"remote_browser_workers: {len(lines)} worker(s) listed",
        "detailed": _clip("\n".join(lines), _RESULT_CAP, "worker list"),
    }


def _arg_list(raw):
    """The command arguments as the hub wants them: strings, nothing nested."""
    if raw is None:
        return [], ""
    if not isinstance(raw, list):
        return None, "args must be a list of strings"
    out = []
    for item in raw:
        if item is None:
            continue
        if isinstance(item, (dict, list)):
            return None, "args must be a list of strings, not a nested object"
        if isinstance(item, bool):
            out.append("true" if item else "false")
        else:
            out.append(str(item))
    return out, ""


# Inline pictures arrive as data URIs ("data:image/png;base64,..."). A
# screenshot is hundreds of kilobytes of base64: as text it blows the prompt
# apart and tells the model nothing. So the data URI never reaches the prompt
# as text. It is decoded, written to a private temp file inside the project
# directory, and handed to the vision plugin through the "inject_image"
# capability hook, which puts it in the conversation as a real image part. The
# text the model reads carries only a placeholder where the picture was.
_EXT_BY_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
# The context object handed to create_plugin. Kept so a tool can ask another
# plugin for a capability (the plugin system owns the hooks, the tool only has
# its arguments).
_CTX = None

# Files the AI may never overwrite with a saved screenshot, used when the jail
# does not export AICODER_PROTECT_FILES itself.
_DEFAULT_PROTECT = (
    ".aicoder/plugins",
    ".aicoder/autoexec",
    ".aicoder/settings.json",
    ".aicoder/stats.log",
    ".aicoder/agent.log",
    ".aicoder/chat.jsonl",
    ".aicoder/session.jsonl",
    ".aicoder/session.jsonl.lock",
    ".aicoder/history",
    "data/app.db",
    "data/app.db-wal",
    "data/app.db-shm",
    "static/icon*.png",
    "static/logo*.png",
    "static/apple-touch-icon*.png",
    "static/favicon*.png",
    "web/icon*.png",
    "web/logo*.png",
    "web/apple-touch-icon*.png",
)


def _image_payload(value):
    """(mime, raw bytes) when value is an inline base64 image, else None."""
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s.startswith("data:image/"):
        return None
    cut = s.find(";base64,")
    if cut < 0 or cut > 80:
        return None
    mime = s[len("data:"):cut].strip().lower()
    if mime not in _EXT_BY_MIME:
        return None
    try:
        raw = base64.b64decode(s[cut + len(";base64,"):].strip(), validate=True)
    except (ValueError, TypeError):
        return None
    if not raw:
        return None
    return mime, raw


def _extract_images(node, images, where=""):
    """Copy of node with every inline image replaced by a placeholder.

    Each picture found is appended to images as (where, mime, raw bytes), the
    location string saying which field it came from.
    """
    if isinstance(node, str):
        payload = _image_payload(node)
        if payload is None:
            return node
        mime, raw = payload
        images.append((where or "result", mime, raw))
        return f"<image: {mime}, {len(raw)} bytes, attached separately>"
    if isinstance(node, dict):
        out = {}
        for key, value in node.items():
            child = f"{where}.{key}" if where else str(key)
            out[key] = _extract_images(value, images, child)
        return out
    if isinstance(node, list):
        out = []
        for index, value in enumerate(node):
            child = f"{where}[{index}]" if where else f"[{index}]"
            out.append(_extract_images(value, images, child))
        return out
    return node


def _inject_images(images, worker, cmd):
    """Hand every image to the vision plugin; count how many became visible.

    The file is written inside the current directory because the vision
    plugin only reads files the jail can see, and it is removed again right
    after the hook returns: it exists for one call and nothing else.
    """
    if not images or _CTX is None:
        return 0
    system = getattr(getattr(_CTX, "app", None), "plugin_system", None)
    if system is None:
        return 0
    cwd = os.getcwd()
    import tempfile  # pulls shutil; only needed when an image is saved
    injected = 0
    for where, mime, raw in images:
        path = None
        try:
            fd, path = tempfile.mkstemp(
                prefix=".remote_browser_", suffix=_EXT_BY_MIME.get(mime, ".img"), dir=cwd
            )
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw)
            note = (
                f"Image from remote_browser_call: command '{cmd}' on worker "
                f"{worker} ({where}, {mime}, {len(raw)} bytes). Look at this "
                "picture before you answer."
            )
            results = system.call_hooks("inject_image", path, note)
            if results and any(bool(one) for one in results):
                injected += 1
        except Exception:
            pass
        finally:
            if path:
                try:
                    os.unlink(path)
                except OSError:
                    pass
    return injected


def _is_protected(rel):
    """True when the relative path names a file the AI must not overwrite."""
    raw = os.environ.get("AICODER_PROTECT_FILES", "").strip()
    entries = raw.split(":") if raw else list(_DEFAULT_PROTECT)
    for entry in entries:
        entry = entry.strip()
        if not entry or entry.startswith("~") or entry.startswith("/"):
            continue
        if entry.startswith("./"):
            entry = entry[2:]
        if "*" in entry or "?" in entry:
            if fnmatch.fnmatch(rel, entry):
                return True
        elif rel == entry or rel.startswith(entry.rstrip("/") + "/"):
            return True
    return False


def _save_image(save, images):
    """Write the first image to an AI-chosen path inside the project.

    Returns (saved path, error sentence); both empty-safe. The path is always
    relative to the project directory: anything that escapes it, and every
    protected file (plugins, settings, logs, database, icons), is refused.
    """
    if not images:
        return "", "the reply carried no image to save"
    cwd = os.path.realpath(os.getcwd())
    target = os.path.realpath(os.path.join(cwd, save))
    if target != cwd and not target.startswith(cwd + os.sep):
        return "", "save must stay inside the project directory"
    rel = os.path.relpath(target, cwd)
    if rel == ".":
        return "", "save must name a file, not the project directory"
    if _is_protected(rel):
        return "", f"{rel} is a protected file and cannot be overwritten"
    _where, mime, raw = images[0]
    if not os.path.splitext(rel)[1]:
        rel += _EXT_BY_MIME.get(mime, ".img")
        target = os.path.join(cwd, rel)
    try:
        parent = os.path.dirname(target)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(target, "wb") as handle:
            handle.write(raw)
    except OSError:
        return "", "the image could not be written there"
    return rel, ""


def remote_browser_call(args=None) -> dict:
    """Run one command on one worker and return its reply."""
    d = args if isinstance(args, dict) else {}
    worker = str(d.get("worker") or "").strip()
    cmd = str(d.get("cmd") or "").strip()
    if not worker or not cmd:
        return _fail(
            _TOOL_CALL,
            "usage: remote_browser_call(worker=\"<alias>\", cmd=\"<command>\", "
            "args=[...], timeout=120). Call remote_browser_workers first for "
            "the aliases and their caps, and remote_browser_help for every "
            "command and the arguments it takes.",
        )
    cargs, err = _arg_list(d.get("args"))
    if err:
        return _fail(_TOOL_CALL, err)
    timeout = _TIMEOUT_DEFAULT
    raw_timeout = d.get("timeout")
    if raw_timeout not in (None, ""):
        try:
            timeout = int(float(raw_timeout))
        except (TypeError, ValueError):
            return _fail(_TOOL_CALL, "timeout must be a number of seconds")
        if timeout < 1:
            timeout = 1
        if timeout > _TIMEOUT_MAX:
            timeout = _TIMEOUT_MAX
    payload = {"worker": worker, "cmd": cmd, "args": cargs, "timeout": timeout}
    _status, doc, err = _call("POST", "/api/command", payload, timeout=timeout + _HTTP_SLACK)
    if err:
        return _fail(_TOOL_CALL, err)
    if isinstance(doc, dict) and doc.get("ok") is False:
        msg = str(doc.get("error") or "the hub refused the command")
        return _fail(_TOOL_CALL, msg)
    res = doc.get("result") if isinstance(doc, dict) else None
    if res is None:
        res = doc
    images = []
    stripped = _extract_images(res, images, "result")
    notes = []
    raw_save = str(d.get("save") or "").strip()
    if raw_save:
        saved, save_err = _save_image(raw_save, images)
        if save_err:
            notes.append(f"save refused: {save_err}")
        else:
            notes.append(f"image saved to {saved}")
    injected = _inject_images(images, worker, cmd)
    if images:
        if injected:
            notes.append(
                f"{injected} of {len(images)} image(s) from this reply are attached "
                "to the conversation as a user message: you can see the picture. "
                "Look at it before you answer."
            )
        else:
            notes.append(
                "the reply carried an image but it could not be attached for "
                "viewing in this turn (no image-capable plugin is available). "
                "Do not guess what the picture shows: say you cannot see it."
            )
    try:
        text = json.dumps(stripped, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(stripped)
    if notes:
        text = text + "\n[" + "; ".join(notes) + "]"
    state = ""
    if isinstance(res, dict):
        state = str(res.get("status") or "").strip()
    tail = f" -> {state}" if state else ""
    if injected:
        tail += ", image attached"
    return {
        "tool": _TOOL_CALL,
        "friendly": f"remote_browser_call: {cmd} on {worker}{tail}",
        "detailed": _clip(text, _RESULT_CAP, "result"),
    }


def _tool_definitions():
    """Tool definitions in tool-manager shape, built fresh on every call so
    a caller mutating one dict cannot poison the next registration."""
    return {
        _TOOL_HELP: {
            "execute": remote_browser_help,
            "description": (
                "Manual of the remote browser service: what a worker is, every "
                "device command with its arguments and reply shape, hub error "
                "codes. Call FIRST before remote_browser_call — command names and "
                "argument shapes are not guessable."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
            "auto_approved": True,
        },
        _TOOL_WORKERS: {
            "execute": remote_browser_workers,
            "description": (
                "List connected remote browser workers: alias, online state, "
                "declared commands (caps). Call before remote_browser_call — an "
                "alias exists only while its device is connected."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
            "auto_approved": True,
        },
        _TOOL_CALL: {
            "execute": remote_browser_call,
            "description": (
                "Run one command on one remote browser worker (a real browser on "
                "another device, e.g. a phone); returns its reply as JSON. See "
                "remote_browser_workers for aliases/caps and remote_browser_help "
                "for commands and args. args = list of strings; timeout in seconds "
                "(default 120, max 600). A screenshot in the reply is attached as "
                "a real image you can see (the text carries a placeholder). "
                "save=\"<path>\" also keeps the image as a file, relative to the "
                "project dir (protected files refused)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "worker": {
                        "type": "string",
                        "description": "Alias of the worker, from remote_browser_workers",
                    },
                    "cmd": {
                        "type": "string",
                        "description": "Command name, from remote_browser_help",
                    },
                    "args": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Command arguments as strings, in the order the manual gives",
                    },
                    "timeout": {
                        "type": "integer",
                        "description": "Seconds to wait for the device (default 120, max 600)",
                    },
                    "save": {
                        "type": "string",
                        "description": (
                            "Optional: also save the reply image here, relative to "
                            "the project dir (e.g. \"shots/home.png\"). Refused "
                            "outside the project or for protected files."
                        ),
                    },
                },
                "required": ["worker", "cmd"],
            },
            "auto_approved": True,
        },
    }


def _app():
    return getattr(_CTX, "app", None) if _CTX is not None else None


def _tool_dicts():
    """(tool_manager.tools, plugin_system.tools); either may be None when the
    plugin was loaded without a live app behind it."""
    app = _app()
    manager_tools = getattr(getattr(app, "tool_manager", None), "tools", None)
    plugin_tools = getattr(getattr(app, "plugin_system", None), "tools", None)
    return (
        manager_tools if isinstance(manager_tools, dict) else None,
        plugin_tools if isinstance(plugin_tools, dict) else None,
    )


def _tools_enabled() -> bool:
    manager_tools, plugin_tools = _tool_dicts()
    live = manager_tools if manager_tools is not None else plugin_tools
    return bool(live) and _TOOL_CALL in live


def _set_tools(enabled: bool) -> bool:
    """Add or remove the three tools in both stores. Returns True when
    anything actually changed, so an idempotent repeat stays silent (no
    pointless system-prompt rebuild)."""
    manager_tools, plugin_tools = _tool_dicts()
    if manager_tools is None and plugin_tools is None:
        return False
    changed = False
    if enabled:
        denied = Config.tools_deny()
        allowed = Config.tools_allow()
        for name, tool_def in _tool_definitions().items():
            if name in denied:
                continue
            if allowed is not None and name not in allowed:
                continue
            if plugin_tools is not None:
                plugin_def = {
                    "fn": tool_def["execute"],
                    "description": tool_def["description"],
                    "parameters": tool_def["parameters"],
                    "auto_approved": tool_def["auto_approved"],
                    "formatArguments": None,
                    "generatePreview": None,
                }
                if plugin_tools.get(name) != plugin_def:
                    plugin_tools[name] = plugin_def
                    changed = True
            # Only fill a missing manager entry: a startup entry already
            # carries "type": "plugin" and must be left as it is.
            if manager_tools is not None and name not in manager_tools:
                manager_tools[name] = {
                    "execute": tool_def["execute"],
                    "description": tool_def["description"],
                    "parameters": tool_def["parameters"],
                    "auto_approved": tool_def["auto_approved"],
                }
                changed = True
    else:
        for name in (_TOOL_HELP, _TOOL_WORKERS, _TOOL_CALL):
            for store in (manager_tools, plugin_tools):
                if store is not None and name in store:
                    del store[name]
                    changed = True
    return changed


def _refresh_after_toggle() -> None:
    """The model schema is baked into the system prompt at startup, so a
    toggle must recalculate tool tokens and rebuild the prompt or the model
    keeps (or never gets) the tools. Same idiom as handoff/redactor."""
    app = _app()
    if app is None:
        return
    for method_name in ("_calculate_tool_tokens", "rebuild_system_prompt"):
        method = getattr(app, method_name, None)
        if callable(method):
            try:
                method()
            except Exception as e:
                LogUtils.warn(f"[remote-browser] {method_name} failed: {e}")


_REMOTE_BROWSER_USAGE = (
    "Remote browser tools toggle (runtime only, nothing is persisted).\n"
    "The commands exist only when REMOTE_BROWSER_URL and REMOTE_BROWSER_TOKEN\n"
    "were both set at process start; a restart re-reads the env vars.\n"
    "  /remote-browser on      add the remote_browser_help / remote_browser_workers /\n"
    "                          remote_browser_call tools back to the model schema\n"
    "  /remote-browser off     remove those three tools for the rest of the session\n"
    "  /remote-browser status  show whether they are currently exposed\n"
    "  /remote-browser help    this text\n"
    "Alias: /rb"
)


def _handle_remote_browser_command(args_str) -> str:
    parts = (args_str or "").strip().lower().split()
    sub = parts[0] if parts else ""
    if not sub or sub == "help":
        return _REMOTE_BROWSER_USAGE
    if sub in TRUTHY:
        if _cfg() is None:
            return (
                "Remote browser stays DISABLED - REMOTE_BROWSER_URL and "
                "REMOTE_BROWSER_TOKEN must both be set at process start."
            )
        if _set_tools(True):
            _refresh_after_toggle()
        if _tools_enabled():
            return (
                "Remote browser ENABLED - the three remote_browser_* tools "
                "are available to the model."
            )
        return (
            "Remote browser stays DISABLED - TOOLS_ALLOW/TOOLS_DENY config "
            "blocks the tools."
        )
    if sub in FALSY:
        if _set_tools(False):
            _refresh_after_toggle()
        return (
            "Remote browser DISABLED - the three remote_browser_* tools are "
            "removed for this session."
        )
    if sub == "status":
        state = "ENABLED" if _tools_enabled() else "DISABLED"
        if _cfg() is None:
            note = "NOT configured (REMOTE_BROWSER_URL/REMOTE_BROWSER_TOKEN missing)"
        else:
            note = "configured"
        return (
            f"Remote browser: {state} ({note}).\n"
            "Runtime toggle only - a restart restores the startup state from env."
        )
    return f"Unknown subcommand: {sub}\nUsage: /remote-browser [on|off|status|help]"


def create_plugin(ctx) -> None:
    global _CTX
    _CTX = ctx
    # No address or no token for this turn: register nothing. A tool the model
    # cannot use is worse than an absent one - it would advertise a service the
    # person never gave this turn access to.
    if _cfg() is None:
        return
    _set_tools(True)
    manager_tools, plugin_tools = _tool_dicts()
    if manager_tools is None and plugin_tools is None:
        # Loaded without a live app behind the context: fall back to the
        # normal registration path (it re-applies TOOLS_ALLOW/TOOLS_DENY).
        for name, tool_def in _tool_definitions().items():
            ctx.register_tool(
                name=name,
                fn=tool_def["execute"],
                description=tool_def["description"],
                parameters=tool_def["parameters"],
                auto_approved=tool_def["auto_approved"],
            )
    ctx.register_command(
        "remote-browser",
        _handle_remote_browser_command,
        "Toggle the remote browser tools (on|off|status)",
    )
    ctx.register_command(
        "rb",
        _handle_remote_browser_command,
        "Alias for /remote-browser",
    )
