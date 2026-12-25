"""Direct access to the dtx host-side command server.

dtx is a dynamic command server on the host machine. It exposes a Unix
socket (normally /run/user/1000/tmp/dtx-server.sock);one command line per
connection is written to the socket and the raw result text is returned.

The command set is dynamic -- commands come and go -- so always run
`help` first to discover what is available,and `help <command>` for the
usage of a specific command. This plugin is a dumb forwarder: any command
line is passed through unchanged and the raw output is returned. At plugin
load time it takes a best-effort snapshot of the available commands (via
`list`) and includes it in the tool description.

Optional @payload framing: the dtx tool's 'payload' parameter is sent
after the header line with a trailing '@payload <nbytes>'; the gateway
streams those bytes into a temp file and substitutes its path as the
final argv entry (also DTX_PAYLOAD_FILE). For big content that does not
fit (or would be mangled) in a single command line.
"""

import os
import socket
import subprocess
from typing import Optional

from aicoder.utils.bool_utils import env_bool
from aicoder.utils.log import LogUtils

SOCKET_PATH = "/run/user/1000/tmp/dtx-server.sock"
# Gateway @payload framing cap (server -max-payload default, 64 MiB).
MAX_PAYLOAD_BYTES = 64 << 20

DTX_DESCRIPTION = (
    "Direct access to the host-side dtx command server. The command set "
    "is dynamic -- commands come and go -- so always run 'help' first to "
    "discover available commands,and 'help <command>' for a command's "
    "usage. One command per call;the returned text is the server's raw "
    "result."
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


def _discover_commands(timeout: float = 5.0) -> Optional[str]:
    """Best-effort snapshot of available dtx commands (via 'list') at plugin init.



    Returns comma-joined names, or None if discovery fails (never raises).
    """
    try:
        result = subprocess.run(
            ["nc", "-N", "-U", _socket_path()],
            input="list\n",
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        if result.returncode != 0:
            return None
        stdout = result.stdout
        if "Output:" in stdout:
            stdout = stdout.split("Output:", 1)[1].split("Stderr:", 1)[0]
        names = [
            line.strip()
            for line in stdout.splitlines()
            if line.strip() and not line.startswith(("Available", "Usage", "Exit"))
        ]
        return ", ".join(names) if names else None
    except Exception:
        return None


def create_plugin(ctx):
    if env_bool("DTX_DISABLED"):
        return
    if not _socket_alive():
        return

    snapshot = _discover_commands()
    description = DTX_DESCRIPTION
    if snapshot:
        description += (
            f" Current commands (snapshot taken at plugin startup): {snapshot}."
        )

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

        # Echo the command line to the terminal BEFORE it runs (dtx calls can
        # take minutes on a slow host; the user should see what is executing).
        # Payload body is never echoed (can be huge); only its size.
        echo = f"> dtx {command}"
        if payload is not None:
            echo += f" (+payload {len(payload.encode('utf-8'))} bytes)"
        LogUtils.printc(echo, color="cyan", bold=True)
        output = _request(command, payload)
        return {
            "tool": "dtx",
            "friendly": output,
            "detailed": output,
        }

    ctx.register_tool(
        "dtx",
        dtx_tool,
        description
        + " When calling as a tool, pass the full command line in 'command'."
        + " Optional 'payload' sends big content: gateway stores it in a"
        " temp file and passes that path as the last argument.",
        {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": (
                        "One full dtx command line, e.g. 'help' or 'help vet'."
                    ),
                },
                "payload": {
                    "type": "string",
                    "description": (
                        "Optional raw body for big content (e.g. a whole file "
                        "to archive). Sent after the header line via @payload "
                        "framing: the gateway stores it in a temp file and "
                        "the command receives that path as its last argument "
                        "(also env DTX_PAYLOAD_FILE). End 'command' where the "
                        "path belongs (e.g. 'archive add notes X --file'). "
                        "Do NOT add '@payload <n>' yourself -- the plugin "
                        "computes the byte length."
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