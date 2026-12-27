"""LiveKit code generation exporter."""

from pprint import pformat
import re
from typing import Any
from typing import cast

from voicetest.exporters.base import ExporterInfo
from voicetest.importers.retell import UNSUPPORTED_NODE_KEY
from voicetest.models.agent import AgentGraph
from voicetest.models.agent import AgentNode
from voicetest.models.agent import NodeType
from voicetest.models.agent import ToolDefinition
from voicetest.models.agent import Transition
from voicetest.models.agent import TransitionCondition


_PASS_THROUGH_TYPES = {NodeType.LOGIC, NodeType.EXTRACT, NodeType.FUNCTION}
_UNCALLED_TOOL_TYPES = {"end_call", "transfer_call", "function_tool"}
_FLOW_DEFINED_TOOL_SOURCES = {"retell"}

_HEADER = '''"""Generated LiveKit agents from voicetest.

Usage:

    python agent.py dev      # run as a LiveKit worker (start, for production)

or, from your own worker:

    session = AgentSession(userdata=new_call_state(dynamic_variables), ...)
    await session.start(agent=await get_entry_agent(session), room=ctx.room)

Run as a worker, it reads LIVEKIT_URL, LIVEKIT_API_KEY and LIVEKIT_API_SECRET, takes
dynamic variables from the job metadata ({"dynamic_variables": {...}}), and uses
OpenAI-compatible endpoints set by VOICETEST_{LLM,STT,TTS}_{URL,MODEL,API_KEY} and
VOICETEST_TTS_VOICE. Set VOICETEST_AGENT_NAME to require explicit dispatch, and
VOICETEST_WORKER_PORT to move the worker's health-check port from 8081.

Per-call values live in session.userdata.variables and are rendered into every
agent's instructions. CONVERSION_WARNINGS lists source settings this file does
not reproduce; AGENT_CONFIG carries them so the hosting worker can apply them.
"""

import asyncio
from dataclasses import dataclass
from dataclasses import field
import json
import logging
import hashlib
import hmac
import os
import random
import re
import time
from typing import Any

import aiohttp
from livekit import api
from livekit import rtc
from livekit.agents import Agent
from livekit.agents import AgentSession
from livekit.agents import JobContext
from livekit.agents import RunContext
from livekit.agents import StopResponse
from livekit.agents import function_tool
from livekit.agents import WorkerOptions
from livekit.agents import cli
from livekit.agents import get_job_context
from livekit.agents.llm import find_function_tools
from livekit.agents.llm.tool_context import get_function_info


logger = logging.getLogger("voicetest.livekit")
'''

