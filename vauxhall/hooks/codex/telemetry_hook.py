# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Vauxhall telemetry command hook for Codex."""

from functools import partial
from typing import Any

from vauxhall.core.json_types import is_json_object
from vauxhall.hooks import events, runner, scratch
from vauxhall.hooks.codex.messages import new_messages

_COMMAND_FIELDS = {"Bash": "command"}


def _classify_tool_response(response: object) -> tuple[str, str, str | None]:
    """Map a Codex tool response to a truthful telemetry outcome.

    Args:
        response: The tool response to classify.

    Returns:
        The state, the status to show, and an error message when one applies.
    """
    if not is_json_object(response):
        return "Thinking", "result unavailable", None
    if events.is_cancelled(response):
        return "Idle", "cancelled", None
    exit_code = response.get("exit_code")
    has_exit_code = isinstance(exit_code, int) and not isinstance(exit_code, bool)
    if has_exit_code and exit_code != 0:
        return "Error", "failed", f"Bash failed (exit code {exit_code})"
    if response.get("isError") is True:
        return "Error", "failed", "Tool reported an error"
    if has_exit_code or response.get("isError") is False:
        return "Thinking", "completed", None
    return "Thinking", "result unavailable", None


def _handle_post_tool(input_data: dict[str, Any]) -> events.Telemetry:
    """Translate a Codex PostToolUse event.

    Args:
        input_data: The hook event carrying the tool response.

    Returns:
        The state for the response, with the tool details and duration.
    """
    duration = scratch.claim_tool_use_duration("codex", input_data)
    return events.tool_result_telemetry(
        input_data, _classify_tool_response(input_data.get("tool_response")), duration
    )


HANDLERS: dict[str, events.EventHandler] = {
    "SessionStart": events.session_start_telemetry,
    "UserPromptSubmit": events.prompt_submit_telemetry,
    "PreToolUse": partial(
        events.pre_tool_telemetry,
        agent="codex",
        question_tool="request_user_input",
        command_fields=_COMMAND_FIELDS,
    ),
    "PermissionRequest": events.permission_request_telemetry,
    "PostToolUse": _handle_post_tool,
    "SubagentStart": events.subagent_start_telemetry,
    "PreCompact": events.pre_compact_telemetry,
    "PostCompact": events.post_compact_telemetry,
    "Stop": events.stop_telemetry,
    "Interrupt": lambda _: ("Idle", {"status": "interrupted"}),
    # Codex currently reports only the "other" reason.
    "SessionEnd": partial(events.session_end_telemetry, statuses={}),
}


def main() -> None:
    """Process one Codex hook event without disrupting its protocol."""
    runner.run_hook(
        lambda input_data: runner.publish_telemetry(
            input_data, "Codex", HANDLERS, messages=new_messages(input_data)
        )
    )


if __name__ == "__main__":
    main()
