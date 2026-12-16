"""
Redactor Plugin - keep personal values out of provider payloads

Local history stays real. Only the outbound copy is masked:

- Outbound (transform_request): every known value is replaced by a stable
  tag: blah@blah.localhost, [REDACTOR:subdomain_1], ...
- What to catch is defined by regex rules in .aicoder/redactor.rules
  (one `prefix = regex` per line, `#` comments allowed). When redactor is
  switched on and the file does not exist, defaults (emails) are written
  there - edit freely; the file is re-read on every `/redactor on`.
  Example for a private domain with per-project subdomains:
      # Filter subdomains of my private domain
      subdomain = (?:[a-z0-9-]+\\.)+mydomain\\.com
  Each distinct match becomes its own tag, so distinct projects stay
  distinct for the model while the real host never leaves the machine.
- Mapping lives in .aicoder/redactor (one `prefix_N=value` per line),
  auto-grown as values are detected. It contains real values - NEVER sent,
  keep it gitignored (.aicoder/ already is). Pre-seed it manually and
  those values are masked from the start.
- Detection: when a message/tool result enters history (after_*_added
  hooks and after_messages_set), rules scan new text only.
- Inbound: model output containing tags is unmasked locally - in the
  stored assistant message (after_assistant_message_added) and in tool
  arguments just before execution (before_tool_execution).

Disabled by default. Enable per session: /redactor on  (or REDACTOR=1,
which also creates/reports the rules file at startup).
Toggle off: /redactor off reverts to unmasked sending immediately.

Known limits: only what your rules match. Tasks that need the real
value's semantics (sending mail, DNS lookups) will not work on a tag.

Env:
- REDACTOR          1 = start enabled (default 0)
- AICODER_REDACTOR_FILE  map file path (default .aicoder/redactor)
- AICODER_REDACTOR_RULES rules file path (default .aicoder/redactor.rules)
"""

import copy
import os
import re

from aicoder.utils.bool_utils import env_bool
from aicoder.utils.log import LogUtils

SYSTEM_NOTE = (
    "Certain values in this conversation are redacted as [REDACTOR:<tag>]. "
    "Each tag stably represents one real value; the real value is NOT lost - "
    "it is kept locally and available to this session. A tag carries full "
    "information: treat [REDACTOR:<tag>] exactly like the real value wherever "
    "it appears. Preserve tags verbatim in code and tool calls; they are "
    "restored locally before execution. Never invent a replacement value "
    "for a tag, and never omit one because its text is hidden."
)

MAP_FILE = os.environ.get("AICODER_REDACTOR_FILE", ".aicoder/redactor")
RULES_FILE = os.environ.get("AICODER_REDACTOR_RULES", ".aicoder/redactor.rules")

DEFAULT_RULES = """\
# Redactor rules - one `prefix = regex` per line, # comments allowed.
# Each distinct match gets a stable tag [REDACTOR:<prefix>_N] and is
# recorded in the map file (.aicoder/redactor). Edit freely; the file is
# re-read on every `/redactor on`.

# Filter emails
email = [A-Za-z0-9._%+\\-]+@[A-Za-z0-9.\\-]+\\.[A-Za-z]{2,}

# Also mask the domain part of any seen email, wherever it appears alone
domain = (?<=@)[A-Za-z0-9.\\-]+\\.[A-Za-z]{2,}

# Example: private domain + per-project subdomains (uncomment & edit)
# domain = mydomain\\.com
# subdomain = (?:[a-z0-9-]+\\.)+mydomain\\.com
"""

TAG_RE = re.compile(r"\[REDACTOR:([A-Za-z0-9_\-]+)_(\d+)\]")
PREFIX_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_\-]*$")


