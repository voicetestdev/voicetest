"""Retell call transcript adapter.

Accepts Retell call records in the shape produced by the Retell API (Get Call) and
the post-call webhook payload. `transcript_with_tool_calls` is read when present
(node transitions, tool calls, DTMF, injected messages); otherwise
`transcript_object`. List Calls (v3) omits transcripts. Input may be a single call object, an array
of call objects, a webhook payload, an array of webhook payloads, or the
v3 list-calls envelope ({"items": [...], "pagination_key": ..., "has_more": ...}).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC
from datetime import datetime
import json
from pathlib import Path
from typing import Any

from voicetest.models.events import ROUTE_TOOL_PREFIX
from voicetest.models.results import TRANSFER_TARGET_SPEAKER
from voicetest.models.results import Message
from voicetest.models.results import TestResult
from voicetest.models.results import ToolCall


# Retell uses role="agent" for the bot; voicetest uses "assistant".
_ROLE_MAP = {
    "agent": "assistant",
    "user": "user",
    "system": "system",
    "tool": "tool",
}


def parse_retell_file(path: Path) -> list[TestResult]:
    """Parse a Retell transcript file (JSON) into TestResult objects."""
    raw = path.read_text(encoding="utf-8")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"Not valid JSON: {e}") from e

    return parse_retell(data)


def parse_retell(data: Any) -> list[TestResult]:
    """Parse a Retell payload (single call, array, or webhook envelope)."""
    calls = list(_iter_call_objects(data))
    if not calls:
        raise ValueError("No Retell call objects found in payload.")
    return [_call_to_result(c) for c in calls]


def _iter_call_objects(data: Any) -> Iterable[dict]:
    """Yield each call object regardless of envelope shape."""
    if isinstance(data, list):
        for item in data:
            yield from _iter_call_objects(item)
        return

    if not isinstance(data, dict):
        return

    if "call" in data and isinstance(data["call"], dict) and _looks_like_call(data["call"]):
        yield data["call"]
        return

    if isinstance(data.get("items"), list):
        yield from _iter_call_objects(data["items"])
        return

    if _looks_like_call(data):
        yield data


def _looks_like_call(obj: dict) -> bool:
    return any(key in obj for key in ("transcript_with_tool_calls", "transcript_object", "call_id"))


def _call_to_result(call: dict) -> TestResult:
    entries = call.get("transcript_with_tool_calls")
    if isinstance(entries, list) and entries:
        transcript = _Transcript(call.get("start_timestamp"))
        for entry in entries:
            if isinstance(entry, dict):
                transcript.add(entry)
        messages = transcript.messages
        nodes_visited = transcript.nodes_visited
        tools_called = transcript.tools_called
    else:
        transcript_object = call.get("transcript_object") or []
        messages = [_turn_to_message(t) for t in transcript_object if _turn_has_content(t)]
        nodes_visited = []
        tools_called = []

    duration_ms = call.get("duration_ms")
    if duration_ms is None:
        start_ts = call.get("start_timestamp")
        end_ts = call.get("end_timestamp")
        if isinstance(start_ts, int) and isinstance(end_ts, int):
            duration_ms = end_ts - start_ts
    if not isinstance(duration_ms, int):
        duration_ms = 0

    end_reason = call.get("disconnection_reason") or call.get("call_status") or ""
    call_id = call.get("call_id")

    return TestResult(
        test_id=call_id,
        test_name=call_id or "imported call",
        status="imported",
        source_kind="imported",
        transcript=messages,
        nodes_visited=nodes_visited,
        tools_called=tools_called,
        turn_count=sum(1 for m in messages if m.role in ("user", "assistant")),
        duration_ms=duration_ms,
        end_reason=str(end_reason),
        dynamic_variables=_string_values(call.get("retell_llm_dynamic_variables")),
        call_ref=call_id,
        source_metadata=_source_metadata(call),
    )


def _string_values(values: Any) -> dict[str, str]:
    if not isinstance(values, dict):
        return {}
    return {str(k): v if isinstance(v, str) else json.dumps(v) for k, v in values.items()}


def _source_metadata(call: dict) -> dict[str, Any]:
    metadata = {"platform": "retell"}
    for key in ("agent_id", "agent_version", "call_type", "collected_dynamic_variables"):
        if call.get(key) is not None:
            metadata[key] = call[key]
    return metadata


def _parse_arguments(arguments: Any) -> dict[str, Any]:
    if isinstance(arguments, dict):
        return arguments
    if not isinstance(arguments, str) or not arguments.strip():
        return {}
    try:
        parsed = json.loads(arguments)
    except ValueError:
        return {"raw": arguments}
    return parsed if isinstance(parsed, dict) else {"value": parsed}


class _Transcript:
    """Builds voicetest messages from a call's `transcript_with_tool_calls` entries.

    Node transitions set the node of the messages that follow them; tool calls and
    their results become one tool message per call, paired by tool_call_id."""

    def __init__(self, start_timestamp: Any):
        self.messages: list[Message] = []
        self.nodes_visited: list[str] = []
        self.tools_called: list[ToolCall] = []
        self._node: str | None = None
        self._origin = start_timestamp if isinstance(start_timestamp, int) else None
        self._tool_messages: dict[str, tuple[Message, ToolCall]] = {}

    def add(self, entry: dict) -> None:
        role = entry.get("role")
        match role:
            case "agent" | "user" | "transfer_target":
                self._add_utterance(entry, role)
            case "node_transition":
                self._add_transition(entry)
            case "tool_call_invocation":
                self._add_tool_call(entry)
            case "tool_call_result":
                self._add_tool_result(entry)
            case "dtmf":
                digit = str(entry.get("digit", ""))
                self._append(Message(role="user", content=f"[DTMF {digit}]"), {"dtmf": digit})
            case "sms":
                self._append(
                    Message(role="user", content=entry.get("content") or ""), {"channel": "sms"}
                )
            case "injected":
                self._append(
                    Message(role="system", content=entry.get("content") or ""), {"injected": True}
                )

    def _metadata(self, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        metadata: dict[str, Any] = {"node_id": self._node} if self._node else {}
        metadata.update(extra or {})
        return metadata

    def _append(self, message: Message, extra: dict[str, Any] | None = None) -> Message:
        message.metadata = self._metadata(extra)
        self.messages.append(message)
        return message

    def _timestamp(self, entry: dict) -> datetime | None:
        words = entry.get("words")
        if self._origin is None or not isinstance(words, list) or not words:
            return None
        start = words[0].get("start") if isinstance(words[0], dict) else None
        if not isinstance(start, int | float):
            return None
        return datetime.fromtimestamp(self._origin / 1000 + start, UTC)

    def _add_utterance(self, entry: dict, role: str) -> None:
        content = entry.get("content") or ""
        if not content:
            return
        extra: dict[str, Any] = {}
        if role == "transfer_target":
            extra["speaker"] = TRANSFER_TARGET_SPEAKER
        if isinstance(entry.get("metadata"), dict) and entry["metadata"]:
            extra["retell"] = entry["metadata"]
        mapped = "assistant" if role == "agent" else "user"
        previous = self.messages[-1] if self.messages else None
        if (
            previous is not None
            and previous.role == mapped
            and previous.metadata.get("node_id") == self._node
            and previous.metadata.get("speaker") == extra.get("speaker")
            and not {"dtmf", "channel", "injected"} & previous.metadata.keys()
        ):
            previous.content = f"{previous.content} {content}"
            return
        self._append(Message(role=mapped, content=content, timestamp=self._timestamp(entry)), extra)

    def _add_transition(self, entry: dict) -> None:
        target = entry.get("new_node_id")
        if not target:
            return
        former = entry.get("former_node_id")
        if not self.nodes_visited and former:
            self.nodes_visited.append(former)
            for message in self.messages:
                message.metadata.setdefault("node_id", former)
        self.nodes_visited.append(target)
        self._node = target
        extra: dict[str, Any] = {"tool_name": f"{ROUTE_TOOL_PREFIX}{target}"}
        if former:
            extra["former_node_id"] = former
        if entry.get("transition_type"):
            extra["transition_type"] = entry["transition_type"]
        self._append(Message(role="tool", content=f"Transitioned to {target}"), extra)

    def _add_tool_call(self, entry: dict) -> None:
        name = entry.get("name") or "tool"
        arguments = _parse_arguments(entry.get("arguments"))
        extra: dict[str, Any] = {"tool_name": name, "arguments": arguments}
        if entry.get("tool_call_id"):
            extra["tool_call_id"] = entry["tool_call_id"]
        if entry.get("type"):
            extra["tool_type"] = entry["type"]
        content = f"Called {name}({json.dumps(arguments, sort_keys=True)})"
        message = self._append(Message(role="tool", content=content), extra)
        tool_call = ToolCall(name=name, arguments=arguments)
        self.tools_called.append(tool_call)
        if entry.get("tool_call_id"):
            self._tool_messages[entry["tool_call_id"]] = (message, tool_call)

    def _add_tool_result(self, entry: dict) -> None:
        result = entry.get("content")
        result = result if isinstance(result, str) else json.dumps(result)
        paired = self._tool_messages.pop(entry.get("tool_call_id"), None)
        if paired is None:
            extra: dict[str, Any] = {"tool_name": "tool", "result": result}
            if entry.get("tool_call_id"):
                extra["tool_call_id"] = entry["tool_call_id"]
            self._append(Message(role="tool", content=f"Result: {result}"), extra)
            return
        message, tool_call = paired
        message.content = f"{message.content} -> {result}"
        message.metadata["result"] = result
        if "successful" in entry:
            message.metadata["successful"] = entry["successful"]
        tool_call.result = result


def _turn_to_message(turn: dict) -> Message:
    role = _ROLE_MAP.get(turn.get("role", "user"), "user")
    content = turn.get("content") or ""
    return Message(role=role, content=content)


def _turn_has_content(turn: Any) -> bool:
    return isinstance(turn, dict) and bool(turn.get("content"))
