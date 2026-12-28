"""Tests for voicetest.importers.retell module."""

from pathlib import Path

import pytest

from voicetest.exporters.retell_cf import export_retell_cf
from voicetest.importers.retell import RetellImporter
from voicetest.models.agent import NodeType


class TestRetellImporter:
    """Tests for Retell JSON importer."""

    def test_source_type(self):
        importer = RetellImporter()
        assert importer.source_type == "retell"

    def test_can_import_dict(self, sample_retell_config):
        importer = RetellImporter()
        assert importer.can_import(sample_retell_config) is True

    def test_can_import_file_path(self, sample_retell_config_path):
        importer = RetellImporter()
        assert importer.can_import(sample_retell_config_path) is True
        assert importer.can_import(str(sample_retell_config_path)) is True

    def test_can_import_rejects_non_retell(self):
        importer = RetellImporter()
        # Missing required fields
        assert importer.can_import({"some": "config"}) is False
        assert importer.can_import({"nodes": []}) is False  # Missing start_node_id
        assert importer.can_import({"start_node_id": "x"}) is False  # Missing nodes

    def test_import_agent_from_dict(self, sample_retell_config):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config)

        assert graph.source_type == "retell"
        assert graph.entry_node_id == "greeting"
        assert len(graph.nodes) == 4
        assert "greeting" in graph.nodes
        assert "billing" in graph.nodes
        assert "support" in graph.nodes
        assert "end_call" in graph.nodes

    def test_import_agent_from_path(self, sample_retell_config_path):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_path)

        assert graph.source_type == "retell"
        assert graph.entry_node_id == "greeting"

    def test_node_instructions_imported(self, sample_retell_config):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config)

        greeting = graph.nodes["greeting"]
        assert "Greet the customer" in greeting.state_prompt

        billing = graph.nodes["billing"]
        assert "billing inquiry" in billing.state_prompt

    def test_transitions_imported(self, sample_retell_config):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config)

        greeting = graph.nodes["greeting"]
        assert len(greeting.transitions) == 2

        targets = [t.target_node_id for t in greeting.transitions]
        assert "billing" in targets
        assert "support" in targets

    def test_transition_conditions_imported(self, sample_retell_config):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config)

        greeting = graph.nodes["greeting"]
        billing_transition = next(t for t in greeting.transitions if t.target_node_id == "billing")
        assert billing_transition.condition.type == "llm_prompt"
        assert "billing" in billing_transition.condition.value.lower()

    def test_source_metadata_captured(self, sample_retell_config):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config)

        assert graph.source_metadata["conversation_flow_id"] == "test-flow-001"

    def test_node_metadata_captured(self, sample_retell_config):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config)

        greeting = graph.nodes["greeting"]
        assert greeting.metadata["retell_type"] == "conversation"

    def test_get_info(self):
        importer = RetellImporter()
        info = importer.get_info()

        assert info.source_type == "retell"
        assert "Retell" in info.description
        assert "*.json" in info.file_patterns


class TestRetellImporterComplex:
    """Tests for Retell importer with complex configuration including tools."""

    def test_import_complex_config(self, sample_retell_config_complex):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_complex)

        assert graph.source_type == "retell"
        assert graph.entry_node_id == "greeting"
        assert len(graph.nodes) == 11

    def test_tools_imported(self, sample_retell_config_complex):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_complex)

        greeting = graph.nodes["greeting"]
        assert greeting.tools is not None
        assert len(greeting.tools) == 6

        tool_names = [t.name for t in greeting.tools]
        assert "lookup_patient" in tool_names
        assert "get_available_slots" in tool_names
        assert "book_appointment" in tool_names
        assert "cancel_appointment" in tool_names
        assert "end_call" in tool_names
        assert "transfer_to_nurse" in tool_names

    def test_tool_parameters_imported(self, sample_retell_config_complex):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_complex)

        greeting = graph.nodes["greeting"]
        lookup_tool = next(t for t in greeting.tools if t.name == "lookup_patient")
        assert lookup_tool.parameters is not None
        assert "properties" in lookup_tool.parameters
        assert "full_name" in lookup_tool.parameters["properties"]
        assert "date_of_birth" in lookup_tool.parameters["properties"]

    def test_global_prompt_stored_separately(self, sample_retell_config_complex):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_complex)

        greeting = graph.nodes["greeting"]
        # state_prompt has only node-specific instructions
        assert "Greet the caller warmly" in greeting.state_prompt
        # general_prompt stored in source_metadata (not merged)
        assert "professional medical receptionist" in graph.source_metadata.get(
            "general_prompt", ""
        )

    def test_source_metadata_includes_model_settings(self, sample_retell_config_complex):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_complex)

        assert graph.source_metadata["conversation_flow_id"] == "cf_healthcare_001"
        assert graph.source_metadata["version"] == 2
        assert graph.source_metadata["model_temperature"] == 0.7
        assert graph.source_metadata["tool_call_strict_mode"] is True
        assert graph.source_metadata["start_speaker"] == "agent"

    def test_source_metadata_includes_model_choice(self, sample_retell_config_complex):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_complex)

        model_choice = graph.source_metadata["model_choice"]
        assert model_choice["type"] == "cascading"
        assert model_choice["model"] == "gpt-4.1"
        assert model_choice["high_priority"] is True

    def test_source_metadata_includes_model_config(self, sample_retell_config_complex):
        model_config = {"type": "cascading", "primary": {"model": "gpt-5.1"}, "temperature": 0.3}
        config = {**sample_retell_config_complex, "model_config": model_config}
        config.pop("model_choice")

        graph = RetellImporter().import_agent(config)

        assert graph.source_metadata["model_config"] == model_config
        assert graph.default_model == "gpt-5.1"

    def test_source_metadata_includes_knowledge_bases(self, sample_retell_config_complex):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_complex)

        kb_ids = graph.source_metadata["knowledge_base_ids"]
        assert "kb_office_policies" in kb_ids
        assert "kb_insurance_info" in kb_ids

    def test_source_metadata_includes_dynamic_variables(self, sample_retell_config_complex):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_complex)

        vars = graph.source_metadata["default_dynamic_variables"]
        assert vars["office_name"] == "Acme Healthcare"
        assert vars["office_hours"] == "Monday-Friday 8am-6pm"
        assert vars["office_phone"] == "555-123-4567"

    def test_all_nodes_have_same_tools(self, sample_retell_config_complex):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_complex)

        for node in graph.nodes.values():
            assert len(node.tools) == 6