class Redactor:
    app = None  # set by create_plugin; used to backfill history on enable

    def __init__(self):
        self.enabled = env_bool("REDACTOR", False)
        self.rules = []
        self.values = {}
        self._load_map()
        if self.enabled:
            self.ensure_rules()

    def ensure_rules(self):
        if not os.path.exists(RULES_FILE):
            try:
                parent = os.path.dirname(RULES_FILE)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                with open(RULES_FILE, "w", encoding="utf-8") as f:
                    f.write(DEFAULT_RULES)
                LogUtils.print(
                    f"[redactor] no rules file found - created defaults at {RULES_FILE} "
                    "(edit it, then /redactor on again to reload)"
                )
            except OSError as e:
                LogUtils.warn(f"[redactor] cannot create rules file {RULES_FILE}: {e}")
        self.load_rules()
        LogUtils.print(
            f"[redactor] loaded {len(self.rules)} rule(s) from {RULES_FILE}: "
            + ", ".join(p for p, _ in self.rules)
        )

    def load_rules(self):
        self.rules = []
        try:
            with open(RULES_FILE, encoding="utf-8") as f:
                lines = f.readlines()
        except FileNotFoundError:
            return
        for lineno, line in enumerate(lines, 1):
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            prefix, pattern = (s.strip() for s in line.split("=", 1))
            if not PREFIX_RE.match(prefix):
                LogUtils.warn(f"[redactor] {RULES_FILE}:{lineno}: bad prefix {prefix!r}, skipped")
                continue
            try:
                self.rules.append((prefix, re.compile(pattern)))
            except re.error as e:
                LogUtils.warn(f"[redactor] {RULES_FILE}:{lineno}: bad regex ({e}), skipped")

    def _load_map(self):
        self.values = {}
        try:
            with open(MAP_FILE, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    tag, value = line.split("=", 1)
                    prefix, _, num = tag.rpartition("_")
                    if prefix and num.isdigit():
                        self.values.setdefault(prefix, {})[num] = value.strip()
        except FileNotFoundError:
            pass

    def _save(self):
        try:
            parent = os.path.dirname(MAP_FILE)
            if parent:
                os.makedirs(parent, exist_ok=True)
            lines = []
            for prefix in sorted(self.values):
                for num, value in sorted(self.values[prefix].items(), key=lambda kv: int(kv[0])):
                    lines.append(f"{prefix}_{num}={value}")
            with open(MAP_FILE, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + ("\n" if lines else ""))
        except OSError as e:
            LogUtils.warn(f"[redactor] cannot write map file: {e}")

    def _next_id(self, prefix):
        table = self.values.get(prefix, {})
        return str(max((int(k) for k in table), default=0) + 1)

    def _add_value(self, prefix, value):
        table = self.values.setdefault(prefix, {})
        low = value.lower()
        if any(v.lower() == low for v in table.values()):
            return False
        table[self._next_id(prefix)] = value
        return True

    def register(self, text):
        if not isinstance(text, str) or not text:
            return 0
        added = 0
        for prefix, pattern in self.rules:
            for match in pattern.finditer(text):
                if self._add_value(prefix, match.group(0)):
                    added += 1
        if added:
            self._save()
        return added

    def has_values(self):
        return any(self.values.values())

    def counts(self):
        parts = [f"{len(t)} {p}(s)" for p, t in sorted(self.values.items()) if t]
        return ", ".join(parts) if parts else "none"

    def mask_text(self, text):
        if not isinstance(text, str) or not self.has_values():
            return text
        pairs = [(v, f"[REDACTOR:{p}_{n}]") for p, table in self.values.items() for n, v in table.items()]
        for value, tag in sorted(pairs, key=lambda p: -len(p[0])):
            text = re.sub(re.escape(value), tag, text, flags=re.IGNORECASE)
        return text

    def unmask_text(self, text):
        if not isinstance(text, str) or "[REDACTOR:" not in text:
            return text
        def repl(m):
            return self.values.get(m.group(1), {}).get(m.group(2), m.group(0))
        return TAG_RE.sub(repl, text)

    def mask_obj(self, obj):
        if isinstance(obj, str):
            return self.mask_text(obj)
        if isinstance(obj, dict):
            return {k: self.mask_obj(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self.mask_obj(v) for v in obj]
        return obj

    def unmask_obj(self, obj):
        if isinstance(obj, str):
            return self.unmask_text(obj)
        if isinstance(obj, dict):
            return {k: self.unmask_obj(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self.unmask_obj(v) for v in obj]
        return obj

    def on_system_prompt_append(self):
        return SYSTEM_NOTE if self.enabled else ""

    def transform_request(self, data, endpoint=None):
        if not self.enabled:
            return data
        # Safety net: register rule matches in the outgoing copy itself
        # (catches history predating enable, system prompt, etc.).
        self._scan(data)
        if not self.has_values():
            return data
        return self.mask_obj(copy.deepcopy(data))

    def _scan(self, obj):
        if isinstance(obj, str):
            self.register(obj)
        elif isinstance(obj, dict):
            for v in obj.values():
                self._scan(v)
        elif isinstance(obj, list):
            for v in obj:
                self._scan(v)

    def _scan_history(self):
        """Backfill map from existing local history (values seen before enable)."""
        app = self.app
        history = getattr(app, "message_history", None) if app else None
        messages = getattr(history, "messages", None) if history else None
        if messages:
            self._scan(messages)

    def after_message_added(self, message):
        if self.enabled:
            self._scan(message)

    def after_messages_set(self, messages):
        if self.enabled:
            self._scan(messages)

    def after_assistant_message_added(self, message):
        if not self.enabled:
            return
        for key in ("content", "tool_calls"):
            if key in message:
                message[key] = self.unmask_obj(message[key])
        try:
            from aicoder.core.token_estimator import cache_message
            cache_message(message)
        except Exception:
            pass

    def before_tool_execution(self, tool_name, arguments):
        if self.enabled and isinstance(arguments, dict):
            for key in list(arguments):
                arguments[key] = self.unmask_obj(arguments[key])

    def _rebuild_system_prompt(self):
        """System prompt is built once at startup; toggling must refresh it
        or the model never sees SYSTEM_NOTE when enabled mid-session."""
        app = self.app
        rebuild = getattr(app, "rebuild_system_prompt", None) if app else None
        if callable(rebuild):
            try:
                rebuild()
            except Exception as e:
                LogUtils.warn(f"[redactor] system prompt rebuild failed: {e}")

    def handle_command(self, *args):
        arg = args[0].strip().lower() if args else ""
        if arg in ("on", "enable", "1"):
            self.enabled = True
            self._load_map()
            self.ensure_rules()
            self._scan_history()
            self._rebuild_system_prompt()
            LogUtils.print(f"[redactor] ON - masked values: {self.counts()}; map: {MAP_FILE}")
        elif arg in ("off", "disable", "0"):
            self.enabled = False
            self._rebuild_system_prompt()
            LogUtils.print("[redactor] OFF - values are sent unmasked")
        elif arg in ("status", ""):
            LogUtils.print(
                f"[redactor] {'ON' if self.enabled else 'OFF'} - "
                f"masked values: {self.counts()}; map: {MAP_FILE}; rules: {RULES_FILE}"
            )
        elif arg == "rules":
            self.ensure_rules()
            if not self.rules:
                LogUtils.print(f"[redactor] no rules in {RULES_FILE}")
            for prefix, pattern in self.rules:
                LogUtils.print(f"  {prefix} = {pattern.pattern}")
        elif arg == "list":
            if not self.has_values():
                LogUtils.print("[redactor] map is empty")
            for prefix in sorted(self.values):
                for num, value in sorted(self.values[prefix].items(), key=lambda kv: int(kv[0])):
                    LogUtils.print(f"  [REDACTOR:{prefix}_{num}] = {value}")
        else:
            LogUtils.print("Usage: /redactor on|off|status|list|rules")
        return None


def create_plugin(ctx):
    redactor = Redactor()
    redactor.app = ctx.app
    ctx.register_hook("transform_request", redactor.transform_request)
    ctx.register_hook("on_system_prompt_append", redactor.on_system_prompt_append)
    ctx.register_hook("after_user_message_added", redactor.after_message_added)
    ctx.register_hook("after_assistant_message_added", redactor.after_assistant_message_added)
    ctx.register_hook("after_tool_results_added", redactor.after_message_added)
    ctx.register_hook("after_messages_set", redactor.after_messages_set)
    ctx.register_hook("before_tool_execution", redactor.before_tool_execution)
    ctx.register_hook(
        "transform_stream_display",
        lambda text: redactor.unmask_text(text) if redactor.enabled else text,
    )
    ctx.register_command(
        "redactor",
        redactor.handle_command,
        "Mask values in provider payloads (rules: .aicoder/redactor.rules): on|off|status|list|rules",
    )
