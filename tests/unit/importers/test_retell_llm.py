"""Tests for voicetest.importers.retell_llm module."""

import pytest

from voicetest.importers.retell_llm import RetellLLMImporter
from voicetest.importers.retell_llm import _extract_agent_envelope


class TestRetellLLMImporter:
    """Tests for Retell LLM JSON importer."""

    def test_source_type(self):
        importer = RetellLLMImporter()
        assert importer.source_type == "retell-llm"

    def test_can_import_dict(self, sample_retell_llm_config):
        importer = RetellLLMImporter()
        assert importer.can_import(sample_retell_llm_config) is True

    def test_can_import_file_path(self, sample_retell_llm_config_path):
        importer = RetellLLMImporter()
        assert importer.can_import(sample_retell_llm_config_path) is True
        assert importer.can_import(str(sample_retell_llm_config_path)) is True

    def test_can_import_rejects_conversation_flow(self, sample_retell_config):
        importer = RetellLLMImporter()
        # Conversation Flow format should be rejected
        assert importer.can_import(sample_retell_config) is False

    def test_can_import_rejects_unknown(self):
        importer = RetellLLMImporter()
        assert importer.can_import({"some": "config"}) is False
        assert importer.can_import({"model": "gpt-4"}) is False

    def test_import_agent_from_dict(self, sample_retell_llm_config):
        graph = RetellLLMImporter().import_agent(sample_retell_llm_config)

        assert graph.source_type == "retell-llm"
        assert graph.entry_node_id == "main"
        assert set(graph.nodes) == {"main", "end_call", "transfer_to_nurse"}

    def test_import_agent_from_path(self, sample_retell_llm_config_path):
        graph = RetellLLMImporter().import_agent(sample_retell_llm_config_path)

        assert graph.source_type == "retell-llm"
        assert graph.entry_node_id == "main"

    def test_general_prompt_is_stored_once(self, sample_retell_llm_config):
        graph = RetellLLMImporter().import_agent(sample_retell_llm_config)

        assert graph.source_metadata["general_prompt"] == sample_retell_llm_config["general_prompt"]
        assert graph.nodes["main"].state_prompt == ""

    def test_source_metadata_captured(self, sample_retell_llm_config):
        importer = RetellLLMImporter()
        graph = importer.import_agent(sample_retell_llm_config)

        assert graph.source_metadata["llm_id"] == "llm_abc123def456"
        assert graph.source_metadata["model"] == "gpt-4o"
        assert "Hello!" in graph.source_metadata["begin_message"]

    def test_get_info(self):
        importer = RetellLLMImporter()
        info = importer.get_info()

        assert info.source_type == "retell-llm"
        assert "Retell LLM" in info.description
        assert "*.json" in info.file_patterns

    def test_tools_imported(self, sample_retell_llm_config):
        graph = RetellLLMImporter().import_agent(sample_retell_llm_config)

        main = graph.nodes["main"]
        assert [t.name for t in main.tools] == [
            "lookup_patient",
            "get_available_slots",
            "book_appointment",
        ]
        conditions = {t.target_node_id: t.condition.value for t in main.transitions}
        assert conditions["end_call"].startswith("End the call when the conversation is complete")
        assert (
            conditions["transfer_to_nurse"] == "Transfer the call to a nurse for medical questions."
        )

    def test_rejects_multi_prompt_agent(self, sample_retell_llm_config):
        config = {
            **sample_retell_llm_config,
            "states": [{"name": "greeting", "state_prompt": "Greet.", "edges": [], "tools": []}],
        }

        with pytest.raises(ValueError, match="Convert to conversation flow"):
            RetellLLMImporter().import_agent(config)

    def test_rejects_wrapped_multi_prompt_agent(self):
        config = {"retellLlmData": {"general_prompt": "Hi.", "states": [{"name": "a"}]}}

        assert RetellLLMImporter().can_import(config) is True
        with pytest.raises(ValueError, match="multi-prompt"):
            RetellLLMImporter().import_agent(config)

    def test_empty_states_is_single_prompt(self):
        graph = RetellLLMImporter().import_agent({"general_prompt": "Hi.", "states": []})

        assert set(graph.nodes) == {"main"}

    def test_tool_parameters_imported(self, sample_retell_llm_config):
        importer = RetellLLMImporter()
        graph = importer.import_agent(sample_retell_llm_config)

        lookup_tool = next(t for t in graph.nodes["main"].tools if t.name == "lookup_patient")
        assert lookup_tool.parameters is not None
        assert "properties" in lookup_tool.parameters
        assert "full_name" in lookup_tool.parameters["properties"]