class TestRetellImporterTransferMetadata:
    """Tests for CF importer preserving transfer tool metadata."""

    def test_cf_importer_preserves_transfer_metadata(self):
        """CF import with transfer_call tool -> transfer_destination in tool metadata."""

        config = {
            "start_node_id": "main",
            "nodes": [
                {
                    "id": "main",
                    "type": "conversation",
                    "instruction": {"type": "prompt", "text": "Help the user."},
                    "edges": [],
                },
            ],
            "tools": [
                {
                    "type": "transfer_call",
                    "name": "transfer_to_billing",
                    "description": "Transfer to billing",
                    "transfer_destination": {
                        "type": "predefined",
                        "number": "+18005551234",
                    },
                    "transfer_option": {
                        "type": "warm_transfer",
                        "agent_detection_timeout_ms": 30000,
                    },
                },
            ],
        }

        importer = RetellImporter()
        graph = importer.import_agent(config)

        main_node = graph.nodes["main"]
        transfer_tool = next(t for t in main_node.tools if t.name == "transfer_to_billing")
        assert transfer_tool.metadata["transfer_destination"]["number"] == "+18005551234"
        assert transfer_tool.metadata["transfer_option"]["type"] == "warm_transfer"


class TestRetellImporterDisplayPosition:
    """Tests for importing display_position data from Retell CF."""

    def test_display_position_preserved_on_import(self):
        """Nodes with display_position in JSON have it stored in metadata."""
        config = {
            "start_node_id": "greeting",
            "nodes": [
                {
                    "id": "greeting",
                    "type": "conversation",
                    "instruction": {"type": "prompt", "text": "Hello."},
                    "edges": [],
                    "display_position": {"x": 100, "y": 200},
                },
                {
                    "id": "farewell",
                    "type": "conversation",
                    "instruction": {"type": "prompt", "text": "Bye."},
                    "edges": [],
                    "display_position": {"x": 600, "y": 200},
                },
            ],
        }

        importer = RetellImporter()
        graph = importer.import_agent(config)

        assert graph.nodes["greeting"].metadata["display_position"] == {"x": 100, "y": 200}
        assert graph.nodes["farewell"].metadata["display_position"] == {"x": 600, "y": 200}

    def test_display_position_absent_not_in_metadata(self):
        """Nodes without display_position don't have it in metadata."""
        config = {
            "start_node_id": "main",
            "nodes": [
                {
                    "id": "main",
                    "type": "conversation",
                    "instruction": {"type": "prompt", "text": "Hi."},
                    "edges": [],
                },
            ],
        }

        importer = RetellImporter()
        graph = importer.import_agent(config)

        assert "display_position" not in graph.nodes["main"].metadata

    def test_begin_tag_display_position_preserved(self):
        """begin_tag_display_position at flow level is stored in source_metadata."""
        config = {
            "start_node_id": "main",
            "nodes": [
                {
                    "id": "main",
                    "type": "conversation",
                    "instruction": {"type": "prompt", "text": "Hi."},
                    "edges": [],
                },
            ],
            "begin_tag_display_position": {"x": -150, "y": 0},
        }

        importer = RetellImporter()
        graph = importer.import_agent(config)

        assert graph.source_metadata["begin_tag_display_position"] == {"x": -150, "y": 0}

    def test_begin_tag_display_position_absent(self):
        """When begin_tag_display_position is missing, it's not in source_metadata."""
        config = {
            "start_node_id": "main",
            "nodes": [
                {
                    "id": "main",
                    "type": "conversation",
                    "instruction": {"type": "prompt", "text": "Hi."},
                    "edges": [],
                },
            ],
        }

        importer = RetellImporter()
        graph = importer.import_agent(config)

        assert "begin_tag_display_position" not in graph.source_metadata


