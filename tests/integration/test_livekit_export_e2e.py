"""End-to-end: an exported LiveKit agent handles a real call.

A Retell Conversation Flow agent is exported to LiveKit Python, linked back into
voicetest as a directory, and run as a LiveKit worker against the local service
stack (scripts/services.sh up): the LiveKit dev server, faster-whisper STT and
Kokoro TTS. The worker's model is a scripted OpenAI-compatible stub, so routing
and tool calls are deterministic while audio, the server API and HTTP tools are
real. A caller participant speaks synthesized lines into the room.
"""

import asyncio
from collections.abc import AsyncIterator
import contextlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from types import SimpleNamespace
from typing import Any
import uuid

from aiohttp import web
from aiohttp.test_utils import TestServer
import httpx
from livekit import api
from livekit import rtc
import pytest
from retell.lib.webhook_auth import verify

from tests.integration.livekit_helpers import NUM_CHANNELS
from tests.integration.livekit_helpers import SAMPLE_RATE
from tests.integration.livekit_helpers import capture_pcm_frames
from tests.integration.livekit_helpers import synthesize_pcm
from tests.integration.llm_stub import LLMStub
from tests.integration.llm_stub import Reply
from tests.integration.llm_stub import system_text
from tests.integration.llm_stub import tool_names
from voicetest.exporters.livekit_codegen import export_livekit_code
from voicetest.importers.livekit import LiveKitImporter
from voicetest.importers.retell import RetellImporter
from voicetest.settings import AudioSettings


LIVEKIT_URL = "ws://localhost:7880"
LIVEKIT_HTTP = "http://localhost:7880"
API_KEY = "devkey"
API_SECRET = "secret"
SIGNING_KEY = "e2e-signing-key"

pytestmark = pytest.mark.stack


ORDER_FLOW: dict[str, Any] = {
    "start_node_id": "greeting",
    "global_prompt": "You are the Acme order line.",
    "nodes": [
        {
            "id": "greeting",
            "type": "conversation",
            "instruction": {
                "type": "static_text",
                "text": "Thanks for calling Acme. How can I help?",
            },
            "edges": [
                {
                    "id": "to_lookup",
                    "destination_node_id": "lookup",
                    "transition_condition": {
                        "type": "prompt",
                        "prompt": "The caller asks about an order",
                    },
                }
            ],
        },
        {
            "id": "lookup",
            "type": "function",
            "tool_id": "tool_lookup",
            "tool_type": "local",
            "wait_for_result": True,
            "speak_during_execution": False,
            "else_edge": {
                "id": "to_report",
                "destination_node_id": "report",
                "transition_condition": {"type": "prompt", "prompt": "Else"},
            },
        },
        {
            "id": "report",
            "type": "conversation",
            "instruction": {
                "type": "prompt",
                "text": "Tell the caller their order status is {{order_status}}.",
            },
            "edges": [
                {
                    "id": "to_bye",
                    "destination_node_id": "bye",
                    "transition_condition": {"type": "prompt", "prompt": "The caller is done"},
                }
            ],
        },
        {
            "id": "human",
            "type": "transfer_call",
            "speak_during_execution": True,
            "instruction": {"type": "prompt", "text": "Say you are transferring them."},
            "transfer_destination": {"type": "predefined", "number": "+15550100"},
            "transfer_option": {"type": "cold_transfer"},
            "edge": {
                "id": "transfer_failed",
                "destination_node_id": "bye",
                "transition_condition": {"type": "prompt", "prompt": "Transfer failed"},
            },
            "edges": [],
            "global_node_setting": {"condition": "The caller asks for a person"},
        },
        {
            "id": "bye",
            "type": "end",
            "speak_during_execution": True,
            "instruction": {"type": "prompt", "text": "Say goodbye."},
            "edges": [],
        },
    ],
    "tools": [
        {
            "type": "custom",
            "tool_id": "tool_lookup",
            "name": "lookup_order",
            "description": "Look up the caller's order.",
            "url": "https://example.invalid/orders",
            "method": "POST",
            "response_variables": {"order_status": "status"},
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string"}},
                "required": ["order_id"],
            },
        }
    ],
}


