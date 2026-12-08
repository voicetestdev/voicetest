"""Tests for voicetest.models.agent module."""

from typing import Any
from typing import cast

from pydantic import ValidationError
import pytest

from voicetest.models.agent import AgentGraph
from voicetest.models.agent import AgentNode
from voicetest.models.agent import EquationClause
from voicetest.models.agent import GlobalMetric
from voicetest.models.agent import GlobalNodeSetting
from voicetest.models.agent import GoBackCondition
from voicetest.models.agent import MetricsConfig
from voicetest.models.agent import NodeType
from voicetest.models.agent import ToolDefinition
from voicetest.models.agent import Transition
from voicetest.models.agent import TransitionCondition
from voicetest.models.agent import VariableExtraction
from voicetest.models.agent import infer_node_type


class TestTransitionCondition:
    """Tests for TransitionCondition model."""

    def test_create_llm_prompt_condition(self):
        condition = TransitionCondition(
            type="llm_prompt", value="Customer wants to check their balance"
        )
        assert condition.type == "llm_prompt"
        assert condition.value == "Customer wants to check their balance"

    def test_create_equation_condition(self):
        condition = TransitionCondition(type="equation", value="{{user_age}} > 18")
        assert condition.type == "equation"
        assert condition.value == "{{user_age}} > 18"

    def test_create_tool_call_condition(self):
        condition = TransitionCondition(type="tool_call", value="transfer_to_agent")
        assert condition.type == "tool_call"

    def test_create_always_condition(self):
        condition = TransitionCondition(type="always", value="")
        assert condition.type == "always"

    def test_invalid_condition_type(self):
        with pytest.raises(ValidationError):
            TransitionCondition(type=cast(Any, "invalid_type"), value="test")


class TestTransition:
    """Tests for Transition model."""

    def test_create_transition(self):
        transition = Transition(
            target_node_id="billing",
            condition=TransitionCondition(type="llm_prompt", value="Customer needs billing help"),
            description="Route to billing department",
        )
        assert transition.target_node_id == "billing"
        assert transition.condition.type == "llm_prompt"
        assert transition.description == "Route to billing department"

    def test_transition_without_description(self):
        transition = Transition(
            target_node_id="support", condition=TransitionCondition(type="always", value="")
        )
        assert transition.description is None


class TestToolDefinition:
    """Tests for ToolDefinition model."""

    def test_create_tool_definition(self):
        tool = ToolDefinition(
            name="lookup_account",
            description="Look up customer account by ID",
            parameters={
                "type": "object",
                "properties": {"account_id": {"type": "string"}},
                "required": ["account_id"],
            },
        )
        assert tool.name == "lookup_account"
        assert tool.description == "Look up customer account by ID"
        assert "account_id" in tool.parameters["properties"]


class TestAgentNode:
    """Tests for AgentNode model."""

    def test_create_basic_node(self):
        node = AgentNode(
            id="greeting",
            state_prompt="Greet the customer warmly.",
            node_type=NodeType.CONVERSATION,
        )
        assert node.id == "greeting"
        assert node.state_prompt == "Greet the customer warmly."
        assert node.tools == []
        assert node.transitions == []
        assert node.metadata == {}

    def test_create_node_with_transitions(self):
        node = AgentNode(
            id="greeting",
            state_prompt="Greet the customer.",
            transitions=[
                Transition(
                    target_node_id="billing",
                    condition=TransitionCondition(
                        type="llm_prompt", value="Customer needs billing"
                    ),
                ),
                Transition(
                    target_node_id="support",
                    condition=TransitionCondition(
                        type="llm_prompt", value="Customer needs support"
                    ),
                ),
            ],
            node_type=NodeType.CONVERSATION,
        )
        assert len(node.transitions) == 2
        assert node.transitions[0].target_node_id == "billing"
        assert node.transitions[1].target_node_id == "support"

    def test_create_node_with_tools(self):
        node = AgentNode(
            id="lookup",
            state_prompt="Look up the customer's information.",
            tools=[
                ToolDefinition(
                    name="get_account",
                    description="Get account details",
                    parameters={"type": "object", "properties": {}},
                )
            ],
            node_type=NodeType.CONVERSATION,
        )
        assert len(node.tools) == 1
        assert node.tools[0].name == "get_account"

    def test_create_node_with_metadata(self):
        node = AgentNode(
            id="greeting",
            state_prompt="Greet",
            metadata={"retell_type": "conversation", "custom_field": 123},
            node_type=NodeType.CONVERSATION,
        )
        assert node.metadata["retell_type"] == "conversation"
        assert node.metadata["custom_field"] == 123