_RUNTIME = """
_VARIABLE = re.compile(r"\\{\\{\\s*(\\w+)\\s*\\}\\}")
_background_tasks: set[asyncio.Task[Any]] = set()


@dataclass
class CallState:
    variables: dict[str, Any] = field(default_factory=dict)
    config: dict[str, Any] = field(default_factory=dict)
    initial_variables: dict[str, Any] = field(default_factory=dict)
    collected_variables: dict[str, Any] = field(default_factory=dict)
    start_timestamp: int = 0
    origin_stack: list[str] = field(default_factory=list)
    current_node: str = ""
    visited: list[str] = field(default_factory=list)
    started: bool = False
    session: AgentSession | None = None

    def history(self):
        return self.session.history if self.session is not None else None


def new_call_state(
    dynamic_variables: dict[str, Any] | None = None,
    agent_override: dict[str, Any] | None = None,
) -> CallState:
    variables = {**DEFAULT_DYNAMIC_VARIABLES, **(dynamic_variables or {})}
    return CallState(
        variables=variables,
        config={**AGENT_CONFIG, **(agent_override or {})},
        initial_variables=dict(variables),
    )


def collect(state: CallState, name: str, value: Any) -> None:
    state.variables[name] = value
    state.collected_variables[name] = value


def render(text: str, variables: dict[str, Any]) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        return str(variables[name]) if name in variables else match.group(0)

    return _VARIABLE.sub(replace, text)


def compose_instructions(prompt: str, state: CallState, static: bool = False) -> str:
    parts = [part for part in (GENERAL_PROMPT, "" if static else prompt) if part]
    return render("\\n\\n".join(parts), state.variables)


def matches(left: str, operator: str, right: str, variables: dict[str, Any]) -> bool:
    if operator == "exists":
        return left in variables
    if operator == "not_exist":
        return left not in variables
    if left not in variables:
        return False
    actual = str(variables[left])
    reference = _VARIABLE.fullmatch(right.strip())
    if reference:
        if reference.group(1) not in variables:
            return operator in ("!=", "not_contains")
        expected = str(variables[reference.group(1)])
    else:
        expected = str(variables[right]) if right in variables else right
    if operator == "==":
        return actual == expected
    if operator == "!=":
        return actual != expected
    if operator == "contains":
        return expected in actual
    if operator == "not_contains":
        return expected not in actual
    if operator in (">", ">=", "<", "<="):
        try:
            left_number = float(actual)
            right_number = float(expected)
        except (ValueError, TypeError):
            return False
        if operator == ">":
            return left_number > right_number
        if operator == ">=":
            return left_number >= right_number
        if operator == "<":
            return left_number < right_number
        return left_number <= right_number
    return False


def cooling(state: CallState) -> set[str]:
    latest = len(state.visited) - 1
    result: set[str] = set()
    for node_id, cool_down in COOL_DOWN.items():
        if node_id in state.visited:
            entered = latest - state.visited[::-1].index(node_id)
            if latest - entered < cool_down:
                result.add(node_id)
    return result


def global_tools(node_id: str, state: CallState) -> list[Any]:
    skipped = cooling(state)
    return [
        tool
        for target, tool in GLOBAL_TOOLS.items()
        if target != node_id and target not in skipped
    ]


def _render_schema(schema: Any, variables: dict[str, Any]) -> Any:
    if isinstance(schema, dict):
        return {
            key: render(value, variables)
            if key == "description" and isinstance(value, str)
            else _render_schema(value, variables)
            for key, value in schema.items()
        }
    if isinstance(schema, list):
        return [_render_schema(item, variables) for item in schema]
    return schema


def _rendered(tool: Any, variables: dict[str, Any]) -> Any:
    info = get_function_info(tool)
    template = info.description or ""
    description = render(template, variables)
    if description == template:
        return tool

    async def call(ctx: RunContext):
        return await tool(ctx)

    return function_tool(call, name=info.name, description=description)


def _constants(parameters: dict[str, Any]) -> dict[str, Any]:
    return {
        name: spec["const"]
        for name, spec in (parameters.get("properties") or {}).items()
        if isinstance(spec, dict) and "const" in spec
    }


def custom_tool(tool_id: str, variables: dict[str, Any]) -> Any:
    tool = TOOLS[tool_id]
    parameters = tool["parameters"] or {"type": "object", "properties": {}}

    async def call(raw_arguments: dict[str, Any], ctx: RunContext):
        arguments = {**raw_arguments, **_constants(parameters)}
        result = await _request_tool(ctx.session, tool, arguments)
        if tool["response_variables"] or tool["status_variable"]:
            await refresh(ctx.session.current_agent)
        return result

    return function_tool(
        call,
        raw_schema={
            "name": tool["name"],
            "description": render(tool["description"], variables),
            "parameters": _render_schema(parameters, variables),
        },
    )


def node_tools(node_id: str, state: CallState) -> list[Any]:
    return [_rendered(tool, state.variables) for tool in global_tools(node_id, state)] + [
        custom_tool(tool_id, state.variables) for tool_id in NODE_TOOLS.get(node_id, ())
    ]


async def refresh(agent: Any) -> None:
    if not isinstance(agent, Agent) or not hasattr(agent, "prompt"):
        return
    state = agent.session.userdata
    await agent.update_instructions(
        compose_instructions(agent.prompt, state, getattr(agent, "static", False))
    )
    await agent.update_tools(
        [
            _rendered(getattr(agent, tool.__name__), state.variables)
            for tool in find_function_tools(type(agent))
        ]
        + node_tools(agent.node_id, state)
    )


def enter_node(agent: Agent) -> Any:
    state = agent.session.userdata
    state.current_node = agent.node_id
    state.visited.append(agent.node_id)
    first_turn = not state.started
    state.started = True
    if first_turn and START_SPEAKER == "user":
        return None
    if getattr(agent, "static", False):
        text = render(agent.prompt, state.variables)
        try:
            return agent.session.say(text)
        except RuntimeError:
            logger.warning("no TTS model to say static text; asking the LLM to say it verbatim")
            return agent.session.generate_reply(
                instructions=f"Say exactly the following text and nothing else: {text}"
            )
    return agent.session.generate_reply()


async def speak(agent: Agent) -> None:
    speech = enter_node(agent)
    if speech is not None:
        await speech


def hand_off(session: AgentSession, agent: Agent | None) -> None:
    if agent is not None:
        session.update_agent(agent)


async def hand_off_on_user_turn(
    session: AgentSession, agent: Agent | None, turn_ctx: Any, new_message: Any
) -> None:
    if agent is None:
        return
    turn_ctx.items.append(new_message)
    await agent.update_chat_ctx(turn_ctx)
    session.update_agent(agent)
    raise StopResponse()


async def return_to_origin(session: AgentSession) -> Agent | None:
    state = session.userdata
    while state.origin_stack:
        agent_class = NODE_AGENTS.get(state.origin_stack.pop())
        if agent_class is not None:
            return agent_class(state)
    return None


async def _llm_json(session: AgentSession, instruction: str) -> dict[str, Any]:
    model = session.llm
    if model is None or not hasattr(model, "chat"):
        logger.warning("no text LLM on the session; skipping: %s", instruction[:80])
        return {}
    chat_ctx = session.history.copy()
    chat_ctx.add_message(role="user", content=instruction)
    text = ""
    async with model.chat(chat_ctx=chat_ctx) as stream:
        async for chunk in stream:
            if chunk.delta and chunk.delta.content:
                text += chunk.delta.content
    found = re.search(r"\\{.*\\}", text, re.DOTALL)
    try:
        parsed = json.loads(found.group(0)) if found else {}
    except json.JSONDecodeError:
        parsed = {}
    return parsed if isinstance(parsed, dict) else {}


async def extract_variables(session: AgentSession, specs: list[dict[str, Any]]) -> None:
    state = session.userdata
    lines = []
    for spec in specs:
        choices = f", one of {spec['choices']}" if spec.get("choices") else ""
        description = render(spec["description"], state.variables)
        lines.append(f"- {spec['name']} ({spec['type']}{choices}): {description}")
    result = await _llm_json(
        session,
        "Extract the following variables from the conversation so far. Reply with only a "
        "JSON object keyed by variable name. Use null for any value that is not known.\\n"
        + "\\n".join(lines),
    )
    for spec in specs:
        value = result.get(spec["name"])
        if value is None:
            continue
        if isinstance(value, bool):
            value = "true" if value else "false"
        collect(state, spec["name"], str(value))


def _room_name() -> str:
    try:
        return get_job_context().room.name
    except RuntimeError:
        return ""


def _transcript_object(session: AgentSession) -> list[dict[str, str]]:
    return [
        {
            "role": "agent" if item.role == "assistant" else "user",
            "content": item.text_content or "",
        }
        for item in session.history.items
        if getattr(item, "type", "") == "message" and item.role in ("user", "assistant")
    ]


def _sip_attributes() -> dict[str, str] | None:
    try:
        participants = get_job_context().room.remote_participants.values()
    except RuntimeError:
        return None
    for participant in participants:
        if participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP:
            return dict(participant.attributes or {})
    return None


def call_object(session: AgentSession) -> dict[str, Any]:
    state = session.userdata
    utterances = _transcript_object(session)
    speakers = {"agent": "Agent", "user": "User"}
    call: dict[str, Any] = {
        "call_id": _room_name(),
        "call_type": "web_call",
        "call_status": "ongoing",
        "start_timestamp": state.start_timestamp,
        "transcript": "\\n".join(
            f"{speakers[entry['role']]}: {entry['content']}" for entry in utterances
        ),
        "transcript_object": utterances,
        "retell_llm_dynamic_variables": state.initial_variables,
        "collected_dynamic_variables": state.collected_variables,
    }
    for key in ("agent_id", "agent_version", "metadata"):
        if state.config.get(key) is not None:
            call[key] = state.config[key]
    attributes = _sip_attributes()
    if attributes is not None:
        inbound = bool(attributes.get("sip.ruleID"))
        caller = attributes.get("sip.phoneNumber", "")
        trunk = attributes.get("sip.trunkPhoneNumber", "")
        call.update(
            call_type="phone_call",
            direction="inbound" if inbound else "outbound",
            from_number=caller if inbound else trunk,
            to_number=trunk if inbound else caller,
        )
    return call


def sign(body: str, key: str) -> str:
    timestamp = str(int(time.time() * 1000))
    digest = hmac.new(key.encode(), (body + timestamp).encode(), hashlib.sha256).hexdigest()
    return f"v={timestamp},d={digest}"


def _lookup(payload: Any, path: str) -> Any:
    for key in path.removeprefix("$.").split("."):
        if isinstance(payload, dict):
            payload = payload.get(key)
        elif isinstance(payload, list) and key.isdigit() and int(key) < len(payload):
            payload = payload[int(key)]
        else:
            return None
    return payload


async def _send(
    tool: dict[str, Any], method: str, url: str, headers: dict[str, str], params: dict[str, str],
    body: str | None,
) -> str:
    timeout = aiohttp.ClientTimeout(total=tool["timeout_ms"] / 1000)
    for attempt in range(tool["max_retry"] + 1):
        if attempt:
            await asyncio.sleep(min(0.5 * 2**attempt, 8.0) * random.uniform(0.5, 1.5))
        try:
            async with aiohttp.ClientSession(timeout=timeout) as http:
                async with http.request(
                    method, url, headers=headers, params=params or None, data=body
                ) as response:
                    response.raise_for_status()
                    return await response.text()
        except Exception:
            logger.exception("tool %s failed (attempt %d)", tool["name"], attempt + 1)
    raise RuntimeError(f"tool {tool['name']} failed")


async def _request_tool(session: AgentSession, tool: dict[str, Any], args: dict[str, Any]) -> str:
    state = session.userdata
    url = os.environ.get(tool["url_env"]) or tool["url"]
    status = tool["status_variable"]
    if not url:
        logger.error("tool %s has no URL; set %s", tool["name"], tool["url_env"])
        if status:
            collect(state, status, "failure")
        return "The tool is not configured."
    variables = state.variables
    headers = {key: render(str(value), variables) for key, value in tool["headers"].items()}
    params = {key: render(str(value), variables) for key, value in tool["query_params"].items()}
    method = tool["method"]
    body = None
    if method not in ("GET", "DELETE"):
        payload: dict[str, Any] = args
        if not tool["args_at_root"]:
            payload = {"name": tool["name"], "args": args, "call": call_object(session)}
        body = json.dumps(payload)
        headers.setdefault("Content-Type", "application/json")
    signing_key = os.environ.get("VOICETEST_TOOL_SIGNING_KEY")
    if signing_key:
        headers["X-Retell-Signature"] = sign(body or "", signing_key)
    try:
        text = await _send(tool, method, render(url, variables), headers, params, body)
    except RuntimeError:
        if status:
            collect(state, status, "failure")
        return "The tool call failed."
    if status:
        collect(state, status, "success")
    try:
        result = json.loads(text)
    except json.JSONDecodeError:
        result = text
    for name, path in tool["response_variables"].items():
        value = _lookup(result, path)
        if value is not None:
            collect(state, name, str(value))
    return text[:TOOL_RESULT_LIMIT]


async def call_tool(session: AgentSession, tool_id: str, wait_for_result: bool) -> None:
    tool = TOOLS[tool_id]
    args: dict[str, Any] = {}
    if tool["parameters"].get("properties"):
        args = await _llm_json(
            session,
            f"Produce the arguments for the tool {tool['name']} ({tool['description']}) from "
            "the conversation so far. Reply with only a JSON object matching this JSON schema:\\n"
            + json.dumps(tool["parameters"]),
        )
    args = {**args, **_constants(tool["parameters"])}
    if wait_for_result:
        await _request_tool(session, tool, args)
        return
    task = asyncio.create_task(_request_tool(session, tool, args))
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def hang_up() -> None:
    try:
        job = get_job_context()
    except RuntimeError:
        logger.warning("no job context; cannot hang up")
        return
    await job.api.room.delete_room(api.DeleteRoomRequest(room=job.room.name))


async def transfer_call(session: AgentSession, destination: str) -> bool:
    target = render(destination, session.userdata.variables)
    if not target:
        logger.error("transfer has no destination")
        return False
    if not target.startswith(("tel:", "sip:")):
        target = f"tel:{target}"
    try:
        job = get_job_context()
    except RuntimeError:
        logger.warning("no job context; cannot transfer")
        return False
    identity = next(
        (
            participant.identity
            for participant in job.room.remote_participants.values()
            if participant.kind == rtc.ParticipantKind.PARTICIPANT_KIND_SIP
        ),
        None,
    )
    if identity is None:
        logger.error("no SIP participant to transfer")
        return False
    try:
        await job.api.sip.transfer_sip_participant(
            api.TransferSIPParticipantRequest(
                room_name=job.room.name,
                participant_identity=identity,
                transfer_to=target,
            )
        )
    except Exception:
        logger.exception("transfer to %s failed", target)
        return False
    return True
"""


