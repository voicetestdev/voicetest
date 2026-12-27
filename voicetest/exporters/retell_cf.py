"""Retell Conversation Flow exporter."""

import json
import re
from typing import Any
from typing import cast

from voicetest.exporters.base import ExporterInfo
from voicetest.exporters.layout import X_SPACING
from voicetest.exporters.layout import Y_SPACING
from voicetest.exporters.layout import compute_layout
from voicetest.importers.retell import UNSPOKEN_INSTRUCTION_KEY
from voicetest.importers.retell import UNSUPPORTED_NODE_KEY
from voicetest.models.agent import AgentGraph
from voicetest.models.agent import AgentNode
from voicetest.models.agent import EquationClause
from voicetest.models.agent import GlobalNodeSetting
from voicetest.models.agent import NodeType
from voicetest.models.agent import ToolDefinition
from voicetest.models.agent import Transition
from voicetest.models.agent import TransitionCondition
from voicetest.services.settings import SettingsService


_TERMINAL_TOOL_TYPES = {"end_call", "transfer_call"}
DEFAULT_RETELL_MODEL = "gpt-4.1"

_NODE_TYPE_TO_RETELL: dict[NodeType, str] = {
    NodeType.EXTRACT: "extract_dynamic_variables",
    NodeType.LOGIC: "logic_split",
    NodeType.END: "end",
    NodeType.TRANSFER: "transfer_call",
    NodeType.CONVERSATION: "conversation",
    NodeType.FUNCTION: "function",
}

_NODE_TYPE_TO_RETELL_REV: dict[str, NodeType] = {v: k for k, v in _NODE_TYPE_TO_RETELL.items()}


class RetellCFExporter:
    """Exports AgentGraph to Retell Conversation Flow format."""

    format_id = "retell-cf"

    def __init__(self, settings_service: SettingsService):
        self._settings_service = settings_service

    def get_info(self) -> ExporterInfo:
        return ExporterInfo(
            format_id=self.format_id,
            name="Retell CF",
            description="Conversation Flow with multi-state routing for Retell AI",
            ext="json",
        )

    def export(self, graph: AgentGraph) -> str:
        """Export as Retell UI-importable agent JSON.

        Wraps the bare conversation flow in the agent envelope that
        Retell's UI import expects (response_engine + conversationFlow)."""
        layout_enabled = self._settings_service.get_settings().export.layout
        cf = export_retell_cf(graph, layout_enabled=layout_enabled)
        metadata = graph.source_metadata or {}
        agent_envelope = metadata.get("agent_envelope")
        agent_wrapper = _wrap_for_retell_ui(cf, agent_envelope)
        return json.dumps(agent_wrapper, indent=2)


def _legacy_model_config(metadata: dict[str, Any], default_model: str) -> dict[str, Any]:
    choice: dict[str, Any] = metadata.get("model_choice") or {}
    config: dict[str, Any] = {
        "type": choice.get("type") or "cascading",
        "primary": {"model": choice.get("model") or default_model},
    }
    if metadata.get("model_temperature") is not None:
        config["temperature"] = metadata["model_temperature"]
    return config