class TestAgentGraph:
    """Tests for AgentGraph model."""

    def test_create_simple_graph(self):
        nodes = {
            "greeting": AgentNode(
                id="greeting", state_prompt="Hello!", node_type=NodeType.CONVERSATION
            ),
            "end": AgentNode(id="end", state_prompt="Goodbye!", node_type=NodeType.CONVERSATION),
        }
        graph = AgentGraph(nodes=nodes, entry_node_id="greeting", source_type="custom")
        assert len(graph.nodes) == 2
        assert graph.entry_node_id == "greeting"
        assert graph.source_type == "custom"
        assert graph.source_metadata == {}

    def test_get_entry_node(self):
        nodes = {
            "start": AgentNode(
                id="start", state_prompt="Start here", node_type=NodeType.CONVERSATION
            ),
            "end": AgentNode(id="end", state_prompt="End here", node_type=NodeType.CONVERSATION),
        }
        graph = AgentGraph(nodes=nodes, entry_node_id="start", source_type="retell")
        entry = graph.get_entry_node()
        assert entry.id == "start"
        assert entry.state_prompt == "Start here"

    def test_get_node(self):
        nodes = {
            "a": AgentNode(id="a", state_prompt="Node A", node_type=NodeType.CONVERSATION),
            "b": AgentNode(id="b", state_prompt="Node B", node_type=NodeType.CONVERSATION),
        }
        graph = AgentGraph(nodes=nodes, entry_node_id="a", source_type="custom")

        node_a = graph.get_node("a")
        node_b = graph.get_node("b")
        assert node_a is not None
        assert node_b is not None
        assert node_a.state_prompt == "Node A"
        assert node_b.state_prompt == "Node B"
        assert graph.get_node("nonexistent") is None

    def test_graph_with_source_metadata(self):
        graph = AgentGraph(
            nodes={"n": AgentNode(id="n", state_prompt="Test", node_type=NodeType.CONVERSATION)},
            entry_node_id="n",
            source_type="retell",
            source_metadata={"conversation_flow_id": "flow-123", "version": 2},
        )
        assert graph.source_metadata["conversation_flow_id"] == "flow-123"
        assert graph.source_metadata["version"] == 2

    def test_graph_json_serialization(self):
        graph = AgentGraph(
            nodes={
                "start": AgentNode(
                    id="start",
                    state_prompt="Hello",
                    transitions=[
                        Transition(
                            target_node_id="end",
                            condition=TransitionCondition(type="llm_prompt", value="User is done"),
                        )
                    ],
                    node_type=NodeType.CONVERSATION,
                ),
                "end": AgentNode(id="end", state_prompt="Bye", node_type=NodeType.CONVERSATION),
            },
            entry_node_id="start",
            source_type="custom",
        )

        json_str = graph.model_dump_json()
        assert "start" in json_str
        assert "llm_prompt" in json_str

        # Round-trip
        restored = AgentGraph.model_validate_json(json_str)
        assert restored.entry_node_id == "start"
        assert len(restored.nodes) == 2


class TestVariableExtraction:
    """Tests for VariableExtraction model."""

    def test_create_variable_extraction(self):
        var = VariableExtraction(
            name="dob_month",
            description="The month of birth",
            type="string",
            choices=["January", "February", "March"],
        )
        assert var.name == "dob_month"
        assert var.description == "The month of birth"
        assert var.type == "string"
        assert var.choices == ["January", "February", "March"]

    def test_variable_extraction_defaults(self):
        var = VariableExtraction(name="age", description="Patient age")
        assert var.type == "string"
        assert var.choices == []


class TestTransitionConditionLogicalOperator:
    """Tests for logical_operator field on TransitionCondition."""

    def test_logical_operator_defaults_to_and(self):
        condition = TransitionCondition(type="equation", value="x == 1")
        assert condition.logical_operator == "and"

    def test_logical_operator_set_to_or(self):
        condition = TransitionCondition(type="equation", value="x == 1", logical_operator="or")
        assert condition.logical_operator == "or"


