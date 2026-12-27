"""Tests for voicetest.exporters.livekit_codegen module."""

import ast
from pathlib import Path

import pytest

from voicetest.exporters.livekit_codegen import export_livekit_code
from voicetest.importers.livekit import LiveKitImporter
from voicetest.importers.retell import RetellImporter
from voicetest.models.agent import AgentGraph
from voicetest.models.agent import AgentNode
from voicetest.models.agent import NodeType


RETELL_FIXTURES = Path(__file__).parents[2] / "fixtures" / "retell"


class TestLiveKitBasic:
    """Baseline LiveKit export tests."""

    def test_generates_agent_classes(self, simple_graph):
        result = export_livekit_code(simple_graph)
        assert "class Agent_greeting" in result
        assert "class Agent_farewell" in result

    def test_generates_entry_point(self, simple_graph):
        result = export_livekit_code(simple_graph)
        assert "return Agent_greeting(state)" in result

    def test_transition_becomes_function_tool(self, simple_graph):
        result = export_livekit_code(simple_graph)
        assert "route_to_farewell" in result
        assert "User wants to leave" in result


class TestLiveKitLogicSplit:
    """Logic split nodes should generate deterministic routing code."""

    def test_logic_node_no_agent_class(self, logic_split_graph):
        """Logic split nodes should not generate an Agent class."""
        result = export_livekit_code(logic_split_graph)
        assert "class Agent_router" not in result

    def test_predecessor_gets_deterministic_routing(self, logic_split_graph):
        """Greeting node should get a routing method for the logic split."""
        result = export_livekit_code(logic_split_graph)
        # The greeting node transitions to router (a logic node).
        # Instead of a function_tool, it should generate a deterministic
        # routing method that evaluates equations.
        assert "Agent_greeting" in result
        # Should route to premium and standard (the logic node's targets)
        assert "Agent_premium" in result
        assert "Agent_standard" in result

    def test_equation_condition_in_routing_code(self, logic_split_graph):
        """Equation conditions should appear in the routing code."""
        result = export_livekit_code(logic_split_graph)
        assert "account_type" in result

    def test_else_branch_in_routing_code(self, logic_split_graph):
        """Always/else condition should generate an else branch."""
        result = export_livekit_code(logic_split_graph)
        assert "else" in result.lower()

    def test_logic_node_targets_have_classes(self, logic_split_graph):
        """Premium and standard nodes should have agent classes."""
        result = export_livekit_code(logic_split_graph)
        assert "class Agent_premium" in result
        assert "class Agent_standard" in result

    def test_no_route_to_logic_node(self, logic_split_graph):
        """No function_tool named route_to_router should exist."""
        result = export_livekit_code(logic_split_graph)
        assert "route_to_router" not in result


@pytest.fixture
def branch_entry_graph() -> AgentGraph:
    return RetellImporter().import_agent(RETELL_FIXTURES / "sample_config_branch_entry.json")


@pytest.fixture
def branch_entry_code(branch_entry_graph: AgentGraph) -> str:
    return export_livekit_code(branch_entry_graph)


def _function(code: str, name: str) -> str:
    for node in ast.walk(ast.parse(code)):
        if isinstance(node, ast.AsyncFunctionDef | ast.ClassDef) and node.name == name:
            return ast.unparse(node)
    raise AssertionError(f"{name} not generated")


