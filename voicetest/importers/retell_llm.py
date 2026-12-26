"""Retell LLM single-prompt JSON importer."""

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from pydantic import ConfigDict

from voicetest.importers.base import ImporterInfo
from voicetest.models.agent import AgentGraph
from voicetest.models.agent import AgentNode
from voicetest.models.agent import NodeType
from voicetest.models.agent import ToolDefinition
from voicetest.models.agent import Transition
from voicetest.models.agent import TransitionCondition


TERMINAL_TOOL_TYPES = ("end_call", "transfer_call")

MULTI_PROMPT_UNSUPPORTED = (
    "Retell multi-prompt agents (Retell LLM with states) are no longer supported. "
    "Convert the agent in Retell with 'Convert to conversation flow', then import the result."
)

_LLM_KEYS = {
    "llm_id",
    "model",
    "model_temperature",
    "general_prompt",
    "begin_message",
    "general_tools",
    "states",
    "retellLlmData",
}


def _extract_agent_envelope(config: dict[str, Any]) -> dict[str, Any]:
    """Extract agent-level fields (voice_id, language, etc.) from the raw config."""
    return {k: v for k, v in config.items() if k not in _LLM_KEYS}


class RetellLLMTool(BaseModel):
    """Retell LLM tool definition."""

    model_config = ConfigDict(extra="allow")

    type: str
    name: str
    description: str = ""
    url: str | None = None
    parameters: dict[str, Any] | None = None
    transfer_destination: dict[str, Any] | None = None
    transfer_option: dict[str, Any] | None = None


class RetellLLMConfig(BaseModel):
    """Retell LLM configuration."""

    model_config = ConfigDict(extra="ignore")

    llm_id: str | None = None
    model: str = "gpt-4o"
    general_prompt: str = ""
    begin_message: str | None = None
    general_tools: list[RetellLLMTool] = []


class RetellLLMImporter:
    """Import Retell LLM single-prompt JSON."""

    @property
    def source_type(self) -> str:
        return "retell-llm"

    def get_info(self) -> ImporterInfo:
        return ImporterInfo(
            source_type="retell-llm",
            description="Import Retell LLM single-prompt JSON exports",
            file_patterns=["*.json"],
        )

    def _unwrap_config(self, config: dict[str, Any]) -> dict[str, Any]:
        """Unwrap retellLlmData if present (dashboard export format).

        Supports both:
        - Top-level format (official API): {"general_prompt": ..., "states": ...}
        - Wrapped format (dashboard): {"retellLlmData": {"general_prompt": ..., "states": ...}}

        Raises ValueError if LLM fields exist at both levels (ambiguous)."""
        llm_fields = {"general_prompt", "llm_id", "states"}
        has_wrapper = "retellLlmData" in config
        has_top_level = bool(llm_fields & set(config.keys()))

        if has_wrapper and has_top_level:
            raise ValueError(
                "Ambiguous config: LLM fields found at both top level and inside retellLlmData"
            )

        if has_wrapper:
            return config["retellLlmData"]
        return config

    def can_import(self, path_or_config: str | Path | dict[str, Any]) -> bool:
        """Detect Retell LLM format by checking for characteristic fields."""
        try:
            config = self._load_config(path_or_config)
            config = self._unwrap_config(config)
            has_general_prompt = "general_prompt" in config
            has_llm_id = "llm_id" in config
            has_states = "states" in config
            # Conversation Flow exports also have llm-like fields; exclude them
            is_not_flow = "start_node_id" not in config and "nodes" not in config
            return (has_general_prompt or has_llm_id or has_states) and is_not_flow
        except Exception:
            return False

    def import_agent(self, path_or_config: str | Path | dict[str, Any]) -> AgentGraph:
        """Convert Retell LLM JSON to AgentGraph."""
        full_config = self._load_config(path_or_config)
        agent_envelope = _extract_agent_envelope(full_config)
        raw_config = self._unwrap_config(full_config)
        if raw_config.get("states"):
            raise ValueError(MULTI_PROMPT_UNSUPPORTED)
        llm_config = RetellLLMConfig.model_validate(raw_config)

        tools = [self._convert_tool(t) for t in llm_config.general_tools]
        terminal_tools = [t for t in tools if t.type in TERMINAL_TOOL_TYPES]
        nodes: dict[str, AgentNode] = {
            "main": AgentNode(
                id="main",
                state_prompt="",
                tools=[t for t in tools if t.type not in TERMINAL_TOOL_TYPES],
                transitions=[
                    Transition(
                        target_node_id=tool.name,
                        condition=TransitionCondition(
                            type="llm_prompt",
                            value=tool.description or f"Invoke {tool.name}",
                        ),
                        description=tool.description,
                    )
                    for tool in terminal_tools
                ],
                node_type=NodeType.CONVERSATION,
            )
        }
        for tool in terminal_tools:
            nodes[tool.name] = AgentNode(
                id=tool.name,
                state_prompt="",
                node_type=NodeType.END if tool.type == "end_call" else NodeType.TRANSFER,
                tools=[tool],
                transitions=[],
            )

        source_metadata: dict[str, Any] = {
            "llm_id": llm_config.llm_id,
            "model": llm_config.model,
            "begin_message": llm_config.begin_message,
            "general_prompt": llm_config.general_prompt,
        }
        if "model_temperature" in raw_config:
            source_metadata["model_temperature"] = raw_config["model_temperature"]
        if agent_envelope:
            source_metadata["agent_envelope"] = agent_envelope
            if agent_envelope.get("start_speaker"):
                source_metadata["start_speaker"] = agent_envelope["start_speaker"]

        return AgentGraph(
            nodes=nodes,
            entry_node_id="main",
            source_type="retell-llm",
            source_metadata=source_metadata,
            default_model=llm_config.model,
        )

    def _load_config(self, path_or_config: str | Path | dict[str, Any]) -> dict[str, Any]:
        """Load config from path or return dict directly."""
        if isinstance(path_or_config, dict):
            return path_or_config
        path = Path(path_or_config)
        return json.loads(path.read_text())

    def _convert_tool(self, tool: RetellLLMTool) -> ToolDefinition:
        """Convert Retell LLM tool to ToolDefinition.

        Retell's LLM format declares built-in actions (end_call, transfer_call)
        as type=custom. This method resolves the actual type from the tool name."""
        tool_type = _resolve_tool_type(tool.name, tool.type)
        metadata: dict[str, Any] = dict(tool.model_extra or {})
        if tool.transfer_destination:
            metadata["transfer_destination"] = tool.transfer_destination
        if tool.transfer_option:
            metadata["transfer_option"] = tool.transfer_option
        return ToolDefinition(
            name=tool.name,
            description=tool.description,
            parameters=tool.parameters or {},
            type=tool_type,
            url=tool.url,
            metadata=metadata,
        )


def _resolve_tool_type(name: str, declared_type: str) -> str:
    """Resolve the effective tool type from its name.

    In Retell's LLM format, built-in actions like end_call and transfer_call
    are declared as type=custom. This function returns the correct type based
    on well-known tool name patterns."""
    if name == "end_call":
        return "end_call"
    if name.startswith("transfer_call"):
        return "transfer_call"
    return declared_type
