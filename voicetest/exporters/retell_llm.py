"""Retell LLM single-prompt exporter."""

import json
from typing import Any

from voicetest.exporters.base import ExporterInfo
from voicetest.models.agent import AgentGraph
from voicetest.models.agent import AgentNode
from voicetest.models.agent import ToolDefinition


TERMINAL_TOOL_TYPES = ("end_call", "transfer_call")

SINGLE_PROMPT_ONLY = (
    "Retell LLM export supports single-prompt agents only. "
    "Export agents with more than one conversation node as Retell Conversation Flow (retell-cf)."
)


class RetellLLMExporter:
    """Exports AgentGraph to Retell LLM format."""

    format_id = "retell-llm"

    def get_info(self) -> ExporterInfo:
        return ExporterInfo(
            format_id=self.format_id,
            name="Retell LLM",
            description="Single-prompt LLM agent config for Retell AI",
            ext="json",
        )

    def export(self, graph: AgentGraph) -> str:
        return json.dumps(export_retell_llm(graph), indent=2)


def export_retell_llm(graph: AgentGraph) -> dict[str, Any]:
    """Export AgentGraph to Retell LLM single-prompt format."""
    result: dict[str, Any] = {}

    if graph.source_metadata:
        for key in ("llm_id", "model", "begin_message", "model_temperature"):
            if key in graph.source_metadata:
                result[key] = graph.source_metadata[key]

    if graph.default_model:
        result["model"] = graph.default_model

    terminal = {node_id: node for node_id, node in graph.nodes.items() if _is_terminal(node)}
    conversation = [node for node_id, node in graph.nodes.items() if node_id not in terminal]
    if len(conversation) != 1:
        raise ValueError(SINGLE_PROMPT_ONLY)
    main = conversation[0]

    conditions = {
        t.target_node_id: t.condition.value
        for t in main.transitions
        if t.target_node_id in terminal
    }
    tools: list[dict[str, Any]] = []
    for node_id, node in terminal.items():
        condition = conditions.get(node_id)
        if condition is None and node.global_node_setting:
            condition = node.global_node_setting.condition
        tools.extend(_convert_tool(tool, condition) for tool in node.tools)
    tools.extend(_convert_tool(tool) for tool in main.tools)
    if tools:
        result["general_tools"] = tools

    prompts = [graph.source_metadata.get("general_prompt") or "", main.state_prompt]
    result["general_prompt"] = "\n\n".join(p for p in prompts if p)

    return result


def _is_terminal(node: AgentNode) -> bool:
    return (
        (node.is_end_node() or node.is_transfer_node())
        and not node.state_prompt
        and not node.transitions
    )


def _convert_tool(tool: ToolDefinition, condition: str | None = None) -> dict[str, Any]:
    terminal = tool.type in TERMINAL_TOOL_TYPES
    description = tool.description
    if terminal and condition and condition != f"Invoke {tool.name}":
        description = condition
    result: dict[str, Any] = {
        "type": tool.type if terminal else "custom",
        "name": tool.name,
        "description": description,
    }
    if tool.parameters:
        result["parameters"] = tool.parameters
    for key in ("transfer_destination", "transfer_option"):
        if key in tool.metadata:
            result[key] = tool.metadata[key]
    return result