class TestRetellImporterLogicSplit:
    """Tests for Retell CF importer handling logic split nodes (no instruction)."""

    def test_import_config_with_logic_split(self, sample_retell_config_logic_split):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_logic_split)

        assert graph.source_type == "retell"
        assert graph.entry_node_id == "greeting"
        assert len(graph.nodes) == 5

    def test_logic_split_node_has_empty_prompt(self, sample_retell_config_logic_split):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_logic_split)

        router = graph.nodes["router"]
        assert router.state_prompt == ""

    def test_logic_split_node_preserves_type_metadata(self, sample_retell_config_logic_split):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_logic_split)

        router = graph.nodes["router"]
        assert router.metadata["retell_type"] == "logic_split"
        assert router.metadata["name"] == "Account Type Router"

    def test_logic_split_node_preserves_display_position(self, sample_retell_config_logic_split):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_logic_split)

        router = graph.nodes["router"]
        assert router.metadata["display_position"] == {"x": 300, "y": 150}

    def test_logic_split_edges_imported(self, sample_retell_config_logic_split):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_logic_split)

        router = graph.nodes["router"]
        assert len(router.transitions) == 2
        targets = {t.target_node_id for t in router.transitions}
        assert targets == {"premium_support", "standard_support"}

    def test_logic_split_edge_conditions_are_equations(self, sample_retell_config_logic_split):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_logic_split)

        router = graph.nodes["router"]
        for transition in router.transitions:
            assert transition.condition.type == "equation"

    def test_logic_split_equation_clauses_preserved(self, sample_retell_config_logic_split):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_logic_split)

        router = graph.nodes["router"]
        premium_transition = next(
            t for t in router.transitions if t.target_node_id == "premium_support"
        )
        assert len(premium_transition.condition.equations) == 1
        clause = premium_transition.condition.equations[0]
        assert clause.left == "account_type"
        assert clause.operator == "=="
        assert clause.right == "premium"

    def test_logic_split_equation_value_readable(self, sample_retell_config_logic_split):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_logic_split)

        router = graph.nodes["router"]
        premium_transition = next(
            t for t in router.transitions if t.target_node_id == "premium_support"
        )
        assert "account_type" in premium_transition.condition.value
        assert "premium" in premium_transition.condition.value

    def test_logic_split_from_file_path(self, sample_retell_config_logic_split_path):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_logic_split_path)

        assert "router" in graph.nodes
        assert graph.nodes["router"].state_prompt == ""

    def test_conversation_nodes_unaffected(self, sample_retell_config_logic_split):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_logic_split)

        assert "Greet the caller" in graph.nodes["greeting"].state_prompt
        assert "premium-tier" in graph.nodes["premium_support"].state_prompt
        assert "standard support" in graph.nodes["standard_support"].state_prompt.lower()
        assert "Thank the caller" in graph.nodes["farewell"].state_prompt


class TestRetellImporterElseEdge:
    """Tests for Retell CF importer handling else_edge on logic/branch nodes."""

    def test_else_edge_imported_as_always_transition(self):
        config = {
            "start_node_id": "greeting",
            "nodes": [
                {
                    "id": "greeting",
                    "type": "conversation",
                    "instruction": {"type": "prompt", "text": "Hello."},
                    "edges": [
                        {
                            "id": "edge-1",
                            "destination_node_id": "router",
                            "transition_condition": {"type": "prompt", "prompt": "Ready"},
                        }
                    ],
                },
                {
                    "id": "router",
                    "type": "branch",
                    "edges": [
                        {
                            "id": "edge-2",
                            "destination_node_id": "premium",
                            "transition_condition": {
                                "type": "equation",
                                "equations": [
                                    {"left": "tier", "operator": "==", "right": "premium"}
                                ],
                            },
                        },
                    ],
                    "else_edge": {
                        "id": "edge-else",
                        "destination_node_id": "fallback",
                        "transition_condition": {
                            "type": "prompt",
                            "prompt": "Else",
                        },
                    },
                },
                {
                    "id": "premium",
                    "type": "conversation",
                    "instruction": {"type": "prompt", "text": "Premium."},
                    "edges": [],
                },
                {
                    "id": "fallback",
                    "type": "conversation",
                    "instruction": {"type": "prompt", "text": "Fallback."},
                    "edges": [],
                },
            ],
        }
        importer = RetellImporter()
        graph = importer.import_agent(config)

        router = graph.nodes["router"]
        assert len(router.transitions) == 2

        else_transition = router.transitions[-1]
        assert else_transition.target_node_id == "fallback"
        assert else_transition.condition.type == "always"

    def test_else_edge_appended_after_equation_edges(self):
        config = {
            "start_node_id": "router",
            "nodes": [
                {
                    "id": "router",
                    "type": "branch",
                    "edges": [
                        {
                            "id": "edge-1",
                            "destination_node_id": "a",
                            "transition_condition": {
                                "type": "equation",
                                "equations": [{"left": "x", "operator": "==", "right": "1"}],
                            },
                        },
                        {
                            "id": "edge-2",
                            "destination_node_id": "b",
                            "transition_condition": {
                                "type": "equation",
                                "equations": [{"left": "x", "operator": "==", "right": "2"}],
                            },
                        },
                    ],
                    "else_edge": {
                        "id": "edge-else",
                        "destination_node_id": "c",
                        "transition_condition": {"type": "prompt", "prompt": "Else"},
                    },
                },
                {
                    "id": "a",
                    "type": "conversation",
                    "instruction": {"type": "prompt", "text": "A."},
                    "edges": [],
                },
                {
                    "id": "b",
                    "type": "conversation",
                    "instruction": {"type": "prompt", "text": "B."},
                    "edges": [],
                },
                {
                    "id": "c",
                    "type": "conversation",
                    "instruction": {"type": "prompt", "text": "C."},
                    "edges": [],
                },
            ],
        }
        importer = RetellImporter()
        graph = importer.import_agent(config)

        router = graph.nodes["router"]
        assert len(router.transitions) == 3
        assert router.transitions[0].condition.type == "equation"
        assert router.transitions[1].condition.type == "equation"
        assert router.transitions[2].condition.type == "always"
        assert router.transitions[2].target_node_id == "c"


