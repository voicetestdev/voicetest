import asyncio
from collections.abc import Callable
import copy
import importlib.util
import json
from pathlib import Path
import sys
from types import ModuleType
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

from aiohttp import web
from aiohttp.test_utils import TestServer
from livekit import rtc
from livekit.agents import AgentSession
from livekit.agents import StopResponse
from livekit.agents import llm
from livekit.agents.llm.tool_context import get_function_info
from livekit.agents.llm.tool_context import get_raw_function_info
from livekit.agents.llm.tool_context import is_raw_function_tool
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS
import pytest
from retell.lib.webhook_auth import verify

from voicetest.engine.equations import evaluate_equation
from voicetest.exporters.livekit_codegen import export_livekit_code
from voicetest.importers.retell import RetellImporter
from voicetest.importers.retell_llm import RetellLLMImporter
from voicetest.models.agent import EquationClause


FIXTURE = Path(__file__).parents[2] / "fixtures" / "retell" / "sample_config_branch_entry.json"
CALL_VARIABLES = {
    "patient_name": "Alex",
    "patient_dob": "1990-01-02",
    "pharmacy_phone": "+15550100",
}


def tool_descriptions_of(tools: Any) -> dict[str, str]:
    descriptions = {}
    for tool in tools:
        if is_raw_function_tool(tool):
            schema = get_raw_function_info(tool).raw_schema
            descriptions[schema["name"]] = schema.get("description", "")
        else:
            info = get_function_info(tool)
            descriptions[info.name] = info.description or ""
    return descriptions


def tool_names_of(tools: Any) -> set[str]:
    return set(tool_descriptions_of(tools))


def current_node_id(session: AgentSession[Any]) -> str:
    agent: Any = session.current_agent
    return agent.node_id


class ScriptedStream(llm.LLMStream):
    async def _run(self) -> None:
        scripted: ScriptedLLM = self._llm  # pyright: ignore[reportAssignmentType]
        items = self._chat_ctx.items
        messages = [item for item in items if item.type == "message"]
        text = (messages[-1].text_content or "") if messages else ""
        tool_names = tool_names_of(self._tools)
        if "Reply with only a JSON object" in text:
            delta = llm.ChoiceDelta(role="assistant", content=json.dumps(scripted.json_reply))
        elif (
            items
            and items[-1].type == "message"
            and messages[-1].role == "user"
            and text.startswith("CALL:")
            and text[5:].split(" ", 1)[0] in tool_names
        ):
            name, _, arguments = text[5:].partition(" ")
            delta = llm.ChoiceDelta(
                role="assistant",
                tool_calls=[
                    llm.FunctionToolCall(
                        name=name, arguments=arguments or "{}", call_id=f"call_{len(items)}"
                    )
                ],
            )
        else:
            delta = llm.ChoiceDelta(role="assistant", content="spoken reply")
        self._event_ch.send_nowait(llm.ChatChunk(id="chunk", delta=delta))


class ScriptedLLM(llm.LLM):
    def __init__(self) -> None:
        super().__init__()
        self.json_reply: dict[str, Any] = {}

    def chat(
        self,
        *,
        chat_ctx: llm.ChatContext,
        tools: list[Any] | None = None,
        conn_options: Any = DEFAULT_API_CONNECT_OPTIONS,
        **kwargs: Any,
    ) -> llm.LLMStream:
        return ScriptedStream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options)


SINGLE_PROMPT: dict[str, Any] = {
    "llm_id": "llm_orders",
    "general_prompt": "Help {{patient_name}} with their order.",
    "general_tools": [
        {
            "type": "custom",
            "name": "lookup_order",
            "description": "Look up an order for {{patient_name}}",
            "url": "",
            "method": "POST",
            "headers": {"X-Store": "{{store}}"},
            "query_params": {"store": "{{store}}"},
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {"type": "string", "description": "Order of {{patient_name}}"},
                    "channel": {"type": "string", "const": "voice"},
                },
            },
            "response_variables": {"order_status": "$.status"},
        },
        {
            "type": "transfer_call",
            "name": "transfer_to_agent",
            "description": "Transfer when the order is {{order_status}}",
            "transfer_destination": {"type": "predefined", "number": "+15550199"},
        },
    ],
}


