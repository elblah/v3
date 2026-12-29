"""
Configuration module for AI Coder

"""

import os
import sys
from typing import Any, Dict, List, Optional, Set
from aicoder.utils.bool_utils import parse_bool, env_bool
from aicoder.utils.log import LogUtils


# Safety ceiling for one model response. Without an explicit limit some
# OpenAI-compatible providers allow 32k+ output tokens, so a runaway stream
# can grow for a very long time. Override with MAX_TOKENS.
DEFAULT_MAX_TOKENS = 16384

# Built-in effort ladder. Used when REASONING_EFFORT_VALID is not set, so the
# effort command and the positional shortcuts work out of the box. The levels
# are the three every endpoint accepts.
DEFAULT_EFFORTS = ["low", "medium", "high"]

# Positional words accepted in place of a ladder entry. The value names a
# position in the active ladder, not a literal level, so 'max' means the top
# rung of whatever ladder the active model exposes.
EFFORT_POSITION_ALIASES = {
    "min": "first",
    "minimum": "first",
    "lowest": "first",
    "med": "middle",
    "mid": "middle",
    "middle": "middle",
    "max": "last",
    "maximum": "last",
    "highest": "last",
}


class Config:
    """
    Configuration module for AI Coder
    
    """

    # ANSI Colors for terminal output - exact match
    colors = {
        "reset": "\x1b[0m",
        "bold": "\x1b[1m",
        "dim": "\x1b[2m",
        "black": "\x1b[30m",
        "red": "\x1b[31m",
        "green": "\x1b[32m",
        "yellow": "\x1b[33m",
        "blue": "\x1b[34m",
        "magenta": "\x1b[35m",
        "cyan": "\x1b[36m",
        "white": "\x1b[37m",
        "brightGreen": "\x1b[92m",
        "brightRed": "\x1b[91m",
        "brightYellow": "\x1b[93m",
        "brightBlue": "\x1b[94m",
        "brightMagenta": "\x1b[95m",
        "brightCyan": "\x1b[96m",
        "brightWhite": "\x1b[97m",
    }

    # YOLO mode state - initialize from env var ONCE at module load time
    # After this, only runtime state is used (env var ignored)
    _yolo_mode = env_bool("YOLO_MODE")

    @staticmethod
    def yolo_mode() -> bool:
        """
        Get YOLO mode state
        
        """
        # Environment variable only affects initial state (set at module load)
        # After initialization, only runtime state is used
        return Config._yolo_mode

    @staticmethod
    def get_yolo_mode() -> bool:
        """
        Get YOLO mode state (backward compatibility)
        
        """
        # Environment variable only affects initial state (set at module load)
        # After initialization, only runtime state is used
        return Config._yolo_mode

    @staticmethod
    def set_yolo_mode(enabled: bool) -> None:
        """
        Set YOLO mode state
        
        """
        Config._yolo_mode = enabled

    # Sandbox and detail mode state - initialize from env var ONCE at module load time
    # After this, only runtime state is used (env var ignored)
    # SANDBOX=0 is the master kill switch: disables both the /sec plugin
    # and the mini sandbox (Sandbox-fs), regardless of MINI_SANDBOX.
    _sandbox_disabled = not (
        env_bool("MINI_SANDBOX", default=True) and env_bool("SANDBOX", default=True)
    )
    _detail_mode = env_bool("DETAIL")
    _detail_tty = env_bool("DETAIL_TTY")

    # Thinking mode - initialize from env var ONCE at module load time
    # After this, only runtime state is used (env var ignored)
    # Supported values: "default", "on" (1/yes/true), "off" (0/no/false)
    def _init_thinking_from_env() -> str:
        try:
            return "on" if parse_bool(os.environ.get("THINKING", "")) else "off"
        except ValueError:
            return "default"

    _thinking = _init_thinking_from_env()

    # Clear thinking - initialize from env var ONCE at module load time
    # After this, only runtime state is used (env var ignored)
    # false = preserve reasoning across turns (recommended for coding)
    # true = strip reasoning from non-tool-call messages before sending (saves bandwidth)
    def _init_clear_thinking_from_env() -> Optional[bool]:
        return parse_bool(os.environ.get("CLEAR_THINKING", ""), default=None)

    _clear_thinking = _init_clear_thinking_from_env()

    @staticmethod
    def clear_thinking() -> Optional[bool]:
        """
        Get reasoning strip state (true=strip from non-tool-call msgs, false=preserve, None=default)
        """
        return Config._clear_thinking

    @classmethod
    def set_clear_thinking(cls, value: bool) -> None:
        """
        Set reasoning strip state (true=strip from non-tool-call msgs, false=preserve)
        """
        cls._clear_thinking = value

    # Show reasoning - initialize from env var ONCE at module load time
    # AICODER_SHOW_REASONING=0 disables printing reasoning on first content
    # Default (unset): enabled; invalid values raise ValueError
    _show_reasoning = env_bool("AICODER_SHOW_REASONING", default=True)

    @staticmethod
    def show_reasoning() -> bool:
        """Get show_reasoning state (true=print reasoning, false=suppress)"""
        return Config._show_reasoning

    @classmethod
    def set_show_reasoning(cls, value: bool) -> None:
        """Set show_reasoning state"""
        cls._show_reasoning = value

    # Show context bar - initialize from env var ONCE at module load time
    # AICODER_SHOW_CONTEXT_BAR=0 disables printing the "Context: ..." bar
    # Default (unset): enabled; invalid values raise ValueError
    _show_context_bar = env_bool("AICODER_SHOW_CONTEXT_BAR", default=True)

    @staticmethod
    def show_context_bar() -> bool:
        """Get show_context_bar state (true=print context bar, false=suppress)"""
        return Config._show_context_bar

    @classmethod
    def set_show_context_bar(cls, value: bool) -> None:
        """Set show_context_bar state"""
        cls._show_context_bar = value

    # Show AI prefix - initialize from env var ONCE at module load time
    # AICODER_SHOW_AI_PREFIX=0 disables printing the "AI: " marker before responses
    # Default (unset): enabled; invalid values raise ValueError
    _show_ai_prefix = env_bool("AICODER_SHOW_AI_PREFIX", default=True)

    @staticmethod
    def show_ai_prefix() -> bool:
        """Get show_ai_prefix state (true=print "AI: " marker, false=suppress)"""
        return Config._show_ai_prefix

    @classmethod
    def set_show_ai_prefix(cls, value: bool) -> None:
        """Set show_ai_prefix state"""
        cls._show_ai_prefix = value

    # Show thinking indicator - initialize from env var ONCE at module load time
    # AICODER_SHOW_THINKING=0 disables printing the "thinking..." indicator
    # Default (unset): enabled; invalid values raise ValueError
    # show_thinking() is dynamic: also false when stdout is not a tty
    _show_thinking = env_bool("AICODER_SHOW_THINKING", default=True)

    @staticmethod
    def show_thinking() -> bool:
        """Get show_thinking state (true=print "thinking..." indicator, false=suppress)"""
        return Config._show_thinking and sys.stdout.isatty()

    @classmethod
    def set_show_thinking(cls, value: bool) -> None:
        """Set show_thinking state"""
        cls._show_thinking = value

    # AI prefix - env override read ONCE at module load time
    # AICODER_AI_PREFIX="Sage: " replaces the whole marker verbatim
    # Default (unset): "AI (<model>): " with the model current at print time
    _ai_prefix_override = os.environ.get("AICODER_AI_PREFIX")

    @staticmethod
    def ai_prefix() -> str:
        """Get AI prefix text printed before responses"""
        if Config._ai_prefix_override is not None:
            return Config._ai_prefix_override
        model = Config.model() or "unknown"
        model_short = model.split("/")[-1] if "/" in model else model
        effort = Config.reasoning_effort()
        if effort and Config.thinking() != "off":
            return f"AI ({model_short}@{effort}): "
        return f"AI ({model_short}): "

    # Suppress error body - initialize from env var ONCE at module load time
    # After this, only runtime state is used (env var ignored)
    # false = include error body in HTTP error messages (default)
    # true = suppress error body from HTTP error messages
    _suppress_error_body = env_bool("AICODER_SUPPRESS_ERROR_BODY")

    @staticmethod
    def suppress_error_body() -> bool:
        """
        Get suppress_error_body state (true=hide error body, false=show error body)
        """
        return Config._suppress_error_body

    # Reasoning effort - initialize from env var ONCE at module load time
    # After this, only runtime state is used (env var ignored)
    # Valid values configurable via REASONING_EFFORT_VALID env var
    def _init_reasoning_effort_from_env() -> Optional[str]:
        """
        Read REASONING_EFFORT at module load.

        Positional symbols (+, -, =) are resolved here against
        REASONING_EFFORT_VALID (or the built-in ladder when it is unset), so
        an env var behaves exactly like the matching slash command. Runs during
        class-body execution, hence the env vars are read directly instead of
        via class helpers.
        """
        env_val = os.environ.get("REASONING_EFFORT", "").strip().lower()
        if not env_val:
            return None
        if env_val in ("+", "-", "="):
            valid_values = [
                v.strip().lower()
                for v in os.environ.get("REASONING_EFFORT_VALID", "").split(",")
                if v.strip()
            ]
            if not valid_values:
                valid_values = DEFAULT_EFFORTS
            if env_val == "+":
                return valid_values[-1]
            if env_val == "-":
                return valid_values[0]
            return valid_values[(len(valid_values) - 1) // 2]
        return env_val

    _reasoning_effort = _init_reasoning_effort_from_env()

    @staticmethod
    def _get_valid_reasoning_efforts() -> Optional[List[str]]:
        """
        Get valid reasoning effort values from env var REASONING_EFFORT_VALID
        Returns ordered list (preserving env var order) or None if not set.
        """
        env_val = os.environ.get("REASONING_EFFORT_VALID", "")
        if not env_val:
            return None
        values = [v.strip().lower() for v in env_val.split(",") if v.strip()]
        return values or None

    @staticmethod
    def _effort_ladder() -> List[str]:
        """
        Ordered effort ladder the active model exposes: REASONING_EFFORT_VALID
        when set, otherwise the built-in DEFAULT_EFFORTS ladder. Unlike
        _get_valid_reasoning_efforts() this never returns None, so callers can
        render and index the ladder directly.
        """
        valid_values = [v for v in (Config._get_valid_reasoning_efforts() or []) if v]
        if valid_values:
            return valid_values
        return list(DEFAULT_EFFORTS)

    @staticmethod
    def _resolve_effort_alias(word: str, ladder: List[str]) -> Optional[str]:
        """
        Map a positional word ('min', 'med', 'max', ...) onto a ladder entry.
        Returns None when the word is not a known alias.
        """
        position = EFFORT_POSITION_ALIASES.get(word)
        if position is None or not ladder:
            return None
        if position == "first":
            return ladder[0]
        if position == "last":
            return ladder[-1]
        return ladder[(len(ladder) - 1) // 2]

    @staticmethod
    def reasoning_effort() -> Optional[str]:
        """
        Get reasoning effort level
        """
        return Config._reasoning_effort

    @classmethod
    def set_reasoning_effort(cls, effort: Optional[str], *, force: bool = False) -> None:
        """
        Set reasoning effort level.

        The ladder is REASONING_EFFORT_VALID when set, otherwise the built-in
        DEFAULT_EFFORTS ladder, so every form below works with no configuration.
          '+' → last position (highest)
          '-' → first position (lowest)
          '=' → middle position (lower of the two middles when the list
                length is even, e.g. medium for low,medium,high,xhigh)
          '++' → one step up from current
          '--' → one step down from current
        Positional words ('min', 'med', 'max', ...) resolve to the matching
        ladder entry, so 'max' means the top rung of the active ladder.
        force=True skips the ladder checks and stores the level as given.
        """
        if effort is None:
            cls._reasoning_effort = None
            return

        val = effort.strip().lower()
        valid_values = cls._get_valid_reasoning_efforts()
        ladder = cls._effort_ladder()

        if val in ("+", "-", "=", "++", "--"):
            if val == "+":
                cls._reasoning_effort = ladder[-1]
            elif val == "-":
                cls._reasoning_effort = ladder[0]
            elif val == "=":
                cls._reasoning_effort = ladder[(len(ladder) - 1) // 2]
            elif val == "++":
                current = cls._reasoning_effort
                if current not in ladder:
                    raise ValueError(f"Current effort '{current}' not in the effort ladder — cannot step up")
                idx = ladder.index(current)
                cls._reasoning_effort = ladder[min(idx + 1, len(ladder) - 1)]
            else:  # '--'
                current = cls._reasoning_effort
                if current not in ladder:
                    raise ValueError(f"Current effort '{current}' not in the effort ladder — cannot step down")
                idx = ladder.index(current)
                cls._reasoning_effort = ladder[max(idx - 1, 0)]
            return

        if force:
            cls._reasoning_effort = val
            return

        if val in ladder:
            cls._reasoning_effort = val
            return

        alias = cls._resolve_effort_alias(val, ladder)
        if alias is not None:
            cls._reasoning_effort = alias
            return

        if valid_values is not None:
            valid_list = ", ".join(valid_values)
            raise ValueError(f"Invalid reasoning effort: {effort}. Valid values: {valid_list}")
        # No ladder published by the provider: accept the literal level.
        cls._reasoning_effort = val

    # Reasoning format registry - maps provider to effort field name
    # Can be extended for new providers
    # Set uses_extra_body=False for providers that only need top-level reasoning_effort
    _reasoning_formats: Dict[str, Dict[str, Any]] = {
        "deepseek": {"effort_field": "reasoning_effort", "uses_extra_body": True},
        "glm": {"effort_field": "reasoning_effort", "uses_extra_body": True},
        "openai": {"effort_field": "reasoning_effort", "uses_extra_body": False},
        "anthropic": {"uses_extra_body": True},
        "minimax": {"uses_extra_body": False},  # M3 needs thinking at top level
    }

    # Model name patterns for auto-detection
    _reasoning_format_patterns: Dict[str, List[str]] = {
        "deepseek": ["deepseek"],
        "glm": ["glm", "zhipuai", "z.ai"],
        "openai": ["gpt", "o1", "o3", "o4", "chatgpt", "openai"],
        "anthropic": ["claude", "anthropic"],
        "minimax": ["minimax-m3", "minimax_m3"],
    }

    @classmethod
    def get_reasoning_format(cls) -> Optional[str]:
        """
        Get reasoning format (deepseek, glm, etc.)
        Priority: 1) anthropic provider (anthropic dialect always), 2) REASONING_FORMAT env var override, 3) auto-detect from model name
        """
        # Anthropic provider speaks the anthropic dialect; openai-style overrides
        # must not apply (they send top-level reasoning_effort which anthropic-style
        # endpoints reject or burn hidden reasoning tokens on).
        if os.environ.get("API_PROVIDER", "").lower() == "anthropic":
            return "anthropic"

        # Check env var override first
        env_format = os.environ.get("REASONING_FORMAT", "")
        if env_format:
            return env_format.lower()

        # Auto-detect from model name
        model = cls.model()
        if model:
            model_lower = model.lower()
            for fmt, patterns in cls._reasoning_format_patterns.items():
                for pattern in patterns:
                    if pattern in model_lower:
                        return fmt
        return "openai"  # default to OpenAI format if no match

    @classmethod
    def get_effort_field(cls) -> str:
        """
        Get the effort field name for current format (e.g., reasoning_effort or reasoningEffort)
        """
        fmt = cls.get_reasoning_format()
        if fmt and fmt in cls._reasoning_formats:
            field = cls._reasoning_formats[fmt].get("effort_field")
            if field:
                return field
        return "reasoning_effort"  # default

    # Default reasoning field names to check across providers
    REASONING_FIELDS_DEFAULT = ["reasoning_content", "reasoning", "thinking", "reasoning_text"]

    @staticmethod
    def get_possible_reasoning_fields() -> List[str]:
        """
        Get list of reasoning field names to check, from env var
        AICODER_REASONING_POSSIBLE_FIELDS (comma-separated) or default list.
        """
        env = os.environ.get("AICODER_REASONING_POSSIBLE_FIELDS")
        if env:
            fields = [f.strip() for f in env.split(",") if f.strip()]
            if fields:
                return fields
        return list(Config.REASONING_FIELDS_DEFAULT)

    @staticmethod
    def get_reasoning_field() -> Optional[str]:
        """
        Get reasoning field name override from env var AICODER_REASONING_FIELD.
        Returns None if not set, allowing fallback to multi-field guessing.
        When set, this field is used exclusively for read/store/send.
        """
        val = os.environ.get("AICODER_REASONING_FIELD")
        if val:
            return val.strip()
        return None

    @staticmethod
    def detail_mode() -> bool:
        """
        Get detail mode state
        """
        return Config._detail_mode

    @staticmethod
    def get_detail_mode() -> bool:
        """
        Get detail mode state (backward compatibility)
        """
        return Config._detail_mode

    @classmethod
    def set_detail_mode(cls, enabled: bool) -> None:
        """
        Set detail mode state
        """
        cls._detail_mode = enabled

    @staticmethod
    def detail_tty() -> bool:
        """Get detail TTY passthrough state"""
        return Config._detail_tty

    @staticmethod
    def set_detail_tty(enabled: bool) -> None:
        """Set detail TTY passthrough state"""
        Config._detail_tty = enabled

    # Thinking mode state - initialize from env var ONCE at module load time
    # After this, only runtime state is used (env var ignored)
    # Values: "default", "on", "off"
    @staticmethod
    def thinking() -> str:
        """
        Get thinking mode state ("default", "on", or "off")
        """
        return Config._thinking

    @classmethod
    def set_thinking(cls, mode: str) -> None:
        """
        Set thinking mode state ("default", "on", or "off")
        """
        cls._thinking = mode

    @staticmethod
    def thinking_budget_tokens() -> int:
        """
        Get budget tokens for thinking mode from THINKING_BUDGET_TOKENS env var (default: 16000)
        """
        val = os.environ.get("THINKING_BUDGET_TOKENS", "")
        if val:
            try:
                return int(val)
            except ValueError:
                pass
        return 16000

    @staticmethod
    def anthropic_thinking_style() -> str:
        """
        Get the thinking payload style for Anthropic-style endpoints from
        ANTHROPIC_THINKING_STYLE env var:
          - "legacy" (default): thinking.type=enabled + budget_tokens (Claude <= 4.6)
          - "adaptive": thinking.type=adaptive + output_config.effort (Claude 4.7+)
        Unknown values fall back to "legacy".
        """
        val = os.environ.get("ANTHROPIC_THINKING_STYLE", "").strip().lower()
        return "adaptive" if val == "adaptive" else "legacy"

    @classmethod
    def thinking_extra_body(cls) -> Optional[dict]:
        """
        Get extra_body for thinking mode if configured
        Returns None for "default", otherwise returns thinking config
        Only includes thinking.type if format uses extra_body (effort goes to top level via thinking_params)
        """
        mode = cls.thinking()
        if mode == "default":
            return None
        elif mode == "off":
            # Some Anthropic-dialect proxies mishandle explicit "disabled" —
            # omit the block entirely there. Keep "disabled" for other
            # dialects that may rely on it.
            if cls.get_reasoning_format() == "anthropic":
                return None
            # Responses destinations reject chat-shape "thinking" blocks
            # in any form; formats without extra_body must omit it too.
            if os.environ.get("API_PROVIDER", "").lower() == "responses":
                return None
            fmt = cls.get_reasoning_format()
            if fmt and fmt in cls._reasoning_formats:
                if not cls._reasoning_formats[fmt].get("uses_extra_body", True):
                    return None
            return {"thinking": {"type": "disabled"}}
        elif mode == "on":
            fmt = cls.get_reasoning_format()
            if fmt and fmt in cls._reasoning_formats:
                if not cls._reasoning_formats[fmt].get("uses_extra_body", True):
                    return None  # Format doesn't use extra_body
            return {"thinking": {"type": "enabled", "budget_tokens": cls.thinking_budget_tokens()}}
        return None

    @classmethod
    def thinking_params(cls) -> Optional[dict]:
        """
        Get thinking parameters for top-level request fields (e.g., reasoning_effort for DeepSeek)
        Returns None if thinking is not "on" or no params are configured.
        Priority for field name: 1) REASONING_FIELD env override, 2) hardcoded format mapping
        """
        mode = cls.thinking()
        if mode != "on":
            return None

        # Anthropic dialect: no openai-style top-level effort field
        if cls.get_reasoning_format() == "anthropic":
            return None

        fmt = cls.get_reasoning_format()

        # MiniMax M3 needs thinking at top level with adaptive type
        if fmt == "minimax":
            return {"thinking": {"type": "adaptive"}}

        params = {}
        effort = cls.reasoning_effort()
        if effort:
            # Check env override first (REASONING_FIELD / AICODER_REASONING_FIELD)
            override = cls.get_reasoning_field()
            field = override if override else cls.get_effort_field()
            params[field] = effort

        return params if params else None

    # Retry Configuration
    _runtime_max_retries = None
    _runtime_max_backoff = None
    _runtime_total_timeout = None

    @staticmethod
    def max_retries() -> int:
        """Get max retry attempts from environment"""
        return int(os.environ.get("MAX_RETRIES", "10"))

    @staticmethod
    def effective_max_retries() -> int:
        """Get effective max retries (runtime override or environment)"""
        if Config._runtime_max_retries is not None:
            return Config._runtime_max_retries
        return Config.max_retries()

    @classmethod
    def set_runtime_max_retries(cls, value: int | None) -> None:
        """Set runtime max retry override"""
        cls._runtime_max_retries = value

    @staticmethod
    def max_backoff() -> int:
        """Get max backoff seconds from environment"""
        return int(os.environ.get("MAX_BACKOFF_SECONDS", "64"))

    @staticmethod
    def effective_max_backoff() -> int:
        """Get effective max backoff (runtime override or environment)"""
        if Config._runtime_max_backoff is not None:
            return Config._runtime_max_backoff
        return Config.max_backoff()

    @classmethod
    def set_runtime_max_backoff(cls, value: int | None) -> None:
        """Set runtime max backoff override"""
        cls._runtime_max_backoff = value

    @staticmethod
    def retry_status_codes() -> set:
        """Get HTTP status codes that should be retried from AICODER_RETRY_STATUS_CODES env var.
        Default: {429}. Format: comma-separated codes like '429,401,502,503'"""
        raw = os.environ.get("AICODER_RETRY_STATUS_CODES", "429")
        codes = set()
        for part in raw.split(","):
            part = part.strip()
            if part.isdigit():
                codes.add(int(part))
        return codes or {429}

    @staticmethod
    def sandbox_disabled() -> bool:
        """
        Check if sandbox is disabled

        """
        # Environment variable only affects initial state (set at module load)
        # After initialization, only runtime state is used
        return Config._sandbox_disabled

    @staticmethod
    def set_sandbox_disabled(disabled: bool) -> None:
        """
        Set sandbox disabled state

        """
        Config._sandbox_disabled = disabled

    # API Configuration
    @staticmethod
    def api_key() -> str:
        """
        Get API key
        
        """
        return os.environ.get("OPENAI_API_KEY") or os.environ.get("API_KEY") or ""

    @staticmethod
    def base_url() -> str:
        """
        Get base URL
        
        """
        return os.environ.get("OPENAI_BASE_URL") or os.environ.get("API_BASE_URL") or ""

    @staticmethod
    def api_endpoint() -> str:
        """
        Get API endpoint - supports full override via API_ENDPOINT env var
        
        """
        override = os.environ.get("API_ENDPOINT")
        if override:
            return override
        base = Config.base_url()
        return f"{base}/chat/completions" if base else ""

    @staticmethod
    def model() -> str:
        """
        Get model name

        """
        return os.environ.get("OPENAI_MODEL") or os.environ.get("API_MODEL") or ""

    @staticmethod
    def system_prompt() -> str:
        """
        Get system prompt override from environment variable
        Takes precedence over PROMPT-OVERRIDE.md file

        """
        return os.environ.get("AICODER_SYSTEM_PROMPT") or ""

    @staticmethod
    def system_prompt_append() -> str:
        """
        Get content to append to system prompt from environment variable.
        Appended AFTER AICODER_SYSTEM_PROMPT or default prompt.

        """
        return os.environ.get("AICODER_SYSTEM_PROMPT_APPEND") or ""

    @staticmethod
    def tools_allow() -> Optional[Set[str]]:
        """
        Get allowed tools from TOOLS_ALLOW environment variable.
        Format: comma-separated list of tool names.
        If set, only these tools will be available.

        Available internal tools:
        - read_file: Read file contents
        - write_file: Write/create files
        - edit_file: Edit files with exact text replacement
        - run_shell_command: Execute shell commands
        - grep: Search text in files
        - list_directory: List files and directories

        Example: TOOLS_ALLOW="read_file,grep,list_directory" (read-only access)
        TOOLS_ALLOW="none" (case-insensitive) means zero tools allowed.

        Returns:
            Set of allowed tool names, or None if not set (all tools allowed)
        """
        env_val = os.environ.get("TOOLS_ALLOW", "").strip()
        if env_val.lower() == "none":
            return set()
        if env_val:
            return set(name.strip() for name in env_val.split(",") if name.strip())
        return None

    @staticmethod
    def tools_deny() -> Set[str]:
        """
        Get denied tools from TOOLS_DENY environment variable.
        Format: comma-separated list of tool names.
        If set, these tools will NOT be available.

        Example: TOOLS_DENY="write_file,run_shell_command" (block write/shell access)

        Returns:
            Set of denied tool names, or empty set if not set
        """
        env_val = os.environ.get("TOOLS_DENY", "").strip()
        if env_val:
            return set(name.strip() for name in env_val.split(",") if name.strip())
        return set()

    @staticmethod
    def tools_execute() -> Optional[Set[str]]:
        """
        Get tool names allowed to actually EXECUTE from TOOLS_EXECUTE.

        Independent of TOOLS_ALLOW: TOOLS_ALLOW controls which tools are
        ADVERTISED to the model, TOOLS_EXECUTE controls which of them may
        really run. A tool that is advertised but not executable still appears
        in the API request and returns an error result when called.

        The execution check happens at the single point where a tool body is
        invoked, so it cannot be bypassed by YOLO mode, auto-approved tools or
        the approval hooks.

        Format: comma-separated list of tool names.
        TOOLS_EXECUTE="none" (case-insensitive) means no tool may execute.

        Example: TOOLS_EXECUTE="read_file,grep,list_directory" (read-only)
        TOOLS_EXECUTE="none" (tools are listed but never run)

        Returns:
            Set of executable tool names, empty set if "none",
            or None if not set (all tools may execute)
        """
        env_val = os.environ.get("TOOLS_EXECUTE", "").strip()
        if env_val.lower() == "none":
            return set()
        if env_val:
            return set(name.strip() for name in env_val.split(",") if name.strip())
        return None

    @staticmethod
    def tools_not_found_relist() -> bool:
        """
        Whether a tool-not-found error relists the available tool names.

        Default: enabled (some models repeatedly call nonexistent tools).
        Set TOOLS_NOT_FOUND_RELIST=0 to disable.
        """
        return env_bool("TOOLS_NOT_FOUND_RELIST", default=True)

    @staticmethod
    def plugins_allow() -> Optional[Set[str]]:
        """
        Get allowed plugins from PLUGINS_ALLOW environment variable.
        Format: comma-separated list of plugin names (without .py extension).
        If set, only these plugins will be loaded.

        Example: PLUGINS_ALLOW="web,github,rag" (only load these plugins)

        Returns:
            Set of allowed plugin names, or None if not set (all plugins allowed)
        """
        env_val = os.environ.get("PLUGINS_ALLOW", "").strip()
        if env_val:
            return set(name.strip() for name in env_val.split(",") if name.strip())
        return None

    @staticmethod
    def plugins_deny() -> Set[str]:
        """
        Get denied plugins from PLUGINS_DENY environment variable.
        Format: comma-separated list of plugin names (without .py extension).
        If set, these plugins will NOT be loaded.

        Example: PLUGINS_DENY="web,github" (block these plugins from loading)

        Returns:
            Set of denied plugin names, or empty set if not set
        """
        env_val = os.environ.get("PLUGINS_DENY", "").strip()
        if env_val:
            return set(name.strip() for name in env_val.split(",") if name.strip())
        return set()

    @staticmethod
    def http_headers() -> Dict[str, str]:
        """
        Get custom HTTP headers from AICODER_HTTP_HEADERS environment variable.
        Format: "Header1: Value1\nHeader2: Value2\n"
        
        Returns:
            Dict of header name to header value
        """
        headers_str = os.environ.get("AICODER_HTTP_HEADERS", "")
        if not headers_str:
            return {}
        
        headers = {}
        for line in headers_str.split('\n'):
            line = line.strip()
            if not line or ':' not in line:
                continue
            
            # Split on first colon only
            parts = line.split(':', 1)
            if len(parts) == 2:
                header_name = parts[0].strip()
                header_value = parts[1].strip()
                if header_name and header_value:
                    headers[header_name] = header_value
        
        return headers

    @staticmethod
    def gzip_enabled() -> bool:
        """
        Check if gzip compression is enabled via AICODER_GZIP environment variable.
        Default is enabled (gzip=True). Set AICODER_GZIP=0 to disable.
        
        Returns:
            bool: True if gzip is enabled, False if disabled
        """
        return env_bool("AICODER_GZIP", default=True)

    @staticmethod
    def streaming_enabled() -> bool:
        """
        Check if streaming is enabled via AICODER_STREAM environment variable.
        Default is enabled (streaming=True). Set AICODER_STREAM=0 to disable.
        
        Returns:
            bool: True if streaming is enabled, False if disabled
        """
        return env_bool("AICODER_STREAM", default=True)

    @staticmethod
    def stream_flush_ms() -> int:
        """Live stream display flush interval in milliseconds.

        AICODER_STREAM_FLUSH_MS: default 500. 0 flushes every chunk immediately.
        Negative values are treated as 0; invalid values fall back to 500.
        """
        raw = os.environ.get("AICODER_STREAM_FLUSH_MS", "").strip()
        if not raw:
            return 500
        try:
            value = int(raw)
        except ValueError:
            return 500
        return max(0, value)

    @staticmethod
    def temperature() -> float:
        """
        Get temperature setting
        
        """
        temp = os.environ.get("TEMPERATURE")
        return float(temp) if temp else None

    @staticmethod
    def max_tokens():
        """
        Get explicit max tokens setting (None when unset)

        """
        max_tokens = os.environ.get("MAX_TOKENS")
        return int(max_tokens) if max_tokens else None

    @staticmethod
    def effective_max_tokens() -> int:
        """Max tokens sent to the provider: explicit MAX_TOKENS or safe default."""
        value = Config.max_tokens()
        return value if value is not None else DEFAULT_MAX_TOKENS

    @staticmethod
    def top_p() -> float:
        """
        Get top_p setting

        """
        top_p = os.environ.get("TOP_P")
        return float(top_p) if top_p else None

    @staticmethod
    def frequency_penalty() -> float:
        """
        Get frequency_penalty setting

        """
        freq_penalty = os.environ.get("FREQUENCY_PENALTY")
        return float(freq_penalty) if freq_penalty else None

    @staticmethod
    def presence_penalty() -> float:
        """
        Get presence_penalty setting

        """
        pres_penalty = os.environ.get("PRESENCE_PENALTY")
        return float(pres_penalty) if pres_penalty else None

    @staticmethod
    def top_k() -> int:
        """
        Get top_k setting

        """
        top_k = os.environ.get("TOP_K")
        return int(top_k) if top_k else None

    @staticmethod
    def session_file() -> str:
        """Get session JSON file path from env var (for load-on-start, save-on-exit)"""
        return os.environ.get("SESSION_JSON_FILE") or os.environ.get("AICODER_SESSION_FILE") or ""

    @staticmethod
    def session_output_file() -> str:
        """Get session output JSONL file path from env var (for AI response logging)"""
        return os.environ.get("SESSION_OUTPUT_FILE") or os.environ.get("AICODER_SESSION_OUTPUT") or ""

    @staticmethod
    def repetition_penalty() -> float:
        """
        Get repetition_penalty setting

        """
        rep_penalty = os.environ.get("REPETITION_PENALTY")
        return float(rep_penalty) if rep_penalty else None

    # Streaming Configuration
    @staticmethod
    def total_timeout() -> int:
        """
        Get total timeout in seconds

        """
        if Config._runtime_total_timeout is not None:
            return Config._runtime_total_timeout
        return int(os.environ.get("TOTAL_TIMEOUT", "300"))

    @classmethod
    def set_runtime_total_timeout(cls, value: int | None) -> None:
        """Set runtime total timeout override (None to restore env default)."""
        cls._runtime_total_timeout = value

    @staticmethod
    def total_timeout_extension() -> int:
        """
        Get timeout extension for active streaming (seconds)
        Grants extra time when data is actively flowing.
        Set to 0 to disable (hard timeout).

        """
        return int(os.environ.get("TOTAL_TIMEOUT_EXTENSION", "30"))

    # Context and Memory Configuration
    _default_context_size = int(os.environ.get("CONTEXT_SIZE", "128000"))
    _context_size = _default_context_size

    @staticmethod
    def context_size() -> int:
        """
        Get context size
        
        """
        return Config._context_size

    @staticmethod
    def default_context_size() -> int:
        """
        Get default context size (from env var)
        
        """
        return Config._default_context_size

    @staticmethod
    def set_context_size(size: int) -> None:
        """
        Set context size at runtime
        
        """
        Config._context_size = size

    @staticmethod
    def context_compact_percentage() -> int:
        """
        Get context compact percentage
        
        """
        return int(os.environ.get("CONTEXT_COMPACT_PERCENTAGE", "95"))

    @staticmethod
    def auto_compact_threshold() -> int:
        """
        Get auto compact threshold
        
        """
        percentage = Config.context_compact_percentage()
        if percentage > 0:
            capped_percentage = min(percentage, 100)
            return int(Config.context_size() * (capped_percentage / 100))
        return 0

    @staticmethod
    def auto_compact_enabled() -> bool:
        """
        Check if auto compact is enabled
        
        """
        return Config.auto_compact_threshold() > 0

    @staticmethod
    def tmux_prune_percentage() -> int:
        """
        Get tmux prune percentage
        
        """
        return int(os.environ.get("TMUX_PRUNE_PERCENTAGE", "50"))

    # Compaction Configuration
    @staticmethod
    def compact_protect_rounds() -> int:
        """
        Get compact protect rounds
        
        """
        return int(os.environ.get("COMPACT_PROTECT_ROUNDS", "2"))

    @staticmethod
    def compact_summary_percent() -> int:
        """
        Get the proportional cap of a summary, in % of the context at compaction.

        CACHE_COMPACT_SUMMARY_PERCENT (default 10, 0 = fixed cap only).
        A fixed cap is arbitrary: a summary written from 65k of context does not
        need the same room as one written from 200k. 10% scales with the input
        and keeps the summary from dominating the post-compaction floor.
        """
        try:
            return int(os.environ.get("CACHE_COMPACT_SUMMARY_PERCENT", "10"))
        except ValueError:
            return 10

    @staticmethod
    def compact_summary_min_tokens() -> int:
        """
        Get the floor of the proportional summary cap, in tokens.

        CACHE_COMPACT_SUMMARY_MIN_TOKENS (default 4000, 0 = no floor).
        Keeps early/small compactions from starving the summary.
        """
        try:
            return int(os.environ.get("CACHE_COMPACT_SUMMARY_MIN_TOKENS", "4000"))
        except ValueError:
            return 4000

    @staticmethod
    def compact_summary_max_tokens() -> int:
        """
        Get the absolute ceiling of a compaction summary, in tokens.

        CACHE_COMPACT_SUMMARY_MAX_TOKENS (default 10000, 0 = no ceiling).
        The summary becomes the retained context, so it needs room for real
        detail — but an uncapped summary grows into a novel and swallows the
        post-compaction budget. This is a ceiling, not a target.
        """
        try:
            return int(os.environ.get("CACHE_COMPACT_SUMMARY_MAX_TOKENS", "10000"))
        except ValueError:
            return 10000

    @staticmethod
    def compact_summary_budget_tokens(basis_tokens: int = 0) -> int:
        """
        Resolve the summary budget in tokens for one compaction.

        basis_tokens is the live context size when the summary is requested.
        With basis > 0 and compact_summary_percent() > 0 the budget is
        percent% of that size, clamped to
        [compact_summary_min_tokens(), compact_summary_max_tokens()].
        Without a basis (module-level instructions) the ceiling is used.
        0 means unlimited.
        """
        ceiling = Config.compact_summary_max_tokens()
        percent = Config.compact_summary_percent()
        if basis_tokens > 0 and percent > 0:
            budget = basis_tokens * percent // 100
        else:
            budget = ceiling
        floor = Config.compact_summary_min_tokens()
        if budget > 0 and floor > 0:
            budget = max(budget, floor)
        if budget > 0 and ceiling > 0:
            budget = min(budget, ceiling)
        return budget

    @staticmethod
    def compact_summary_max_chars(basis_tokens: int = 0) -> int:
        """
        Get the summary budget in characters (0 = unlimited).

        Derived from compact_summary_budget_tokens() at ~4 chars/token, because
        the summarizer prompt and the truncation guard work on characters.
        """
        tokens = Config.compact_summary_budget_tokens(basis_tokens)
        if tokens <= 0:
            return 0
        return tokens * 4

    @staticmethod
    def compaction_send_tools() -> bool:
        """
        Get whether tool definitions are included in compaction summarizer requests.

        Set AICODER_COMPACTION_SEND_TOOLS=1 to include tool definitions.
        Default (unset): disabled.
        """
        return env_bool("AICODER_COMPACTION_SEND_TOOLS", default=False)

    @staticmethod
    def compaction_stream() -> bool:
        """
        Get whether the compaction summarizer request uses streaming.

        Set AICODER_COMPACTION_STREAM=1 for gateways that reject
        non-streaming requests. Default (unset): non-streaming.
        """
        return env_bool("AICODER_COMPACTION_STREAM", default=False)

    @staticmethod
    def min_summary_length() -> int:
        """
        Get minimum summary length
        
        """
        return int(os.environ.get("MIN_SUMMARY_LENGTH", "100"))

    @staticmethod
    def force_compact_size() -> int:
        """
        Get force compact size
        
        """
        return int(os.environ.get("FORCE_COMPACT_SIZE", "5"))

    # Tool Configuration
    @staticmethod
    def max_tool_result_size() -> int:
        """
        Get max tool result size

        """
        return int(os.environ.get("MAX_TOOL_RESULT_SIZE", "20000"))

    @staticmethod
    def default_read_limit() -> int:
        """
        Get default read file limit

        """
        return int(os.environ.get("DEFAULT_READ_LIMIT", "150"))

    @staticmethod
    def default_grep_max_results() -> int:
        """
        Get default grep max results

        """
        return int(os.environ.get("DEFAULT_GREP_MAX_RESULTS", "500"))

    @staticmethod
    def default_shell_timeout() -> int:
        """
        Get default shell command timeout

        """
        return int(os.environ.get("DEFAULT_SHELL_TIMEOUT", "30"))

    @staticmethod
    def shell_prepend_cmd() -> str:
        """
        Get command to prepend to every shell execution from AICODER_SHELL_PREPEND_CMD.
        Example: AICODER_SHELL_PREPEND_CMD="rtk" → every `ls` runs as `rtk ls`
        Returns empty string if unset.
        """
        return os.environ.get("AICODER_SHELL_PREPEND_CMD", "").strip()

    @staticmethod
    def no_exec() -> bool:
        """
        True when this process cannot spawn external commands at all
        (AICODER_NO_EXEC=1, e.g. inside a jail with an unshared PID namespace
        where even bwrap cannot start).
        Tools must then use their in-process (pure-Python) implementations.
        """
        return env_bool("AICODER_NO_EXEC")

    # Default directories to ignore when listing files
    DEFAULT_IGNORE_DIRS = [
        '.git',
        '__pycache__',
        '.ruff_cache',
        '.pytest_cache',
        '.aicoder',
        'node_modules',
        '.egg-info',
        '.dist-info',
        '.tox',
        '.venv',
        'venv',
        '.mypy_cache',
        '.hg',
        '.svn',
    ]

    # Default file patterns to ignore (matched with endswith)
    DEFAULT_IGNORE_PATTERNS = [
        '.pyc',
        '.pyo',
        '.DS_Store',
        '._',
        '*~',
        '.*.swp',
    ]

    @staticmethod
    def ignore_dirs() -> list:
        """
        Get directories to ignore when listing files.
        Returns default ignore dirs plus any user-specified via AICODER_IGNORE_DIRS.
        """
        env_value = os.environ.get('AICODER_IGNORE_DIRS', '')
        if not env_value:
            return Config.DEFAULT_IGNORE_DIRS

        user_dirs = [d.strip() for d in env_value.split(',') if d.strip()]
        return Config.DEFAULT_IGNORE_DIRS + user_dirs

    @staticmethod
    def ignore_patterns() -> list:
        """
        Get file patterns to ignore when listing files.
        Returns default patterns plus any user-specified via AICODER_IGNORE_PATTERNS.
        """
        env_value = os.environ.get('AICODER_IGNORE_PATTERNS', '')
        if not env_value:
            return Config.DEFAULT_IGNORE_PATTERNS

        user_patterns = [p.strip() for p in env_value.split(',') if p.strip()]
        return Config.DEFAULT_IGNORE_PATTERNS + user_patterns

    # Debug and Development - initialize from env var ONCE at module load time
    _debug_enabled = env_bool("DEBUG")

    @staticmethod
    def debug() -> bool:
        """
        Check if debug mode is enabled

        """
        # Environment variable only affects initial state (set at module load)
        # After initialization, only runtime state is used
        return Config._debug_enabled

    @classmethod
    def set_debug(cls, enabled: bool) -> None:
        """
        Set debug mode state

        """
        cls._debug_enabled = enabled

    # Timestamped debug captures - initialize from env var ONCE at module load
    _debug_timestamped = env_bool("AICODER_DEBUG_TIMESTAMPED")

    @staticmethod
    def debug_timestamped() -> bool:
        """Check if debug captures write timestamped filenames"""
        return Config._debug_timestamped

    @classmethod
    def set_debug_timestamped(cls, enabled: bool) -> None:
        """Set timestamped debug capture state"""
        cls._debug_timestamped = enabled

    # No fallbacks - use only configured provider
    @staticmethod
    def fallback_configs():
        """
        Get fallback configurations
        
        """
        return []

    @staticmethod
    def missing_config() -> List[str]:
        """Required environment variables that are still unset.

        Returns an empty list when the configuration is complete. The startup
        `on_config_missing` plugin hook receives this list, so a plugin can set
        the values (from its own config file or a wizard) before
        validate_config() prints the error and exits.
        """
        api_provider = os.environ.get("API_PROVIDER", "").lower()
        if api_provider == "anthropic":
            # Anthropic uses API_ENDPOINT directly
            return [] if os.environ.get("API_ENDPOINT") else ["API_ENDPOINT"]
        if api_provider == "responses":
            # Responses prefers the full endpoint URL; a base URL also works
            # because the client appends /responses to it.
            if os.environ.get("API_ENDPOINT") or Config.base_url():
                return []
            return ["API_ENDPOINT"]
        return [] if Config.base_url() else ["API_BASE_URL"]

    # Validate required configuration
    @staticmethod
    def validate_config() -> None:
        """
        Validate required configuration
        
        """
        missing = Config.missing_config()
        if not missing:
            return

        if missing == ["API_ENDPOINT"]:
            LogUtils.error("Error: Missing required environment variable:")
            LogUtils.error("  - API_ENDPOINT")
            LogUtils.print("")
            LogUtils.success("Example configuration:")
            if os.environ.get("API_PROVIDER", "").lower() == "responses":
                LogUtils.success('  export API_PROVIDER=responses')
                LogUtils.success('  export API_ENDPOINT="https://your-api-provider.com/v1/responses"')
            else:
                LogUtils.success('  export API_PROVIDER=anthropic')
                LogUtils.success('  export API_ENDPOINT="https://api.minimax.io/anthropic/v1/messages"')
            LogUtils.print("")
            LogUtils.print("Optional variables:")
            LogUtils.print('  export API_KEY="your-api-key-here"')
            LogUtils.print('  export API_MODEL="your-model-name"')
            LogUtils.print("  export DEBUG=1")
        else:
            LogUtils.error("Error: Missing required environment variable:")
            LogUtils.error("  - API_BASE_URL or OPENAI_BASE_URL")
            LogUtils.print("")
            LogUtils.success("Example configuration:")
            LogUtils.success('  export API_BASE_URL="https://your-api-provider.com/v1"')
            LogUtils.print("")
            LogUtils.print("Optional variables:")
            LogUtils.print('  export API_KEY="your-api-key-here" (optional, some providers don\'t require it)')
            LogUtils.print('  export API_MODEL="your-model-name" (optional, some providers have a default)')
            LogUtils.print("  export TEMPERATURE=0.0")
            LogUtils.print("  export MAX_TOKENS=4096")
            LogUtils.print("  export DEBUG=1")
            LogUtils.print('  export AICODER_SYSTEM_PROMPT="your-custom-prompt"')
            LogUtils.print('  export AICODER_SYSTEM_PROMPT_APPEND="additional-instructions"')
        sys.exit(1)

    # Print configuration info at startup
    @staticmethod
    def print_startup_info() -> None:
        """
        Print configuration info at startup

        """
        if not sys.stdout.isatty():
            return

        # Original behavior: use green for configuration messages
        LogUtils.success("Configuration:")

        # API Provider (show only if explicitly set)
        api_provider = os.environ.get("API_PROVIDER", "")
        if api_provider:
            LogUtils.success(f"  API Provider: {api_provider}")

        LogUtils.success(f"  API Endpoint: {Config.api_endpoint()}")
        LogUtils.success(f"  Model: {Config.model()}")

        if Config.debug():
            LogUtils.warn("DEBUG MODE IS ON")

        # Thinking mode
        mode = Config.thinking()
        if mode != "default":
            mode_text = f"  Thinking: {mode}"
            if mode == "on":
                effort = Config.reasoning_effort()
                if effort:
                    mode_text += f" (effort: {effort})"
                fmt = Config.get_reasoning_format()
                if fmt:
                    override = os.environ.get("REASONING_FORMAT", "")
                    # Override shown only when it actually applies (anthropic provider ignores it)
                    suffix = ", override" if override and fmt != "anthropic" else ""
                    mode_text += f" (format: {fmt}{suffix})"
            LogUtils.success(mode_text)

        if os.environ.get("TEMPERATURE"):
            LogUtils.success(f"  Temperature: {Config.temperature()}")

        if os.environ.get("MAX_TOKENS"):
            LogUtils.success(f"  Max tokens: {Config.max_tokens()}")

        if Config.system_prompt():
            LogUtils.success("  System prompt: overridden via AICODER_SYSTEM_PROMPT environment variable")

        if Config.system_prompt_append():
            LogUtils.success("  System prompt append: set via AICODER_SYSTEM_PROMPT_APPEND environment variable")

        if Config.auto_compact_enabled():
            LogUtils.success(
                f"  Auto-compaction enabled (context: {Config.context_size()} tokens, triggers at {Config.context_compact_percentage()}%)"
            )

        if not Config.streaming_enabled():
            LogUtils.success("  Non-streaming mode enabled")

    @staticmethod
    def reset() -> None:
        """
        Reset all runtime state to defaults (for testing)

        """
        Config._yolo_mode = env_bool("YOLO_MODE")
        Config._sandbox_disabled = not (
            env_bool("MINI_SANDBOX", default=True) and env_bool("SANDBOX", default=True)
        )
        Config._detail_mode = env_bool("DETAIL")
        Config._debug_enabled = env_bool("DEBUG")

    @staticmethod
    def in_tmux() -> bool:
        """
        Check if running in tmux
        
        """
        return bool(os.environ.get("TMUX_PANE"))

    @staticmethod
    def socket_only() -> bool:
        """
        Check if running in socket-only mode (no readline input)
        When true, AI Coder only responds to socket commands
        """
        return env_bool("AICODER_SOCKET_ONLY")