class TestRetellImporterMustacheStripping:
    """Tests for stripping {{}} from equation variable names during import."""

    def test_mustache_stripped_from_equation_left(self):
        config = {
            "start_node_id": "router",
            "nodes": [
                {
                    "id": "router",
                    "type": "branch",
                    "edges": [
                        {
                            "id": "edge-1",
                            "destination_node_id": "target",
                            "transition_condition": {
                                "type": "equation",
                                "equations": [
                                    {
                                        "left": "{{patient_is_minor}}",
                                        "operator": "==",
                                        "right": "True",
                                    }
                                ],
                            },
                        },
                    ],
                },
                {
                    "id": "target",
                    "type": "conversation",
                    "instruction": {"type": "prompt", "text": "Target."},
                    "edges": [],
                },
            ],
        }
        importer = RetellImporter()
        graph = importer.import_agent(config)

        clause = graph.nodes["router"].transitions[0].condition.equations[0]
        assert clause.left == "patient_is_minor"

    def test_variable_reference_kept_on_equation_right(self):
        config = {
            "start_node_id": "router",
            "nodes": [
                {
                    "id": "router",
                    "type": "branch",
                    "edges": [
                        {
                            "id": "edge-1",
                            "destination_node_id": "target",
                            "transition_condition": {
                                "type": "equation",
                                "equations": [
                                    {
                                        "left": "status",
                                        "operator": "==",
                                        "right": "{{expected_status}}",
                                    }
                                ],
                            },
                        },
                    ],
                },
                {
                    "id": "target",
                    "type": "conversation",
                    "instruction": {"type": "prompt", "text": "Target."},
                    "edges": [],
                },
            ],
        }
        importer = RetellImporter()
        graph = importer.import_agent(config)

        clause = graph.nodes["router"].transitions[0].condition.equations[0]
        assert clause.right == "{{expected_status}}"
        exported = export_retell_cf(graph)
        router = next(n for n in exported["nodes"] if n["id"] == "router")
        assert router["edges"][0]["transition_condition"]["equations"][0] == {
            "left": "{{status}}",
            "operator": "==",
            "right": "{{expected_status}}",
        }

    def test_plain_values_unchanged(self):
        config = {
            "start_node_id": "router",
            "nodes": [
                {
                    "id": "router",
                    "type": "branch",
                    "edges": [
                        {
                            "id": "edge-1",
                            "destination_node_id": "target",
                            "transition_condition": {
                                "type": "equation",
                                "equations": [
                                    {
                                        "left": "account_type",
                                        "operator": "==",
                                        "right": "premium",
                                    }
                                ],
                            },
                        },
                    ],
                },
                {
                    "id": "target",
                    "type": "conversation",
                    "instruction": {"type": "prompt", "text": "Target."},
                    "edges": [],
                },
            ],
        }
        importer = RetellImporter()
        graph = importer.import_agent(config)

        clause = graph.nodes["router"].transitions[0].condition.equations[0]
        assert clause.left == "account_type"
        assert clause.right == "premium"


class TestRetellImporterExtractDynamicVariables:
    """Tests for importing extract_dynamic_variables nodes."""

    def test_import_extract_node_preserves_variables(self, sample_retell_config_extract_variables):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_extract_variables)

        extract_node = graph.nodes["extract_dob"]
        assert len(extract_node.variables_to_extract) == 3
        assert extract_node.variables_to_extract[0].name == "dob_month"
        assert extract_node.variables_to_extract[0].description == (
            "The month of birth as a number 1-12. Convert month names to numbers "
            "(January=1, February=2, ... December=12). If no date was provided, use 0."
        )
        assert extract_node.variables_to_extract[0].type == "string"
        assert extract_node.variables_to_extract[0].choices == []

    def test_extract_node_retell_type_metadata(self, sample_retell_config_extract_variables):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_extract_variables)

        extract_node = graph.nodes["extract_dob"]
        assert extract_node.metadata["retell_type"] == "extract_dynamic_variables"

    def test_extract_node_has_equation_edges(self, sample_retell_config_extract_variables):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_extract_variables)

        extract_node = graph.nodes["extract_dob"]
        equation_transitions = [
            t for t in extract_node.transitions if t.condition.type == "equation"
        ]
        assert len(equation_transitions) == 1
        assert len(equation_transitions[0].condition.equations) == 3

    def test_extract_node_has_else_edge(self, sample_retell_config_extract_variables):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_extract_variables)

        extract_node = graph.nodes["extract_dob"]
        always_transitions = [t for t in extract_node.transitions if t.condition.type == "always"]
        assert len(always_transitions) == 1
        assert always_transitions[0].target_node_id == "dob_retry"

    def test_extract_node_is_extract_node(self, sample_retell_config_extract_variables):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_extract_variables)

        assert graph.nodes["extract_dob"].is_extract_node() is True
        assert graph.nodes["ask_dob"].is_extract_node() is False

    def test_full_graph_structure(self, sample_retell_config_extract_variables):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_extract_variables)

        assert len(graph.nodes) == 4
        assert graph.entry_node_id == "ask_dob"
        assert "extract_dob" in graph.nodes
        assert "dob_match" in graph.nodes
        assert "dob_retry" in graph.nodes


class TestRetellImporterFunctionNode:
    """Tests for Retell CF importer handling function (tool-call) nodes.

    Voicetest does not execute the underlying tool — see
    voicetestdev/voicetest#51 — but the importer must still map the
    Retell `function` type, preserve the tool definitions, and keep the
    else_edge so the engine can route through.
    """

    def test_import_config_with_function_node(self, sample_retell_config_function_node):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_function_node)

        assert graph.source_type == "retell"
        assert graph.entry_node_id == "greeting"
        assert "submit_order" in graph.nodes

    def test_function_node_imports_with_function_type(self, sample_retell_config_function_node):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_function_node)

        submit_order = graph.nodes["submit_order"]
        assert submit_order.node_type == NodeType.FUNCTION
        assert submit_order.is_function_node()

    def test_function_node_preserves_retell_type_metadata(self, sample_retell_config_function_node):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_function_node)

        submit_order = graph.nodes["submit_order"]
        assert submit_order.metadata["retell_type"] == "function"
        assert submit_order.metadata["name"] == "Submit Order to Kitchen"

    def test_function_node_else_edge_imported_as_always_transition(
        self, sample_retell_config_function_node
    ):
        """else_edge becomes an `always`-type transition the engine can follow."""
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_function_node)

        transitions = graph.nodes["submit_order"].transitions
        always_transitions = [t for t in transitions if t.condition.type == "always"]
        assert len(always_transitions) == 1
        assert always_transitions[0].target_node_id == "confirm_order"

    def test_tool_definition_imported_onto_every_node(self, sample_retell_config_function_node):
        """Retell's top-level tools array attaches to every node (current behavior)."""
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_function_node)

        tools = graph.nodes["submit_order"].tools
        assert len(tools) == 1
        assert tools[0].name == "submit-order-to-kitchen"
        assert tools[0].tool_id == "tool_order_001"
        assert tools[0].url == "https://example.invalid/orders"