def load_module(code: str, path: Path):
    path.write_text(code)
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[path.stem] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def generated(tmp_path: Path):
    code = export_livekit_code(RetellImporter().import_agent(FIXTURE))
    module = load_module(code, tmp_path / "generated_branch_entry_agent.py")
    yield module
    del sys.modules[module.__name__]


STATIC_GREETING = {
    "start_node_id": "greeting",
    "nodes": [
        {
            "id": "greeting",
            "type": "conversation",
            "instruction": {
                "type": "static_text",
                "text": "This call is recorded, {{patient_name}}.",
            },
            "edges": [],
        }
    ],
}


@pytest.fixture
def build(tmp_path: Path):
    names: list[str] = []

    def make(code: str) -> ModuleType:
        module = load_module(code, tmp_path / f"generated_agent_{len(names)}.py")
        names.append(module.__name__)
        return module

    yield make
    for name in names:
        del sys.modules[name]


@pytest.fixture
def single_prompt(build):
    return build(export_livekit_code(RetellLLMImporter().import_agent(SINGLE_PROMPT)))


def single_prompt_with(build, **settings: Any) -> ModuleType:
    config = copy.deepcopy(SINGLE_PROMPT)
    config["general_tools"][0].update(settings)
    return build(export_livekit_code(RetellLLMImporter().import_agent(config)))


async def serve(handler: Callable[..., Any], monkeypatch: pytest.MonkeyPatch) -> TestServer:
    app = web.Application()
    app.router.add_route("*", "/orders", handler)
    server = TestServer(app)
    await server.start_server()
    monkeypatch.setenv("VOICETEST_TOOL_URL_LOOKUP_ORDER", str(server.make_url("/orders")))
    return server


@pytest.fixture
def job(generated: ModuleType, monkeypatch: pytest.MonkeyPatch):
    caller = SimpleNamespace(
        identity="sip-caller",
        kind=rtc.ParticipantKind.PARTICIPANT_KIND_SIP,
        attributes={
            "sip.phoneNumber": "+15550123",
            "sip.trunkPhoneNumber": "+15550999",
            "sip.ruleID": "SDR_inbound",
        },
    )
    context = SimpleNamespace(
        room=SimpleNamespace(name="room-1", remote_participants={"sip-caller": caller}),
        api=SimpleNamespace(
            room=SimpleNamespace(delete_room=AsyncMock()),
            sip=SimpleNamespace(transfer_sip_participant=AsyncMock()),
        ),
    )
    monkeypatch.setattr(generated, "get_job_context", lambda: context)
    return context


async def wait_for(condition: Callable[[], bool]) -> None:
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


async def start(module: ModuleType, model: ScriptedLLM, **variables: str) -> AgentSession[Any]:
    state = module.new_call_state({**CALL_VARIABLES, **variables})
    session: AgentSession[Any] = AgentSession(userdata=state, llm=model)
    await session.start(agent=await module.get_entry_agent(session))
    return session


async def call_tool(session: AgentSession[Any], tool_name: str, lands_on: str) -> None:
    await wait_for(lambda: bool(session.history.items))
    session.generate_reply(user_input=f"CALL:{tool_name}")
    await wait_for(lambda: session.userdata.current_node == lands_on)


class TestEntry:
    async def test_branch_entry_picks_else_agent(self, generated, job):
        session = await start(generated, ScriptedLLM())
        assert current_node_id(session) == "ask_dob"
        await session.aclose()

    async def test_branch_entry_evaluates_or_equations(self, generated, job):
        session = await start(generated, ScriptedLLM(), call_type="patient feedback")
        await wait_for(lambda: job.api.room.delete_room.await_count == 1)
        assert current_node_id(session) == "goodbye"
        await session.aclose()

    async def test_every_agent_gets_rendered_global_prompt(self, generated, job):
        session = await start(generated, ScriptedLLM())
        state = session.userdata
        for agent_class in generated.NODE_AGENTS.values():
            instructions = str(agent_class(state).instructions)
            assert instructions.startswith("You are Sam, calling for Example Pharmacy.")
            assert "{{" not in instructions
        assert "Ask Alex for their date of birth." in str(session.current_agent.instructions)
        await session.aclose()