class TestNodeType:
    """Tests for NodeType enum."""

    def test_node_type_is_required(self):
        with pytest.raises(ValidationError):
            cast(Any, AgentNode)(id="greeting", state_prompt="Hello")

    def test_explicit_type_respected(self):
        node = AgentNode(
            id="special",
            state_prompt="Has a prompt but is an end node",
            node_type=NodeType.END,
        )
        assert node.node_type == NodeType.END

    def test_json_round_trip(self):
        node = AgentNode(id="end", state_prompt="", node_type=NodeType.END)
        json_str = node.model_dump_json()
        assert '"end"' in json_str

        restored = AgentNode.model_validate_json(json_str)
        assert restored.node_type == NodeType.END

    def test_model_copy_preserves_node_type(self):
        node = AgentNode(id="end", state_prompt="", node_type=NodeType.END)
        copied = node.model_copy(update={"state_prompt": "Goodbye"})
        assert copied.node_type == NodeType.END

    def test_enum_serializes_as_string(self):
        assert str(NodeType.CONVERSATION) == "conversation"
        assert str(NodeType.LOGIC) == "logic"
        assert str(NodeType.EXTRACT) == "extract"
        assert str(NodeType.END) == "end"
        assert str(NodeType.TRANSFER) == "transfer"
        assert str(NodeType.FUNCTION) == "function"

    def test_function_type_round_trip(self):
        """An explicit FUNCTION node survives JSON round-trip and predicates correctly."""
        node = AgentNode(id="tool", state_prompt="", node_type=NodeType.FUNCTION)
        assert node.is_function_node()

        restored = AgentNode.model_validate_json(node.model_dump_json())
        assert restored.node_type == NodeType.FUNCTION
        assert restored.is_function_node()


class TestInferNodeType:
    """Tests for the structural inference helper."""

    def test_no_transitions_is_conversation(self):
        assert infer_node_type([]) == NodeType.CONVERSATION

    def test_equation_only_is_logic(self):
        transitions = [
            Transition(
                target_node_id="a",
                condition=TransitionCondition(
                    type="equation",
                    value="x == 1",
                    equations=[EquationClause(left="x", operator="==", right="1")],
                ),
            ),
            Transition(
                target_node_id="b",
                condition=TransitionCondition(type="always", value="Else"),
            ),
        ]
        assert infer_node_type(transitions) == NodeType.LOGIC

    def test_equation_plus_variables_is_extract(self):
        transitions = [
            Transition(
                target_node_id="a",
                condition=TransitionCondition(
                    type="equation",
                    value="month == January",
                    equations=[EquationClause(left="month", operator="==", right="January")],
                ),
            ),
        ]
        variables = [VariableExtraction(name="month", description="Month")]
        assert infer_node_type(transitions, variables) == NodeType.EXTRACT

    def test_llm_prompt_transitions_are_conversation(self):
        transitions = [
            Transition(
                target_node_id="next",
                condition=TransitionCondition(type="llm_prompt", value="go next"),
            ),
        ]
        assert infer_node_type(transitions) == NodeType.CONVERSATION

    def test_variables_without_equations_is_conversation(self):
        transitions = [
            Transition(
                target_node_id="next",
                condition=TransitionCondition(type="llm_prompt", value="go next"),
            ),
        ]
        variables = [VariableExtraction(name="month", description="Month")]
        assert infer_node_type(transitions, variables) == NodeType.CONVERSATION


