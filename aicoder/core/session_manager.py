"""
Session Manager - Handles AI session processing workflow
Extracted from AICoder class for better separation of concerns
"""

import json
from typing import Dict, Any, List

from aicoder.core.config import Config
from aicoder.core.compaction_service import CompactionError
from aicoder.utils.log import LogUtils


class SessionManager:
    """Handles the main AI session processing workflow"""

    def __init__(self, app):
        self.app = app
        self.message_history = app.message_history
        self.streaming_client = app.streaming_client
        self.stream_processor = app.stream_processor
        self.tool_executor = app.tool_executor
        self.context_bar = app.context_bar
        self.stats = app.stats
        self.compaction_service = app.compaction_service
        self.plugin_system = app.plugin_system
        self.is_processing = False
        self._retry_empty_content = False

    def process_with_ai(self) -> None:
        """Process conversation with AI"""
        if Config.debug():
            LogUtils.debug("*** process_with_ai called")

        # Ensure all tool calls have corresponding responses before making API call
        self._ensure_tool_calls_have_responses()

        self.is_processing = True

        try:
            preparation = self._prepare_for_processing()
            if Config.debug():
                LogUtils.debug(
                    f"*** prepare_for_processing returned should_continue={preparation.get('should_continue')}"
                )
            if not preparation["should_continue"]:
                return

            self.streaming_client.reset_colorizer()

            streaming_result = self._stream_response(preparation["messages"])
            if not streaming_result["should_continue"]:
                return

            has_tool_calls, status = self._validate_and_process_tool_calls(
                streaming_result["full_response"],
                streaming_result.get("reasoning_content", ""),
                streaming_result.get("reasoning_field"),
                streaming_result["accumulated_tool_calls"],
                streaming_result.get("thinking_signature", ""),
                streaming_result.get("reasoning_items"),
                streaming_result.get("reasoning_details"),
            )

            self._handle_post_processing(has_tool_calls, status)

        except Exception as e:
            self._handle_processing_error(e)
        finally:
            self.is_processing = False

    def _prepare_for_processing(self) -> Dict[str, Any]:
        """Prepare for AI processing"""
        # Handle compaction
        if Config.auto_compact_enabled():
            current_size = self.stats.current_prompt_size or 0
            if current_size > Config.context_size():
                self._force_compaction()

        # Show context bar before AI response
        LogUtils.print()
        self.context_bar.print_context_bar(self.stats, self.message_history)
        
        # Call plugin hook before AI processing starts
        if self.plugin_system:
            self.plugin_system.call_hooks("before_ai_processing")
        
        if Config.show_ai_prefix():
            LogUtils.printc(Config.ai_prefix(), color="cyan", bold=True)

        # Check if interrupted
        if not self.is_processing:
            LogUtils.print("\n[AI response interrupted before starting]")
            return {"should_continue": False, "messages": []}

        messages = self.message_history.get_messages()
        return {"should_continue": True, "messages": messages}

    def _stream_response(self, messages: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Stream response from API"""
        if Config.debug():
            LogUtils.debug(f"*** stream_response called with {len(messages)} messages")

        # Use StreamProcessor to handle the streaming
        result = self.stream_processor.process_stream(
            messages,
            lambda: self.is_processing,  # is_processing_callback
            self.stream_processor.accumulate_tool_call  # process_chunk_callback
        )

        # Expose the provider's finish_reason to plugins (over, etc.)
        self.app.last_finish_reason = result.get("finish_reason") or ""

        # Handle error case by adding to message history
        if result.get("error"):
            self.message_history.add_assistant_message(
                {"content": f"[API Error: {result['error']}]"}
            )

        return result

    def _validate_and_process_tool_calls(
        self, full_response: str, reasoning_content: str, reasoning_field: str, accumulated_tool_calls: dict, thinking_signature: str = "", reasoning_items: list | None = None, reasoning_details: list | None = None
    ) -> tuple[bool, str]:
        """Validate and process accumulated tool calls
        
        Returns:
            tuple: (has_tool_calls, status) where status is one of:
                - "success": Tool calls executed successfully
                - "text_content": AI responded with text (no tool calls)
                - "empty_content": AI responded with empty content
                - "validation_error": Tool calls had invalid JSON (error condition)
        """
        if not accumulated_tool_calls:
            content_status = self._handle_empty_response(full_response, reasoning_content, reasoning_field, thinking_signature, reasoning_items, reasoning_details)
            return False, content_status

        valid_tool_calls = self._validate_tool_calls(accumulated_tool_calls)
        if not valid_tool_calls:
            LogUtils.error("No valid tool calls to execute")
            # Add user message to inform AI about the JSON validation failure
            self.message_history.add_user_message(self._format_validation_error())
            return False, "validation_error"

        # Add assistant message with tool calls and reasoning
        tool_calls_for_message = []
        for i, call in enumerate(valid_tool_calls):
            entry = {
                "id": call.get("id"),
                "type": call.get("type", "function"),
                "function": {
                    "name": call.get("function", {}).get("name"),
                    "arguments": call.get("function", {}).get("arguments"),
                },
                "index": i,
            }
            # Preserve provider metadata (Gemini thought_signature) so it is
            # replayed verbatim in the next request.
            if call.get("extra_content"):
                entry["extra_content"] = call["extra_content"]
            tool_calls_for_message.append(entry)

        assistant_message = {
            "content": full_response or "",
            "tool_calls": tool_calls_for_message,
        }

        # Add reasoning with the provider's field name for continuity
        if reasoning_content and reasoning_field:
            field = Config.get_reasoning_field() or reasoning_field
            assistant_message[field] = reasoning_content
            if thinking_signature:
                assistant_message["thinking_signature"] = thinking_signature

        # Encrypted reasoning items (Responses API) - independent of text
        # reasoning: some models emit encrypted blobs only, no text.
        if reasoning_items:
            assistant_message["reasoning_items"] = reasoning_items
        if reasoning_details:
            assistant_message["reasoning_details"] = reasoning_details

        self.message_history.add_assistant_message(assistant_message)

        self.tool_executor.execute_tool_calls(valid_tool_calls)
        return True, "success"

    def _handle_post_processing(self, has_tool_calls: bool, status: str) -> None:
        """Handle post-processing after AI response"""
        # Check if user requested guidance mode (stop after current tool)
        if self.tool_executor.is_guidance_mode():
            LogUtils.success("[*] Guidance mode: Your turn - tell the AI how to proceed")
            self.tool_executor.clear_guidance_mode()
            return

        # Call plugin hooks after AI processing (skip for truly empty responses)
        if self.plugin_system and status != "empty_content":
            hook_results = self.plugin_system.call_hooks("after_ai_processing", has_tool_calls)
            if hook_results:
                for result in hook_results:
                    if result and isinstance(result, str):
                        self.app.set_next_prompt(result)

        if has_tool_calls and self.is_processing and self.message_history.should_auto_compact():
            self._perform_auto_compaction()

        # Continue processing only when appropriate
        if self.is_processing:
            if has_tool_calls:
                # Continue processing for recursive tool calls
                self.process_with_ai()
            elif status == "validation_error":
                # Continue processing to allow AI to respond to validation error
                self.process_with_ai()
            elif status == "empty_content" and self._retry_empty_content:
                # Direct retry on empty — plugin signaled via flag, no history add
                self._retry_empty_content = False
                self.process_with_ai()

    def _handle_processing_error(self, error: Exception) -> None:
        """Handle processing errors"""
        LogUtils.error(f"Processing error: {error}")

    def _handle_empty_response(self, full_response: str, reasoning_content: str, reasoning_field: str, thinking_signature: str = "", reasoning_items: list | None = None, reasoning_details: list | None = None) -> str:
        """Handle empty/no-tool response from AI. Returns status: 'text_content' or 'empty_content'."""
        field = Config.get_reasoning_field() or reasoning_field

        if full_response and full_response.strip() != "":
            # AI provided text response but no tools
            assistant_message = {"content": full_response}
            if reasoning_content and reasoning_field:
                assistant_message[field] = reasoning_content
                if thinking_signature:
                    assistant_message["thinking_signature"] = thinking_signature
            if reasoning_items:
                assistant_message["reasoning_items"] = reasoning_items
            if reasoning_details:
                assistant_message["reasoning_details"] = reasoning_details
            self.message_history.add_assistant_message(assistant_message)
            LogUtils.print("")
            return "text_content"
        else:
            # AI provided no text response - fire hook so plugins can handle retry
            # Don't add {"content": ""} to history - some models reject this
            if self.plugin_system:
                hook_results = self.plugin_system.call_hooks("on_empty_ai_response",
                    reasoning_content=reasoning_content,
                    reasoning_field=reasoning_field,
                    thinking_signature=thinking_signature)
                if hook_results:
                    for result in hook_results:
                        if result and isinstance(result, str):
                            self.app.set_next_prompt(result)
            LogUtils.print("")
            return "empty_content"

    def _validate_tool_calls(self, tool_calls: dict) -> list:
        """Validate tool calls - rejects malformed JSON completely"""
        valid_tool_calls = []
        rejected = []

        for tool_call in tool_calls.values():
            function = tool_call.get("function", {})
            name = function.get("name", "") or "(unknown)"
            call_id = tool_call.get("id", "")

            # Basic structure validation
            if not (function.get("name") and call_id):
                reason = []
                if not function.get("name"):
                    reason.append("missing function name")
                if not call_id:
                    reason.append("missing id")
                rejected.append((name, "; ".join(reason)))
                continue

            arguments_raw = function.get("arguments", "")

            # Validate JSON format - reject if malformed
            if isinstance(arguments_raw, str):
                try:
                    # Try to parse the JSON - if it fails, reject this tool call entirely
                    json.loads(arguments_raw)
                except json.JSONDecodeError as e:
                    if Config.debug():
                        LogUtils.warn(f"[!] Malformed JSON in tool call '{name}': {arguments_raw}")
                    rejected.append((name, f"invalid JSON arguments ({e.msg})"))
                    continue  # Skip this tool call entirely

            valid_tool_calls.append(tool_call)

        self._last_rejected_calls = rejected
        return valid_tool_calls

    def _format_validation_error(self) -> str:
        """Build user-facing error message for rejected tool calls"""
        msg = ("ERROR: The tool calls you sent had invalid JSON format and could not be "
               "processed. Please try again with properly formatted JSON.")
        rejected = getattr(self, "_last_rejected_calls", None)
        if rejected:
            details = "; ".join(f"{name} ({reason})" for name, reason in rejected)
            msg += f"\nRejected tool calls: {details}"
        if self.tool_executor and self.tool_executor.tool_manager:
            names = sorted(self.tool_executor.tool_manager.tools.keys())
            if names:
                msg += f"\nAvailable tools: {', '.join(names)}"
        return msg

    def _force_compaction(self) -> None:
        """Force compaction of messages (compacts 1 oldest round)"""
        try:
            self.message_history.force_compact_rounds(1)
        except Exception as e:
            LogUtils.error(f"Force compaction failed: {e}")

    def _perform_auto_compaction(self) -> None:
        """Perform automatic compaction

        Plugins can intercept via before_auto_compaction hook.
        Hook returns True to skip AI compaction (e.g., if pruning was effective).
        """
        try:
            # Call before_auto_compaction hook - skip if plugin handles it
            if self.plugin_system:
                skip_compaction = self.plugin_system.call_hooks("before_auto_compaction")
                if skip_compaction and True in skip_compaction:
                    return

            self.message_history.compact_memory()
        except CompactionError as e:
            # Deterministic failure (empty/invalid summary) — retrying this turn
            # would loop on ~90k-token summarizer calls. Abort the turn instead.
            LogUtils.error(f"[X] Auto-compaction failed: {e}")
            LogUtils.warn("[!] Returning to prompt to avoid a retry loop. Context remains over threshold.")
            self.is_processing = False
        except Exception as e:
            if Config.debug():
                LogUtils.warn(f"[!] Auto-compaction failed: {e}")

    def _ensure_tool_calls_have_responses(self) -> None:
        """Ensure all tool calls have corresponding tool responses.

        This fixes corrupted message history when tool execution is interrupted
        (e.g., user presses Ctrl+C or sends 'stop' via socket). Without this check,
        incomplete tool call/response pairs can cause models to stop responding.

        Ordering and duplicates are repaired first: a call_id that already has an
        output anywhere in its turn must never get a second one, otherwise every
        request fails with "Duplicate function_call_output for call_id".
        """
        from aicoder.core.message_history import CANCELLED_TOOL_OUTPUT

        self.message_history.normalize_tool_pairs()

        messages = self.message_history.messages
        i = 0

        while i < len(messages):
            msg = messages[i]

            # Look for assistant messages with tool_calls
            if msg.get("role") == "assistant" and msg.get("tool_calls"):
                tool_call_ids = {tc.get("id") for tc in msg["tool_calls"] if isinstance(tc, dict)}

                # Collect the ids answered anywhere in this turn (a user/plugin
                # message may sit between a call and its output -- keep looking).
                response_ids = set()
                j = i + 1
                while j < len(messages) and messages[j].get("role") != "assistant":
                    tool_id = messages[j].get("tool_call_id")
                    if messages[j].get("role") == "tool" and tool_id:
                        response_ids.add(tool_id)
                    j += 1

                # Add a placeholder only for calls with no output at all.
                missing_ids = tool_call_ids - response_ids
                for offset, tool_id in enumerate(sorted(missing_ids)):
                    self.message_history.messages.insert(i + 1 + offset, {
                        "role": "tool",
                        "tool_call_id": tool_id,
                        "content": CANCELLED_TOOL_OUTPUT,
                    })
                i += len(missing_ids)  # Account for inserted messages

            i += 1

        # Chain is closed for every call now (real output or placeholder
        # above), so anything queued mid-chain is safe to append -- and must
        # be appended BEFORE the request is built, or the model never sees
        # it. Keep this last: the placeholders have to come first.
        flushed = self.message_history.flush_deferred_user_messages()
        if flushed:
            LogUtils.debug(f"[*] Released {flushed} deferred message(s) before request")