class TestVerification:
    async def test_matching_dob_reaches_fulfillment(self, generated, job):
        model = ScriptedLLM()
        model.json_reply = {"stated_dob": "1990-01-02"}
        session = await start(generated, model)
        await call_tool(session, "route_to_dob_extract", lands_on="fulfillment")
        assert session.userdata.variables["stated_dob"] == "1990-01-02"
        job.api.sip.transfer_sip_participant.assert_not_awaited()
        await session.aclose()

    async def test_wrong_dob_transfers_instead_of_verifying(self, generated, job):
        model = ScriptedLLM()
        model.json_reply = {"stated_dob": "1985-05-05"}
        session = await start(generated, model)
        await call_tool(session, "route_to_dob_extract_2", lands_on="transfer_to_person")
        await wait_for(lambda: job.api.sip.transfer_sip_participant.await_count == 1)
        request = job.api.sip.transfer_sip_participant.await_args.args[0]
        assert request.transfer_to == "tel:+15550100;ext=204"
        assert request.participant_identity == "sip-caller"
        assert request.room_name == "room-1"
        job.api.room.delete_room.assert_not_awaited()
        await session.aclose()

    async def test_failed_transfer_follows_failure_edge_and_hangs_up(self, generated, job):
        job.api.sip.transfer_sip_participant.side_effect = RuntimeError("trunk rejected")
        model = ScriptedLLM()
        model.json_reply = {"stated_dob": None}
        session = await start(generated, model)
        await call_tool(session, "route_to_dob_extract", lands_on="goodbye")
        await wait_for(lambda: job.api.room.delete_room.await_count == 1)
        assert job.api.room.delete_room.await_args.args[0].room == "room-1"
        await session.aclose()


class TestFunctionNode:
    async def test_posts_to_configured_url_and_routes_on_response(
        self, generated, job, monkeypatch
    ):
        received: list[dict[str, Any]] = []

        async def notes(request: web.Request) -> web.Response:
            received.append({"body": await request.json(), "source": request.headers["X-Source"]})
            return web.json_response({"result": {"status": "saved"}})

        app = web.Application()
        app.router.add_post("/notes", notes)
        server = TestServer(app)
        await server.start_server()
        monkeypatch.setenv("VOICETEST_TOOL_URL_TRANSCRIPT_TO_NOTE", str(server.make_url("/notes")))

        model = ScriptedLLM()
        model.json_reply = {"stated_dob": "1990-01-02", "summary": "refill confirmed"}
        session = await start(generated, model)
        await call_tool(session, "route_to_dob_extract", lands_on="fulfillment")
        await call_tool(session, "route_to_post_to_pms", lands_on="goodbye")

        assert received[0]["source"] == "voice"
        body = received[0]["body"]
        assert body["name"] == "transcript-to-note"
        assert body["args"]["summary"] == "refill confirmed"
        call = body["call"]
        assert call["call_id"] == "room-1"
        assert call["call_type"] == "phone_call"
        assert call["direction"] == "inbound"
        assert call["from_number"] == "+15550123"
        assert call["to_number"] == "+15550999"
        assert call["call_status"] == "ongoing"
        assert call["start_timestamp"] > 0
        assert call["retell_llm_dynamic_variables"]["patient_name"] == "Alex"
        assert "stated_dob" not in call["retell_llm_dynamic_variables"]
        assert call["collected_dynamic_variables"]["stated_dob"] == "1990-01-02"
        assert call["transcript_object"][0]["role"] == "agent"
        assert call["transcript"].startswith("Agent: ")
        assert session.userdata.variables["note_status"] == "saved"
        await session.aclose()
        await server.close()

    async def test_tool_failure_takes_else_edge(self, generated, job, monkeypatch):
        monkeypatch.setenv("VOICETEST_TOOL_URL_TRANSCRIPT_TO_NOTE", "http://127.0.0.1:9/notes")
        model = ScriptedLLM()
        model.json_reply = {"stated_dob": "1990-01-02"}
        session = await start(generated, model)
        await call_tool(session, "route_to_dob_extract", lands_on="fulfillment")
        await call_tool(session, "route_to_post_to_pms", lands_on="transfer_to_person")
        await session.aclose()