class TestLiveKitConversion:
    @pytest.mark.parametrize("fixture", sorted(RETELL_FIXTURES.glob("sample_config*.json")))
    def test_retell_fixtures_generate_valid_python(self, fixture: Path):
        code = export_livekit_code(RetellImporter().import_agent(fixture))
        compile(code, fixture.name, "exec")

    def test_logic_entry_routes_instead_of_instantiating_missing_class(self, branch_entry_code):
        entry = _function(branch_entry_code, "get_entry_agent")
        assert "Agent_call_type_router" not in branch_entry_code
        assert "await enter_call_type_router(session)" in entry

    def test_or_equations_and_operators_survive(self, branch_entry_code):
        router = _function(branch_entry_code, "enter_call_type_router")
        assert (
            "matches('call_type', '==', 'survey', variables) or "
            "matches('call_type', 'contains', 'feedback', variables)"
        ) in router

    def test_extract_node_extracts_then_compares(self, branch_entry_code):
        extract = _function(branch_entry_code, "enter_dob_extract")
        assert "await extract_variables(" in extract
        assert "'name': 'stated_dob'" in extract
        assert "matches('stated_dob', '==', '{{patient_dob}}', variables)" in extract
        assert extract.index("extract_variables") < extract.index("matches(")

    def test_edges_into_same_target_get_distinct_tools(self, branch_entry_code):
        ask_dob = _function(branch_entry_code, "Agent_ask_dob")
        assert "async def route_to_dob_extract(" in ask_dob
        assert "async def route_to_dob_extract_2(" in ask_dob
        assert "Caller stated a date of birth" in ask_dob
        assert "Caller corrected their date of birth" in ask_dob

    def test_always_edge_is_not_an_llm_tool(self, branch_entry_code):
        survey = _function(branch_entry_code, "Agent_survey_intro")
        assert "function_tool" not in survey
        assert "hand_off(self.session, Agent_goodbye(self.session.userdata))" in survey
        assert "Else" not in branch_entry_code.split("CONVERSION_WARNINGS")[-1]

    def test_end_node_hangs_up(self, branch_entry_code):
        assert "await hang_up()" in _function(branch_entry_code, "Agent_goodbye")

    def test_speaking_terminal_nodes_speak_first(self, branch_entry_code):
        for name in ("Agent_goodbye", "Agent_transfer_to_person"):
            assert "await speak(self)" in _function(branch_entry_code, name)

    def test_silent_terminal_nodes_still_record_the_current_node(self, branch_entry_graph):
        for node_id in ("goodbye", "transfer_to_person"):
            branch_entry_graph.nodes[node_id].state_prompt = ""

        code = export_livekit_code(branch_entry_graph)

        for name in ("Agent_goodbye", "Agent_transfer_to_person"):
            body = _function(code, name)
            assert "speak(self)" not in body
            assert "self.session.userdata.current_node = self.node_id" in body

    def test_transfer_node_transfers_with_failure_fallback(self, branch_entry_code):
        transfer = _function(branch_entry_code, "Agent_transfer_to_person")
        assert "transfer_call(self.session, '{{pharmacy_phone}};ext=204')" in transfer
        assert "hand_off(self.session, Agent_goodbye(self.session.userdata))" in transfer

    def test_function_node_invokes_bound_tool(self, branch_entry_code):
        function = _function(branch_entry_code, "enter_post_to_pms")
        assert "await call_tool(session, 'tool_note_001', wait_for_result=True)" in function
        assert "VOICETEST_TOOL_URL_TRANSCRIPT_TO_NOTE" in branch_entry_code

    def test_global_node_exposed_with_go_back(self, branch_entry_code):
        assert "Caller asks to stop or hang up" in _function(branch_entry_code, "global_end_check")
        assert "return await return_to_origin(ctx.session)" in _function(
            branch_entry_code, "Agent_end_check"
        )

    def test_envelope_recorded_with_warnings(self, branch_entry_code):
        namespace = {
            target.id: ast.literal_eval(statement.value)
            for statement in ast.parse(branch_entry_code).body
            if isinstance(statement, ast.Assign)
            for target in statement.targets
            if isinstance(target, ast.Name)
            and target.id in ("AGENT_CONFIG", "CONVERSION_WARNINGS", "DEFAULT_DYNAMIC_VARIABLES")
        }
        config = namespace["AGENT_CONFIG"]
        warnings = namespace["CONVERSION_WARNINGS"]
        assert isinstance(config, dict) and isinstance(warnings, list)
        assert config["voice_id"] == "11labs-Example"
        assert config["post_call_analysis_model"] == "gpt-4o-mini"
        assert any("voice_id" in warning and "not applied" in warning for warning in warnings)
        assert any("no end-of-call analysis" in warning for warning in warnings)
        assert namespace["DEFAULT_DYNAMIC_VARIABLES"] == {
            "agent_name": "Sam",
            "call_type": "refill",
        }

    def test_non_identifier_node_ids_generate_valid_names(self):
        graph = AgentGraph(
            nodes={
                "node-1 a": AgentNode(
                    id="node-1 a", state_prompt='Say """hi"""\n\\d', node_type=NodeType.END
                ),
                "node-1.a": AgentNode(id="node-1.a", state_prompt="", node_type=NodeType.END),
            },
            entry_node_id="node-1 a",
            source_type="test",
        )
        code = export_livekit_code(graph)
        tree = ast.parse(code)
        names = {node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef)}
        assert {"Agent_node_1_a", "Agent_node_1_a_2"} <= names
        prompts = [
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ]
        assert 'Say """hi"""\n\\d' in prompts

    def test_export_reimports_through_livekit_importer(self, branch_entry_code):
        graph = LiveKitImporter().import_agent({"code": branch_entry_code})
        assert graph.source_metadata["general_prompt"].startswith("You are {{agent_name}}")
        assert (
            graph.nodes["ask_dob"].state_prompt == "Ask {{patient_name}} for their date of birth."
        )
        assert graph.nodes["end_check"].transitions[0].target_node_id == "goodbye"


class TestStaticTextRoundTrip:
    def test_static_node_reimports_as_static(self):
        graph = AgentGraph(
            nodes={
                "greeting": AgentNode(
                    id="greeting",
                    state_prompt="This call is recorded.",
                    instruction_type="static_text",
                    node_type=NodeType.CONVERSATION,
                ),
                "help": AgentNode(
                    id="help", state_prompt="Help the caller.", node_type=NodeType.CONVERSATION
                ),
            },
            entry_node_id="greeting",
            source_type="custom",
        )

        reimported = LiveKitImporter().import_agent({"code": export_livekit_code(graph)})

        assert reimported.nodes["greeting"].instruction_type == "static_text"
        assert reimported.nodes["greeting"].state_prompt == "This call is recorded."
        assert reimported.nodes["help"].instruction_type == "prompt"