class TestRetellImporterNodeTypeAliases:
    """Newer Retell CF exports emit `branch` and `function` node types that
    older versions of voicetest's importer silently treated as conversation
    nodes — wrong behavior, no error. These tests pin the correct mapping.
    """

    def _cf_with_node(self, node: dict) -> dict:
        return {
            "conversation_flow_id": "cf-1",
            "start_node_id": "n",
            "nodes": [node],
            "tools": [],
        }

    def test_branch_node_imports_as_logic(self):
        """Retell's `branch` type is the equation-router shape — map to LOGIC."""
        importer = RetellImporter()
        cf = self._cf_with_node(
            {
                "id": "n",
                "type": "branch",
                "edges": [],
                "else_edge": {
                    "id": "e1",
                    "destination_node_id": "n",
                    "transition_condition": {"type": "prompt", "prompt": "Else"},
                },
            }
        )

        graph = importer.import_agent(cf)

        assert graph.nodes["n"].is_logic_node()

    def test_function_node_imports_as_function(self):
        """Retell's `function` (tool-call) type gets its own NodeType."""
        importer = RetellImporter()
        cf = self._cf_with_node(
            {
                "id": "n",
                "type": "function",
                "tool_id": "tool-1",
                "tool_type": "local",
                "edges": [],
                "else_edge": {
                    "id": "e1",
                    "destination_node_id": "n",
                    "transition_condition": {"type": "prompt", "prompt": "Else"},
                },
            }
        )

        graph = importer.import_agent(cf)

        assert graph.nodes["n"].node_type == NodeType.FUNCTION
        assert graph.nodes["n"].is_function_node()


class TestRetellImporterOperatorField:
    """Tests for importing the operator field on equation transition conditions."""

    def test_and_operator_imported(self):
        config = {
            "start_node_id": "router",
            "nodes": [
                {
                    "id": "router",
                    "type": "branch",
                    "edges": [
                        {
                            "id": "edge-1",
                            "destination_node_id": "target",
                            "transition_condition": {
                                "type": "equation",
                                "operator": "&&",
                                "equations": [
                                    {"left": "x", "operator": "==", "right": "1"},
                                    {"left": "y", "operator": "==", "right": "2"},
                                ],
                            },
                        },
                    ],
                },
                {
                    "id": "target",
                    "type": "conversation",
                    "instruction": {"type": "prompt", "text": "Target."},
                    "edges": [],
                },
            ],
        }
        importer = RetellImporter()
        graph = importer.import_agent(config)

        condition = graph.nodes["router"].transitions[0].condition
        assert condition.logical_operator == "and"

    def test_or_operator_imported(self):
        config = {
            "start_node_id": "router",
            "nodes": [
                {
                    "id": "router",
                    "type": "branch",
                    "edges": [
                        {
                            "id": "edge-1",
                            "destination_node_id": "target",
                            "transition_condition": {
                                "type": "equation",
                                "operator": "||",
                                "equations": [
                                    {"left": "x", "operator": "==", "right": "1"},
                                    {"left": "y", "operator": "==", "right": "2"},
                                ],
                            },
                        },
                    ],
                },
                {
                    "id": "target",
                    "type": "conversation",
                    "instruction": {"type": "prompt", "text": "Target."},
                    "edges": [],
                },
            ],
        }
        importer = RetellImporter()
        graph = importer.import_agent(config)

        condition = graph.nodes["router"].transitions[0].condition
        assert condition.logical_operator == "or"

    def test_no_operator_defaults_to_and(self):
        config = {
            "start_node_id": "router",
            "nodes": [
                {
                    "id": "router",
                    "type": "branch",
                    "edges": [
                        {
                            "id": "edge-1",
                            "destination_node_id": "target",
                            "transition_condition": {
                                "type": "equation",
                                "equations": [
                                    {"left": "x", "operator": "==", "right": "1"},
                                ],
                            },
                        },
                    ],
                },
                {
                    "id": "target",
                    "type": "conversation",
                    "instruction": {"type": "prompt", "text": "Target."},
                    "edges": [],
                },
            ],
        }
        importer = RetellImporter()
        graph = importer.import_agent(config)

        condition = graph.nodes["router"].transitions[0].condition
        assert condition.logical_operator == "and"