class TestGlobalNodes:
    async def test_global_node_reachable_and_goes_back(self, generated, job):
        session = await start(generated, ScriptedLLM())
        await call_tool(session, "global_end_check", lands_on="end_check")
        assert session.userdata.origin_stack == ["ask_dob"]
        await call_tool(session, "go_back", lands_on="ask_dob")
        assert session.userdata.origin_stack == []
        await session.aclose()

    async def test_global_node_does_not_offer_itself(self, generated, job):
        session = await start(generated, ScriptedLLM())
        agent = generated.NODE_AGENTS["end_check"](session.userdata)
        assert tool_names_of(agent.tools) == {"route_to_goodbye", "go_back"}
        await session.aclose()


class TestEquationParity:
    @pytest.mark.parametrize(
        "operator",
        ["==", "!=", ">", ">=", "<", "<=", "contains", "not_contains", "exists", "not_exist"],
    )
    @pytest.mark.parametrize(
        ("left", "right"),
        [
            ("count", "3"),
            ("count", "limit"),
            ("count", "{{limit}}"),
            ("name", "Al"),
            ("missing", "3"),
            ("name", "other"),
            ("name", "{{other}}"),
            ("name", "{{unset}}"),
        ],
    )
    def test_matches_mirrors_evaluate_equation(self, generated, operator, left, right):
        variables = {"count": 5, "limit": "5", "name": "Alex", "other": "Alex"}
        expected = evaluate_equation(
            EquationClause(left=left, operator=operator, right=right), variables
        )
        assert generated.matches(left, operator, right, variables) is expected


class TestConversationTools:
    async def test_flow_tools_are_not_offered_to_conversation_nodes(self, generated, job):
        session = await start(generated, ScriptedLLM())
        assert "transcript-to-note" not in tool_names_of(session.current_agent.tools)
        await session.aclose()

    async def test_model_calls_tool_and_variables_refresh(self, single_prompt, job, monkeypatch):
        received: list[dict[str, Any]] = []

        async def lookup(request: web.Request) -> web.Response:
            received.append(
                {
                    "body": await request.json(),
                    "query": dict(request.query),
                    "store": request.headers["X-Store"],
                }
            )
            return web.json_response({"status": "shipped"})

        app = web.Application()
        app.router.add_post("/orders", lookup)
        server = TestServer(app)
        await server.start_server()
        monkeypatch.setenv("VOICETEST_TOOL_URL_LOOKUP_ORDER", str(server.make_url("/orders")))

        session = await start(single_prompt, ScriptedLLM(), store="north", order_status="pending")
        await wait_for(lambda: bool(session.history.items))
        descriptions = tool_descriptions_of(session.current_agent.tools)
        assert descriptions["lookup_order"] == "Look up an order for Alex"
        assert descriptions["route_to_transfer_to_agent"] == "Transfer when the order is pending"
        assert "Help Alex with their order." in str(session.current_agent.instructions)

        session.generate_reply(user_input='CALL:lookup_order {"order_id": "A1"}')
        await wait_for(lambda: session.userdata.variables.get("order_status") == "shipped")
        await wait_for(
            lambda: (
                tool_descriptions_of(session.current_agent.tools)["route_to_transfer_to_agent"]
                == "Transfer when the order is shipped"
            )
        )
        context = session.current_agent.chat_ctx.items
        outputs = [item for item in context if item.type == "function_call_output"]
        assert '"status": "shipped"' in outputs[0].output

        assert received[0]["body"]["args"] == {"order_id": "A1", "channel": "voice"}
        assert received[0]["query"] == {"store": "north"}
        assert received[0]["store"] == "north"
        await session.aclose()
        await server.close()


