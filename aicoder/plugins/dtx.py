"""Direct access to the dtx host-side command server.

dtx is a dynamic command server on the host machine. It exposes a Unix
socket (normally /run/user/1000/tmp/dtx-server.sock);one command line per
connection is written to the socket and the raw result text is returned.

The command set is dynamic -- commands come and go -- so always run
`help` first to discover what is available,and `help <command>` for the
usage of a specific command. This plugin is a dumb forwarder: any command
line is passed through unchanged and the raw output is returned. The command
list is never fetched at plugin load: `list` (and `help`) are one tool call
away and a round trip there would delay every startup.

Optional @payload framing: the dtx tool's 'payload' parameter is sent
after the header line with a trailing '@payload <nbytes>'; the gateway
streams those bytes into a temp file and substitutes its path as the
final argv entry (also DTX_PAYLOAD_FILE). For big content that does not
fit (or would be mangled) in a single command line.
"""

import hashlib
import json
import os
import socket
import subprocess
import time
from typing import Dict, List, Optional, Tuple

from aicoder.core.config import Config
from aicoder.utils.bool_utils import env_bool
from aicoder.utils.log import LogUtils
from aicoder.utils.num_utils import coerce_int

SOCKET_PATH = "/run/user/1000/tmp/dtx-server.sock"
# Gateway @payload framing cap (server -max-payload default, 64 MiB).
MAX_PAYLOAD_BYTES = 64 << 20

# Paging of long results. The full output of an oversized command is kept in
# this plugin's memory (never re-run: dtx commands can take minutes) and the
# AI is served one slice per call. Page size follows the live tool-result cap
# (Config.max_tool_result_size(), i.e. /tools cap or MAX_TOOL_RESULT_SIZE).
PAGE_CACHE_MAX_ENTRIES = 8
PAGE_CACHE_MAX_BYTES = 8 << 20
PAGE_FOOTER_BUDGET = 400  # chars reserved for the footer line
PAGE_FOOTER_HINT_MAX = 160  # chars kept from the command in the hint

DTX_DESCRIPTION = (
    "Direct access to the host-side dtx command server. The command set is "
    "dynamic: run 'help' first, then 'help <command>' for usage. One command "
    "per call; the returned text is the server's raw result."
)


def _socket_path() -> str:
    tmpdir = os.environ.get("TMP")
    if tmpdir:
        return os.path.join(tmpdir, "dtx-server.sock")
    return SOCKET_PATH


def _socket_alive(timeout: float = 1.0) -> bool:
    """True only if the dtx socket exists AND a server is accepting connections.

    Equivalent to `nc -z -U <path>`: a stale socket file with no listener
    fails (ECONNREFUSED), a missing file fails (ENOENT).
    """
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(_socket_path())
            return True
    except OSError:
        return False


def _frame_payload(cmdline: str, payload: str) -> bytes:
    """Header line with trailing '@payload <nbytes>' + raw body bytes.

    The gateway streams nbytes after the newline into a temp file it
    creates and substitutes that path as the final argv entry (also
    DTX_PAYLOAD_FILE). The client never names a path.
    """
    body = payload.encode("utf-8")
    if len(body) > MAX_PAYLOAD_BYTES:
        raise ValueError(
            f"dtx: payload too large ({len(body)} bytes > {MAX_PAYLOAD_BYTES})"
        )
    header = f"{cmdline.strip()} @payload {len(body)}\n".encode("utf-8")
    return header + body