class TestRetellLLMDashboardExport:
    """Tests for Retell LLM dashboard export format (wrapped in retellLlmData)."""

    def test_can_import_wrapped_format(self, sample_retell_llm_dashboard_export):
        importer = RetellLLMImporter()
        assert importer.can_import(sample_retell_llm_dashboard_export) is True

    def test_can_import_wrapped_format_path(self, sample_retell_llm_dashboard_export_path):
        importer = RetellLLMImporter()
        assert importer.can_import(sample_retell_llm_dashboard_export_path) is True

    def test_import_agent_from_wrapped_format(self, sample_retell_llm_dashboard_export):
        graph = RetellLLMImporter().import_agent(sample_retell_llm_dashboard_export)

        assert graph.source_type == "retell-llm"
        assert graph.entry_node_id == "main"
        assert set(graph.nodes) == {"main", "end_call", "transfer_to_nurse"}

    def test_wrapped_format_metadata(self, sample_retell_llm_dashboard_export):
        importer = RetellLLMImporter()
        graph = importer.import_agent(sample_retell_llm_dashboard_export)

        assert graph.source_metadata["llm_id"] == "llm_abc123def456"
        assert graph.source_metadata["model"] == "gpt-4o"

    def test_ambiguous_config_raises_error(self):
        """Config with LLM fields at both top level and in retellLlmData should error."""

        ambiguous_config = {
            "general_prompt": "Top level prompt",
            "retellLlmData": {
                "general_prompt": "Wrapped prompt",
                "llm_id": "llm_123",
            },
        }

        importer = RetellLLMImporter()
        with pytest.raises(ValueError, match="[Aa]mbiguous"):
            importer.import_agent(ambiguous_config)

    def test_ambiguous_config_can_import_returns_false(self):
        """can_import should return False for ambiguous configs."""

        ambiguous_config = {
            "llm_id": "top_level_id",
            "retellLlmData": {
                "general_prompt": "Wrapped prompt",
            },
        }

        importer = RetellLLMImporter()
        assert importer.can_import(ambiguous_config) is False

    def test_end_call_tool_gets_correct_type(self):
        """Tools named end_call should become a synthetic node with type='end_call'."""

        config = {
            "general_prompt": "You are a helpful agent.",
            "general_tools": [
                {"type": "custom", "name": "end_call", "description": ""},
            ],
        }

        importer = RetellLLMImporter()
        graph = importer.import_agent(config)
        # end_call tool is now on the synthetic node, not main
        tool = graph.nodes["end_call"].tools[0]
        assert tool.name == "end_call"
        assert tool.type == "end_call"

    def test_transfer_call_tool_gets_correct_type(self):
        """transfer_call_to_* tools should become synthetic nodes."""

        config = {
            "general_prompt": "You are a helpful agent.",
            "general_tools": [
                {
                    "type": "custom",
                    "name": "transfer_call_to_person",
                    "description": "Transfer the call",
                },
            ],
        }

        importer = RetellLLMImporter()
        graph = importer.import_agent(config)
        # transfer tool is now on the synthetic node
        tool = graph.nodes["transfer_call_to_person"].tools[0]
        assert tool.name == "transfer_call_to_person"
        assert tool.type == "transfer_call"

    def test_custom_tool_keeps_custom_type(self):
        """Regular custom tools should keep type='custom'."""

        config = {
            "general_prompt": "You are a helpful agent.",
            "general_tools": [
                {
                    "type": "custom",
                    "name": "lookup_patient",
                    "description": "Look up a patient",
                },
            ],
        }

        importer = RetellLLMImporter()
        graph = importer.import_agent(config)
        tool = graph.nodes["main"].tools[0]
        assert tool.name == "lookup_patient"
        assert tool.type == "custom"

    def test_end_call_tool_creates_end_node_with_one_edge(self):
        config = {
            "general_prompt": "You are a helpful agent.",
            "general_tools": [
                {"type": "end_call", "name": "end_call", "description": "End the call."},
                {"type": "custom", "name": "lookup", "description": "Look up data."},
            ],
        }

        graph = RetellLLMImporter().import_agent(config)

        end_node = graph.nodes["end_call"]
        assert end_node.is_end_node()
        assert end_node.state_prompt == ""
        assert end_node.transitions == []
        main = graph.nodes["main"]
        assert [
            (t.target_node_id, t.condition.type, t.condition.value) for t in main.transitions
        ] == [("end_call", "llm_prompt", "End the call.")]
        assert [t.name for t in main.tools] == ["lookup"]

    def test_transfer_call_tool_creates_transfer_node(self):
        config = {
            "general_prompt": "You are a helpful agent.",
            "general_tools": [
                {
                    "type": "transfer_call",
                    "name": "transfer_to_nurse",
                    "description": "Transfer to a nurse.",
                },
            ],
        }

        graph = RetellLLMImporter().import_agent(config)

        assert graph.nodes["transfer_to_nurse"].is_transfer_node()
        assert [t.target_node_id for t in graph.nodes["main"].transitions] == ["transfer_to_nurse"]

    def test_extract_agent_envelope(self):
        """_extract_agent_envelope filters LLM keys, keeps agent fields."""

        config = {
            "voice_id": "voice_abc",
            "language": "en-US",
            "agent_name": "My Agent",
            "general_prompt": "You are helpful.",
            "llm_id": "llm_123",
            "model": "gpt-4o",
            "begin_message": "Hello!",
            "general_tools": [],
            "states": [],
            "retellLlmData": {"nested": "data"},
        }

        envelope = _extract_agent_envelope(config)
        assert envelope["voice_id"] == "voice_abc"
        assert envelope["language"] == "en-US"
        assert envelope["agent_name"] == "My Agent"
        # LLM keys should be filtered out
        assert "general_prompt" not in envelope
        assert "llm_id" not in envelope
        assert "model" not in envelope
        assert "begin_message" not in envelope
        assert "general_tools" not in envelope
        assert "states" not in envelope
        assert "retellLlmData" not in envelope

    def test_agent_envelope_stored_in_metadata(self):
        """Full agent export -> agent_envelope in source_metadata."""

        config = {
            "voice_id": "voice_xyz",
            "language": "ja-JP",
            "general_prompt": "You are a helpful agent.",
            "model": "gpt-4o",
            "general_tools": [],
        }

        importer = RetellLLMImporter()
        graph = importer.import_agent(config)

        assert "agent_envelope" in graph.source_metadata
        envelope = graph.source_metadata["agent_envelope"]
        assert envelope["voice_id"] == "voice_xyz"
        assert envelope["language"] == "ja-JP"
        assert "general_prompt" not in envelope


class TestRetellLLMStartSpeaker:
    def test_start_speaker_surfaced_from_envelope(self, sample_retell_llm_config):
        config = {**sample_retell_llm_config, "start_speaker": "user"}

        graph = RetellLLMImporter().import_agent(config)

        assert graph.source_metadata["start_speaker"] == "user"
        assert graph.source_metadata["agent_envelope"]["start_speaker"] == "user"

    def test_no_start_speaker_when_absent(self, sample_retell_llm_config):
        graph = RetellLLMImporter().import_agent(sample_retell_llm_config)

        assert "start_speaker" not in graph.source_metadata