class TestToolRequests:
    async def test_signature_verifies_with_retell_sdk(self, build, job, monkeypatch):
        verified: list[bool] = []

        async def lookup(request: web.Request) -> web.Response:
            body = await request.text()
            signature = request.headers["X-Retell-Signature"]
            verified.append(bool(verify(body, "key_test", signature)))
            verified.append(bool(verify(body + " ", "key_test", signature)))
            return web.json_response({"status": "shipped"})

        server = await serve(lookup, monkeypatch)
        monkeypatch.setenv("VOICETEST_TOOL_SIGNING_KEY", "key_test")
        session = await start(single_prompt_with(build), ScriptedLLM())
        await wait_for(lambda: bool(session.history.items))
        session.generate_reply(user_input='CALL:lookup_order {"order_id": "A1"}')
        await wait_for(lambda: len(verified) == 2)
        assert verified == [True, False]
        await session.aclose()
        await server.close()

    async def test_unsigned_without_key(self, build, job, monkeypatch):
        headers: list[dict[str, str]] = []

        async def lookup(request: web.Request) -> web.Response:
            headers.append(dict(request.headers))
            return web.json_response({"status": "shipped"})

        server = await serve(lookup, monkeypatch)
        session = await start(single_prompt_with(build), ScriptedLLM())
        await wait_for(lambda: bool(session.history.items))
        session.generate_reply(user_input='CALL:lookup_order {"order_id": "A1"}')
        await wait_for(lambda: bool(headers))
        assert "X-Retell-Signature" not in headers[0]
        await session.aclose()
        await server.close()

    async def test_retries_then_records_success(self, build, job, monkeypatch):
        attempts: list[int] = []

        async def lookup(request: web.Request) -> web.Response:
            attempts.append(1)
            if len(attempts) < 3:
                return web.Response(status=503)
            return web.json_response({"status": "shipped"})

        server = await serve(lookup, monkeypatch)
        module = single_prompt_with(build, max_retry=2, execution_status_variable="lookup_result")
        monkeypatch.setattr(module.random, "uniform", lambda low, high: 0.01)
        session = await start(module, ScriptedLLM())
        await wait_for(lambda: bool(session.history.items))
        session.generate_reply(user_input='CALL:lookup_order {"order_id": "A1"}')
        await wait_for(lambda: "lookup_result" in session.userdata.variables)
        assert session.userdata.variables["lookup_result"] == "success"
        assert session.userdata.variables["order_status"] == "shipped"
        assert len(attempts) == 3
        await session.aclose()
        await server.close()

    async def test_exhausted_retries_record_failure(self, build, job, monkeypatch):
        attempts: list[int] = []

        async def lookup(request: web.Request) -> web.Response:
            attempts.append(1)
            return web.Response(status=500)

        server = await serve(lookup, monkeypatch)
        module = single_prompt_with(build, max_retry=1, execution_status_variable="lookup_result")
        monkeypatch.setattr(module.random, "uniform", lambda low, high: 0.01)
        session = await start(module, ScriptedLLM())
        await wait_for(lambda: bool(session.history.items))
        session.generate_reply(user_input='CALL:lookup_order {"order_id": "A1"}')
        await wait_for(lambda: "lookup_result" in session.userdata.variables)
        assert session.userdata.variables["lookup_result"] == "failure"
        assert len(attempts) == 2
        await session.aclose()
        await server.close()

    async def test_get_sends_no_body_and_signs_empty_string(self, build, job, monkeypatch):
        received: list[tuple[str, bool]] = []

        async def lookup(request: web.Request) -> web.Response:
            body = await request.text()
            received.append(
                (body, bool(verify("", "key_test", request.headers["X-Retell-Signature"])))
            )
            return web.json_response({"status": "shipped"})

        server = await serve(lookup, monkeypatch)
        monkeypatch.setenv("VOICETEST_TOOL_SIGNING_KEY", "key_test")
        session = await start(single_prompt_with(build, method="GET"), ScriptedLLM())
        await wait_for(lambda: bool(session.history.items))
        session.generate_reply(user_input='CALL:lookup_order {"order_id": "A1"}')
        await wait_for(lambda: bool(received))
        assert received == [("", True)]
        await session.aclose()
        await server.close()