class LiveKitExporter:
    """Exports AgentGraph to LiveKit Python agent code."""

    format_id = "livekit"

    def get_info(self) -> ExporterInfo:
        return ExporterInfo(
            format_id=self.format_id,
            name="LiveKit",
            description="Python agent code for LiveKit voice platform",
            ext="py",
        )

    def export(self, graph: AgentGraph) -> str:
        return export_livekit_code(graph)


def export_livekit_code(graph: AgentGraph) -> str:
    return _Generator(graph).generate()


def _literal(text: str) -> str:
    if "\n" not in text:
        return repr(text)
    escaped = text.replace("\\", "\\\\").replace('"""', '\\"\\"\\"')
    if escaped.endswith('"'):
        escaped = escaped[:-1] + '\\"'
    return f'"""{escaped}"""'


def _docstring(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"""', '\\"\\"\\"')
    if escaped.endswith('"'):
        escaped = escaped[:-1] + '\\"'
    return f'"""{escaped}"""'


def _url_env(tool: ToolDefinition) -> str:
    return "VOICETEST_TOOL_URL_" + re.sub(r"\W", "_", tool.name).upper()


def _constant(name: str, value: Any) -> list[str]:
    return [f"{name} = {pformat(value, width=96, sort_dicts=False)}", ""]


def _condition_expr(condition: TransitionCondition) -> str:
    if not condition.equations:
        return "False"
    joiner = " or " if condition.logical_operator == "or" else " and "
    return joiner.join(
        f"matches({eq.left!r}, {eq.operator!r}, {eq.right!r}, variables)"
        for eq in condition.equations
    )


_WORKER = """

def _endpoint(kind: str, model: str) -> dict[str, Any]:
    base_url = os.environ.get(f"VOICETEST_{kind}_URL")
    settings: dict[str, Any] = {"model": os.environ.get(f"VOICETEST_{kind}_MODEL") or model}
    if base_url:
        settings["base_url"] = base_url
        settings["api_key"] = os.environ.get(f"VOICETEST_{kind}_API_KEY") or "not-needed"
    return settings


def build_session(
    dynamic_variables: dict[str, Any] | None = None,
    agent_override: dict[str, Any] | None = None,
) -> AgentSession:
    from livekit.plugins import openai
    from livekit.plugins import silero

    return AgentSession(
        userdata=new_call_state(dynamic_variables, agent_override),
        llm=openai.LLM(**_endpoint("LLM", "gpt-4o-mini")),
        stt=openai.STT(**_endpoint("STT", "whisper-1")),
        tts=openai.TTS(
            voice=os.environ.get("VOICETEST_TTS_VOICE") or "alloy",
            **_endpoint("TTS", "tts-1"),
        ),
        vad=silero.VAD.load(),
    )


async def entrypoint(ctx: JobContext) -> None:
    metadata = json.loads(ctx.job.metadata or "{}")
    await ctx.connect()
    session = build_session(metadata.get("dynamic_variables"), metadata.get("agent_override"))
    await session.start(agent=await get_entry_agent(session), room=ctx.room)


if __name__ == "__main__":
    cli.run_app(
        WorkerOptions(
            entrypoint_fnc=entrypoint,
            agent_name=os.environ.get("VOICETEST_AGENT_NAME", ""),
            port=int(os.environ.get("VOICETEST_WORKER_PORT") or 8081),
        )
    )
"""


class _Generator:
    def __init__(self, graph: AgentGraph) -> None:
        self.graph = graph
        self.warnings: list[str] = []
        self.idents = self._assign_idents()
        self.tools = self._collect_tools()
        self.node_tools = self._collect_node_tools()

    def generate(self) -> str:
        body: list[str] = []
        for node in self.graph.nodes.values():
            unsupported = node.metadata.get(UNSUPPORTED_NODE_KEY)
            if isinstance(unsupported, dict):
                retell_type = cast(dict[str, Any], unsupported).get("type")
                self.warnings.append(
                    f"node {node.id}: Retell {retell_type} nodes are not supported; "
                    "the node is passed through without doing anything"
                )
        for node in self.graph.nodes.values():
            setting = node.global_node_setting
            if setting is None:
                continue
            if setting.go_back_conditions and self._is_pass_through(node.id):
                self.warnings.append(
                    f"global node {node.id} has go-back conditions but is not a conversation "
                    "node; the conversation does not return to the originating node"
                )
            if setting.condition.strip():
                body.extend(self._global_tool(node))
        body.extend(self._global_tool_registry())
        for node in self.graph.nodes.values():
            if node.node_type in _PASS_THROUGH_TYPES:
                body.extend(self._enter_function(node))
            else:
                body.extend(self._agent_class(node))
        body.extend(self._agent_registry())
        body.extend(self._entry_point())
        body.append(_WORKER)

        lines = [_HEADER, ""]
        lines.extend(self._constants())
        lines.append(_RUNTIME)
        lines.extend(body)
        return "\n".join(lines).rstrip("\n") + "\n"

    def _assign_idents(self) -> dict[str, str]:
        idents: dict[str, str] = {}
        used: set[str] = set()
        for node_id in self.graph.nodes:
            base = re.sub(r"\W", "_", node_id) or "node"
            ident = base
            suffix = 2
            while ident in used:
                ident = f"{base}_{suffix}"
                suffix += 1
            used.add(ident)
            idents[node_id] = ident
        return idents

    def _collect_tools(self) -> dict[str, ToolDefinition]:
        tools: dict[str, ToolDefinition] = {}
        for node in self.graph.nodes.values():
            for tool in node.tools:
                tools.setdefault(tool.tool_id or tool.name, tool)
        return tools

    def _collect_node_tools(self) -> dict[str, list[str]]:
        node_tools: dict[str, list[str]] = {}
        if self.graph.source_type in _FLOW_DEFINED_TOOL_SOURCES:
            return node_tools
        for node in self.graph.nodes.values():
            if node.node_type in _PASS_THROUGH_TYPES or node.is_end_node():
                continue
            if node.is_transfer_node():
                continue
            tool_ids: list[str] = []
            for tool in node.tools:
                if tool.type in _UNCALLED_TOOL_TYPES:
                    continue
                if not tool.url:
                    self.warnings.append(
                        f"node {node.id}: tool {tool.name} has no URL; set {_url_env(tool)}"
                    )
                tool_ids.append(tool.tool_id or tool.name)
            if tool_ids:
                node_tools[node.id] = tool_ids
        return node_tools

    def _is_pass_through(self, node_id: str) -> bool:
        return self.graph.nodes[node_id].node_type in _PASS_THROUGH_TYPES

    def _target(self, node_id: str, session: str, state: str) -> str:
        ident = self.idents[node_id]
        if self._is_pass_through(node_id):
            return f"await enter_{ident}({session})"
        return f"Agent_{ident}({state})"

    def _valid(self, node: AgentNode, transitions: list[Transition]) -> list[Transition]:
        valid: list[Transition] = []
        for transition in transitions:
            if transition.target_node_id in self.graph.nodes:
                valid.append(transition)
            else:
                self.warnings.append(
                    f"node {node.id}: transition to unknown node "
                    f"{transition.target_node_id} was dropped"
                )
        return valid

    def _description(self, text: str, fallback: str) -> str:
        return _docstring(text.strip() or fallback)

    def _constants(self) -> list[str]:
        metadata = self.graph.source_metadata
        envelope = cast(dict[str, Any], metadata.get("agent_envelope") or {})
        config: dict[str, Any] = {
            key: metadata[key]
            for key in (
                "model_choice",
                "model_temperature",
                "model_config",
                "start_speaker",
                "knowledge_base_ids",
            )
            if key in metadata
        }
        config.update(envelope)
        if envelope:
            self.warnings.append(
                "agent settings are recorded in AGENT_CONFIG but not applied by this file: "
                + ", ".join(sorted(envelope))
            )
        analysis_keys = sorted(
            key for key in envelope if key.startswith("post_call_analysis") or "webhook" in key
        )
        if analysis_keys:
            self.warnings.append(
                "no end-of-call analysis or webhook delivery is generated for: "
                + ", ".join(analysis_keys)
            )
        if metadata.get("knowledge_base_ids"):
            self.warnings.append("knowledge_base_ids are not connected to any retrieval")

        function_nodes = [
            node for node in self.graph.nodes.values() if node.node_type == NodeType.FUNCTION
        ]
        used_tools = [
            cast(str, node.metadata["tool_id"])
            for node in function_nodes
            if node.metadata.get("tool_id") in self.tools
        ]
        for tool_ids in self.node_tools.values():
            used_tools.extend(tool_ids)
        tool_table = {tool_id: self._tool_entry(tool_id) for tool_id in dict.fromkeys(used_tools)}

        lines = [f"GENERAL_PROMPT = {_literal(str(metadata.get('general_prompt') or ''))}", ""]
        lines.extend(
            _constant("DEFAULT_DYNAMIC_VARIABLES", metadata.get("default_dynamic_variables") or {})
        )
        lines.append(f"START_SPEAKER = {str(metadata.get('start_speaker') or 'agent')!r}")
        lines.append("")
        lines.extend(_constant("AGENT_CONFIG", config))
        lines.extend(_constant("TOOLS", tool_table))
        lines.extend(_constant("NODE_TOOLS", self.node_tools))
        lines.append("TOOL_RESULT_LIMIT = 15000")
        lines.append("")
        lines.extend(_constant("CONVERSION_WARNINGS", self.warnings))
        return lines

    def _tool_entry(self, tool_id: str) -> dict[str, Any]:
        tool = self.tools[tool_id]
        return {
            "name": tool.name,
            "description": tool.description,
            "url_env": _url_env(tool),
            "url": tool.url or "",
            "method": str(tool.metadata.get("method") or "POST").upper(),
            "headers": tool.metadata.get("headers") or {},
            "query_params": tool.metadata.get("query_params") or {},
            "timeout_ms": tool.metadata.get("timeout_ms") or 120000,
            "max_retry": int(tool.metadata.get("max_retry") or 0),
            "status_variable": tool.metadata.get("execution_status_variable") or "",
            "args_at_root": bool(tool.metadata.get("args_at_root")),
            "response_variables": tool.metadata.get("response_variables") or {},
            "parameters": tool.parameters,
        }

    def _global_tool(self, node: AgentNode) -> list[str]:
        setting = node.global_node_setting
        assert setting is not None
        ident = self.idents[node.id]
        lines = [
            "",
            "@function_tool",
            f"async def global_{ident}(ctx: RunContext):",
            f"    {self._description(setting.condition, f'Switch to {node.id}')}",
        ]
        if self._records_origin(node):
            lines.append("    ctx.userdata.origin_stack.append(ctx.userdata.current_node)")
        lines.append(f"    return {self._target(node.id, 'ctx.session', 'ctx.userdata')}")
        lines.append("")
        return lines

    def _records_origin(self, node: AgentNode) -> bool:
        setting = node.global_node_setting
        return bool(setting and setting.go_back_conditions) and not self._is_pass_through(node.id)

    def _global_tool_registry(self) -> list[str]:
        lines = ["", "GLOBAL_TOOLS = {"]
        for node in self.graph.nodes.values():
            if node.global_node_setting is not None and node.global_node_setting.condition.strip():
                lines.append(f"    {node.id!r}: global_{self.idents[node.id]},")
        lines.extend(["}", "", "COOL_DOWN = {"])
        for node in self.graph.global_nodes:
            if node.global_node_setting.cool_down:
                lines.append(f"    {node.id!r}: {node.global_node_setting.cool_down},")
        lines.extend(["}", ""])
        return lines

    def _agent_registry(self) -> list[str]:
        lines = ["", "NODE_AGENTS = {"]
        for node in self.graph.nodes.values():
            if node.node_type not in _PASS_THROUGH_TYPES:
                lines.append(f"    {node.id!r}: Agent_{self.idents[node.id]},")
        lines.extend(["}", ""])
        return lines

    def _class_header(self, node: AgentNode, with_tools: bool) -> list[str]:
        lines = [
            "",
            f"class Agent_{self.idents[node.id]}(Agent):",
            f"    node_id = {node.id!r}",
            "",
            f"    prompt = {_literal(node.state_prompt)}",
            f"    static = {node.instruction_type == 'static_text'}",
            "",
            "    def __init__(self, state: CallState):",
            "        super().__init__(",
            "            instructions=compose_instructions(self.prompt, state, self.static),",
            "            chat_ctx=state.history(),",
        ]
        if with_tools:
            lines.append("            tools=node_tools(self.node_id, state),")
        lines.append("        )")
        return lines

    def _agent_class(self, node: AgentNode) -> list[str]:
        if node.node_type == NodeType.END:
            return self._end_class(node)
        if node.node_type == NodeType.TRANSFER:
            return self._transfer_class(node)
        return self._conversation_class(node)

    def _end_class(self, node: AgentNode) -> list[str]:
        lines = self._class_header(node, with_tools=False)
        lines.extend(["", "    async def on_enter(self):"])
        if node.state_prompt.strip():
            lines.append("        await speak(self)")
        else:
            lines.extend(
                [
                    "        self.session.userdata.current_node = self.node_id",
                    "        self.session.userdata.visited.append(self.node_id)",
                ]
            )
        lines.extend(["        await hang_up()", ""])
        return lines

    def _transfer_class(self, node: AgentNode) -> list[str]:
        destination, option = self._transfer_settings(node)
        number = str(destination.get("number") or "")
        if destination.get("type") == "inferred" or not number:
            self.warnings.append(
                f"transfer node {node.id}: no predefined number; the transfer will fail until "
                "a destination is filled in"
            )
        if destination.get("extension"):
            number = f"{number};ext={destination['extension']}"
            self.warnings.append(
                f"transfer node {node.id}: the extension is sent as a tel: ;ext= parameter, "
                "which the SIP trunk must honour"
            )
        if option.get("type") not in (None, "cold_transfer"):
            self.warnings.append(
                f"transfer node {node.id}: {option.get('type')} is performed as a cold SIP "
                "REFER transfer"
            )
        if self._valid(node, node.transitions):
            self.warnings.append(f"transfer node {node.id}: outgoing transitions are ignored")

        lines = self._class_header(node, with_tools=False)
        lines.extend(["", "    async def on_enter(self):"])
        if node.state_prompt.strip():
            lines.append("        await speak(self)")
        else:
            lines.extend(
                [
                    "        self.session.userdata.current_node = self.node_id",
                    "        self.session.userdata.visited.append(self.node_id)",
                ]
            )
        failed = cast(dict[str, Any], node.metadata.get("transfer_failed_edge") or {})
        failed_target = failed.get("destination_node_id")
        if failed_target in self.graph.nodes:
            target = self._target(cast(str, failed_target), "self.session", "self.session.userdata")
            lines.extend(
                [
                    f"        if not await transfer_call(self.session, {number!r}):",
                    f"            hand_off(self.session, {target})",
                ]
            )
        else:
            lines.append(f"        await transfer_call(self.session, {number!r})")
        lines.append("")
        return lines

    def _transfer_settings(self, node: AgentNode) -> tuple[dict[str, Any], dict[str, Any]]:
        if "transfer_destination" in node.metadata:
            source = node.metadata
        else:
            transfer_tools = [tool for tool in node.tools if tool.type == "transfer_call"]
            source = transfer_tools[0].metadata if len(transfer_tools) == 1 else {}
        return (
            cast(dict[str, Any], source.get("transfer_destination") or {}),
            cast(dict[str, Any], source.get("transfer_option") or {}),
        )

    def _conversation_class(self, node: AgentNode) -> list[str]:
        transitions = self._valid(node, node.transitions)
        always = [t for t in transitions if t.condition.type == "always"]
        equations = [t for t in transitions if t.condition.type == "equation"]
        prompted = [t for t in transitions if t.condition.type in ("llm_prompt", "tool_call")]
        if len(always) > 1:
            self.warnings.append(f"node {node.id}: only the first always transition is used")

        lines = self._class_header(node, with_tools=True)
        lines.extend(["", "    async def on_enter(self):", "        await refresh(self)"])
        if always:
            target = self._target(always[0].target_node_id, "self.session", "self.session.userdata")
            lines.extend(["        await speak(self)", f"        hand_off(self.session, {target})"])
        else:
            lines.append("        enter_node(self)")

        checks = self._deterministic_checks(node)
        if equations or checks:
            lines.extend(
                [
                    "",
                    "    async def on_user_turn_completed(self, turn_ctx, new_message):",
                    "        variables = self.session.userdata.variables",
                ]
            )
            lines.extend(checks)
            for transition in equations:
                target = self._target(
                    transition.target_node_id, "self.session", "self.session.userdata"
                )
                lines.extend(
                    [
                        f"        if {_condition_expr(transition.condition)}:",
                        "            await hand_off_on_user_turn(",
                        f"                self.session, {target}, turn_ctx, new_message",
                        "            )",
                        "            return",
                    ]
                )

        used: set[str] = set()
        for transition in prompted:
            target_id = transition.target_node_id
            prefix = "route_via" if self.graph.nodes[target_id].is_logic_node() else "route_to"
            name = self._unique(f"{prefix}_{self.idents[target_id]}", used)
            description = self._description(
                transition.condition.value, f"Transition to {target_id}"
            )
            lines.extend(
                [
                    "",
                    "    @function_tool",
                    f"    async def {name}(self, ctx: RunContext):",
                    f"        {description}",
                    f"        return {self._target(target_id, 'ctx.session', 'ctx.userdata')}",
                ]
            )

        if node.global_node_setting is not None:
            for go_back in node.global_node_setting.go_back_conditions:
                if go_back.condition.type == "equation":
                    continue
                name = self._unique("go_back", used)
                description = self._description(
                    go_back.condition.value, "Return to the previous topic"
                )
                lines.extend(
                    [
                        "",
                        "    @function_tool",
                        f"    async def {name}(self, ctx: RunContext):",
                        f"        {description}",
                        "        return await return_to_origin(ctx.session)",
                    ]
                )

        lines.append("")
        return lines

    def _deterministic_checks(self, node: AgentNode) -> list[str]:
        lines: list[str] = []
        hand_off = [
            "            await hand_off_on_user_turn(",
            "                self.session, {target}, turn_ctx, new_message",
            "            )",
            "            return",
        ]
        if node.global_node_setting is not None:
            for go_back in node.global_node_setting.go_back_conditions:
                if go_back.condition.type == "equation" and go_back.condition.equations:
                    lines.append(f"        if {_condition_expr(go_back.condition)}:")
                    lines.extend(
                        line.format(target="await return_to_origin(self.session)")
                        for line in hand_off
                    )
        for global_node in self.graph.global_nodes:
            setting = global_node.global_node_setting
            if global_node.id == node.id or not setting.equations:
                continue
            condition = TransitionCondition(
                type="equation",
                value="",
                equations=setting.equations,
                logical_operator=setting.logical_operator,
            )
            ready = f"{global_node.id!r} not in cooling(self.session.userdata)"
            lines.append(f"        if {ready} and ({_condition_expr(condition)}):")
            if self._records_origin(self.graph.nodes[global_node.id]):
                lines.append("            self.session.userdata.origin_stack.append(self.node_id)")
            target = self._target(global_node.id, "self.session", "self.session.userdata")
            lines.extend(line.format(target=target) for line in hand_off)
        return lines

    def _unique(self, base: str, used: set[str]) -> str:
        name = base
        suffix = 2
        while name in used:
            name = f"{base}_{suffix}"
            suffix += 1
        used.add(name)
        return name

    def _enter_function(self, node: AgentNode) -> list[str]:
        lines = [
            "",
            f"async def enter_{self.idents[node.id]}(session: AgentSession) -> Agent | None:",
            f"    session.userdata.visited.append({node.id!r})",
        ]
        if node.node_type == NodeType.EXTRACT and node.variables_to_extract:
            specs = [spec.model_dump() for spec in node.variables_to_extract]
            rendered = pformat(specs, width=88, sort_dicts=False).replace("\n", "\n        ")
            lines.extend(
                [
                    "    await extract_variables(",
                    "        session,",
                    f"        {rendered},",
                    "    )",
                ]
            )
        if node.node_type == NodeType.FUNCTION:
            lines.extend(self._tool_call(node))

        lines.append("    variables = session.userdata.variables")
        fallback: Transition | None = None
        for transition in self._valid(node, node.transitions):
            target = self._target(transition.target_node_id, "session", "session.userdata")
            if transition.condition.type == "always":
                fallback = fallback or transition
            elif transition.condition.type == "equation":
                if not transition.condition.equations:
                    self.warnings.append(
                        f"node {node.id}: equation transition to {transition.target_node_id} "
                        "has no structured clauses and never fires"
                    )
                lines.extend(
                    [
                        f"    if {_condition_expr(transition.condition)}:",
                        f"        return {target}",
                    ]
                )
            else:
                self.warnings.append(
                    f"node {node.id}: {transition.condition.type} transition to "
                    f"{transition.target_node_id} cannot be evaluated on a "
                    f"{node.node_type.value} node and was dropped"
                )
        if fallback is not None:
            target = self._target(fallback.target_node_id, "session", "session.userdata")
            lines.append(f"    return {target}")
        else:
            lines.append("    return None")
        lines.append("")
        return lines

    def _tool_call(self, node: AgentNode) -> list[str]:
        tool_id = node.metadata.get("tool_id")
        if tool_id not in self.tools:
            if UNSUPPORTED_NODE_KEY in node.metadata:
                return []
            self.warnings.append(
                f"function node {node.id}: no tool is bound to the node, so nothing is invoked"
            )
            return []
        tool = self.tools[cast(str, tool_id)]
        if not tool.url:
            self.warnings.append(
                f"function node {node.id}: tool {tool.name} has no URL; set {_url_env(tool)}"
            )
        if node.metadata.get("speak_during_execution") or tool.metadata.get(
            "speak_during_execution"
        ):
            self.warnings.append(
                f"function node {node.id}: speak_during_execution is not reproduced"
            )
        wait = node.metadata.get("wait_for_result", True) is not False
        return [f"    await call_tool(session, {tool_id!r}, wait_for_result={wait})"]

    def _entry_point(self) -> list[str]:
        entry_id = self.graph.entry_node_id
        lines = [
            "",
            "async def get_entry_agent(session: AgentSession) -> Agent:",
            "    state = session.userdata",
            "    state.session = session",
            "    state.start_timestamp = int(time.time() * 1000)",
            "    for warning in CONVERSION_WARNINGS:",
            "        logger.warning(warning)",
        ]
        if self._is_pass_through(entry_id):
            message = f"entry node {entry_id} matched no transition"
            lines.extend(
                [
                    f"    agent = await enter_{self.idents[entry_id]}(session)",
                    "    if agent is None:",
                    f"        raise RuntimeError({message!r})",
                    "    return agent",
                ]
            )
        else:
            lines.append(f"    return Agent_{self.idents[entry_id]}(state)")
        return lines