class TestRetellImporterAlwaysEdge:
    """Tests for importing always_edge on conversation nodes."""

    def test_always_edge_imported_as_always_transition(self):
        config = {
            "start_node_id": "main",
            "nodes": [
                {
                    "id": "main",
                    "type": "conversation",
                    "instruction": {"type": "prompt", "text": "Say goodbye."},
                    "edges": [],
                    "always_edge": {
                        "id": "always-edge-1",
                        "destination_node_id": "end",
                        "transition_condition": {
                            "type": "prompt",
                            "prompt": "Always",
                        },
                    },
                },
                {
                    "id": "end",
                    "type": "end",
                    "instruction": {"type": "prompt", "text": "End."},
                    "edges": [],
                },
            ],
        }
        importer = RetellImporter()
        graph = importer.import_agent(config)

        main = graph.nodes["main"]
        assert len(main.transitions) == 1
        assert main.transitions[0].target_node_id == "end"
        assert main.transitions[0].condition.type == "always"

    def test_always_edge_appended_after_regular_edges(self):
        config = {
            "start_node_id": "main",
            "nodes": [
                {
                    "id": "main",
                    "type": "conversation",
                    "instruction": {"type": "prompt", "text": "Help."},
                    "edges": [
                        {
                            "id": "edge-1",
                            "destination_node_id": "branch",
                            "transition_condition": {
                                "type": "prompt",
                                "prompt": "User needs help",
                            },
                        },
                    ],
                    "always_edge": {
                        "id": "always-edge-1",
                        "destination_node_id": "end",
                        "transition_condition": {
                            "type": "prompt",
                            "prompt": "Always",
                        },
                    },
                },
                {
                    "id": "branch",
                    "type": "conversation",
                    "instruction": {"type": "prompt", "text": "Branch."},
                    "edges": [],
                },
                {
                    "id": "end",
                    "type": "end",
                    "instruction": {"type": "prompt", "text": "End."},
                    "edges": [],
                },
            ],
        }
        importer = RetellImporter()
        graph = importer.import_agent(config)

        main = graph.nodes["main"]
        assert len(main.transitions) == 2
        assert main.transitions[0].condition.type == "llm_prompt"
        assert main.transitions[1].condition.type == "always"
        assert main.transitions[1].target_node_id == "end"

    def test_pharmacy_fixture_always_edge_imported(self):
        """The pharmacy refill agent uses always_edge on conversation nodes."""
        fixture_path = Path("test-data/template_pharmacy_refill_agent_cf.json")
        if not fixture_path.exists():
            pytest.skip("test-data/ fixtures not available (gitignored)")
        importer = RetellImporter()
        graph = importer.import_agent(fixture_path)

        patient_unavailable = graph.nodes["patient_unavailable"]
        assert len(patient_unavailable.transitions) == 1
        assert patient_unavailable.transitions[0].target_node_id == "synth_end_call"
        assert patient_unavailable.transitions[0].condition.type == "always"

        guardian_unavailable = graph.nodes["guardian_unavailable"]
        assert len(guardian_unavailable.transitions) == 1
        assert guardian_unavailable.transitions[0].target_node_id == "synth_end_call"
        assert guardian_unavailable.transitions[0].condition.type == "always"


class TestRetellImporterGlobalNodes:
    """Tests for importing global_node_setting from Retell CF."""

    def test_global_node_setting_imported(self, sample_retell_config_global_nodes):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_global_nodes)

        cancel = graph.nodes["cancel_request"]
        assert cancel.global_node_setting is not None

    def test_global_node_condition_text(self, sample_retell_config_global_nodes):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_global_nodes)

        cancel = graph.nodes["cancel_request"]
        assert cancel.global_node_setting is not None
        assert "cancel" in cancel.global_node_setting.condition.lower()

    def test_global_node_go_back_conditions(self, sample_retell_config_global_nodes):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_global_nodes)

        cancel = graph.nodes["cancel_request"]
        assert cancel.global_node_setting is not None
        assert len(cancel.global_node_setting.go_back_conditions) == 1
        gb = cancel.global_node_setting.go_back_conditions[0]
        assert gb.condition.type == "llm_prompt"
        assert "continue" in gb.condition.value.lower()

    def test_global_node_go_back_condition_id(self, sample_retell_config_global_nodes):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_global_nodes)

        cancel = graph.nodes["cancel_request"]
        assert cancel.global_node_setting is not None
        assert cancel.global_node_setting.go_back_conditions[0].id == "go-back-cancel-1"

    def test_multiple_go_back_conditions(self, sample_retell_config_global_nodes):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_global_nodes)

        specials = graph.nodes["ask_about_specials"]
        assert specials.global_node_setting is not None
        assert len(specials.global_node_setting.go_back_conditions) == 2
        gb_ids = {gb.id for gb in specials.global_node_setting.go_back_conditions}
        assert gb_ids == {"go-back-specials-1", "go-back-specials-2"}

    def test_nodes_without_global_setting_unaffected(self, sample_retell_config_global_nodes):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_global_nodes)

        assert graph.nodes["greeting"].global_node_setting is None
        assert graph.nodes["customize_order"].global_node_setting is None
        assert graph.nodes["confirm_order"].global_node_setting is None
        assert graph.nodes["order_complete"].global_node_setting is None

    def test_global_node_regular_edges_preserved(self, sample_retell_config_global_nodes):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_global_nodes)

        cancel = graph.nodes["cancel_request"]
        assert len(cancel.transitions) == 1
        assert cancel.transitions[0].target_node_id == "order_complete"

    def test_graph_global_nodes_property(self, sample_retell_config_global_nodes):
        importer = RetellImporter()
        graph = importer.import_agent(sample_retell_config_global_nodes)

        global_ids = {n.id for n in graph.global_nodes}
        assert global_ids == {"cancel_request", "ask_about_specials"}

    def test_global_node_with_no_go_back_conditions(self):
        config = {
            "start_node_id": "main",
            "nodes": [
                {
                    "id": "main",
                    "type": "conversation",
                    "instruction": {"type": "prompt", "text": "Hello."},
                    "edges": [],
                },
                {
                    "id": "emergency",
                    "type": "end",
                    "instruction": {"type": "prompt", "text": "Emergency."},
                    "edges": [],
                    "global_node_setting": {
                        "condition": "Caller reports an emergency",
                        "go_back_conditions": [],
                    },
                },
            ],
        }
        importer = RetellImporter()
        graph = importer.import_agent(config)

        emergency = graph.nodes["emergency"]
        assert emergency.global_node_setting is not None
        assert emergency.global_node_setting.condition == "Caller reports an emergency"
        assert emergency.global_node_setting.go_back_conditions == []