def export_retell_cf(graph: AgentGraph, *, layout_enabled: bool = False) -> dict[str, Any]:
    """Export AgentGraph to Retell Conversation Flow format."""
    metadata = graph.source_metadata or {}

    positions: dict[str, dict[str, float]] = {}
    if layout_enabled:
        positions = compute_layout(graph)

    model_config = metadata.get("model_config") or _legacy_model_config(
        metadata, graph.default_model or DEFAULT_RETELL_MODEL
    )
    if graph.default_model:
        model_config = {
            **model_config,
            "primary": {**model_config.get("primary", {}), "model": graph.default_model},
        }

    begin_message = metadata.get("begin_message", "")

    result: dict[str, Any] = {
        "start_node_id": graph.entry_node_id,
        "nodes": _build_nodes(graph, graph.entry_node_id, begin_message, positions),
        "start_speaker": metadata.get("start_speaker", "agent"),
        "model_config": model_config,
    }

    general_prompt = metadata.get("general_prompt", "")
    if general_prompt:
        result["global_prompt"] = general_prompt

    all_tools = _collect_all_tools(graph)
    result["tools"] = [_convert_tool(t) for t in all_tools]

    if "conversation_flow_id" in metadata:
        result["conversation_flow_id"] = metadata["conversation_flow_id"]
    if "version" in metadata:
        result["version"] = metadata["version"]
    if "tool_call_strict_mode" in metadata:
        result["tool_call_strict_mode"] = metadata["tool_call_strict_mode"]
    if "knowledge_base_ids" in metadata:
        result["knowledge_base_ids"] = metadata["knowledge_base_ids"]
    if "default_dynamic_variables" in metadata:
        result["default_dynamic_variables"] = metadata["default_dynamic_variables"]

    if layout_enabled:
        preserved = metadata.get("begin_tag_display_position")
        if preserved:
            result["begin_tag_display_position"] = preserved
        else:
            entry_pos = positions.get(graph.entry_node_id, {"x": 0, "y": 0})
            result["begin_tag_display_position"] = {
                "x": entry_pos["x"] - X_SPACING,
                "y": entry_pos["y"],
            }

    return result


def _find_terminal_tools(graph: AgentGraph) -> list[ToolDefinition]:
    """Collect unique tools with type in {end_call, transfer_call} across all nodes."""
    seen_names: set[str] = set()
    tools: list[ToolDefinition] = []

    for node in graph.nodes.values():
        for tool in node.tools:
            if tool.type in _TERMINAL_TOOL_TYPES and tool.name not in seen_names:
                tools.append(tool)
                seen_names.add(tool.name)

    return tools


def _find_nodes_mentioning(graph: AgentGraph, tool_name: str) -> list[str]:
    """Return node IDs where tool_name appears in state_prompt (word-boundary match)."""
    pattern = re.compile(r"\b" + re.escape(tool_name) + r"\b")
    return [node.id for node in graph.nodes.values() if pattern.search(node.state_prompt)]


def _has_node_of_type(graph: AgentGraph, retell_type: str) -> bool:
    """Check if graph already has a node with the given retell_type."""
    target_node_type = _NODE_TYPE_TO_RETELL_REV.get(retell_type)
    return any(
        node.metadata.get("retell_type") == retell_type
        or (target_node_type and node.node_type == target_node_type)
        for node in graph.nodes.values()
    )