def _text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, list):
        return " ".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return str(content or "")


class CallScript:
    def __init__(self, prefer: str):
        self.prefer = prefer
        self.consumed: set[str] = set()
        self.called: list[str] = []

    def __call__(self, request: dict[str, Any]) -> Reply:
        messages = request.get("messages", [])
        last = messages[-1] if messages else {}
        if "Produce the arguments for the tool" in _text(last):
            return Reply(content=json.dumps({"order_id": "A100"}))
        names = tool_names(request)
        if last.get("role") == "user" and _text(last) not in self.consumed:
            choice = next((n for n in names if n.startswith(self.prefer)), None)
            choice = choice or next((n for n in names if n.startswith("route_to_")), None)
            if choice:
                self.consumed.add(_text(last))
                self.called.append(choice)
                return Reply(tool_calls=[(choice, {})])
        if "order status is shipped" in system_text(request):
            return Reply(content="Your order has shipped.")
        return Reply(content="Okay.")


class ToolServer:
    def __init__(self):
        self.requests: list[tuple[bytes, dict[str, str]]] = []
        self._server: TestServer | None = None

    async def start(self) -> str:
        app = web.Application()
        app.router.add_post("/orders", self._handle)
        self._server = TestServer(app, host="127.0.0.1")
        await self._server.start_server()
        return str(self._server.make_url("/orders"))

    async def _handle(self, request: web.Request) -> web.Response:
        self.requests.append((await request.read(), dict(request.headers)))
        return web.json_response({"status": "shipped"})

    async def close(self) -> None:
        if self._server is not None:
            await self._server.close()


@pytest.fixture
def agent_directory(tmp_path: Path) -> Path:
    graph = RetellImporter().import_agent(ORDER_FLOW)
    (tmp_path / "agent.py").write_text(export_livekit_code(graph))
    return tmp_path


async def _wait(condition, timeout: float, message: str, log: Path | None = None) -> None:
    try:
        async with asyncio.timeout(timeout):
            while not await condition():
                await asyncio.sleep(0.25)
    except TimeoutError:
        details = f"\n{log.read_text()}" if log is not None else ""
        raise AssertionError(f"{message}{details}") from None


async def _speech(text: str) -> bytes:
    for _ in range(60):
        try:
            return await synthesize_pcm(text)
        except httpx.HTTPError:
            await asyncio.sleep(2)
    return await synthesize_pcm(text)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


async def _room_exists(lkapi: api.LiveKitAPI, room: str) -> bool:
    rooms = await lkapi.room.list_rooms(api.ListRoomsRequest(names=[room]))
    return bool(rooms.rooms)