class TestRetellImporterWrappedFormat:
    """Tests for importing Retell UI agent wrapper format."""

    def test_can_import_wrapped_format(self, sample_retell_config):
        wrapped = {
            "agent_id": "",
            "response_engine": {"type": "conversation-flow"},
            "conversationFlow": sample_retell_config,
        }
        importer = RetellImporter()
        assert importer.can_import(wrapped) is True

    def test_import_wrapped_format(self, sample_retell_config):
        wrapped = {
            "agent_id": "",
            "response_engine": {"type": "conversation-flow"},
            "conversationFlow": sample_retell_config,
        }
        importer = RetellImporter()
        graph = importer.import_agent(wrapped)

        assert graph.source_type == "retell"
        assert graph.entry_node_id == "greeting"
        assert len(graph.nodes) == 4


class TestRetellImporterNodeSideEffectFields:
    @pytest.fixture
    def graph(self):
        fixture = Path(__file__).parents[2] / "fixtures/retell/sample_config_branch_entry.json"
        return RetellImporter().import_agent(fixture)

    def test_function_node_keeps_tool_binding(self, graph):
        metadata = graph.nodes["post_to_pms"].metadata
        assert metadata["tool_id"] == "tool_note_001"
        assert metadata["wait_for_result"] is True
        assert metadata["speak_during_execution"] is False

    def test_transfer_node_keeps_destination_and_failure_edge(self, graph):
        metadata = graph.nodes["transfer_to_person"].metadata
        assert metadata["transfer_destination"] == {
            "type": "predefined",
            "number": "{{pharmacy_phone}}",
            "extension": "204",
        }
        assert metadata["transfer_option"]["type"] == "cold_transfer"
        assert metadata["transfer_failed_edge"]["destination_node_id"] == "goodbye"
        assert graph.nodes["transfer_to_person"].transitions == []

    def test_tool_keeps_request_settings(self, graph):
        tool = graph.nodes["post_to_pms"].tools[0]
        assert tool.metadata["method"] == "POST"
        assert tool.metadata["headers"] == {"X-Source": "voice"}
        assert tool.metadata["timeout_ms"] == 5000
        assert tool.metadata["response_variables"] == {"note_status": "result.status"}


def _flow(**terminal: object) -> dict:
    return {
        "start_node_id": "main",
        "nodes": [
            {
                "id": "main",
                "type": "conversation",
                "instruction": {"type": "prompt", "text": "Help the caller."},
                "edges": [],
            },
            {
                "id": "bye",
                "type": "end",
                "instruction": {"type": "prompt", "text": "Say goodbye."},
                **terminal,
            },
        ],
    }


class TestRetellSpokenInstructions:
    def test_terminal_node_speaks_only_when_speak_during_execution(self):
        speaking = RetellImporter().import_agent(_flow(speak_during_execution=True))
        silent = RetellImporter().import_agent(_flow(speak_during_execution=False))
        unset = RetellImporter().import_agent(_flow())

        assert speaking.nodes["bye"].state_prompt == "Say goodbye."
        assert silent.nodes["bye"].state_prompt == ""
        assert unset.nodes["bye"].state_prompt == ""

    def test_conversation_node_prompt_is_not_gated(self):
        graph = RetellImporter().import_agent(_flow())

        assert graph.nodes["main"].state_prompt == "Help the caller."

    @pytest.mark.parametrize("speak", [True, False, None])
    def test_terminal_instruction_round_trips(self, speak):
        terminal = {} if speak is None else {"speak_during_execution": speak}
        graph = RetellImporter().import_agent(_flow(**terminal))

        node = next(n for n in export_retell_cf(graph)["nodes"] if n["id"] == "bye")

        assert node["instruction"] == {"type": "prompt", "text": "Say goodbye."}
        assert node.get("speak_during_execution") == speak

    def test_giving_a_silent_terminal_node_a_prompt_makes_it_speak(self):
        graph = RetellImporter().import_agent(_flow(speak_during_execution=False))
        graph.nodes["bye"].state_prompt = "Thank the caller."

        node = next(n for n in export_retell_cf(graph)["nodes"] if n["id"] == "bye")

        assert node["speak_during_execution"] is True
        assert node["instruction"]["text"] == "Thank the caller."

    def test_static_text_instruction_round_trips(self):
        flow = _flow(speak_during_execution=True)
        flow["nodes"][1]["instruction"] = {"type": "static_text", "text": "Goodbye!"}

        graph = RetellImporter().import_agent(flow)
        node = next(n for n in export_retell_cf(graph)["nodes"] if n["id"] == "bye")

        assert graph.nodes["bye"].instruction_type == "static_text"
        assert graph.nodes["main"].instruction_type == "prompt"
        assert node["instruction"] == {"type": "static_text", "text": "Goodbye!"}


class TestRetellToolRequestSettings:
    def test_retry_and_status_variable_round_trip(self):
        tool = {
            "type": "custom",
            "name": "lookup_order",
            "tool_id": "tool_lookup",
            "description": "Look up an order",
            "url": "https://example.com/orders",
            "max_retry": 3,
            "execution_status_variable": "lookup_result",
        }
        graph = RetellImporter().import_agent({**_flow(), "tools": [tool]})

        assert graph.nodes["main"].tools[0].metadata["max_retry"] == 3
        exported = export_retell_cf(graph)["tools"][0]
        assert exported["max_retry"] == 3
        assert exported["execution_status_variable"] == "lookup_result"