def _synthesize_end_node(
    tool: ToolDefinition,
    display_position: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Build a CF end node dict from an end_call tool."""
    node: dict[str, Any] = {
        "id": f"synth_{tool.name}",
        "name": f"synth_{tool.name}",
        "type": "end",
        "instruction": {
            "type": "prompt",
            "text": tool.description or "End the call.",
        },
    }
    if display_position:
        node["display_position"] = display_position
    return node


_DEFAULT_TRANSFER_DESTINATION = {"type": "predefined", "number": "+16505555555"}
_DEFAULT_TRANSFER_OPTION = {"type": "cold_transfer", "show_transferee_as_caller": True}


def _synthesize_transfer_node(
    tool: ToolDefinition,
    failure_dest_id: str,
    display_position: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Build a CF transfer_call node dict from a transfer_call tool.

    Retell's transfer_call nodes use a singular ``edge`` (failure edge)
    instead of the ``edges`` array that conversation nodes use, plus
    required ``transfer_destination`` and ``transfer_option`` fields.
    Uses values from tool.metadata if the importer preserved them,
    otherwise falls back to placeholder defaults."""
    node_id = f"synth_{tool.name}"
    transfer_dest = tool.metadata.get("transfer_destination", _DEFAULT_TRANSFER_DESTINATION)
    transfer_opt = tool.metadata.get("transfer_option", _DEFAULT_TRANSFER_OPTION)
    node: dict[str, Any] = {
        "id": node_id,
        "name": node_id,
        "type": "transfer_call",
        "instruction": {
            "type": "prompt",
            "text": tool.description or "Transferring the call.",
        },
        "transfer_destination": transfer_dest,
        "transfer_option": transfer_opt,
        "edge": {
            "id": f"edge_{node_id}_transfer_failed",
            "destination_node_id": failure_dest_id,
            "condition": "Transfer failed",
            "transition_condition": {
                "type": "prompt",
                "prompt": "Transfer failed",
            },
        },
    }
    if display_position:
        node["display_position"] = display_position
    return node


def _build_nodes(
    graph: AgentGraph,
    entry_node_id: str,
    begin_message: str,
    positions: dict[str, dict[str, float]] | None = None,
) -> list[dict[str, Any]]:
    """Build nodes array from graph, synthesizing terminal nodes from tools.

    Processes end_call tools first so the end node ID is available as
    the failure destination for transfer_call nodes."""
    positions = positions or {}
    nodes = [
        _convert_node(
            node,
            is_entry=(node.id == entry_node_id),
            begin_message=begin_message,
            display_position=positions.get(node.id),
        )
        for node in graph.nodes.values()
    ]

    terminal_tools = _find_terminal_tools(graph)
    end_tools = [t for t in terminal_tools if t.type == "end_call"]
    transfer_tools = [t for t in terminal_tools if t.type == "transfer_call"]

    synth_position = _synth_node_position(positions) if positions else None
    synth_index = 0

    end_node_id: str | None = None
    for tool in end_tools:
        if _has_node_of_type(graph, "end"):
            break
        pos = _offset_synth_position(synth_position, synth_index) if synth_position else None
        synth_index += 1
        synth_node = _synthesize_end_node(tool, display_position=pos)
        end_node_id = synth_node["id"]
        _wire_edges_for_tool(nodes, graph, tool, synth_node)
        nodes.append(synth_node)

    if end_node_id is None:
        for node in graph.nodes.values():
            if node.node_type == NodeType.END or node.metadata.get("retell_type") == "end":
                end_node_id = node.id
                break

    # Transfer-failure edges target the end node (computed above)
    for tool in transfer_tools:
        if _has_node_of_type(graph, "transfer_call"):
            break
        pos = _offset_synth_position(synth_position, synth_index) if synth_position else None
        synth_index += 1
        failure_dest = end_node_id or entry_node_id
        synth_node = _synthesize_transfer_node(tool, failure_dest, display_position=pos)
        _wire_edges_for_tool(nodes, graph, tool, synth_node)
        nodes.append(synth_node)

    return nodes


def _wire_edges_for_tool(
    nodes: list[dict[str, Any]],
    graph: AgentGraph,
    tool: ToolDefinition,
    synth_node: dict[str, Any],
) -> None:
    """Append edges from nodes whose prompts mention the tool to the synthesized node."""
    mentioning_ids = _find_nodes_mentioning(graph, tool.name)
    for cf_node in nodes:
        if cf_node["id"] in mentioning_ids:
            if tool.type == "end_call":
                condition_text = "Conversation is complete and call should end"
            else:
                condition_text = f"Caller should be transferred ({tool.description})"

            edge_id = f"edge_{cf_node['id']}_to_{synth_node['id']}_{len(cf_node['edges'])}"
            cf_node["edges"].append(
                {
                    "id": edge_id,
                    "destination_node_id": synth_node["id"],
                    "transition_condition": {
                        "type": "prompt",
                        "prompt": condition_text,
                    },
                }
            )


def _convert_node(
    node: AgentNode,
    *,
    is_entry: bool = False,
    begin_message: str = "",
    display_position: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Convert an AgentNode to a Retell Conversation Flow node."""
    unsupported = node.metadata.get(UNSUPPORTED_NODE_KEY)
    if isinstance(unsupported, dict):
        return dict(cast(dict[str, Any], unsupported))
    node_type = _NODE_TYPE_TO_RETELL.get(
        node.node_type, node.metadata.get("retell_type", "conversation")
    )

    speak_gated = node.node_type in (NodeType.END, NodeType.TRANSFER)
    prompt_text = node.state_prompt
    if speak_gated and not prompt_text:
        prompt_text = node.metadata.get(UNSPOKEN_INSTRUCTION_KEY, "")
    if is_entry and begin_message:
        prompt_text = f"[Begin message: {begin_message}]\n\n{prompt_text}"

    # Separate always-type transitions for logic/extract/function nodes
    # (else_edge — Retell's convention for non-speaking routers) and
    # conversation nodes (always_edge).
    regular_transitions: list[Transition] = []
    else_transition = None
    always_transition = None
    for t in node.transitions:
        if t.condition.type == "always":
            if node.is_logic_node() or node.is_extract_node() or node.is_function_node():
                else_transition = t
            else:
                always_transition = t
        else:
            regular_transitions.append(t)

    result: dict[str, Any] = {
        "id": node.id,
        "name": node.metadata.get("name", node.id),
        "type": node_type,
        "instruction": {
            "type": node.instruction_type,
            "text": prompt_text,
        },
        "edges": [
            _convert_transition_to_edge(t, node.id, i) for i, t in enumerate(regular_transitions)
        ],
    }

    if else_transition:
        result["else_edge"] = _convert_transition_to_edge(
            else_transition,
            node.id,
            len(regular_transitions),
        )

    if always_transition:
        result["always_edge"] = _convert_transition_to_edge(
            always_transition,
            node.id,
            len(regular_transitions),
        )

    if speak_gated and (node.state_prompt or "speak_during_execution" in node.metadata):
        result["speak_during_execution"] = bool(node.state_prompt)

    if node.node_type == NodeType.TRANSFER:
        transfer_tool = next((t for t in node.tools if t.type == "transfer_call"), None)
        transfer_source = (
            node.metadata
            if "transfer_destination" in node.metadata or transfer_tool is None
            else transfer_tool.metadata
        )
        if transfer_tool or "transfer_destination" in node.metadata:
            result["transfer_destination"] = transfer_source.get(
                "transfer_destination", _DEFAULT_TRANSFER_DESTINATION
            )
            result["transfer_option"] = transfer_source.get(
                "transfer_option", _DEFAULT_TRANSFER_OPTION
            )
        if "transfer_failed_edge" in node.metadata:
            result["edge"] = node.metadata["transfer_failed_edge"]

    if node.node_type == NodeType.FUNCTION:
        for key in ("tool_id", "tool_type", "wait_for_result", "speak_during_execution"):
            if key in node.metadata:
                result[key] = node.metadata[key]

    if node.variables_to_extract:
        result["variables"] = [
            {
                "name": v.name,
                "description": v.description,
                "type": v.type,
                "choices": v.choices,
            }
            for v in node.variables_to_extract
        ]

    if node.global_node_setting:
        gns: dict[str, Any] = {
            "condition": _global_condition(node.global_node_setting),
            "go_back_conditions": [
                {
                    "id": gb.id,
                    "transition_condition": _transition_condition(gb.condition),
                }
                for gb in node.global_node_setting.go_back_conditions
            ],
        }
        if node.global_node_setting.cool_down is not None:
            gns["cool_down"] = node.global_node_setting.cool_down
        for key, value in node.global_node_setting.metadata.items():
            gns.setdefault(key, value)
        result["global_node_setting"] = gns

    # Preserved position from import wins over computed position
    preserved = node.metadata.get("display_position")
    if preserved:
        result["display_position"] = preserved
    elif display_position:
        result["display_position"] = display_position

    return result


def _variable(name: str) -> str:
    return name if name.strip().startswith("{{") else f"{{{{{name}}}}}"


def _equations(clauses: list[EquationClause]) -> list[dict[str, str]]:
    return [
        {"left": _variable(eq.left), "operator": eq.operator, "right": eq.right} for eq in clauses
    ]


def _transition_condition(condition: TransitionCondition) -> dict[str, Any]:
    if condition.type != "equation":
        return {"type": "prompt", "prompt": condition.value}
    tc: dict[str, Any] = {"type": "equation"}
    if condition.equations:
        tc["equations"] = _equations(condition.equations)
    else:
        tc["equation"] = condition.value
    tc["operator"] = "||" if condition.logical_operator == "or" else "&&"
    return tc


def _global_condition(setting: GlobalNodeSetting) -> str | dict[str, Any]:
    if not setting.equations:
        return setting.condition
    operator = "||" if setting.logical_operator == "or" else "&&"
    if not setting.condition:
        return {
            "type": "equation",
            "equations": _equations(setting.equations),
            "operator": operator,
        }
    return {
        "type": "equation_prompt",
        "equations": _equations(setting.equations),
        "operator": operator,
        "prompt_condition": {"type": "prompt", "prompt": setting.condition},
    }


def _convert_transition_to_edge(
    transition: Transition, source_node_id: str, index: int
) -> dict[str, Any]:
    """Convert a Transition to a Retell Conversation Flow edge."""
    edge: dict[str, Any] = {
        "id": transition.id or f"edge_{source_node_id}_to_{transition.target_node_id}_{index}",
        "destination_node_id": transition.target_node_id,
    }

    edge["transition_condition"] = _transition_condition(transition.condition)
    return edge


def _synth_node_position(positions: dict[str, dict[str, float]]) -> dict[str, float]:
    """Compute base position for synthesized nodes (one layer right of deepest real node)."""
    if not positions:
        return {"x": float(X_SPACING), "y": 0.0}
    max_x = max(p["x"] for p in positions.values())
    return {"x": max_x + X_SPACING, "y": 0.0}


def _offset_synth_position(base: dict[str, float], index: int) -> dict[str, float]:
    """Offset a synthesized node position vertically by index."""
    return {"x": base["x"], "y": base["y"] + index * Y_SPACING}


def _collect_all_tools(graph: AgentGraph) -> list[ToolDefinition]:
    """Collect and deduplicate all non-terminal tools from all nodes.

    Terminal tool types (end_call, transfer_call) are converted to CF nodes
    by _build_nodes and excluded from the tools array."""
    seen_names: set[str] = set()
    tools: list[ToolDefinition] = []

    for node in graph.nodes.values():
        for tool in node.tools:
            if tool.type in _TERMINAL_TOOL_TYPES:
                continue
            if tool.name not in seen_names:
                tools.append(tool)
                seen_names.add(tool.name)

    return tools


_TOOL_PASSTHROUGH_FIELDS = (
    "method",
    "headers",
    "query_params",
    "parameter_type",
    "timeout_ms",
    "response_variables",
    "args_at_root",
    "speak_during_execution",
    "speak_after_execution",
    "execution_message_description",
    "max_retry",
    "execution_status_variable",
)


def _convert_tool(tool: ToolDefinition) -> dict[str, Any]:
    """Convert a ToolDefinition to Retell Conversation Flow tool format."""
    result: dict[str, Any] = {
        "type": tool.type,
        "name": tool.name,
        "description": tool.description,
    }
    if tool.parameters:
        result["parameters"] = tool.parameters
    if tool.url:
        result["url"] = tool.url
    if tool.tool_id:
        result["tool_id"] = tool.tool_id
    for key in _TOOL_PASSTHROUGH_FIELDS:
        if key in tool.metadata:
            result[key] = tool.metadata[key]
    return result


def _wrap_for_retell_ui(
    cf: dict[str, Any], agent_envelope: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Wrap a bare conversation flow dict in the agent envelope Retell's UI expects."""
    cf_id = cf.get("conversation_flow_id", "")

    wrapper: dict[str, Any] = {
        "agent_id": "",
        "response_engine": {
            "type": "conversation-flow",
            "conversation_flow_id": cf_id,
        },
        "conversationFlow": cf,
    }

    if agent_envelope:
        for key, value in agent_envelope.items():
            if key not in ("response_engine", "conversationFlow"):
                wrapper[key] = value

    return wrapper
