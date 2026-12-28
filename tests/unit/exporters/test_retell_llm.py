"""Tests for voicetest.exporters.retell_llm module."""

import pytest

from voicetest.exporters.retell_llm import export_retell_llm
from voicetest.importers.retell_llm import RetellLLMImporter
from voicetest.models.agent import AgentGraph
from voicetest.models.agent import AgentNode
from voicetest.models.agent import GlobalNodeSetting
from voicetest.models.agent import NodeType
from voicetest.models.agent import ToolDefinition


@pytest.fixture
def graph_with_metadata() -> AgentGraph:
    return AgentGraph(
        nodes={
            "main": AgentNode(
                id="main",
                state_prompt="",
                transitions=[],
                node_type=NodeType.CONVERSATION,
            ),
        },
        entry_node_id="main",
        source_type="retell-llm",
        source_metadata={
            "llm_id": "llm_test123",
            "model": "gpt-4o",
            "begin_message": "Hello! How can I help?",
            "general_prompt": "You are a helpful assistant.",
        },
    )


def _transfer_config(description: str = "Transfer to a nurse.") -> dict:
    return {
        "general_prompt": "You are a clinic receptionist.",
        "general_tools": [
            {"type": "end_call", "name": "end_call", "description": ""},
            {
                "type": "transfer_call",
                "name": "transfer_to_nurse",
                "description": description,
                "transfer_destination": {"type": "predefined", "number": "+18005551234"},
                "transfer_option": {"type": "warm_transfer"},
            },
            {
                "type": "custom",
                "name": "lookup_patient",
                "description": "Look up a patient.",
                "parameters": {"type": "object", "properties": {"name": {"type": "string"}}},
            },
        ],
    }


class TestRetellLLMExporter:
    def test_rejects_agents_with_more_than_one_conversation_node(self, three_node_graph):
        with pytest.raises(ValueError, match="single-prompt"):
            export_retell_llm(three_node_graph)

    def test_export_has_no_states(self, graph_with_metadata):
        assert "states" not in export_retell_llm(graph_with_metadata)

    def test_export_preserves_metadata(self, graph_with_metadata):
        result = export_retell_llm(graph_with_metadata)

        assert result["llm_id"] == "llm_test123"
        assert result["model"] == "gpt-4o"
        assert result["begin_message"] == "Hello! How can I help?"
        assert result["general_prompt"] == "You are a helpful assistant."

    def test_node_prompt_is_appended_to_general_prompt(self, graph_with_metadata):
        graph_with_metadata.nodes["main"].state_prompt = "Answer billing questions."

        result = export_retell_llm(graph_with_metadata)

        assert result["general_prompt"] == (
            "You are a helpful assistant.\n\nAnswer billing questions."
        )

    def test_roundtrip_import_export(self, sample_retell_llm_config):
        graph = RetellLLMImporter().import_agent(sample_retell_llm_config)
        exported = export_retell_llm(graph)

        assert exported["llm_id"] == "llm_abc123def456"
        assert exported["general_prompt"] == sample_retell_llm_config["general_prompt"]
        assert {t["name"]: t["description"] for t in exported["general_tools"]} == {
            t["name"]: t["description"] for t in sample_retell_llm_config["general_tools"]
        }
        assert RetellLLMImporter().import_agent(exported).model_dump() == graph.model_dump()

    def test_custom_tool_request_settings_survive_roundtrip(self):
        tool = {
            "type": "custom",
            "name": "lookup_order",
            "description": "Look up an order",
            "url": "https://example.com/orders",
            "method": "GET",
            "headers": {"Authorization": "Bearer {{token}}"},
            "query_params": {"store": "{{store}}"},
            "timeout_ms": 5000,
            "response_variables": {"order_status": "$.status"},
            "args_at_root": True,
            "speak_during_execution": True,
            "execution_message_description": "Checking your order",
        }
        config = {"llm_id": "llm_orders", "general_prompt": "Help.", "general_tools": [tool]}

        graph = RetellLLMImporter().import_agent(config)

        assert graph.nodes["main"].tools[0].url == "https://example.com/orders"
        assert export_retell_llm(graph)["general_tools"] == [tool]

    def test_terminal_tools_keep_their_type_and_transfer_settings(self):
        graph = RetellLLMImporter().import_agent(_transfer_config())

        tools = {t["name"]: t for t in export_retell_llm(graph)["general_tools"]}

        assert tools["end_call"]["type"] == "end_call"
        assert tools["transfer_to_nurse"]["type"] == "transfer_call"
        assert tools["transfer_to_nurse"]["transfer_destination"]["number"] == "+18005551234"
        assert tools["transfer_to_nurse"]["transfer_option"] == {"type": "warm_transfer"}
        assert tools["lookup_patient"]["type"] == "custom"
        assert tools["lookup_patient"]["parameters"]["properties"] == {"name": {"type": "string"}}

    def test_edited_edge_condition_becomes_tool_description(self):
        graph = RetellLLMImporter().import_agent(_transfer_config())
        edge = next(
            t for t in graph.nodes["main"].transitions if t.target_node_id == "transfer_to_nurse"
        )
        edge.condition.value = "Caller asks for a nurse. Say you are transferring them first."

        exported = export_retell_llm(graph)
        reimported = RetellLLMImporter().import_agent(exported)

        tools = {t["name"]: t for t in exported["general_tools"]}
        assert tools["transfer_to_nurse"]["description"] == edge.condition.value
        assert [
            t.condition.value
            for t in reimported.nodes["main"].transitions
            if t.target_node_id == "transfer_to_nurse"
        ] == [edge.condition.value]

    def test_placeholder_condition_keeps_empty_description(self):
        graph = RetellLLMImporter().import_agent(_transfer_config())

        tools = {t["name"]: t for t in export_retell_llm(graph)["general_tools"]}

        assert tools["end_call"]["description"] == ""

    def test_global_terminal_node_condition_becomes_tool_description(self, graph_with_metadata):
        graph_with_metadata.nodes["end_call"] = AgentNode(
            id="end_call",
            state_prompt="",
            node_type=NodeType.END,
            tools=[ToolDefinition(name="end_call", description="", type="end_call")],
            transitions=[],
            global_node_setting=GlobalNodeSetting(condition="The caller says goodbye."),
        )

        tools = export_retell_llm(graph_with_metadata)["general_tools"]

        assert tools == [
            {"type": "end_call", "name": "end_call", "description": "The caller says goodbye."}
        ]