VERIFIED_EQUATION = {"left": "{{verified}}", "operator": "==", "right": "false"}


def _global_flow(setting: dict) -> dict:
    flow = _flow()
    flow["nodes"][1]["global_node_setting"] = setting
    return flow


class TestRetellGlobalSettingRoundTrip:
    def test_cool_down_and_other_settings_survive_import_and_export(self):
        setting = {
            "condition": "Caller wants to hang up",
            "cool_down": 3,
            "positive_finetune_examples": [{"transcript": [{"role": "user", "content": "Bye"}]}],
        }
        graph = RetellImporter().import_agent(_global_flow(setting))

        imported = graph.nodes["bye"].global_node_setting
        assert imported is not None
        assert imported.cool_down == 3
        exported = next(n for n in export_retell_cf(graph)["nodes"] if n["id"] == "bye")
        assert exported["global_node_setting"]["cool_down"] == 3
        assert (
            exported["global_node_setting"]["positive_finetune_examples"]
            == setting["positive_finetune_examples"]
        )


class TestRetellTypedGlobalConditions:
    @pytest.mark.parametrize(
        ("condition", "text", "equations"),
        [
            ("Caller wants to hang up", "Caller wants to hang up", 0),
            ({"type": "prompt", "prompt": "Caller wants to hang up"}, "Caller wants to hang up", 0),
            ({"type": "equation", "equations": [VERIFIED_EQUATION], "operator": "&&"}, "", 1),
            (
                {
                    "type": "equation_prompt",
                    "equations": [VERIFIED_EQUATION],
                    "operator": "||",
                    "prompt_condition": {"type": "prompt", "prompt": "Caller wants to hang up"},
                },
                "Caller wants to hang up",
                1,
            ),
        ],
    )
    def test_condition_forms_import(self, condition, text, equations):
        graph = RetellImporter().import_agent(_global_flow({"condition": condition}))

        setting = graph.nodes["bye"].global_node_setting
        assert setting is not None
        assert setting.condition == text
        assert len(setting.equations) == equations
        if equations:
            assert setting.equations[0].left == "verified"

    @pytest.mark.parametrize(
        "condition",
        [
            "Caller wants to hang up",
            {"type": "equation", "equations": [VERIFIED_EQUATION], "operator": "&&"},
            {
                "type": "equation_prompt",
                "equations": [VERIFIED_EQUATION],
                "operator": "||",
                "prompt_condition": {"type": "prompt", "prompt": "Caller wants to hang up"},
            },
        ],
    )
    def test_condition_forms_export_in_the_same_form(self, condition):
        graph = RetellImporter().import_agent(_global_flow({"condition": condition}))

        exported = export_retell_cf(graph)
        bye = next(n for n in exported["nodes"] if n["id"] == "bye")
        written = bye["global_node_setting"]["condition"]
        if isinstance(condition, str):
            assert written == condition
        else:
            assert written["type"] == condition["type"]
            assert written["operator"] == condition["operator"]
            assert written["equations"][0]["operator"] == "=="
            assert written.get("prompt_condition") == condition.get("prompt_condition")

    def test_equation_go_back_keeps_its_equations(self):
        setting = {
            "condition": "Caller asks about billing",
            "go_back_conditions": [
                {
                    "id": "back",
                    "transition_condition": {
                        "type": "equation",
                        "equations": [VERIFIED_EQUATION],
                        "operator": "&&",
                    },
                }
            ],
        }
        graph = RetellImporter().import_agent(_global_flow(setting))

        setting = graph.nodes["bye"].global_node_setting
        assert setting is not None
        go_back = setting.go_back_conditions[0]
        assert go_back.condition.type == "equation"
        assert go_back.condition.equations[0].left == "verified"
        exported = export_retell_cf(graph)
        bye = next(n for n in exported["nodes"] if n["id"] == "bye")
        written = bye["global_node_setting"]["go_back_conditions"][0]["transition_condition"]
        assert written["type"] == "equation"


SMS_NODE = {
    "id": "text_link",
    "type": "sms",
    "name": "Text the link",
    "instruction": {"type": "prompt", "text": "Send the booking link."},
    "success_edge": {
        "id": "sent",
        "destination_node_id": "bye",
        "transition_condition": {"type": "prompt", "prompt": "Sent"},
    },
    "failed_edge": {
        "id": "not_sent",
        "destination_node_id": "main",
        "transition_condition": {"type": "prompt", "prompt": "Failed"},
    },
    "sms_destination": {"type": "caller"},
}


class TestRetellUnsupportedNodes:
    def test_unsupported_node_is_passed_through_and_warned(self, caplog):
        flow = _flow()
        flow["nodes"].append(SMS_NODE)

        with caplog.at_level("WARNING"):
            graph = RetellImporter().import_agent(flow)

        node = graph.nodes["text_link"]
        assert node.node_type == NodeType.FUNCTION
        assert [t.target_node_id for t in node.transitions] == ["bye"]
        assert "sms node text_link is not supported" in caplog.text

    def test_unsupported_node_exports_unchanged(self):
        flow = _flow()
        flow["nodes"].append(SMS_NODE)

        exported = export_retell_cf(RetellImporter().import_agent(flow))

        assert next(n for n in exported["nodes"] if n["id"] == "text_link") == SMS_NODE

    def test_subagent_node_is_a_conversation(self):
        flow = _flow()
        flow["nodes"].append(
            {
                "id": "helper",
                "type": "subagent",
                "instruction": {"type": "prompt", "text": "Answer billing questions."},
                "edges": [],
            }
        )

        node = RetellImporter().import_agent(flow).nodes["helper"]

        assert node.node_type == NodeType.CONVERSATION
        assert node.state_prompt == "Answer billing questions."
