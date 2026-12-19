"""
Centralized compaction service - clean, simple, focused
Takes messages, returns compacted messages. That's it.
 - synchronous version
"""

from typing import List, Dict, Any, Optional

from aicoder.utils.log import LogUtils
from aicoder.core.config import Config


class CompactionError(Exception):
    """Raised when AI compaction cannot produce a valid summary."""
    pass


class MessageGroup:
    """Group of messages that should stay together - simple class instead of dataclass"""

    __slots__ = ('messages', 'is_summary', 'is_user_turn')

    def __init__(self, messages: List[Dict[str, Any]], is_summary: bool, is_user_turn: bool):
        self.messages = messages
        self.is_summary = is_summary
        self.is_user_turn = is_user_turn


class CompactionService:
    """Simple compaction service with clean interfaces"""

    def __init__(self, api_client):
        self.api_client = api_client
        # Context size (tokens) the current summary is written from — the basis
        # of the proportional summary budget. Set by each compaction entry point.
        self._basis_tokens = 0
        # Streaming client for API calls
        self.streaming_client = None
        if api_client:
            self.streaming_client = api_client

    @staticmethod
    def _is_image_part(item: Any) -> bool:
        return isinstance(item, dict) and item.get("type") in ("image_url", "image", "input_audio", "video_url")

    @staticmethod
    def _get_content_as_string(content: Any) -> Optional[str]:
        """Safely get message content as string (handles both string and list types).
        Returns None if content contains images or audio (should be filtered out)."""
        if isinstance(content, list):
            # For multi-modal messages, check for images or audio
            for item in content:
                if CompactionService._is_image_part(item):
                    return None  # Discard messages with images
            # Extract text content
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    return item.get("text", "")
            return ""
        return str(content) if content else ""

    @staticmethod
    def _has_image_content(msg: Dict[str, Any]) -> bool:
        """Check if message contains image content"""
        content = msg.get("content", "")
        if isinstance(content, list):
            for item in content:
                if CompactionService._is_image_part(item):
                    return True
        return False

    def compact(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Compact messages using sliding window + AI summarization"""
        if len(messages) <= 3:
            return messages  # Too short to compact

        # Extract summaries and find where to insert new summary
        system_message = messages[0]
        other_summaries = []
        messages_to_compact = []

        for i, msg in enumerate(messages):
            # Skip messages with images
            if self._has_image_content(msg):
                continue
            content = self._get_content_as_string(msg.get("content", ""))
            if content and content.startswith("[SUMMARY]"):
                other_summaries.append(msg)
            elif i == 0 and msg.get("role") == "system":
                # Skip system message for now, add it back later
                continue
            else:
                messages_to_compact.append(msg)

        # Group only non-summary messages for compaction
        groups = self.group_messages(messages_to_compact)
        protect = Config.compact_protect_rounds()
        if len(groups) <= protect:
            return messages  # Too few groups to compact — all are "recent"
        recent_groups = groups[-protect:]
        old_groups = groups[:len(groups) - protect]

        if len(old_groups) == 0:
            return messages  # Nothing old enough to compact

        self._basis_tokens = self._estimate_tokens(messages)
        try:
            summary = self._get_ai_summary(old_groups)
            summary_message = self._create_summary_message(summary)

            # Rebuild: system + existing summaries + new summary + recent messages
            recent_messages = []
            for g in recent_groups:
                recent_messages.extend(g.messages)
            new_messages: List[Dict[str, Any]] = [
                system_message,
                *other_summaries,
                summary_message,
                *recent_messages,
            ]

            return new_messages
        except Exception as e:
            LogUtils.error(f"[X] Compaction failed: {e}")
            raise e  # Re-throw to let caller handle it

    def force_compact_rounds(self, messages: List[Dict[str, Any]], n: int) -> List[Dict[str, Any]]:
        """Force compact conversation rounds.

        Args:
            messages: List of message dicts
            n: Number of rounds to compact.
               Positive: compact N oldest rounds
               Negative: keep only |N| newest rounds, compact everything else
        """
        rounds = self._identify_rounds(messages)
        if len(rounds) == 0:
            return messages

        if n < 0:
            # Negative: keep only |n| newest rounds, compact the rest
            keep_count = abs(n)
            rounds_to_compact = rounds[:max(0, len(rounds) - keep_count)]
        else:
            # Positive: compact N oldest rounds
            rounds_to_compact = rounds[:min(n, len(rounds))]

        if len(rounds_to_compact) == 0:
            return messages

        messages_to_compact = []
        for round in rounds_to_compact:
            messages_to_compact.extend(round.messages)
        # Filter out any summary messages and image messages from compaction
        filtered_messages = []
        for msg in messages_to_compact:
            if self._has_image_content(msg):
                continue
            content = self._get_content_as_string(msg.get("content", ""))
            if content and not content.startswith("[SUMMARY]"):
                filtered_messages.append(msg)

        if len(filtered_messages) == 0:
            return messages

        self._basis_tokens = self._estimate_tokens(messages)
        summary = self._get_ai_summary(
            [
                MessageGroup(
                    messages=[msg],
                    is_summary=False,
                    is_user_turn=False,
                )
                for msg in filtered_messages
            ]
        )
        summary_message = self._create_summary_message(summary)

        return self._replace_messages_with_summary(messages, filtered_messages, summary_message)

    def force_compact_messages(self, messages: List[Dict[str, Any]], n: int) -> List[Dict[str, Any]]:
        """Force compact individual messages.

        Args:
            messages: List of message dicts
            n: Number of messages to compact.
               Positive: compact N oldest messages
               Negative: keep only |N| newest messages, compact rest
        """
        eligible_messages = []
        for msg in messages:
            if msg.get("role") == "system":
                continue
            if self._has_image_content(msg):
                continue
            content = self._get_content_as_string(msg.get("content", ""))
            if content and not content.startswith("[SUMMARY]"):
                eligible_messages.append(msg)

        if len(eligible_messages) == 0:
            return messages

        if n < 0:
            # Negative: keep only |n| newest messages, compact the rest
            keep_count = abs(n)
            messages_to_compact = eligible_messages[:max(0, len(eligible_messages) - keep_count)]
        else:
            # Positive: compact N oldest messages
            messages_to_compact = eligible_messages[:min(n, len(eligible_messages))]

        if len(messages_to_compact) == 0:
            return messages

        self._basis_tokens = self._estimate_tokens(messages)
        summary = self._get_ai_summary(
            [
                MessageGroup(
                    messages=[msg],
                    is_summary=False,
                    is_user_turn=False,
                )
                for msg in messages_to_compact
            ]
        )
        summary_message = self._create_summary_message(summary)

        return self._replace_messages_with_summary(messages, messages_to_compact, summary_message)

    def group_messages(self, messages: List[Dict[str, Any]]) -> List[MessageGroup]:
        """Group messages into atomic units (tool calls stay with responses)"""
        groups: List[MessageGroup] = []
        current: List[Dict[str, Any]] = []

        for msg in messages:
            # Skip messages with images
            if self._has_image_content(msg):
                continue

            current.append(msg)

            # Complete group at tool result OR new user message (not first)
            if msg.get("role") == "tool" or (msg.get("role") == "user" and len(current) > 1):
                content = self._get_content_as_string(current[0].get("content", "")) if current[0] else ""
                groups.append(
                    MessageGroup(
                        messages=list(current[:-1]),
                        is_summary=bool(content and content.startswith("[SUMMARY]")),
                        is_user_turn=current[0].get("role") == "user",
                    )
                )
                current = [msg] if msg.get("role") == "user" else []

        if len(current) > 0:
            content = self._get_content_as_string(current[0].get("content", "")) if current[0] else ""
            groups.append(
                MessageGroup(
                    messages=current,
                    is_summary=bool(content and content.startswith("[SUMMARY]")),
                    is_user_turn=current[0].get("role") == "user",
                )
            )

        return groups

    def _identify_rounds(self, messages: List[Dict[str, Any]]) -> List[MessageGroup]:
        """Identify conversation rounds"""
        rounds: List[MessageGroup] = []
        current_round: List[Dict[str, Any]] = []

        for msg in messages:
            # Skip messages with images
            if self._has_image_content(msg):
                continue

            content = self._get_content_as_string(msg.get("content", ""))
            if msg.get("role") == "system" or (content and content.startswith("[SUMMARY]")):
                continue  # Skip system and summary messages

            current_round.append(msg)

            # Round ends at next user message
            if msg.get("role") == "user" and len(current_round) > 1:
                content_first = self._get_content_as_string(current_round[0].get("content", "")) if current_round[0] else ""
                if len(current_round) > 1:
                    rounds.append(
                        MessageGroup(
                            messages=list(current_round[:-1]),
                            is_summary=bool(content_first and content_first.startswith("[SUMMARY]")),
                            is_user_turn=current_round[0].get("role") == "user",
                        )
                    )
                current_round = [msg]  # Start new round

        if len(current_round) > 0:
            content_first = self._get_content_as_string(current_round[0].get("content", "")) if current_round[0] else ""
            rounds.append(
                MessageGroup(
                    messages=current_round,
                    is_summary=bool(content_first and content_first.startswith("[SUMMARY]")),
                    is_user_turn=current_round[0].get("role") == "user",
                )
            )

        return rounds

    def _get_ai_summary(self, groups: List[MessageGroup]) -> Optional[str]:
        """Get AI summary using existing streaming client"""
        messages = []
        for g in groups:
            messages.extend(g.messages)
        messages_to_summarize = []
        for msg in messages:
            if self._has_image_content(msg):
                continue
            content = self._get_content_as_string(msg.get("content", ""))
            if content and not content.startswith("[SUMMARY]"):
                messages_to_summarize.append(msg)

        if len(messages_to_summarize) == 0:
            return "No previous content"

        prompt = f"""Generate a self-contained session summary. This will be the ONLY context retained.

**CRITICAL: Output must be at minimum 100 characters.**
If the conversation contains only routine tool calls with no significant decisions or changes, 
output: "Routine session - {len(messages_to_summarize)} messages processed. No significant decisions, file modifications, or user decisions occurred. All interactions were routine tool invocations."
Otherwise, include all important details.

Conversation:
{self._format_messages_for_summary(messages_to_summarize)}

---

Include:
- Task and progress made
- Key decisions with rationale
- Current state: files modified/created (with paths and line numbers)
- Failed approaches to avoid repeating
- Session flow: brief narrative of exploration, iterations, user corrections (3-5 sentences)
- Next steps

Guidelines:
- Be specific: file paths, function names, line numbers
- Be assertive: no questions at the end
- No meta-commentary: the summary IS the output
- HARD LIMIT: at most ~{self._summary_budget_tokens()} tokens
  ({Config.compact_summary_max_chars(self._basis_tokens)} characters) - a
  ceiling, not a target.
  Stop when the facts are covered. Terse bullets only - no code blocks, no
  transcripts, no restating of system/developer rules (they are already in
  context). Anything longer is truncated."""

        try:
            system_prompt = """You are a helpful AI assistant tasked with summarizing conversations for context preservation.

The summary you generate will be the ONLY context retained. It must be self-contained and actionable.

Prioritize:
- Specific file paths and line numbers over general descriptions
- Rationale behind decisions, not just outcomes
- Failed approaches to prevent repeated mistakes
- Narrative flow showing how the session progressed"""

            if not self.streaming_client:
                LogUtils.warn("[!] No streaming client available for summarization")
                return f"Previous conversation condensed: {len(messages_to_summarize)} messages"

            # Build messages for summarization
            summary_messages: List[Dict[str, Any]] = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ]

            # Non-streaming request to get complete summary
            full_response = ""
            for chunk in self.streaming_client.stream_request(
                summary_messages,
                stream=Config.compaction_stream(),
                throw_on_error=True,
                send_tools=Config.compaction_send_tools(),
            ):
                choices = chunk.get("choices") or []
                if choices:
                    content = choices[0].get("delta", {}).get("content", "")
                    if content:
                        full_response += content

            if Config.debug():
                LogUtils.warn(f"[!] Compaction: got summary response ({len(full_response)} chars)")
                if full_response:
                    LogUtils.warn(f"[!] Summary preview: {full_response[:300]}")

            if not self._validate_summary(full_response):
                LogUtils.warn(f"[!] Generated summary too short ({len(full_response)} chars)")
                if full_response:
                    LogUtils.warn(f"[!] Summary was: {full_response[:200]}...")
                else:
                    LogUtils.warn(f"[!] Summary was EMPTY")
                raise CompactionError(
                    f"summary empty or too short ({len(full_response)} chars) - "
                    "provider/gateway may be misconfigured"
                )

            return full_response or "Conversation summarized"

        except CompactionError:
            raise
        except Exception as e:
            raise Exception(f"AI summarization failed: {e}")

    def _format_messages_for_summary(self, messages: List[Dict[str, Any]]) -> str:
        """Format messages for AI summarization with temporal tagging (Python strategy)"""
        total_messages = len(messages)
        result = []

        for i, msg in enumerate(messages):
            role = msg.get("role")
            content = self._get_content_as_string(msg.get("content", ""))

            # Skip messages with no text content
            if not content:
                continue

            # Calculate temporal position (Python's exact strategy)
            current_index = i + 1
            position_ratio = current_index / total_messages
            position_percent = position_ratio * 100

            # Add temporal priority indicator
            if position_percent >= 80:
                priority = "🔴 VERY RECENT (Last 20%)"
            elif position_percent >= 60:
                priority = "🟡 RECENT (Last 40%)"
            elif position_percent >= 30:
                priority = "🟢 MIDDLE"
            else:
                priority = "🔵 OLD (First 30%)"

            prefix = f"[{current_index:03d}/{total_messages}] {priority} "

            # Format based on role with enhanced details
            if role == "assistant":
                tool_calls = msg.get("tool_calls", [])
                if tool_calls and len(tool_calls) > 0:
                    tool_info = "\n".join(
                        f"Tool Call: {call.get('function', {}).get('name', 'unknown')}({call.get('function', {}).get('arguments', '{}')})"
                        for call in tool_calls
                    )
                    result.append(f"{prefix} Assistant: {content}\n{tool_info}")
                else:
                    result.append(f"{prefix} Assistant: {content}")
            elif role == "tool":
                tool_call_id = msg.get("tool_call_id", "unknown")
                tool_content = content

                # Truncate very long tool results for summarization
                if len(tool_content) > 500:
                    tool_content = tool_content[:500] + "... (truncated for summarization)"

                result.append(f"{prefix} Tool Result (ID: {tool_call_id}): {tool_content}")
            elif role == "user":
                result.append(f"{prefix} User: {content}")
            else:
                result.append(f"{prefix} {role.capitalize() if role else 'Unknown'}: {content}")

            result.append("---")

        return "\n".join(result)

    def _validate_summary(self, summary: str) -> bool:
        """Validate summary quality"""
        return bool(summary and len(summary) >= 100)

    def _create_summary_message(self, summary: str) -> Dict[str, Any]:
        """Create summary message (user role to avoid model issues)"""
        return {
            "role": "user",
            "content": f"[SUMMARY] {self._cap_summary(summary)}",
        }

    def _summary_budget_tokens(self) -> int:
        """Summary budget in tokens for the current compaction (0 = unlimited)."""
        try:
            return Config.compact_summary_budget_tokens(self._basis_tokens)
        except Exception:
            return 0

    @staticmethod
    def _estimate_tokens(messages: List[Dict[str, Any]]) -> int:
        """Estimate context size in tokens; 0 when the estimator is unavailable."""
        try:
            from aicoder.core.token_estimator import message_tokens
            return sum(message_tokens(m) for m in messages)
        except Exception:
            return 0

    def _cap_summary(self, text: str) -> str:
        """Enforce the configured summary budget (0 = unlimited).

        The prompt asks for the limit, this guarantees it: truncate on a line
        boundary (fallback: word boundary) and mark the cut."""
        limit = Config.compact_summary_max_chars(self._basis_tokens)
        if limit <= 0 or len(text) <= limit:
            return text
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = text.rfind(" ", 0, limit)
        if cut <= 0:
            cut = limit
        return text[:cut].rstrip() + f"\n\n[summary truncated at {limit} chars]"

    def _replace_messages_with_summary(
        self,
        messages: List[Dict[str, Any]],
        to_replace: List[Dict[str, Any]],
        summary: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """Replace a range of messages with summary"""
        if len(to_replace) == 0:
            return messages

        # Match by object identity (handles duplicate content correctly)
        first_index = -1
        last_index = -1
        
        # Find start by matching first object in to_replace
        for i, msg in enumerate(messages):
            if msg is to_replace[0]:
                first_index = i
                break
        
        if first_index == -1:
            return messages
        
        # Find end by matching last object in to_replace
        for i, msg in enumerate(messages):
            if msg is to_replace[-1]:
                last_index = i
                break
        
        if last_index == -1 or last_index < first_index:
            return messages

        return messages[:first_index] + [summary] + messages[last_index + 1:]