class TestStaticText:
    async def test_static_sentence_is_said_verbatim(self, build, job):
        module = build(export_livekit_code(RetellImporter().import_agent(STATIC_GREETING)))
        session = await start(module, ScriptedLLM())
        await wait_for(lambda: bool(session.history.items))
        message = session.history.items[0]
        assert isinstance(message, llm.ChatMessage)
        assert message.text_content == "This call is recorded, Alex."
        assert "This call is recorded" not in str(session.current_agent.instructions)
        await session.aclose()


EQUATION_GLOBAL = {
    "start_node_id": "main",
    "nodes": [
        {
            "id": "main",
            "type": "conversation",
            "instruction": {"type": "prompt", "text": "Help the caller."},
            "edges": [],
        },
        {
            "id": "verify",
            "type": "conversation",
            "instruction": {"type": "prompt", "text": "Verify the caller."},
            "edges": [],
            "global_node_setting": {
                "condition": {
                    "type": "equation",
                    "equations": [{"left": "{{verified}}", "operator": "==", "right": "false"}],
                    "operator": "&&",
                },
                "go_back_conditions": [
                    {
                        "id": "back",
                        "transition_condition": {
                            "type": "equation",
                            "equations": [
                                {"left": "{{verified}}", "operator": "==", "right": "true"}
                            ],
                            "operator": "&&",
                        },
                    }
                ],
            },
        },
    ],
}


async def user_turn(session: AgentSession[Any], text: str) -> None:
    agent = session.current_agent
    message = llm.ChatMessage(role="user", content=[text])
    with pytest.raises(StopResponse):
        await agent.on_user_turn_completed(agent.chat_ctx.copy(), message)


class TestEquationGlobalNodes:
    async def test_equation_global_enters_and_goes_back_without_tools(self, build, job):
        module = build(export_livekit_code(RetellImporter().import_agent(EQUATION_GLOBAL)))
        session = await start(module, ScriptedLLM(), verified="false")
        await wait_for(lambda: session.userdata.current_node == "main")
        assert "global_verify" not in tool_names_of(session.current_agent.tools)

        await user_turn(session, "Hi")
        await wait_for(lambda: session.userdata.current_node == "verify")
        assert session.userdata.origin_stack == ["main"]

        session.userdata.variables["verified"] = "true"
        await user_turn(session, "It is March third.")
        await wait_for(lambda: session.userdata.current_node == "main")
        await session.aclose()

    @pytest.mark.parametrize(("cool_down", "expected"), [(None, "verify"), (2, "main")])
    async def test_cool_down_blocks_reentering_a_global_node(self, build, job, cool_down, expected):
        flow: dict[str, Any] = copy.deepcopy(EQUATION_GLOBAL)
        flow["nodes"][1]["global_node_setting"]["cool_down"] = cool_down
        module = build(export_livekit_code(RetellImporter().import_agent(flow)))
        session = await start(module, ScriptedLLM(), verified="false")
        await wait_for(lambda: session.userdata.current_node == "main")
        await user_turn(session, "Hi")
        await wait_for(lambda: session.userdata.current_node == "verify")
        session.userdata.variables["verified"] = "true"
        await user_turn(session, "It is March third.")
        await wait_for(lambda: session.userdata.current_node == "main")

        session.userdata.variables["verified"] = "false"
        agent = session.current_agent
        message = llm.ChatMessage(role="user", content=["Check again."])
        handed_off = False
        try:
            await agent.on_user_turn_completed(agent.chat_ctx.copy(), message)
        except StopResponse:
            handed_off = True
        assert handed_off is (expected == "verify")
        await wait_for(lambda: session.userdata.current_node == expected)
        await session.aclose()
