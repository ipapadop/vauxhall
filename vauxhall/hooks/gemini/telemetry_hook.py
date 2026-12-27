# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Vauxhall telemetry hook for Gemini CLI.

Reads one hook event (SessionStart, BeforeAgent, AfterAgent, AfterModel,
BeforeTool, AfterTool, Notification, PreCompress, or SessionEnd) as JSON from
stdin and publishes its telemetry.
"""

import json
from functools import partial
from typing import Any

from vauxhall.core.json_types import is_json_array, is_json_object
from vauxhall.core.telemetry import MAX_DETAIL_STRING_LENGTH
from vauxhall.hooks import events, runner, scratch
from vauxhall.hooks.identity import resolve_session_id

# Finish reasons that do not end a streamed model response.
_UNFINISHED_REASONS = ("", "FINISH_REASON_UNSPECIFIED")
_SESSION_END_STATUSES = {
    "exit": "session exited",
    "clear": "session cleared",
    "logout": "logged out",
    "prompt_input_exit": "input closed",
}
# The tool input field shown as cmd for each tool.
_COMMAND_FIELDS = {
    "run_shell_command": "command",
    "read_file": "file_path",
    "write_file": "file_path",
    "replace": "file_path",
}


def _tool_call_identity(input_data: dict[str, Any]) -> list[object]:
    """Identify one Gemini tool call, for which Gemini CLI sends no ID.

    BeforeTool and AfterTool both carry the workspace, session, tool name, and
    tool input.

    Args:
        input_data: The hook event to build the identity from.

    Returns:
        The values that identify the call across its two events.
    """
    return [
        input_data.get("cwd"),
        resolve_session_id(input_data),
        input_data.get("tool_name"),
        input_data.get("tool_input"),
    ]


def _classify_tool_response(response: object) -> tuple[str, str, str | None]:
    """Map a Gemini tool response to a truthful telemetry outcome.

    Args:
        response: The tool response to classify.

    Returns:
        The state, the status to show, and an error message when one applies.
    """
    if not is_json_object(response):
        return "Thinking", "result unavailable", None
    if events.is_cancelled(response):
        return "Idle", "cancelled", None
    if response.get("error") is not None:
        return "Error", "failed", "Tool reported an error"
    return "Thinking", "completed", None


def _handle_notification(input_data: dict[str, Any]) -> events.Telemetry | None:
    """Map a ToolPermission notification to a waiting state; ignore others.

    Args:
        input_data: The hook event naming the notification type.

    Returns:
        The waiting state and the prompt to show, or ``None`` for a notification
        that does not await the user.
    """
    if input_data.get("notification_type", "") != "ToolPermission":
        return None
    # Gemini CLI names the tool only for MCP confirmations, as toolName.
    confirmation = input_data.get("details")
    tool_name = confirmation.get("toolName") if is_json_object(confirmation) else None
    details = {"prompt": input_data.get("message", "Permission required...")}
    if isinstance(tool_name, str) and tool_name:
        details["tool"] = tool_name
    return "Waiting for Input", details


def _handle_before_tool(input_data: dict[str, Any]) -> events.Telemetry:
    """Record a tool's start time and map BeforeTool to a state and details.

    Args:
        input_data: The hook event naming the tool about to run.

    Returns:
        The waiting state for a question tool, otherwise the acting state and
        the tool details.
    """
    scratch.record_tool_start("gemini", _tool_call_identity(input_data))
    tool_input = input_data.get("tool_input", {})
    if input_data.get("tool_name") == "ask_user":
        return "Waiting for Input", {"prompt": events.question_prompt(tool_input)}
    details: dict[str, Any] = {"cmd": ""}
    args = json.dumps(tool_input)
    # Truncating would publish the start of a large input, such as a file's
    # contents; leave it out instead.
    if len(args) <= MAX_DETAIL_STRING_LENGTH:
        details["args"] = args
    return "Acting", {**details, **events.tool_details(input_data, _COMMAND_FIELDS)}


def _handle_after_tool(input_data: dict[str, Any]) -> events.Telemetry:
    """Map an AfterTool outcome and its duration to a state and details.

    Args:
        input_data: The hook event carrying the tool response.

    Returns:
        The state for the response, with the tool details and duration.
    """
    duration = scratch.claim_tool_duration("gemini", _tool_call_identity(input_data))
    return events.tool_result_telemetry(
        input_data, _classify_tool_response(input_data.get("tool_response")), duration
    )


def _handle_pre_compress(input_data: dict[str, Any]) -> events.Telemetry:
    """Manual compression runs at the prompt; automatic compression is mid-turn.

    Args:
        input_data: The hook event naming what triggered compression.

    Returns:
        The state to resume in and a compaction status.
    """
    state = "Idle" if input_data.get("trigger") == "manual" else "Thinking"
    return state, {"status": "Compacting context"}


def _part_text(part: object) -> str:
    """Return the text of one response part, which may be a string or an object.

    Args:
        part: One entry of a response's ``parts`` list.

    Returns:
        The part's text, or an empty string when it carries none.
    """
    if isinstance(part, str):
        return part
    if is_json_object(part) and isinstance(part.get("text"), str):
        return part["text"]
    return ""


def _is_final_model_response(llm_response: object) -> bool:
    """Return whether a model response chunk carries a finish reason.

    Args:
        llm_response: The streamed response chunk to inspect.

    Returns:
        Whether a candidate reports a reason that ends the response.
    """
    if not is_json_object(llm_response):
        return False
    candidates = llm_response.get("candidates")
    if not is_json_array(candidates):
        return False
    return any(
        is_json_object(candidate)
        and isinstance(candidate.get("finishReason"), str)
        and candidate["finishReason"] not in _UNFINISHED_REASONS
        for candidate in candidates
    )


def _handle_after_model(input_data: dict[str, Any]) -> events.Telemetry | None:
    """Map the final AfterModel chunk to a thinking state with its token count.

    Gemini CLI fires AfterModel for every streamed chunk, so only the chunk that
    finishes the response is published.

    Args:
        input_data: The hook event carrying one streamed response chunk.

    Returns:
        The thinking state and the reply's token count, or ``None`` for a chunk
        that does not finish the response.
    """
    llm_response = input_data.get("llm_response")
    if not is_json_object(llm_response):
        return None
    candidates = llm_response.get("candidates")
    first = candidates[0] if is_json_array(candidates) and candidates else None
    content = first.get("content") if is_json_object(first) else None
    parts = content.get("parts") if is_json_object(content) else None
    delta = "".join(_part_text(part) for part in parts) if is_json_array(parts) else ""
    final = _is_final_model_response(llm_response)
    session_id = resolve_session_id(input_data)
    message = (
        scratch.collect_message_chunk(
            "gemini", [input_data.get("cwd"), session_id], delta, final=final
        )
        if session_id is not None and (delta or final)
        else None
    )
    if not final:
        return None
    details: dict[str, Any] = {"status": "Model replied"}
    if message is not None:
        details["message"] = message
    usage = llm_response.get("usageMetadata")
    if is_json_object(usage) and usage.get("totalTokenCount") is not None:
        details["tokens"] = usage["totalTokenCount"]
    return "Thinking", details


def _handle_before_agent(input_data: dict[str, Any]) -> events.Telemetry:
    """Discard unfinished model text before reporting a new user prompt.

    Args:
        input_data: The hook event starting a new turn.

    Returns:
        The thinking state and the submitted prompt.
    """
    session_id = resolve_session_id(input_data)
    if session_id is not None:
        scratch.discard_message_chunks("gemini", [input_data.get("cwd"), session_id])
    return events.prompt_submit_telemetry(input_data)


HANDLERS: dict[str, events.EventHandler] = {
    "SessionStart": events.session_start_telemetry,
    "BeforeAgent": _handle_before_agent,
    "AfterAgent": events.ready_telemetry,
    "AfterModel": _handle_after_model,
    "BeforeTool": _handle_before_tool,
    "AfterTool": _handle_after_tool,
    "Notification": _handle_notification,
    "PreCompress": _handle_pre_compress,
    "SessionEnd": partial(events.session_end_telemetry, statuses=_SESSION_END_STATUSES),
}


def main() -> None:
    """Process a hook event without disrupting the Gemini CLI protocol."""
    runner.run_hook(
        partial(runner.publish_telemetry, agent="Gemini", handlers=HANDLERS)
    )


if __name__ == "__main__":
    main()