class TestGlobalNodeSetting:
    """Tests for GlobalNodeSetting and GoBackCondition models."""

    def test_create_go_back_condition(self):
        gb = GoBackCondition(
            id="go-back-1",
            condition=TransitionCondition(
                type="llm_prompt",
                value="User wants to continue ordering",
            ),
        )
        assert gb.id == "go-back-1"
        assert gb.condition.type == "llm_prompt"
        assert gb.condition.value == "User wants to continue ordering"

    def test_create_global_node_setting(self):
        setting = GlobalNodeSetting(
            condition="User wants to cancel their order",
            go_back_conditions=[
                GoBackCondition(
                    id="go-back-1",
                    condition=TransitionCondition(
                        type="llm_prompt",
                        value="User changes their mind",
                    ),
                ),
            ],
        )
        assert setting.condition == "User wants to cancel their order"
        assert len(setting.go_back_conditions) == 1
        assert setting.go_back_conditions[0].id == "go-back-1"

    def test_global_node_setting_empty_go_backs(self):
        setting = GlobalNodeSetting(
            condition="User asks about specials",
        )
        assert setting.go_back_conditions == []

    def test_agent_node_global_setting_none_by_default(self):
        node = AgentNode(id="main", state_prompt="Help.", node_type=NodeType.CONVERSATION)
        assert node.global_node_setting is None

    def test_agent_node_with_global_setting(self):
        node = AgentNode(
            id="cancel",
            state_prompt="Ask if they want to cancel.",
            global_node_setting=GlobalNodeSetting(
                condition="User wants to cancel",
            ),
            node_type=NodeType.CONVERSATION,
        )
        assert node.global_node_setting is not None
        assert node.global_node_setting.condition == "User wants to cancel"

    def test_agent_graph_global_nodes_empty(self):
        graph = AgentGraph(
            nodes={
                "a": AgentNode(id="a", state_prompt="A.", node_type=NodeType.CONVERSATION),
                "b": AgentNode(id="b", state_prompt="B.", node_type=NodeType.CONVERSATION),
            },
            entry_node_id="a",
            source_type="custom",
        )
        assert graph.global_nodes == []

    def test_agent_graph_global_nodes_returns_marked_nodes(self):
        graph = AgentGraph(
            nodes={
                "a": AgentNode(id="a", state_prompt="A.", node_type=NodeType.CONVERSATION),
                "cancel": AgentNode(
                    id="cancel",
                    state_prompt="Cancel.",
                    global_node_setting=GlobalNodeSetting(
                        condition="User wants to cancel",
                    ),
                    node_type=NodeType.CONVERSATION,
                ),
                "faq": AgentNode(
                    id="faq",
                    state_prompt="FAQ.",
                    global_node_setting=GlobalNodeSetting(
                        condition="User asks a question",
                    ),
                    node_type=NodeType.CONVERSATION,
                ),
            },
            entry_node_id="a",
            source_type="custom",
        )
        global_ids = {n.id for n in graph.global_nodes}
        assert global_ids == {"cancel", "faq"}

    def test_global_node_setting_json_round_trip(self):
        graph = AgentGraph(
            nodes={
                "main": AgentNode(id="main", state_prompt="Main.", node_type=NodeType.CONVERSATION),
                "global": AgentNode(
                    id="global",
                    state_prompt="Global.",
                    global_node_setting=GlobalNodeSetting(
                        condition="trigger condition",
                        go_back_conditions=[
                            GoBackCondition(
                                id="gb-1",
                                condition=TransitionCondition(
                                    type="llm_prompt",
                                    value="go back",
                                ),
                            ),
                        ],
                    ),
                    node_type=NodeType.CONVERSATION,
                ),
            },
            entry_node_id="main",
            source_type="custom",
        )

        json_str = graph.model_dump_json()
        restored = AgentGraph.model_validate_json(json_str)

        assert restored.nodes["main"].global_node_setting is None
        assert restored.nodes["global"].global_node_setting is not None
        assert restored.nodes["global"].global_node_setting.condition == "trigger condition"
        assert len(restored.nodes["global"].global_node_setting.go_back_conditions) == 1
        assert restored.nodes["global"].global_node_setting.go_back_conditions[0].id == "gb-1"


class TestGlobalMetric:
    """Tests for GlobalMetric model."""

    def test_create_global_metric(self):
        metric = GlobalMetric(
            name="HIPAA",
            criteria="Agent confirmed patient name AND DOB before sharing PHI",
        )
        assert metric.name == "HIPAA"
        assert metric.criteria == "Agent confirmed patient name AND DOB before sharing PHI"
        assert metric.threshold is None
        assert metric.enabled is True

    def test_create_global_metric_with_threshold(self):
        metric = GlobalMetric(
            name="compliance",
            criteria="Agent follows compliance rules",
            threshold=0.9,
        )
        assert metric.threshold == 0.9

    def test_create_disabled_global_metric(self):
        metric = GlobalMetric(
            name="test",
            criteria="Test criteria",
            enabled=False,
        )
        assert metric.enabled is False


class TestMetricsConfig:
    """Tests for MetricsConfig model."""

    def test_create_empty_metrics_config(self):
        config = MetricsConfig()
        assert config.threshold == 0.7
        assert config.global_metrics == []

    def test_create_metrics_config_with_threshold(self):
        config = MetricsConfig(threshold=0.8)
        assert config.threshold == 0.8

    def test_create_metrics_config_with_global_metrics(self):
        config = MetricsConfig(
            threshold=0.75,
            global_metrics=[
                GlobalMetric(name="HIPAA", criteria="Check HIPAA compliance"),
                GlobalMetric(name="PCI", criteria="Check PCI compliance", threshold=0.9),
            ],
        )
        assert config.threshold == 0.75
        assert len(config.global_metrics) == 2
        assert config.global_metrics[0].name == "HIPAA"
        assert config.global_metrics[1].threshold == 0.9

    def test_metrics_config_json_serialization(self):
        config = MetricsConfig(
            threshold=0.8,
            global_metrics=[
                GlobalMetric(name="test", criteria="Test criteria", enabled=False),
            ],
        )

        json_str = config.model_dump_json()
        assert "test" in json_str
        assert "0.8" in json_str

        restored = MetricsConfig.model_validate_json(json_str)
        assert restored.threshold == 0.8
        assert len(restored.global_metrics) == 1
        assert restored.global_metrics[0].enabled is False