@pytest.fixture
async def call(agent_directory: Path, tmp_path: Path) -> AsyncIterator[Any]:
    tools = ToolServer()
    tool_url = await tools.start()
    audio = AudioSettings()
    agent_name = f"e2e-{uuid.uuid4().hex[:8]}"
    log_path = tmp_path / "worker.log"
    script = CallScript(prefer="route_to_")
    stub = await LLMStub(script).start()
    env = {
        **os.environ,
        "LIVEKIT_URL": LIVEKIT_URL,
        "LIVEKIT_API_KEY": API_KEY,
        "LIVEKIT_API_SECRET": API_SECRET,
        "VOICETEST_AGENT_NAME": agent_name,
        "VOICETEST_WORKER_PORT": str(_free_port()),
        "VOICETEST_LLM_URL": stub.base_url,
        "VOICETEST_LLM_MODEL": "stub",
        "VOICETEST_STT_URL": audio.stt_url,
        "VOICETEST_STT_MODEL": audio.stt_model,
        "VOICETEST_TTS_URL": audio.tts_url,
        "VOICETEST_TTS_MODEL": audio.tts_model,
        "VOICETEST_TTS_VOICE": audio.voice,
        "VOICETEST_TOOL_URL_LOOKUP_ORDER": tool_url,
        "VOICETEST_TOOL_SIGNING_KEY": SIGNING_KEY,
    }
    log = log_path.open("w")
    worker = subprocess.Popen(
        [sys.executable, str(agent_directory / "agent.py"), "start"],
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
        cwd=agent_directory,
    )
    lkapi = api.LiveKitAPI(LIVEKIT_HTTP, API_KEY, API_SECRET)
    caller = rtc.Room()
    room = f"e2e-room-{uuid.uuid4().hex[:8]}"

    async def registered() -> bool:
        if worker.poll() is not None:
            raise AssertionError(f"worker exited:\n{log_path.read_text()}")
        return "registered worker" in log_path.read_text()

    async def say(text: str) -> None:
        source = rtc.AudioSource(SAMPLE_RATE, NUM_CHANNELS)
        track = rtc.LocalAudioTrack.create_audio_track(f"caller-{uuid.uuid4().hex[:4]}", source)
        publication = await caller.local_participant.publish_track(
            track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE)
        )
        await capture_pcm_frames(source, await _speech(text))
        await caller.local_participant.unpublish_track(publication.sid)

    try:
        await _wait(registered, 60, "worker did not register")
        await lkapi.agent_dispatch.create_dispatch(
            api.CreateAgentDispatchRequest(
                agent_name=agent_name,
                room=room,
                metadata=json.dumps({"dynamic_variables": {"caller_name": "Sam"}}),
            )
        )
        token = (
            api.AccessToken(API_KEY, API_SECRET)
            .with_identity("caller")
            .with_grants(api.VideoGrants(room_join=True, room=room))
            .to_jwt()
        )
        await caller.connect(LIVEKIT_URL, token)

        yield SimpleNamespace(
            room=room,
            say=say,
            script=script,
            stub=stub,
            tools=tools,
            lkapi=lkapi,
            log=log_path,
        )
    finally:
        worker.terminate()
        try:
            worker.wait(timeout=10)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.wait()
        log.close()
        with contextlib.suppress(Exception):
            await caller.disconnect()
            if await _room_exists(lkapi, room):
                await lkapi.room.delete_room(api.DeleteRoomRequest(room=room))
        await lkapi.aclose()
        await stub.close()
        await tools.close()


class TestExportedAgentCall:
    def test_linked_directory_imports_the_exported_agent(self, agent_directory):
        graph = LiveKitImporter().import_agent(agent_directory)

        assert graph.entry_node_id == "greeting"
        assert {"greeting", "report", "human", "bye"} <= set(graph.nodes)

    async def test_order_lookup_calls_the_tool_and_hangs_up(self, call):
        await asyncio.sleep(3)
        await call.say("Hi, I want to check on my order.")

        async def looked_up() -> bool:
            return bool(call.tools.requests)

        await _wait(looked_up, 90, "tool never called", call.log)
        body, headers = call.tools.requests[0]
        payload = json.loads(body)
        assert payload["name"] == "lookup_order"
        assert payload["args"]["order_id"] == "A100"
        assert payload["call"]["call_id"] == call.room
        assert bool(verify(body.decode(), SIGNING_KEY, headers["X-Retell-Signature"]))

        async def reported() -> bool:
            return any("order status is shipped" in system_text(r) for r in call.stub.requests)

        await _wait(reported, 60, "status never reached the prompt", call.log)

        await asyncio.sleep(2)
        await call.say("That's all, thanks.")

        async def hung_up() -> bool:
            return not await _room_exists(call.lkapi, call.room)

        await _wait(hung_up, 90, "agent never hung up", call.log)
        assert any(name.startswith("route_to_bye") for name in call.script.called)

    async def test_transfer_without_sip_follows_the_failure_edge(self, call):
        call.script.prefer = "global_human"
        await asyncio.sleep(3)
        await call.say("Can I talk to a person, please?")

        async def hung_up() -> bool:
            return not await _room_exists(call.lkapi, call.room)

        await _wait(hung_up, 90, "agent never hung up", call.log)
        assert call.script.called[0] == "global_human"
        assert not call.tools.requests
