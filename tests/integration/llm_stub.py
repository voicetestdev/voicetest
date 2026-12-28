"""A scripted OpenAI-compatible chat completions server for deterministic tests."""

import asyncio
from collections.abc import Callable
from collections.abc import Generator
import contextlib
from dataclasses import dataclass
from dataclasses import field
import json
import re
import threading
from typing import Any
import uuid

from aiohttp import web
from aiohttp.test_utils import TestServer


@dataclass
class Reply:
    content: str = ""
    tool_calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)


Script = Callable[[dict[str, Any]], Reply]


def tool_names(request: dict[str, Any]) -> list[str]:
    return [tool["function"]["name"] for tool in request.get("tools") or []]


def system_text(request: dict[str, Any]) -> str:
    parts: list[str] = []
    for message in request.get("messages", []):
        if message.get("role") in ("system", "developer"):
            content = message.get("content")
            if isinstance(content, list):
                parts.extend(str(item.get("text", "")) for item in content)
            else:
                parts.append(str(content or ""))
    return "\n".join(parts)


def user_turns(request: dict[str, Any]) -> int:
    return sum(1 for message in request.get("messages", []) if message.get("role") == "user")


class LLMStub:
    def __init__(self, script: Script):
        self.script = script
        self.requests: list[dict[str, Any]] = []
        self._server: TestServer | None = None

    @property
    def base_url(self) -> str:
        assert self._server is not None
        return str(self._server.make_url("/v1"))

    async def start(self) -> "LLMStub":
        app = web.Application()
        app.router.add_post("/v1/chat/completions", self._complete)
        app.router.add_get("/v1/models", self._models)
        self._server = TestServer(app, host="127.0.0.1")
        await self._server.start_server()
        return self

    async def close(self) -> None:
        if self._server is not None:
            await self._server.close()

    async def _models(self, _request: web.Request) -> web.Response:
        return web.json_response({"object": "list", "data": [{"id": "stub", "object": "model"}]})

    async def _complete(self, request: web.Request) -> web.StreamResponse:
        body = await request.json()
        self.requests.append(body)
        reply = self.script(body)
        completion_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
        calls = [
            {
                "index": index,
                "id": f"call_{uuid.uuid4().hex[:12]}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }
            for index, (name, arguments) in enumerate(reply.tool_calls)
        ]
        finish = "tool_calls" if calls else "stop"
        model = body.get("model", "stub")
        if not body.get("stream"):
            message: dict[str, Any] = {"role": "assistant", "content": reply.content or None}
            if calls:
                message["tool_calls"] = [
                    {key: value for key, value in call.items() if key != "index"} for call in calls
                ]
            return web.json_response(
                {
                    "id": completion_id,
                    "object": "chat.completion",
                    "model": model,
                    "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                }
            )

        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)

        async def send(delta: dict[str, Any], finish_reason: str | None = None) -> None:
            chunk = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "model": model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
            }
            await response.write(f"data: {json.dumps(chunk)}\n\n".encode())

        await send({"role": "assistant", "content": ""})
        for start in range(0, len(reply.content), 4):
            await send({"content": reply.content[start : start + 4]})
        if calls:
            await send({"tool_calls": calls})
        await send({}, finish)
        usage = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "model": model,
            "choices": [],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }
        await response.write(f"data: {json.dumps(usage)}\n\n".encode())
        await response.write(b"data: [DONE]\n\n")
        await response.write_eof()
        return response


_OUTPUT_FIELD = re.compile(r"^\d+\. `(\w+)` \(([^)]*)\)", re.MULTILINE)


def _field_value(name: str, kind: str) -> str:
    kind = kind.strip()
    if name == "reasoning":
        return "Scripted reasoning."
    if name == "transition_to":
        return "none"
    if kind == "bool":
        return "False"
    if kind == "int":
        return "1"
    if kind == "float":
        return "1.0"
    if kind.startswith(("list", "List")):
        return "[]"
    if kind.startswith(("dict", "Dict")):
        return "{}"
    if kind.startswith("Literal["):
        return kind[len("Literal[") :].split(",")[0].strip(" '\"]")
    return "Hello there, how can I help you today?"


def _json_value(name: str, kind: str) -> Any:
    text = _field_value(name, kind)
    if kind.strip() in ("bool", "int", "float") or text in ("[]", "{}"):
        return json.loads(text.lower())
    return text


def dspy_reply(request: dict[str, Any]) -> Reply:
    """Answer a DSPy ChatAdapter prompt by filling every output field it asks for."""
    text = system_text(request)
    outputs = text.split("Your output fields are:", 1)
    declared = outputs[1].split("All interactions", 1)[0] if len(outputs) > 1 else ""
    fields = _OUTPUT_FIELD.findall(declared)
    if not fields:
        return Reply(content="Hello there, how can I help you today?")
    if request.get("response_format"):
        values = {name: _json_value(name, kind) for name, kind in fields}
        return Reply(content=json.dumps(values))
    sections = [f"[[ ## {name} ## ]]\n{_field_value(name, kind)}" for name, kind in fields]
    return Reply(content="\n\n".join([*sections, "[[ ## completed ## ]]"]))


@contextlib.contextmanager
def stub_in_thread(script: Script = dspy_reply) -> Generator[LLMStub, None, None]:
    """Run a stub on its own event loop, for callers on other loops or in subprocesses."""
    loop = asyncio.new_event_loop()
    started = threading.Event()
    stub = LLMStub(script)

    def run() -> None:
        asyncio.set_event_loop(loop)
        loop.run_until_complete(stub.start())
        started.set()
        loop.run_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    started.wait(timeout=10)
    try:
        yield stub
    finally:
        asyncio.run_coroutine_threadsafe(stub.close(), loop).result(timeout=10)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=10)
        loop.close()