def _request(cmdline: str, payload: Optional[str] = None) -> str:
    """Send one dtx command line and return the raw result text.

    With payload, sends '@payload' framing (raw bytes) instead of a
    plain text line; the command receives a gateway temp-file path.
    """
    if not cmdline.strip():
        raise ValueError("dtx: empty command line (try 'help')")

    socket_path = _socket_path()
    if payload is None:
        result = subprocess.run(
            ["nc", "-N", "-U", socket_path],
            input=cmdline + "\n",
            text=True,
            capture_output=True,
            timeout=300,
            check=False,
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or f"socket {socket_path} unreachable"
            raise RuntimeError(f"dtx request failed: {detail}")
        return result.stdout.strip()

    result = subprocess.run(
        ["nc", "-N", "-U", socket_path],
        input=_frame_payload(cmdline, payload),
        capture_output=True,
        timeout=300,
        check=False,
    )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip() or (
            f"socket {socket_path} unreachable"
        )
        raise RuntimeError(f"dtx request failed: {detail}")
    return result.stdout.decode("utf-8", "replace").strip()


def _max_result_len() -> int:
    """AI-facing result limit, same arithmetic as ToolManager._check_size."""
    max_size = Config.max_tool_result_size()
    return max_size - (max_size // 100)


def _page_len() -> int:
    """Chars per page: the live cap minus room for the footer line.

    Read on every call so `/tools cap <bytes>` (MAX_TOOL_RESULT_SIZE) applies
    to the next dtx call without a restart.
    """
    max_len = _max_result_len()
    reserve = min(PAGE_FOOTER_BUDGET, max_len // 4)
    return max(1, max_len - reserve)


def _page_bounds(content: str, page_len: int) -> List[Tuple[int, int]]:
    """Split content into newline-aligned character ranges of <= page_len."""
    bounds: List[Tuple[int, int]] = []
    start = 0
    total = len(content)
    while start < total:
        end = min(start + page_len, total)
        if end < total:
            cut = content.rfind("\n", start, end)
            if cut >= start:
                end = cut + 1
        if end <= start:  # one line longer than a page: hard cut
            end = min(start + page_len, total)
        bounds.append((start, end))
        start = end
    return bounds


def _fit_page(body: str, footer: str, max_len: int) -> str:
    """Body + footer; trims the body only if the footer would push the result
    over the tool-result cap (tiny caps)."""
    room = max_len - len(footer) - 1
    if room <= 0:
        return footer
    if len(body) > room:
        body = body[:room]
    return body + "\n" + footer


def create_plugin(ctx):
    if env_bool("DTX_DISABLED"):
        return
    if not _socket_alive():
        return

    # No 'list' round trip here: it costs up to half a second of startup on a
    # slow box, and the description already says to run 'help' first.
    description = DTX_DESCRIPTION

    # Full output of oversized commands, keyed by command line + payload hash.
    # Values: (last_access, content, page_len). The page_len recorded at cache
    # time keeps the page boundaries stable for the caller that is paging
    # through it, even if the cap changes mid-way.
    _page_cache: Dict[str, Tuple[float, str, int]] = {}

    def _cache_key(command: str, payload: Optional[str]) -> str:
        key = command.strip()
        if payload is not None:
            digest = hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]
            key += f"\x00payload:{digest}"
        return key

    def _cache_get(key: str) -> Optional[Tuple[str, int]]:
        entry = _page_cache.get(key)
        if entry is None:
            return None
        _page_cache[key] = (time.time(), entry[1], entry[2])  # refresh LRU
        return entry[1], entry[2]

    def _cache_set(key: str, content: str, page_len: int) -> None:
        _page_cache[key] = (time.time(), content, page_len)
        while len(_page_cache) > 1:
            total = sum(len(c) for _, c, _ in _page_cache.values())
            if (
                len(_page_cache) <= PAGE_CACHE_MAX_ENTRIES
                and total <= PAGE_CACHE_MAX_BYTES
            ):
                break
            victim = min(_page_cache, key=lambda k: _page_cache[k][0])
            del _page_cache[victim]

    def _footer(
        page_no: int,
        total_pages: int,
        total_chars: int,
        start: int,
        end: int,
        command: str,
        payload: Optional[str],
    ) -> str:
        """One-line footer telling the AI that the result was split and how to
        get the next part (copy-pasteable call, same command line)."""
        head = (
            f"[dtx page {page_no}/{total_pages} | {total_chars} chars total | "
            f"showing chars {start}-{end} | "
        )
        if page_no >= total_pages:
            return head + "last page]"
        cmd = command.strip()
        if len(cmd) > PAGE_FOOTER_HINT_MAX:
            cmd = cmd[:PAGE_FOOTER_HINT_MAX] + "..."
        hint = f"dtx(command={json.dumps(cmd)}, page={page_no + 1}"
        if payload is not None:
            hint += ", payload=<the same payload>"
        hint += ")"
        return head + f"MORE: call {hint}]"

    def dtx_command(args_str: str) -> str:
        return _request(args_str)

    def dtx_tool(args: dict) -> dict:
        if not isinstance(args, dict):
            raise TypeError("dtx arguments must be an object")

        command = args.get("command")
        if not isinstance(command, str) or not command.strip():
            raise ValueError("dtx: 'command' is required (e.g. 'help')")

        payload = args.get("payload")
        if payload is not None and not isinstance(payload, str):
            raise TypeError("dtx: 'payload' must be a string")

        page_no = coerce_int(args.get("page"), "page", default=1)
        if page_no < 1:
            raise ValueError("dtx: 'page' is 1-based and must be >= 1")

        key = _cache_key(command, payload)
        max_len = _max_result_len()

        # page > 1 is served from the cache: a dtx command can take minutes,
        # it must never be re-run just to read the rest of its output.
        if page_no > 1:
            cached = _cache_get(key)
            if cached is None:
                msg = (
                    f"dtx: no cached result for this command, so page {page_no} "
                    "cannot be served. Re-run the command WITHOUT 'page' to "
                    f"capture it again: dtx(command={json.dumps(command.strip())})"
                )
                LogUtils.printc(msg, color="yellow")
                return {"tool": "dtx", "friendly": msg, "detailed": msg}
            content, cached_page_len = cached
            bounds = _page_bounds(content, cached_page_len)
            total_pages = max(1, len(bounds))
            echo = f"> dtx {command} (page {page_no}, cached)"
            if payload is not None:
                echo += f" (+payload {len(payload.encode('utf-8'))} bytes)"
            LogUtils.printc(echo, color="cyan", bold=True)
            if page_no > total_pages:
                msg = (
                    f"dtx: page {page_no} is out of range; this cached result "
                    f"has {total_pages} page(s) "
                    f"({len(content)} chars total)."
                )
                LogUtils.printc(msg, color="yellow")
                return {"tool": "dtx", "friendly": msg, "detailed": msg}
            start, end = bounds[page_no - 1]
            footer = _footer(
                page_no,
                total_pages,
                len(content),
                start,
                end,
                command,
                payload,
            )
            page_text = _fit_page(content[start:end], footer, max_len)
            # Nothing new for the terminal on a later page: show that page
            # only, not the whole output again.
            return {"tool": "dtx", "friendly": page_text, "detailed": page_text}

        # Echo the command line to the terminal BEFORE it runs (dtx calls can
        # take minutes on a slow host; the user should see what is executing).
        # Payload body is never echoed (can be huge); only its size.
        echo = f"> dtx {command}"
        if payload is not None:
            echo += f" (+payload {len(payload.encode('utf-8'))} bytes)"
        LogUtils.printc(echo, color="cyan", bold=True)
        output = _request(command, payload)

        # Small enough to be delivered as-is: no footer, no cache entry.
        if len(output) <= max_len:
            return {
                "tool": "dtx",
                "friendly": output,
                "detailed": output,
            }

        # Oversized: keep the full text and hand the AI page 1 of it.
        page_len = _page_len()
        _cache_set(key, output, page_len)
        bounds = _page_bounds(output, page_len)
        total_pages = max(1, len(bounds))
        start, end = bounds[0]
        footer = _footer(1, total_pages, len(output), start, end, command, payload)
        return {
            "tool": "dtx",
            "friendly": output,  # terminal still shows everything
            "detailed": _fit_page(output[start:end], footer, max_len),
        }

    ctx.register_tool(
        "dtx",
        dtx_tool,
        description
        + " Pass the full command line in 'command'. Optional 'payload' sends"
        " big content: the gateway stores it in a temp file and passes that"
        " path as the last argument. Long results are split into pages: the"
        " reply ends with a footer saying which page this is and how to get"
        " the rest (call again with the same 'command' and 'page': N) — a"
        " later page is served from this plugin's cache, the command is"
        " NOT re-run.",
        {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": (
                        "One full dtx command line, e.g. 'help' or 'help vet'."
                    ),
                },
                "page": {
                    "type": "integer",
                    "description": (
                        "Page of a previous long result (1-based; default 1 = "
                        "run the command). Use the number from the footer of an "
                        "earlier result to read the next part without re-running "
                        "the command."
                    ),
                    "default": 1,
                },
                "payload": {
                    "type": "string",
                    "description": (
                        "Optional raw body for big content (e.g. a whole file "
                        "to archive). The gateway stores it in a temp file and "
                        "passes that path as the command's last argument (also "
                        "env DTX_PAYLOAD_FILE). End 'command' where the path "
                        "belongs (e.g. 'archive add notes X --file'). Do NOT "
                        "add '@payload <n>' yourself — the plugin computes the "
                        "byte length."
                    ),
                },
            },
            "required": ["command"],
        },
        auto_approved=True,
    )

    ctx.register_command("dtx", dtx_command, description)

    if env_bool("DEBUG"):
        print("  - dtx tool")
        print("  - /dtx command")