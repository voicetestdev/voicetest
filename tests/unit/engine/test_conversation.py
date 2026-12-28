"""Tests for voicetest.engine.conversation module."""

import logging
from typing import Any
from typing import cast
from unittest.mock import AsyncMock
from unittest.mock import patch

import pytest

from voicetest.engine.conversation import ConversationEngine
from voicetest.engine.conversation import TurnResult
from voicetest.models.agent import AgentGraph
from voicetest.models.agent import AgentNode
from voicetest.models.agent import EquationClause
from voicetest.models.agent import GlobalNodeSetting
from voicetest.models.agent import GoBackCondition
from voicetest.models.agent import NodeType
from voicetest.models.agent import ToolDefinition
from voicetest.models.agent import Transition
from voicetest.models.agent import TransitionCondition
from voicetest.models.agent import VariableExtraction


class TestConversationEngine:
    """Tests for ConversationEngine."""

    def test_create_engine(self, simple_graph):
        engine = ConversationEngine(simple_graph, model="openai/gpt-4o-mini")

        assert engine.graph == simple_graph
        assert engine.model == "openai/gpt-4o-mini"
        assert engine.current_node == "greeting"

    def test_engine_initial_state(self, simple_graph):
        engine = ConversationEngine(simple_graph, model="openai/gpt-4o-mini")

        assert engine.current_node == "greeting"
        assert engine.transcript == []
        assert engine.nodes_visited == ["greeting"]
        assert engine.tools_called == []
        assert engine.end_call_invoked is False

    @pytest.mark.asyncio
    async def test_add_user_message(self, simple_graph):
        engine = ConversationEngine(simple_graph, model="openai/gpt-4o-mini")
        await engine.add_user_message("Hello!")

        assert len(engine.transcript) == 1
        assert engine.transcript[0].role == "user"
        assert engine.transcript[0].content == "Hello!"
        assert engine.transcript[0].metadata["node_id"] == "greeting"

    @pytest.mark.asyncio
    async def test_reset_engine(self, simple_graph):
        engine = ConversationEngine(simple_graph, model="openai/gpt-4o-mini")
        await engine.add_user_message("Hello!")
        engine._current_node = "farewell"
        engine._nodes_visited.append("farewell")

        engine.reset()

        assert engine.current_node == "greeting"
        assert engine.transcript == []
        assert engine.nodes_visited == ["greeting"]

    @pytest.mark.asyncio
    async def test_transcript_returns_copy(self, simple_graph):
        engine = ConversationEngine(simple_graph, model="openai/gpt-4o-mini")
        await engine.add_user_message("Hello!")

        transcript = engine.transcript
        transcript.append(cast(Any, None))  # Modify the copy

        assert len(engine.transcript) == 1  # Original unchanged

    def test_nodes_visited_returns_copy(self, simple_graph):
        engine = ConversationEngine(simple_graph, model="openai/gpt-4o-mini")

        nodes = engine.nodes_visited
        nodes.append("fake_node")  # Modify the copy

        assert len(engine.nodes_visited) == 1  # Original unchanged


class TestTurnResult:
    """Tests for TurnResult dataclass."""

    def test_create_turn_result(self):
        result = TurnResult(response="Hello there!")

        assert result.response == "Hello there!"
        assert result.transitioned_to is None
        assert result.tool_calls == []
        assert result.end_call_invoked is False

    def test_turn_result_with_transition(self):
        result = TurnResult(response="Goodbye!", transitioned_to="farewell")

        assert result.response == "Goodbye!"
        assert result.transitioned_to == "farewell"

    def test_turn_result_with_end_call(self):
        result = TurnResult(response="Ending call.", end_call_invoked=True)

        assert result.end_call_invoked is True


class TestProcessTurn:
    """Tests for ConversationEngine.advance()."""

    @pytest.mark.asyncio
    async def test_advance_calls_llm(self, simple_graph):
        """Test that advance calls the LLM with correct parameters."""

        engine = ConversationEngine(simple_graph, model="openai/gpt-4o-mini")

        captured_kwargs = {}

        async def mock_call_llm(model, signature, **kwargs):
            captured_kwargs.update(kwargs)
            captured_kwargs["model"] = model

            class MockResult:
                response = "Hello there!"
                objectives_complete = False
                transition_to = "none"

            return MockResult()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            await engine.add_user_message("Hi!")
            result = await engine.advance()

        assert result.response == "Hello there!"
        assert "user_message" in captured_kwargs
        assert captured_kwargs["user_message"] == "Hi!"
        assert captured_kwargs["model"] == "openai/gpt-4o-mini"

    @pytest.mark.asyncio
    async def test_advance_records_response(self, simple_graph):
        """Test that advance records the response in transcript."""

        engine = ConversationEngine(simple_graph, model="openai/gpt-4o-mini")

        async def mock_call_llm(model, signature, **kwargs):
            class MockResult:
                response = "Hello there!"
                objectives_complete = False
                transition_to = "none"

            return MockResult()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            await engine.add_user_message("Hi!")
            await engine.advance()

        agent_msgs = [m for m in engine.transcript if m.role == "assistant"]
        assert len(agent_msgs) == 1
        assert agent_msgs[0].content == "Hello there!"

    @pytest.mark.asyncio
    async def test_advance_handles_transition(self, simple_graph):
        """Test that advance handles node transitions."""

        engine = ConversationEngine(simple_graph, model="openai/gpt-4o-mini")

        async def mock_call_llm(model, signature, **kwargs):
            class MockResult:
                response = "Goodbye!"
                objectives_complete = True
                transition_to = "farewell"

            return MockResult()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            await engine.add_user_message("I want to leave")
            result = await engine.advance()

        assert result.transitioned_to == "farewell"
        assert engine.current_node == "farewell"
        assert engine.nodes_visited == ["greeting", "farewell"]

    @pytest.mark.asyncio
    async def test_terminal_node_does_not_auto_end(self, simple_graph):
        """Terminal node (no transitions) should NOT auto-set end_call_invoked."""

        engine = ConversationEngine(simple_graph, model="openai/gpt-4o-mini")
        engine._current_node = "farewell"

        async def mock_call_llm(model, signature, **kwargs):
            class MockResult:
                response = "Goodbye!"
                objectives_complete = False
                transition_to = "none"

            return MockResult()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            await engine.add_user_message("Bye!")
            result = await engine.advance()

        assert result.response == "Goodbye!"
        assert result.end_call_invoked is False
        assert engine.end_call_invoked is False

    @pytest.mark.asyncio
    async def test_advance_with_dynamic_variables(self, graph_with_dynamic_variables):
        """Test that dynamic variables are substituted in prompts."""

        dynamic_vars = {
            "customer_name": "Alice",
            "account_status": "active",
            "company_name": "Acme Corp",
        }
        engine = ConversationEngine(
            graph_with_dynamic_variables, model="openai/gpt-4o-mini", dynamic_variables=dynamic_vars
        )

        captured_kwargs = {}
        captured_signature = None

        async def mock_call_llm(model, signature, **kwargs):
            nonlocal captured_signature
            captured_kwargs.update(kwargs)
            captured_signature = signature

            class MockResult:
                response = "Hello Alice!"
                objectives_complete = False
                transition_to = "none"

            return MockResult()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            await engine.add_user_message("Hello")
            await engine.advance()

        assert "Acme Corp" in captured_kwargs["general_instructions"]
        # State prompt is now the signature docstring
        assert "Alice" in cast(str, captured_signature.__doc__)
        assert "active" in cast(str, captured_signature.__doc__)


class TestLogicNodeHandling:
    """Tests for deterministic logic node transitions (no LLM call)."""

    @pytest.fixture
    def logic_graph(self):
        """Graph with a logic_split node that has equation transitions."""
        return AgentGraph(
            nodes={
                "greeting": AgentNode(
                    id="greeting",
                    state_prompt="Greet the user.",
                    transitions=[
                        Transition(
                            target_node_id="router",
                            condition=TransitionCondition(
                                type="llm_prompt", value="User provided account"
                            ),
                        )
                    ],
                    node_type=NodeType.CONVERSATION,
                ),
                "router": AgentNode(
                    id="router",
                    state_prompt="",
                    transitions=[
                        Transition(
                            target_node_id="premium_support",
                            condition=TransitionCondition(
                                type="equation",
                                value="account_type == premium",
                                equations=[
                                    EquationClause(
                                        left="account_type",
                                        operator="==",
                                        right="premium",
                                    )
                                ],
                            ),
                        ),
                        Transition(
                            target_node_id="standard_support",
                            condition=TransitionCondition(
                                type="equation",
                                value="account_type == standard",
                                equations=[
                                    EquationClause(
                                        left="account_type",
                                        operator="==",
                                        right="standard",
                                    )
                                ],
                            ),
                        ),
                    ],
                    metadata={"retell_type": "logic_split"},
                    node_type=NodeType.LOGIC,
                ),
                "premium_support": AgentNode(
                    id="premium_support",
                    state_prompt="Premium support.",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
                "standard_support": AgentNode(
                    id="standard_support",
                    state_prompt="Standard support.",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
            },
            entry_node_id="greeting",
            source_type="retell",
        )

    @pytest.mark.asyncio
    async def test_logic_node_transitions_to_matching_target(self, logic_graph):
        """Logic node with matching variable transitions without LLM call."""

        engine = ConversationEngine(
            logic_graph,
            model="openai/gpt-4o-mini",
            dynamic_variables={"account_type": "premium"},
        )
        engine._current_node = "router"
        engine._nodes_visited = ["greeting", "router"]

        call_count = 0

        async def mock_call_llm(model, signature, **kwargs):
            nonlocal call_count
            call_count += 1

            class MockResult:
                response = "test"
                objectives_complete = False
                transition_to = "none"

            return MockResult()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            result = await engine._process_node()

        assert call_count == 0, "LLM should not be called for logic nodes"
        assert result.transitioned_to == "premium_support"
        assert engine.current_node == "premium_support"

    @pytest.mark.asyncio
    async def test_logic_node_no_match_stays_put(self, logic_graph):
        """Logic node with no matching variable does not transition."""

        engine = ConversationEngine(
            logic_graph,
            model="openai/gpt-4o-mini",
            dynamic_variables={"account_type": "enterprise"},
        )
        engine._current_node = "router"
        engine._nodes_visited = ["greeting", "router"]

        with patch("voicetest.engine.conversation.call_llm") as mock_llm:
            result = await engine._process_node()

        mock_llm.assert_not_called()
        assert result.transitioned_to is None
        assert engine.current_node == "router"

    @pytest.mark.asyncio
    async def test_logic_node_produces_empty_response(self, logic_graph):
        """Logic node produces an empty string response."""

        engine = ConversationEngine(
            logic_graph,
            model="openai/gpt-4o-mini",
            dynamic_variables={"account_type": "premium"},
        )
        engine._current_node = "router"
        engine._nodes_visited = ["greeting", "router"]

        with patch("voicetest.engine.conversation.call_llm"):
            result = await engine._process_node()

        assert result.response == ""

    @pytest.mark.asyncio
    async def test_logic_node_transition_recorded(self, logic_graph):
        """Logic node transition is recorded in nodes_visited and tool_calls."""

        engine = ConversationEngine(
            logic_graph,
            model="openai/gpt-4o-mini",
            dynamic_variables={"account_type": "standard"},
        )
        engine._current_node = "router"
        engine._nodes_visited = ["greeting", "router"]

        with patch("voicetest.engine.conversation.call_llm"):
            result = await engine._process_node()

        assert result.transitioned_to == "standard_support"
        assert "standard_support" in engine.nodes_visited
        assert len(result.tool_calls) == 1
        assert result.tool_calls[0].name == "route_to_standard_support"

    @pytest.fixture
    def logic_graph_with_fallback(self):
        """Graph with a logic node that has equation edges + an always fallback."""
        return AgentGraph(
            nodes={
                "router": AgentNode(
                    id="router",
                    state_prompt="",
                    transitions=[
                        Transition(
                            target_node_id="premium_support",
                            condition=TransitionCondition(
                                type="equation",
                                value="account_type == premium",
                                equations=[
                                    EquationClause(
                                        left="account_type",
                                        operator="==",
                                        right="premium",
                                    )
                                ],
                            ),
                        ),
                        Transition(
                            target_node_id="fallback",
                            condition=TransitionCondition(
                                type="always",
                                value="Else",
                            ),
                        ),
                    ],
                    metadata={"retell_type": "branch"},
                    node_type=NodeType.LOGIC,
                ),
                "premium_support": AgentNode(
                    id="premium_support",
                    state_prompt="Premium support.",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
                "fallback": AgentNode(
                    id="fallback",
                    state_prompt="Fallback support.",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
            },
            entry_node_id="router",
            source_type="retell",
        )

    @pytest.mark.asyncio
    async def test_logic_node_with_always_fallback(self, logic_graph_with_fallback):
        """When no equation matches, the always transition fires."""

        engine = ConversationEngine(
            logic_graph_with_fallback,
            model="openai/gpt-4o-mini",
            dynamic_variables={"account_type": "enterprise"},
        )

        with patch("voicetest.engine.conversation.call_llm") as mock_llm:
            result = await engine._process_node()

        mock_llm.assert_not_called()
        assert result.transitioned_to == "fallback"
        assert engine.current_node == "fallback"

    @pytest.mark.asyncio
    async def test_logic_node_equation_takes_priority_over_always(self, logic_graph_with_fallback):
        """When an equation matches, it fires instead of the always fallback."""

        engine = ConversationEngine(
            logic_graph_with_fallback,
            model="openai/gpt-4o-mini",
            dynamic_variables={"account_type": "premium"},
        )

        with patch("voicetest.engine.conversation.call_llm") as mock_llm:
            result = await engine._process_node()

        mock_llm.assert_not_called()
        assert result.transitioned_to == "premium_support"

    @pytest.mark.asyncio
    async def test_non_logic_node_still_calls_llm(self, logic_graph):
        """Regular conversation nodes still go through LLM as normal."""

        engine = ConversationEngine(
            logic_graph,
            model="openai/gpt-4o-mini",
            dynamic_variables={"account_type": "premium"},
        )

        async def mock_call_llm(model, signature, **kwargs):
            class MockResult:
                response = "Hello!"
                objectives_complete = False
                transition_to = "none"

            return MockResult()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm) as mock_llm:
            await engine.add_user_message("Hi")
            result = await engine._process_node()

        assert mock_llm.called
        assert result.response == "Hello!"


class TestFunctionNodeHandling:
    """Function (tool-call) nodes are weakly supported: voicetest does not
    execute the underlying HTTP/webhook tool, but it must not crash when
    one appears mid-graph — the engine logs a warning and follows the
    always (else) edge so the conversation can continue.
    """

    @pytest.fixture
    def function_graph(self):
        return AgentGraph(
            nodes={
                "greet": AgentNode(
                    id="greet",
                    state_prompt="Greet the user.",
                    transitions=[
                        Transition(
                            target_node_id="call_tool",
                            condition=TransitionCondition(type="llm_prompt", value="User ready"),
                        )
                    ],
                    node_type=NodeType.CONVERSATION,
                ),
                "call_tool": AgentNode(
                    id="call_tool",
                    state_prompt="",
                    node_type=NodeType.FUNCTION,
                    transitions=[
                        Transition(
                            target_node_id="after_tool",
                            condition=TransitionCondition(type="always", value="Else"),
                        )
                    ],
                ),
                "after_tool": AgentNode(
                    id="after_tool",
                    state_prompt="Thanks, your request was processed.",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
            },
            entry_node_id="greet",
            source_type="retell",
        )

    @pytest.mark.asyncio
    async def test_function_node_follows_else_edge(self, function_graph, caplog):
        """Engine takes the always edge through a function node and logs a warning."""
        engine = ConversationEngine(function_graph, model="openai/gpt-4o-mini")
        engine._current_node = "call_tool"
        engine._nodes_visited = ["greet", "call_tool"]

        with caplog.at_level(logging.WARNING, logger="voicetest.engine.conversation"):
            result = await engine._process_node()

        assert result.transitioned_to == "after_tool"
        assert "after_tool" in engine.nodes_visited
        # The synthetic ToolCall records the routing decision, same as logic/extract nodes do.
        assert any(tc.name == "route_to_after_tool" for tc in result.tool_calls)
        # And the user gets a single warning explaining tool execution is unsupported.
        assert any(
            "function node" in rec.message.lower() and "call_tool" in rec.message
            for rec in caplog.records
        )

    @pytest.mark.asyncio
    async def test_function_node_without_transition_does_not_crash(self):
        """A function node with no outbound edges stalls cleanly — no LLM call, no exception."""
        graph = AgentGraph(
            nodes={
                "lone_tool": AgentNode(
                    id="lone_tool",
                    state_prompt="",
                    node_type=NodeType.FUNCTION,
                    transitions=[],
                ),
            },
            entry_node_id="lone_tool",
            source_type="retell",
        )

        engine = ConversationEngine(graph, model="openai/gpt-4o-mini")
        result = await engine._process_node()

        assert result.response == ""
        assert result.transitioned_to is None


class TestCentralizedTransitionDispatch:
    """Verifies the centralized `_evaluate_transitions` dispatcher behaves
    consistently across node types. Each node type's "step 1" (LLM
    response, extraction, warning, no-op) runs first; transition routing
    then funnels through a single typed dispatcher.
    """

    @pytest.mark.asyncio
    async def test_function_node_routes_via_equation_on_extracted_variable(self):
        """A function node with an equation edge on a pre-existing extracted
        variable routes via that equation — not silently dropped to the
        always edge. Verifies the dispatch is uniform with logic nodes.
        """
        graph = AgentGraph(
            nodes={
                "tool": AgentNode(
                    id="tool",
                    state_prompt="",
                    node_type=NodeType.FUNCTION,
                    transitions=[
                        Transition(
                            target_node_id="vip_path",
                            condition=TransitionCondition(
                                type="equation",
                                value="tier == vip",
                                equations=[EquationClause(left="tier", operator="==", right="vip")],
                            ),
                        ),
                        Transition(
                            target_node_id="standard_path",
                            condition=TransitionCondition(type="always", value="Else"),
                        ),
                    ],
                ),
                "vip_path": AgentNode(
                    id="vip_path",
                    state_prompt="vip",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
                "standard_path": AgentNode(
                    id="standard_path",
                    state_prompt="standard",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
            },
            entry_node_id="tool",
            source_type="retell",
        )

        engine = ConversationEngine(
            graph, model="openai/gpt-4o-mini", dynamic_variables={"tier": "vip"}
        )
        result = await engine._process_node()

        assert result.transitioned_to == "vip_path"

    @pytest.mark.asyncio
    async def test_tool_call_transition_skipped_with_warning(self, caplog):
        """`tool_call`-typed transitions (Telnyx/LiveKit handoff shape) are
        skipped with a per-node warning, falling through to the always edge.
        Until #51 ships tool execution there's no signal to fire them on.
        """
        graph = AgentGraph(
            nodes={
                "router": AgentNode(
                    id="router",
                    state_prompt="",
                    node_type=NodeType.LOGIC,
                    transitions=[
                        Transition(
                            target_node_id="handoff_target",
                            condition=TransitionCondition(
                                type="tool_call", value="handoff_billing"
                            ),
                        ),
                        Transition(
                            target_node_id="fallback",
                            condition=TransitionCondition(type="always", value="Else"),
                        ),
                    ],
                ),
                "handoff_target": AgentNode(
                    id="handoff_target",
                    state_prompt="billed",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
                "fallback": AgentNode(
                    id="fallback",
                    state_prompt="fallback",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
            },
            entry_node_id="router",
            source_type="retell",
        )

        engine = ConversationEngine(graph, model="openai/gpt-4o-mini")
        with caplog.at_level(logging.WARNING, logger="voicetest.engine.conversation"):
            result = await engine._process_node()

        assert result.transitioned_to == "fallback"
        assert any("tool_call transition on node router" in rec.message for rec in caplog.records)

    @pytest.mark.asyncio
    async def test_conversation_node_equation_fires_deterministically(self):
        """An equation-typed transition on a conversation node fires by
        deterministic evaluation, not by LLM text-reasoning. The LLM's
        transition_to pick is ignored when the equation matches first.
        """
        graph = AgentGraph(
            nodes={
                "talk": AgentNode(
                    id="talk",
                    state_prompt="Ask the caller something.",
                    transitions=[
                        Transition(
                            target_node_id="vip_branch",
                            condition=TransitionCondition(
                                type="equation",
                                value="tier == vip",
                                equations=[EquationClause(left="tier", operator="==", right="vip")],
                            ),
                        ),
                        Transition(
                            target_node_id="llm_branch",
                            condition=TransitionCondition(
                                type="llm_prompt", value="User asked about billing"
                            ),
                        ),
                    ],
                    node_type=NodeType.CONVERSATION,
                ),
                "vip_branch": AgentNode(
                    id="vip_branch",
                    state_prompt="vip",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
                "llm_branch": AgentNode(
                    id="llm_branch",
                    state_prompt="billing",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
            },
            entry_node_id="talk",
            source_type="retell",
        )

        engine = ConversationEngine(
            graph, model="openai/gpt-4o-mini", dynamic_variables={"tier": "vip"}
        )

        # LLM gate passes (objectives_complete=True) but picks `llm_branch`.
        # The deterministic equation on `tier == vip` matches first, so the
        # LLM's pick is ignored and we route to vip_branch.
        async def mock_call_llm(model, signature, **kwargs):
            class MockResult:
                objectives_complete = True
                transition_to = "llm_branch"
                reasoning = ""
                response = "ok"

            return MockResult()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            await engine.add_user_message("hi")
            await engine.advance()

        assert engine.current_node == "vip_branch"

    @pytest.mark.asyncio
    async def test_conversation_node_gate_blocks_equation_when_objectives_incomplete(self):
        """`objectives_complete=False` blocks every transition type — even matching equations."""
        # Mixed-type transitions force the node to stay CONVERSATION
        # (model_post_init would infer LOGIC for equation-only nodes).
        graph = AgentGraph(
            nodes={
                "ask": AgentNode(
                    id="ask",
                    state_prompt="Ask the caller for their tier.",
                    transitions=[
                        Transition(
                            target_node_id="vip_branch",
                            condition=TransitionCondition(
                                type="equation",
                                value="tier == vip",
                                equations=[EquationClause(left="tier", operator="==", right="vip")],
                            ),
                        ),
                        Transition(
                            target_node_id="other_branch",
                            condition=TransitionCondition(
                                type="llm_prompt", value="User asked something else"
                            ),
                        ),
                    ],
                    node_type=NodeType.CONVERSATION,
                ),
                "vip_branch": AgentNode(
                    id="vip_branch",
                    state_prompt="vip",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
                "other_branch": AgentNode(
                    id="other_branch",
                    state_prompt="other",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
            },
            entry_node_id="ask",
            source_type="retell",
        )

        engine = ConversationEngine(
            graph, model="openai/gpt-4o-mini", dynamic_variables={"tier": "vip"}
        )

        async def mock_call_llm(model, signature, **kwargs):
            class MockResult:
                objectives_complete = False
                transition_to = "none"
                reasoning = ""
                response = "What tier are you on?"

            return MockResult()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            await engine.add_user_message("hi")
            await engine.advance()

        # Gate blocks the equation: we stay in `ask` despite the equation matching.
        assert engine.current_node == "ask"

    @pytest.mark.asyncio
    async def test_function_node_absent_variable_falls_through_to_else(self, caplog):
        """Function node with an equation referencing an absent variable
        (the load-bearing case for weak tool support — tool_result.* is
        never set because voicetest doesn't execute the tool) falls through
        to the else edge instead of incorrectly routing."""
        graph = AgentGraph(
            nodes={
                "tool": AgentNode(
                    id="tool",
                    state_prompt="",
                    node_type=NodeType.FUNCTION,
                    transitions=[
                        Transition(
                            target_node_id="success_path",
                            condition=TransitionCondition(
                                type="equation",
                                value="tool_result.status == success",
                                equations=[
                                    EquationClause(
                                        left="tool_result.status",
                                        operator="==",
                                        right="success",
                                    )
                                ],
                            ),
                        ),
                        Transition(
                            target_node_id="failure_path",
                            condition=TransitionCondition(type="always", value="Else"),
                        ),
                    ],
                ),
                "success_path": AgentNode(
                    id="success_path",
                    state_prompt="success",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
                "failure_path": AgentNode(
                    id="failure_path",
                    state_prompt="failure",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
            },
            entry_node_id="tool",
            source_type="retell",
        )

        engine = ConversationEngine(graph, model="openai/gpt-4o-mini")
        with caplog.at_level(logging.WARNING, logger="voicetest.engine.conversation"):
            result = await engine._process_node()

        # Equation on `tool_result.status` evaluates False (variable absent),
        # falls through to the always edge.
        assert result.transitioned_to == "failure_path"


class TestLogicalOperator:
    """Tests for logical_operator (AND/OR) on equation transitions."""

    @pytest.fixture
    def or_logic_graph(self):
        """Graph with a logic node using OR logical_operator."""
        return AgentGraph(
            nodes={
                "router": AgentNode(
                    id="router",
                    state_prompt="",
                    transitions=[
                        Transition(
                            target_node_id="match",
                            condition=TransitionCondition(
                                type="equation",
                                value="x == 1 OR y == 2",
                                logical_operator="or",
                                equations=[
                                    EquationClause(left="x", operator="==", right="1"),
                                    EquationClause(left="y", operator="==", right="2"),
                                ],
                            ),
                        ),
                        Transition(
                            target_node_id="fallback",
                            condition=TransitionCondition(type="always", value="Else"),
                        ),
                    ],
                    node_type=NodeType.LOGIC,
                ),
                "match": AgentNode(
                    id="match",
                    state_prompt="Matched.",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
                "fallback": AgentNode(
                    id="fallback",
                    state_prompt="Fallback.",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
            },
            entry_node_id="router",
            source_type="retell",
        )

    @pytest.mark.asyncio
    async def test_or_operator_any_clause_matches(self, or_logic_graph):
        """OR operator: any single clause matching triggers transition."""
        engine = ConversationEngine(
            or_logic_graph,
            model="openai/gpt-4o-mini",
            dynamic_variables={"x": "1", "y": "99"},
        )

        with patch("voicetest.engine.conversation.call_llm") as mock_llm:
            result = await engine._process_node()

        mock_llm.assert_not_called()
        assert result.transitioned_to == "match"

    @pytest.mark.asyncio
    async def test_or_operator_no_clause_matches_falls_through(self, or_logic_graph):
        """OR operator: no clauses matching falls through to else."""
        engine = ConversationEngine(
            or_logic_graph,
            model="openai/gpt-4o-mini",
            dynamic_variables={"x": "99", "y": "99"},
        )

        with patch("voicetest.engine.conversation.call_llm") as mock_llm:
            result = await engine._process_node()

        mock_llm.assert_not_called()
        assert result.transitioned_to == "fallback"

    @pytest.mark.asyncio
    async def test_and_operator_explicit_all_must_match(self):
        """AND operator (explicit): all clauses must match."""
        graph = AgentGraph(
            nodes={
                "router": AgentNode(
                    id="router",
                    state_prompt="",
                    transitions=[
                        Transition(
                            target_node_id="match",
                            condition=TransitionCondition(
                                type="equation",
                                value="x == 1 AND y == 2",
                                logical_operator="and",
                                equations=[
                                    EquationClause(left="x", operator="==", right="1"),
                                    EquationClause(left="y", operator="==", right="2"),
                                ],
                            ),
                        ),
                        Transition(
                            target_node_id="fallback",
                            condition=TransitionCondition(type="always", value="Else"),
                        ),
                    ],
                    node_type=NodeType.LOGIC,
                ),
                "match": AgentNode(
                    id="match",
                    state_prompt="Matched.",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
                "fallback": AgentNode(
                    id="fallback",
                    state_prompt="Fallback.",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
            },
            entry_node_id="router",
            source_type="retell",
        )

        engine = ConversationEngine(
            graph,
            model="openai/gpt-4o-mini",
            dynamic_variables={"x": "1", "y": "99"},
        )

        with patch("voicetest.engine.conversation.call_llm"):
            result = await engine._process_node()

        assert result.transitioned_to == "fallback"


class TestExtractNodeHandling:
    """Tests for extract_dynamic_variables node processing."""

    @pytest.fixture
    def extract_graph(self):
        """Graph with an extract node that extracts variables then routes."""
        return AgentGraph(
            nodes={
                "extract": AgentNode(
                    id="extract",
                    state_prompt="",
                    variables_to_extract=[
                        VariableExtraction(
                            name="dob_month",
                            description="The month of birth",
                            type="string",
                            choices=["January", "February"],
                        ),
                        VariableExtraction(
                            name="dob_year",
                            description="The year of birth",
                            type="string",
                        ),
                    ],
                    transitions=[
                        Transition(
                            target_node_id="match",
                            condition=TransitionCondition(
                                type="equation",
                                value="dob_month == January AND dob_year == 1990",
                                equations=[
                                    EquationClause(
                                        left="dob_month",
                                        operator="==",
                                        right="January",
                                    ),
                                    EquationClause(
                                        left="dob_year",
                                        operator="==",
                                        right="1990",
                                    ),
                                ],
                            ),
                        ),
                        Transition(
                            target_node_id="no_match",
                            condition=TransitionCondition(type="always", value="Else"),
                        ),
                    ],
                    metadata={"retell_type": "extract_dynamic_variables"},
                    node_type=NodeType.EXTRACT,
                ),
                "match": AgentNode(
                    id="match",
                    state_prompt="Verified.",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
                "no_match": AgentNode(
                    id="no_match",
                    state_prompt="Not verified.",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
            },
            entry_node_id="extract",
            source_type="retell",
        )

    @pytest.mark.asyncio
    async def test_extract_node_calls_llm_to_extract_variables(self, extract_graph):
        """Extract node calls LLM to extract variables from conversation."""
        mock_result = AsyncMock()
        mock_result.dob_month = "January"
        mock_result.dob_year = "1990"

        with patch("voicetest.engine.conversation.call_llm", return_value=mock_result) as mock_llm:
            engine = ConversationEngine(extract_graph, model="openai/gpt-4o-mini")
            await engine.add_user_message("My birthday is January 15, 1990")
            await engine._process_node()

        mock_llm.assert_called_once()

    @pytest.mark.asyncio
    async def test_extract_node_stores_variables(self, extract_graph):
        """Extracted values are stored in dynamic variables."""
        mock_result = AsyncMock()
        mock_result.dob_month = "January"
        mock_result.dob_year = "1990"

        with patch("voicetest.engine.conversation.call_llm", return_value=mock_result):
            engine = ConversationEngine(extract_graph, model="openai/gpt-4o-mini")
            await engine.add_user_message("My birthday is January 15, 1990")
            await engine._process_node()

        assert engine._dynamic_variables["dob_month"] == "January"
        assert engine._dynamic_variables["dob_year"] == "1990"

    @pytest.mark.asyncio
    async def test_extract_node_routes_on_match(self, extract_graph):
        """Extract node routes to match when equations match extracted values."""
        mock_result = AsyncMock()
        mock_result.dob_month = "January"
        mock_result.dob_year = "1990"

        with patch("voicetest.engine.conversation.call_llm", return_value=mock_result):
            engine = ConversationEngine(extract_graph, model="openai/gpt-4o-mini")
            await engine.add_user_message("My birthday is January 15, 1990")
            result = await engine._process_node()

        assert result.transitioned_to == "match"

    @pytest.mark.asyncio
    async def test_extract_node_falls_through_on_no_match(self, extract_graph):
        """Extract node falls through to else when equations don't match."""
        mock_result = AsyncMock()
        mock_result.dob_month = "February"
        mock_result.dob_year = "2000"

        with patch("voicetest.engine.conversation.call_llm", return_value=mock_result):
            engine = ConversationEngine(extract_graph, model="openai/gpt-4o-mini")
            await engine.add_user_message("My birthday is February 1, 2000")
            result = await engine._process_node()

        assert result.transitioned_to == "no_match"

    @pytest.mark.asyncio
    async def test_extraction_does_not_mutate_caller_variables(self, extract_graph):
        mock_result = AsyncMock()
        mock_result.dob_month = "January"
        mock_result.dob_year = "1990"
        caller_variables = {"name": "Ada"}

        with patch("voicetest.engine.conversation.call_llm", return_value=mock_result):
            engine = ConversationEngine(
                extract_graph, model="openai/gpt-4o-mini", dynamic_variables=caller_variables
            )
            await engine.add_user_message("My birthday is January 15, 1990")
            await engine._process_node()

        assert caller_variables == {"name": "Ada"}
        assert engine._dynamic_variables["dob_month"] == "January"

    @pytest.mark.asyncio
    async def test_reset_restores_initial_variables_and_rerenders(self):
        graph = AgentGraph(
            nodes={
                "extract": AgentNode(
                    id="extract",
                    state_prompt="",
                    variables_to_extract=[VariableExtraction(name="color", description="Color")],
                    transitions=[
                        Transition(
                            target_node_id="confirm",
                            condition=TransitionCondition(type="always", value="Else"),
                        ),
                    ],
                    node_type=NodeType.EXTRACT,
                ),
                "confirm": AgentNode(
                    id="confirm",
                    state_prompt="Chose {{color}} for {{name}}.",
                    node_type=NodeType.CONVERSATION,
                ),
            },
            entry_node_id="extract",
            source_type="retell",
        )
        mock_result = AsyncMock()
        mock_result.color = "blue"

        with patch("voicetest.engine.conversation.call_llm", return_value=mock_result):
            engine = ConversationEngine(
                graph, model="openai/gpt-4o-mini", dynamic_variables={"name": "Ada"}
            )
            await engine.add_user_message("Blue")
            await engine._process_node()
        assert engine.graph.nodes["confirm"].state_prompt == "Chose blue for Ada."

        engine.reset()

        assert engine._dynamic_variables == {"name": "Ada"}
        assert engine.graph.nodes["confirm"].state_prompt == "Chose {{color}} for Ada."

    @pytest.mark.asyncio
    async def test_extract_node_produces_empty_response(self, extract_graph):
        """Extract node produces empty response like logic nodes."""
        mock_result = AsyncMock()
        mock_result.dob_month = "January"
        mock_result.dob_year = "1990"

        with patch("voicetest.engine.conversation.call_llm", return_value=mock_result):
            engine = ConversationEngine(extract_graph, model="openai/gpt-4o-mini")
            await engine.add_user_message("My birthday is January 15, 1990")
            result = await engine._process_node()

        assert result.response == ""

    @pytest.mark.asyncio
    async def test_extract_node_records_transition(self, extract_graph):
        """Extract node records transition in nodes_visited."""
        mock_result = AsyncMock()
        mock_result.dob_month = "January"
        mock_result.dob_year = "1990"

        with patch("voicetest.engine.conversation.call_llm", return_value=mock_result):
            engine = ConversationEngine(extract_graph, model="openai/gpt-4o-mini")
            await engine.add_user_message("My birthday is January 15, 1990")
            result = await engine._process_node()

        assert "match" in engine.nodes_visited
        assert len(result.tool_calls) == 1
        assert result.tool_calls[0].name == "route_to_match"

    @pytest.mark.asyncio
    async def test_extract_node_expands_dynamic_variables_in_field_description(self):
        graph = AgentGraph(
            nodes={
                "extract": AgentNode(
                    id="extract",
                    state_prompt="",
                    variables_to_extract=[
                        VariableExtraction(
                            name="selected_color",
                            description=(
                                "If the caller accepts the suggested color, "
                                "return the value from {{available_color}}."
                            ),
                            type="string",
                        ),
                    ],
                    transitions=[],
                    node_type=NodeType.EXTRACT,
                ),
            },
            entry_node_id="extract",
            source_type="retell",
        )
        mock_result = AsyncMock()
        mock_result.selected_color = "blue"

        with patch("voicetest.engine.conversation.call_llm", return_value=mock_result) as mock_llm:
            engine = ConversationEngine(
                graph,
                model="openai/gpt-4o-mini",
                dynamic_variables={"available_color": "blue"},
            )
            await engine.add_user_message("Yes, use it.")
            await engine._process_node()

        sig = mock_llm.call_args.args[1]
        desc = sig.output_fields["selected_color"].json_schema_extra["desc"]
        assert "{{available_color}}" not in desc
        assert "return the value from blue." in desc

    @pytest.mark.asyncio
    async def test_extraction_rerenders_graph_with_extracted_variables(self):
        graph = AgentGraph(
            nodes={
                "extract": AgentNode(
                    id="extract",
                    state_prompt="",
                    variables_to_extract=[
                        VariableExtraction(name="color", description="The chosen color"),
                    ],
                    transitions=[
                        Transition(
                            target_node_id="confirm",
                            condition=TransitionCondition(type="always", value="Else"),
                        ),
                    ],
                    node_type=NodeType.EXTRACT,
                ),
                "confirm": AgentNode(
                    id="confirm",
                    state_prompt="Confirm the caller chose {{color}}.",
                    node_type=NodeType.CONVERSATION,
                ),
            },
            entry_node_id="extract",
            source_type="retell",
        )
        signatures = []

        async def mock_call_llm(model, signature, **kwargs):
            signatures.append(signature)

            class MockResult:
                color = "blue"
                response = "You chose blue."

            return MockResult()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            engine = ConversationEngine(graph, model="openai/gpt-4o-mini")
            await engine.add_user_message("Blue, please.")
            await engine.advance()

        assert signatures[-1].__doc__ == "Confirm the caller chose blue."
        assert engine.graph.nodes["confirm"].state_prompt == "Confirm the caller chose blue."
        assert graph.nodes["confirm"].state_prompt == "Confirm the caller chose {{color}}."


class TestTransitionTextRendering:
    @pytest.mark.asyncio
    async def test_transition_and_global_conditions_are_rendered(self):
        graph = AgentGraph(
            nodes={
                "main": AgentNode(
                    id="main",
                    state_prompt="Help the caller.",
                    transitions=[
                        Transition(
                            target_node_id="sales",
                            condition=TransitionCondition(
                                type="llm_prompt",
                                value="Caller asks about {{product}}",
                            ),
                            description="Route {{product}} questions",
                        ),
                    ],
                    node_type=NodeType.CONVERSATION,
                ),
                "sales": AgentNode(
                    id="sales",
                    state_prompt="Sell.",
                    node_type=NodeType.CONVERSATION,
                ),
                "support": AgentNode(
                    id="support",
                    state_prompt="Support.",
                    node_type=NodeType.CONVERSATION,
                    global_node_setting=GlobalNodeSetting(
                        condition="Caller reports a broken {{product}}",
                    ),
                ),
            },
            entry_node_id="main",
            source_type="retell",
        )
        captured_transitions = []

        async def mock_call_llm(model, signature, **kwargs):
            if "available_transitions" in kwargs:
                captured_transitions.extend(kwargs["available_transitions"])

            class MockResult:
                objectives_complete = False
                transition_to = "none"
                response = "Sure."

            return MockResult()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            engine = ConversationEngine(
                graph,
                model="openai/gpt-4o-mini",
                dynamic_variables={"product": "kettle"},
            )
            await engine.add_user_message("Hi")
            await engine.advance()

        by_target = {t.target: t for t in captured_transitions}
        assert by_target["sales"].condition == "Caller asks about kettle"
        assert by_target["sales"].description == "Route kettle questions"
        assert by_target["support"].condition == "Caller reports a broken kettle"


class TestAlwaysEdgeOnConversationNodes:
    """Tests for always_edge auto-transition on conversation nodes."""

    @pytest.fixture
    def graph_with_always_edge(self):
        """Conversation node with only an always_edge (speak then auto-transition)."""
        return AgentGraph(
            nodes={
                "farewell": AgentNode(
                    id="farewell",
                    state_prompt="Thank the caller and provide contact info.",
                    transitions=[
                        Transition(
                            target_node_id="end",
                            condition=TransitionCondition(type="always", value="Always"),
                        ),
                    ],
                    metadata={"retell_type": "conversation"},
                    node_type=NodeType.CONVERSATION,
                ),
                "end": AgentNode(
                    id="end",
                    state_prompt="End.",
                    transitions=[],
                    metadata={"retell_type": "end"},
                    node_type=NodeType.CONVERSATION,
                ),
            },
            entry_node_id="farewell",
            source_type="retell",
        )

    @pytest.mark.asyncio
    async def test_always_edge_auto_fires_after_response(self, graph_with_always_edge):
        """Conversation node with only always transition: LLM speaks, then auto-transitions."""
        engine = ConversationEngine(graph_with_always_edge, model="openai/gpt-4o-mini")

        async def mock_call_llm(model, signature, **kwargs):
            # The LLM should NOT see available_transitions for always-only nodes
            class MockResult:
                response = "Thank you, please call us at 555-1234."
                objectives_complete = False
                transition_to = "none"

            return MockResult()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            await engine.add_user_message("ok bye")
            result = await engine._process_node()

        assert result.response == "Thank you, please call us at 555-1234."
        assert result.transitioned_to == "end"
        assert engine.current_node == "end"

    @pytest.fixture
    def graph_with_mixed_edges_and_always(self):
        """Conversation node with regular edges + an always_edge fallback."""
        return AgentGraph(
            nodes={
                "main": AgentNode(
                    id="main",
                    state_prompt="Help the user.",
                    transitions=[
                        Transition(
                            target_node_id="billing",
                            condition=TransitionCondition(
                                type="llm_prompt", value="User has billing question"
                            ),
                        ),
                        Transition(
                            target_node_id="end",
                            condition=TransitionCondition(type="always", value="Always"),
                        ),
                    ],
                    metadata={"retell_type": "conversation"},
                    node_type=NodeType.CONVERSATION,
                ),
                "billing": AgentNode(
                    id="billing",
                    state_prompt="Billing.",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
                "end": AgentNode(
                    id="end", state_prompt="End.", transitions=[], node_type=NodeType.CONVERSATION
                ),
            },
            entry_node_id="main",
            source_type="retell",
        )

    @pytest.mark.asyncio
    async def test_llm_transition_takes_priority_over_always(
        self, graph_with_mixed_edges_and_always
    ):
        """If LLM picks a regular transition, always doesn't fire."""
        engine = ConversationEngine(graph_with_mixed_edges_and_always, model="openai/gpt-4o-mini")

        async def mock_call_llm(model, signature, **kwargs):
            class MockResult:
                response = "Let me help with billing."
                objectives_complete = True
                transition_to = "billing"

            return MockResult()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            await engine.add_user_message("I have a billing question")
            result = await engine.advance()

        assert result.transitioned_to == "billing"

    @pytest.mark.asyncio
    async def test_always_fires_as_fallback_when_llm_picks_none(
        self, graph_with_mixed_edges_and_always
    ):
        """If LLM picks 'none', always transition fires as fallback."""
        engine = ConversationEngine(graph_with_mixed_edges_and_always, model="openai/gpt-4o-mini")

        async def mock_call_llm(model, signature, **kwargs):
            class MockResult:
                response = "Goodbye!"
                objectives_complete = False
                transition_to = "none"

            return MockResult()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            await engine.add_user_message("thanks, bye")
            result = await engine.advance()

        assert result.transitioned_to == "end"
        assert engine.current_node == "end"


class TestToolMessagesInTranscript:
    """Tests for tool messages appearing in transcript for non-speech actions."""

    @pytest.fixture
    def logic_graph_with_fallback(self):
        """Graph with a logic node that has equation edges + an always fallback."""
        return AgentGraph(
            nodes={
                "router": AgentNode(
                    id="router",
                    state_prompt="",
                    transitions=[
                        Transition(
                            target_node_id="premium_support",
                            condition=TransitionCondition(
                                type="equation",
                                value="account_type == premium",
                                equations=[
                                    EquationClause(
                                        left="account_type",
                                        operator="==",
                                        right="premium",
                                    )
                                ],
                            ),
                        ),
                        Transition(
                            target_node_id="fallback",
                            condition=TransitionCondition(
                                type="always",
                                value="Else",
                            ),
                        ),
                    ],
                    metadata={"retell_type": "branch"},
                    node_type=NodeType.LOGIC,
                ),
                "premium_support": AgentNode(
                    id="premium_support",
                    state_prompt="Premium support.",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
                "fallback": AgentNode(
                    id="fallback",
                    state_prompt="Fallback support.",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
            },
            entry_node_id="router",
            source_type="retell",
        )

    @pytest.fixture
    def extract_graph(self):
        """Graph with an extract node that extracts variables then routes."""
        return AgentGraph(
            nodes={
                "extract": AgentNode(
                    id="extract",
                    state_prompt="",
                    variables_to_extract=[
                        VariableExtraction(
                            name="dob_month",
                            description="The month of birth",
                            type="string",
                            choices=["January", "February"],
                        ),
                        VariableExtraction(
                            name="dob_year",
                            description="The year of birth",
                            type="string",
                        ),
                    ],
                    transitions=[
                        Transition(
                            target_node_id="match",
                            condition=TransitionCondition(
                                type="equation",
                                value="dob_month == January AND dob_year == 1990",
                                equations=[
                                    EquationClause(
                                        left="dob_month",
                                        operator="==",
                                        right="January",
                                    ),
                                    EquationClause(
                                        left="dob_year",
                                        operator="==",
                                        right="1990",
                                    ),
                                ],
                            ),
                        ),
                        Transition(
                            target_node_id="no_match",
                            condition=TransitionCondition(type="always", value="Else"),
                        ),
                    ],
                    metadata={"retell_type": "extract_dynamic_variables"},
                    node_type=NodeType.EXTRACT,
                ),
                "match": AgentNode(
                    id="match",
                    state_prompt="Verified.",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
                "no_match": AgentNode(
                    id="no_match",
                    state_prompt="Not verified.",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
            },
            entry_node_id="extract",
            source_type="retell",
        )

    @pytest.mark.asyncio
    async def test_apply_transition_adds_tool_message(self, logic_graph_with_fallback):
        """_apply_transition should append a tool message to the transcript."""

        engine = ConversationEngine(
            logic_graph_with_fallback,
            model="openai/gpt-4o-mini",
            dynamic_variables={"account_type": "premium"},
        )
        turn_result = TurnResult(response="")
        await engine._apply_transition(turn_result, "premium_support")

        tool_msgs = [m for m in engine._transcript if m.role == "tool"]
        assert len(tool_msgs) == 1
        assert "Transitioned to premium_support" in tool_msgs[0].content
        assert tool_msgs[0].metadata["tool_name"] == "route_to_premium_support"
        assert tool_msgs[0].metadata["node_id"] == "premium_support"

    @pytest.mark.asyncio
    async def test_logic_node_produces_tool_message_not_empty_agent(
        self, logic_graph_with_fallback
    ):
        """Logic node should produce tool messages, not an empty agent message."""
        with patch("voicetest.engine.conversation.call_llm"):
            engine = ConversationEngine(
                logic_graph_with_fallback,
                model="openai/gpt-4o-mini",
                dynamic_variables={"account_type": "premium"},
            )
            await engine._process_node()

        tool_msgs = [m for m in engine._transcript if m.role == "tool"]
        assert len(tool_msgs) >= 1
        assert "Transitioned to premium_support" in tool_msgs[0].content

        agent_msgs = [m for m in engine._transcript if m.role == "assistant"]
        empty_agent = [m for m in agent_msgs if m.content == ""]
        assert len(empty_agent) == 0

    @pytest.mark.asyncio
    async def test_logic_node_always_fallback_produces_tool_message(
        self, logic_graph_with_fallback
    ):
        """Always-edge fallback should also produce a tool message."""
        with patch("voicetest.engine.conversation.call_llm"):
            engine = ConversationEngine(
                logic_graph_with_fallback,
                model="openai/gpt-4o-mini",
                dynamic_variables={"account_type": "enterprise"},
            )
            await engine._process_node()

        tool_msgs = [m for m in engine._transcript if m.role == "tool"]
        assert len(tool_msgs) >= 1
        assert "Transitioned to fallback" in tool_msgs[0].content

    @pytest.mark.asyncio
    async def test_extract_node_produces_extraction_tool_message(self, extract_graph):
        """Extract node should produce a tool message with extracted variable values."""
        mock_result = AsyncMock()
        mock_result.dob_month = "January"
        mock_result.dob_year = "1990"

        with patch("voicetest.engine.conversation.call_llm", return_value=mock_result):
            engine = ConversationEngine(extract_graph, model="openai/gpt-4o-mini")
            await engine.add_user_message("My birthday is January 15, 1990")
            await engine._process_node()

        tool_msgs = [m for m in engine._transcript if m.role == "tool"]
        extract_msgs = [m for m in tool_msgs if "Extracted" in m.content]
        assert len(extract_msgs) == 1
        assert "dob_month=January" in extract_msgs[0].content
        assert "dob_year=1990" in extract_msgs[0].content
        assert extract_msgs[0].metadata["tool_name"] == "extract_variables"
        assert extract_msgs[0].metadata["extracted"] == {
            "dob_month": "January",
            "dob_year": "1990",
        }

    @pytest.mark.asyncio
    async def test_extract_node_extraction_plus_transition_tool_messages(self, extract_graph):
        """Extract node should have both extraction and transition tool messages."""
        mock_result = AsyncMock()
        mock_result.dob_month = "January"
        mock_result.dob_year = "1990"

        with patch("voicetest.engine.conversation.call_llm", return_value=mock_result):
            engine = ConversationEngine(extract_graph, model="openai/gpt-4o-mini")
            await engine.add_user_message("My birthday is January 15, 1990")
            await engine._process_node()

        tool_msgs = [m for m in engine._transcript if m.role == "tool"]
        assert len(tool_msgs) == 2
        assert "Extracted" in tool_msgs[0].content
        assert "Transitioned to" in tool_msgs[1].content

    @pytest.mark.asyncio
    async def test_tool_messages_have_correct_metadata(self, logic_graph_with_fallback):
        """Tool messages should have tool_name and node_id metadata."""
        with patch("voicetest.engine.conversation.call_llm"):
            engine = ConversationEngine(
                logic_graph_with_fallback,
                model="openai/gpt-4o-mini",
                dynamic_variables={"account_type": "premium"},
            )
            await engine._process_node()

        tool_msgs = [m for m in engine._transcript if m.role == "tool"]
        for msg in tool_msgs:
            assert "tool_name" in msg.metadata
            assert "node_id" in msg.metadata


class TestTranscriptOrdering:
    """Assistant response must appear before transition tool message in transcript."""

    @pytest.fixture
    def two_node_graph(self):
        return AgentGraph(
            nodes={
                "greeting": AgentNode(
                    id="greeting",
                    state_prompt="Greet the user.",
                    transitions=[
                        Transition(
                            target_node_id="billing",
                            condition=TransitionCondition(
                                type="llm_prompt",
                                value="User asks about billing",
                            ),
                        ),
                    ],
                    node_type=NodeType.CONVERSATION,
                ),
                "billing": AgentNode(
                    id="billing",
                    state_prompt="Help with billing.",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
            },
            entry_node_id="greeting",
            source_type="custom",
        )

    @pytest.mark.asyncio
    async def test_transition_before_response_in_transcript(self, two_node_graph):
        """When advance() transitions and responds, the transition tool message
        should precede the agent response (agent responds from destination)."""
        engine = ConversationEngine(
            graph=two_node_graph,
            model="test/model",
        )
        await engine.add_user_message("I need help with my bill")

        async def mock_call_llm(model, signature, **kwargs):
            class Result:
                response = "Let me help you with billing."
                objectives_complete = True
                transition_to = "billing"

            return Result()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            await engine.advance()

        transcript = engine.transcript
        tool_msgs = [m for m in transcript if m.role == "tool"]
        agent_msgs = [m for m in transcript if m.role == "assistant"]

        assert len(tool_msgs) == 1
        assert "billing" in tool_msgs[0].content
        assert len(agent_msgs) == 1

        tool_idx = next(i for i, m in enumerate(transcript) if m.role == "tool")
        agent_idx = next(i for i, m in enumerate(transcript) if m.role == "assistant")
        assert tool_idx < agent_idx, (
            f"Transition (index {tool_idx}) should come before "
            f"agent response (index {agent_idx}). "
            f"Transcript: {[(m.role, m.content[:40]) for m in transcript]}"
        )


class TestEndCallNode:
    """End call nodes: agent speaks from the node's prompt (if any), then ends."""

    @pytest.fixture
    def graph_with_prompted_end_node(self):
        """Graph where end_call node has its own prompt (CF-style)."""
        return AgentGraph(
            nodes={
                "greeting": AgentNode(
                    id="greeting",
                    state_prompt="Greet the user.",
                    transitions=[
                        Transition(
                            target_node_id="end_call",
                            condition=TransitionCondition(
                                type="llm_prompt",
                                value="User wants to end",
                            ),
                        ),
                    ],
                    node_type=NodeType.CONVERSATION,
                ),
                "end_call": AgentNode(
                    id="end_call",
                    state_prompt="Thank the customer for calling. Say goodbye.",
                    node_type=NodeType.END,
                    tools=[
                        ToolDefinition(
                            name="end_call",
                            description="End the call",
                            type="end_call",
                        ),
                    ],
                    transitions=[],
                ),
            },
            entry_node_id="greeting",
            source_type="retell",
        )

    @pytest.fixture
    def graph_with_promptless_end_node(self):
        """Graph where end_call node has no prompt (LLM-style synthetic)."""
        return AgentGraph(
            nodes={
                "greeting": AgentNode(
                    id="greeting",
                    state_prompt="Greet the user.",
                    transitions=[
                        Transition(
                            target_node_id="end_call",
                            condition=TransitionCondition(
                                type="llm_prompt",
                                value="User wants to end",
                            ),
                        ),
                    ],
                    node_type=NodeType.CONVERSATION,
                ),
                "end_call": AgentNode(
                    id="end_call",
                    state_prompt="",
                    node_type=NodeType.END,
                    tools=[
                        ToolDefinition(
                            name="end_call",
                            description="End the call",
                            type="end_call",
                        ),
                    ],
                    transitions=[],
                ),
            },
            entry_node_id="greeting",
            source_type="retell-llm",
        )

    @pytest.mark.asyncio
    async def test_end_node_with_prompt_speaks_then_ends(self, graph_with_prompted_end_node):
        """End call node with a prompt should speak from it, then set end_call_invoked."""
        engine = ConversationEngine(
            graph=graph_with_prompted_end_node,
            model="test/model",
        )
        engine._current_node = "end_call"
        await engine.add_user_message("Goodbye")

        async def mock_call_llm(model, signature, **kwargs):
            class MockResult:
                response = "Thank you for calling! Goodbye."
                objectives_complete = False
                transition_to = "none"

            return MockResult()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            result = await engine.advance()

        assert result.response == "Thank you for calling! Goodbye."
        assert result.end_call_invoked is True
        assert engine.end_call_invoked is True

    @pytest.mark.asyncio
    async def test_end_node_without_prompt_ends_immediately(self, graph_with_promptless_end_node):
        """End call node without a prompt should end immediately (no LLM call)."""
        engine = ConversationEngine(
            graph=graph_with_promptless_end_node,
            model="test/model",
        )
        engine._current_node = "end_call"

        result = await engine.advance()

        assert result.response == ""
        assert result.end_call_invoked is True
        assert engine.end_call_invoked is True

    @pytest.mark.asyncio
    async def test_transition_to_end_node_then_speaks(self, graph_with_prompted_end_node):
        """When advance() transitions to an end node with a prompt, the end node should
        speak in the NEXT advance() call (not auto-fire like logic nodes)."""
        engine = ConversationEngine(
            graph=graph_with_prompted_end_node,
            model="test/model",
        )
        await engine.add_user_message("I want to leave")

        call_count = 0

        async def mock_call_llm(model, signature, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:

                class TransitionResult:
                    objectives_complete = True
                    transition_to = "end_call"

                return TransitionResult()

            class EndResult:
                response = "Thank you for calling!"

            return EndResult()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            result1 = await engine.advance()

        assert result1.response == "Thank you for calling!"
        assert result1.transitioned_to == "end_call"
        assert result1.end_call_invoked is True


class TestEngineExpandsSnippets:
    """Verify snippet refs in prompts are resolved before LLM call."""

    @pytest.fixture
    def graph_with_snippets(self):
        """Graph with snippet refs in both general and node prompts."""
        return AgentGraph(
            nodes={
                "main": AgentNode(
                    id="main",
                    state_prompt="Node says: {%greeting%}. Use {{name}}.",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
            },
            entry_node_id="main",
            source_type="custom",
            source_metadata={"general_prompt": "General: {%greeting%}"},
            snippets={"greeting": "Hello friend"},
        )

    @pytest.mark.asyncio
    async def test_snippets_expanded_before_llm_call(self, graph_with_snippets):
        engine = ConversationEngine(
            graph=graph_with_snippets,
            model="test/model",
            dynamic_variables={"name": "Alice"},
        )
        await engine.add_user_message("hi")

        mock_result = AsyncMock()
        mock_result.response = "mock response"
        mock_result.objectives_complete = False
        mock_result.transition_to = "none"

        with patch("voicetest.engine.conversation.call_llm", return_value=mock_result) as mock_llm:
            await engine._process_node()

            call_kwargs = mock_llm.call_args
            general = call_kwargs.kwargs.get("general_instructions", "")
            # State prompt is now the signature docstring
            signature = call_kwargs.args[1]
            state = signature.__doc__

            assert "Hello friend" in general
            assert "{%greeting%}" not in general

            assert "Hello friend" in state
            assert "{%greeting%}" not in state
            assert "Alice" in state
            assert "{{name}}" not in state


class TestOnTurnCallback:
    """Tests for real-time transcript updates via _on_turn callback."""

    @pytest.mark.asyncio
    async def test_on_turn_fires_on_transition(self, simple_graph):
        """on_turn should fire when a transition appends a tool message mid-advance."""

        engine = ConversationEngine(simple_graph, model="openai/gpt-4o-mini")

        snapshots = []

        async def on_turn(transcript):
            snapshots.append([m.role for m in transcript])

        engine._on_turn = on_turn

        async def mock_call_llm(model, signature, **kwargs):
            class MockResult:
                response = "Goodbye!"
                objectives_complete = True
                transition_to = "farewell"

            return MockResult()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            await engine.add_user_message("I want to leave")
            await engine.advance()

        assert len(snapshots) == 3
        assert snapshots[0] == ["user"]
        assert snapshots[1] == ["user", "tool"]
        assert snapshots[2] == ["user", "tool", "assistant"]

    @pytest.mark.asyncio
    async def test_on_turn_fires_on_response_without_transition(self, simple_graph):
        """on_turn should fire when response is appended even without transition."""

        engine = ConversationEngine(simple_graph, model="openai/gpt-4o-mini")

        snapshots = []

        async def on_turn(transcript):
            snapshots.append([m.role for m in transcript])

        engine._on_turn = on_turn

        async def mock_call_llm(model, signature, **kwargs):
            class MockResult:
                response = "Hello there!"
                objectives_complete = False
                transition_to = "none"

            return MockResult()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            await engine.add_user_message("Hi!")
            await engine.advance()

        assert len(snapshots) == 2
        assert snapshots[0] == ["user"]
        assert snapshots[1] == ["user", "assistant"]

    @pytest.mark.asyncio
    async def test_no_callback_when_on_turn_not_set(self, simple_graph):
        """Engine works fine without on_turn set (default None)."""

        engine = ConversationEngine(simple_graph, model="openai/gpt-4o-mini")

        async def mock_call_llm(model, signature, **kwargs):
            class MockResult:
                response = "Hello!"
                objectives_complete = False
                transition_to = "none"

            return MockResult()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            await engine.add_user_message("Hi!")
            result = await engine.advance()

        assert result.response == "Hello!"


class TestGlobalNodeConversation:
    """Tests for global node support in ConversationEngine."""

    def test_engine_initial_originator_stack_empty(self, graph_with_global_node):
        engine = ConversationEngine(graph_with_global_node, model="openai/gpt-4o-mini")
        assert engine.originator_stack == []

    @pytest.mark.asyncio
    async def test_transition_to_global_node_pushes_originator(self, graph_with_global_node):
        engine = ConversationEngine(graph_with_global_node, model="openai/gpt-4o-mini")

        call_count = 0

        async def mock_call_llm(model, signature, **kwargs):
            nonlocal call_count
            call_count += 1

            class ResponseResult:
                response = "Hello!"

            class TransitionToGlobal:
                objectives_complete = True
                transition_to = "cancel_request"
                reasoning = ""

            class NoTransition:
                objectives_complete = False
                transition_to = "none"
                reasoning = ""

            if call_count == 1:
                return TransitionToGlobal()
            if call_count == 2:
                return ResponseResult()
            return NoTransition()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            await engine.add_user_message("I want to cancel")
            await engine.advance()

        assert engine.current_node == "cancel_request"
        assert engine.originator_stack == ["greeting"]

    @pytest.mark.asyncio
    async def test_go_back_pops_originator(self, graph_with_global_node):
        engine = ConversationEngine(graph_with_global_node, model="openai/gpt-4o-mini")

        call_count = 0

        async def mock_call_llm(model, signature, **kwargs):
            nonlocal call_count
            call_count += 1

            class ResponseResult:
                response = "OK!"

            class TransitionToGlobal:
                objectives_complete = True
                transition_to = "cancel_request"
                reasoning = ""

            class GoBack:
                objectives_complete = True
                transition_to = "greeting"
                reasoning = ""

            class NoTransition:
                objectives_complete = False
                transition_to = "none"
                reasoning = ""

            if call_count == 1:
                return TransitionToGlobal()
            if call_count == 2:
                return ResponseResult()
            if call_count == 3:
                return GoBack()
            if call_count == 4:
                return ResponseResult()
            return NoTransition()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            await engine.add_user_message("I want to cancel")
            await engine.advance()
            assert engine.originator_stack == ["greeting"]

            await engine.add_user_message("Actually, never mind")
            await engine.advance()

        assert engine.current_node == "greeting"
        assert engine.originator_stack == []

    @pytest.mark.asyncio
    async def test_global_node_with_no_go_back_uses_regular_edges(
        self, graph_with_global_no_go_back
    ):
        engine = ConversationEngine(graph_with_global_no_go_back, model="openai/gpt-4o-mini")

        call_count = 0

        async def mock_call_llm(model, signature, **kwargs):
            nonlocal call_count
            call_count += 1

            class ResponseResult:
                response = "Emergency!"

            class TransitionToGlobal:
                objectives_complete = True
                transition_to = "emergency_end"
                reasoning = ""

            if call_count == 1:
                return TransitionToGlobal()
            return ResponseResult()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            await engine.add_user_message("There is a fire!")
            result = await engine.advance()

        assert engine.current_node == "emergency_end"
        assert result.end_call_invoked is True

    @pytest.mark.asyncio
    async def test_forward_from_global_node_pops_originator(self):
        """Taking a regular edge from a global node (not go-back) cleans up the stack."""

        graph = AgentGraph(
            nodes={
                "greeting": AgentNode(
                    id="greeting",
                    state_prompt="Greet.",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
                "cancel": AgentNode(
                    id="cancel",
                    state_prompt="Confirm cancellation.",
                    transitions=[
                        Transition(
                            target_node_id="cancelled",
                            condition=TransitionCondition(
                                type="llm_prompt",
                                value="Caller confirms cancel",
                            ),
                        ),
                    ],
                    global_node_setting=GlobalNodeSetting(
                        condition="Caller wants to cancel",
                        go_back_conditions=[
                            GoBackCondition(
                                id="gb-1",
                                condition=TransitionCondition(
                                    type="llm_prompt",
                                    value="Caller changes mind",
                                ),
                            ),
                        ],
                    ),
                    node_type=NodeType.CONVERSATION,
                ),
                "cancelled": AgentNode(
                    id="cancelled",
                    state_prompt="Order cancelled.",
                    transitions=[],
                    node_type=NodeType.CONVERSATION,
                ),
            },
            entry_node_id="greeting",
            source_type="retell",
        )

        engine = ConversationEngine(graph, model="openai/gpt-4o-mini")
        call_count = 0

        async def mock_call_llm(model, signature, **kwargs):
            nonlocal call_count
            call_count += 1

            class ResponseResult:
                response = "OK!"

            class ToCancel:
                objectives_complete = True
                transition_to = "cancel"
                reasoning = ""

            class ToCancelled:
                objectives_complete = True
                transition_to = "cancelled"
                reasoning = ""

            if call_count == 1:
                return ToCancel()
            if call_count == 2:
                return ResponseResult()
            if call_count == 3:
                return ToCancelled()
            return ResponseResult()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            await engine.add_user_message("I want to cancel")
            await engine.advance()
            assert engine.originator_stack == ["greeting"]

            await engine.add_user_message("Yes, cancel it")
            await engine.advance()

        assert engine.current_node == "cancelled"
        assert engine.originator_stack == []

    def test_reset_clears_originator_stack(self, graph_with_global_node):
        engine = ConversationEngine(graph_with_global_node, model="openai/gpt-4o-mini")
        engine._originator_stack = ["greeting"]
        engine.reset()
        assert engine.originator_stack == []

    @pytest.mark.asyncio
    async def test_stacking_multiple_global_nodes(self, graph_with_multiple_global_nodes):
        """Entering global A from greeting, then global B from A, builds a stack."""
        engine = ConversationEngine(graph_with_multiple_global_nodes, model="openai/gpt-4o-mini")

        call_count = 0

        async def mock_call_llm(model, signature, **kwargs):
            nonlocal call_count
            call_count += 1

            class ResponseResult:
                response = "OK!"

            class ToCancel:
                objectives_complete = True
                transition_to = "cancel_request"
                reasoning = ""

            class ToSpecials:
                objectives_complete = True
                transition_to = "ask_specials"
                reasoning = ""

            class BackToCancel:
                objectives_complete = True
                transition_to = "cancel_request"
                reasoning = ""

            class BackToGreeting:
                objectives_complete = True
                transition_to = "greeting"
                reasoning = ""

            class NoTransition:
                objectives_complete = False
                transition_to = "none"
                reasoning = ""

            if call_count == 1:
                return ToCancel()
            if call_count == 2:
                return ResponseResult()
            if call_count == 3:
                return ToSpecials()
            if call_count == 4:
                return ResponseResult()
            if call_count == 5:
                return BackToCancel()
            if call_count == 6:
                return ResponseResult()
            if call_count == 7:
                return BackToGreeting()
            if call_count == 8:
                return ResponseResult()
            return NoTransition()

        with patch("voicetest.engine.conversation.call_llm", side_effect=mock_call_llm):
            await engine.add_user_message("I want to cancel")
            await engine.advance()
            assert engine.originator_stack == ["greeting"]

            await engine.add_user_message("What are the specials?")
            await engine.advance()
            assert engine.originator_stack == ["greeting", "cancel_request"]

            await engine.add_user_message("Not interested in specials")
            await engine.advance()
            assert engine.originator_stack == ["greeting"]
            assert engine.current_node == "cancel_request"

            await engine.add_user_message("Actually I want to keep ordering")
            await engine.advance()
            assert engine.originator_stack == []
            assert engine.current_node == "greeting"


def _transition_then_respond(pick: str):
    call_count = 0

    async def mock_call_llm(model, signature, **kwargs):
        nonlocal call_count
        call_count += 1

        class Pick:
            objectives_complete = True
            transition_to = pick
            reasoning = ""

        class ResponseResult:
            response = "OK!"

        return Pick() if call_count == 1 else ResponseResult()

    return mock_call_llm


class TestConversationTransitionFallbackValidation:
    """The conversation-node fallback only fires LLM picks that were offered (#53)."""

    @pytest.mark.asyncio
    async def test_unoffered_graph_node_is_not_entered(self, graph_with_global_node, caplog):
        engine = ConversationEngine(graph_with_global_node, model="openai/gpt-4o-mini")

        with (
            patch(
                "voicetest.engine.conversation.call_llm",
                side_effect=_transition_then_respond("confirm"),
            ),
            caplog.at_level(logging.WARNING, logger="voicetest.engine.conversation"),
        ):
            await engine.add_user_message("Pepperoni please")
            await engine.advance()

        assert engine.current_node == "greeting"
        assert engine.nodes_visited == ["greeting"]
        assert "'confirm'" in caplog.text
        assert "not offered" in caplog.text

    @pytest.mark.asyncio
    async def test_failed_equation_target_is_not_entered_via_llm_pick(self):
        graph = AgentGraph(
            nodes={
                "talk": AgentNode(
                    id="talk",
                    state_prompt="Ask the caller something.",
                    transitions=[
                        Transition(
                            target_node_id="vip_branch",
                            condition=TransitionCondition(
                                type="equation",
                                value="tier == vip",
                                equations=[EquationClause(left="tier", operator="==", right="vip")],
                            ),
                        ),
                        Transition(
                            target_node_id="llm_branch",
                            condition=TransitionCondition(
                                type="llm_prompt", value="User asked about billing"
                            ),
                        ),
                    ],
                    node_type=NodeType.CONVERSATION,
                ),
                "vip_branch": AgentNode(
                    id="vip_branch", state_prompt="vip", node_type=NodeType.CONVERSATION
                ),
                "llm_branch": AgentNode(
                    id="llm_branch", state_prompt="billing", node_type=NodeType.CONVERSATION
                ),
            },
            entry_node_id="talk",
            source_type="retell",
        )
        engine = ConversationEngine(
            graph, model="openai/gpt-4o-mini", dynamic_variables={"tier": "basic"}
        )

        with patch(
            "voicetest.engine.conversation.call_llm",
            side_effect=_transition_then_respond("vip_branch"),
        ):
            await engine.add_user_message("hi")
            await engine.advance()

        assert engine.current_node == "talk"

    @pytest.mark.asyncio
    async def test_global_node_with_mixed_case_id_is_entered(self):
        graph = AgentGraph(
            nodes={
                "greeting": AgentNode(
                    id="greeting",
                    state_prompt="Greet the caller.",
                    node_type=NodeType.CONVERSATION,
                ),
                "Cancel_Request": AgentNode(
                    id="Cancel_Request",
                    state_prompt="Confirm cancellation.",
                    global_node_setting=GlobalNodeSetting(condition="Caller wants to cancel"),
                    node_type=NodeType.CONVERSATION,
                ),
            },
            entry_node_id="greeting",
            source_type="retell",
        )
        engine = ConversationEngine(graph, model="openai/gpt-4o-mini")

        with patch(
            "voicetest.engine.conversation.call_llm",
            side_effect=_transition_then_respond("Cancel_Request"),
        ):
            await engine.add_user_message("Cancel my order")
            await engine.advance()

        assert engine.current_node == "Cancel_Request"
        assert engine.originator_stack == ["greeting"]


def _transfer_graph(transfer_prompt: str) -> AgentGraph:
    return AgentGraph(
        nodes={
            "main": AgentNode(
                id="main",
                state_prompt="Help the caller.",
                transitions=[
                    Transition(
                        target_node_id="nurse",
                        condition=TransitionCondition(type="llm_prompt", value="Wants a nurse"),
                    )
                ],
                node_type=NodeType.CONVERSATION,
            ),
            "nurse": AgentNode(
                id="nurse",
                state_prompt=transfer_prompt,
                node_type=NodeType.TRANSFER,
            ),
        },
        entry_node_id="main",
        source_type="custom",
    )


class _Reply:
    response = "Let me transfer you to a nurse now."
    objectives_complete = True
    transition_to = "nurse"


class TestTerminalNodeSpeech:
    @pytest.mark.asyncio
    async def test_transfer_node_with_prompt_speaks_then_ends(self):
        engine = ConversationEngine(
            _transfer_graph("Tell the caller you are transferring them."),
            model="openai/gpt-4o-mini",
        )

        with patch("voicetest.engine.conversation.call_llm", return_value=_Reply()):
            await engine.add_user_message("Can I talk to a nurse?")
            result = await engine.advance()

        assert engine.current_node == "nurse"
        assert result.response == "Let me transfer you to a nurse now."
        assert result.end_call_invoked is True

    @pytest.mark.asyncio
    async def test_transfer_node_without_prompt_ends_silently(self):
        engine = ConversationEngine(_transfer_graph(""), model="openai/gpt-4o-mini")

        with patch("voicetest.engine.conversation.call_llm", return_value=_Reply()):
            await engine.add_user_message("Can I talk to a nurse?")
            result = await engine.advance()

        assert result.response == ""
        assert result.end_call_invoked is True


class TestStaticTextNodes:
    @pytest.mark.asyncio
    async def test_static_text_is_spoken_verbatim_without_the_model(self):
        graph = AgentGraph(
            nodes={
                "main": AgentNode(
                    id="main",
                    state_prompt="Hi {{name}}, thanks for calling.",
                    instruction_type="static_text",
                    node_type=NodeType.CONVERSATION,
                ),
            },
            entry_node_id="main",
            source_type="custom",
        )
        engine = ConversationEngine(
            graph, model="openai/gpt-4o-mini", dynamic_variables={"name": "Alice"}
        )
        tokens: list[str] = []

        async def on_token(token: str) -> None:
            tokens.append(token)

        with patch("voicetest.engine.conversation.call_llm") as mock_llm:
            result = await engine.advance(on_token=on_token)

        mock_llm.assert_not_called()
        assert result.response == "Hi Alice, thanks for calling."
        assert tokens == ["Hi Alice, thanks for calling."]
        assert engine.transcript[-1].content == "Hi Alice, thanks for calling."


class TestDeterministicGlobalConditions:
    @staticmethod
    def _graph(
        go_back: bool = False, cool_down: int | None = None, condition: str = ""
    ) -> AgentGraph:
        unverified = [EquationClause(left="verified", operator="==", right="false")]
        go_backs = (
            [
                GoBackCondition(
                    id="back",
                    condition=TransitionCondition(
                        type="equation",
                        value="verified == true",
                        equations=[EquationClause(left="verified", operator="==", right="true")],
                    ),
                )
            ]
            if go_back
            else []
        )
        return AgentGraph(
            nodes={
                "main": AgentNode(
                    id="main", state_prompt="Help the caller.", node_type=NodeType.CONVERSATION
                ),
                "verify": AgentNode(
                    id="verify",
                    state_prompt="Verify the caller.",
                    node_type=NodeType.CONVERSATION,
                    global_node_setting=GlobalNodeSetting(
                        condition=condition,
                        equations=unverified,
                        go_back_conditions=go_backs,
                        cool_down=cool_down,
                    ),
                ),
            },
            entry_node_id="main",
            source_type="retell",
        )

    @staticmethod
    def _llm(offered: list[str]):
        async def mock_call_llm(model, signature, **kwargs):
            if "available_transitions" in kwargs:
                offered.extend(t.target for t in kwargs["available_transitions"])

            class MockResult:
                objectives_complete = False
                transition_to = "none"
                response = "Okay."

            return MockResult()

        return mock_call_llm

    @pytest.mark.asyncio
    async def test_matching_equation_enters_global_node_without_asking_the_llm(self):
        offered: list[str] = []
        with patch("voicetest.engine.conversation.call_llm", side_effect=self._llm(offered)):
            engine = ConversationEngine(
                self._graph(), model="openai/gpt-4o-mini", dynamic_variables={"verified": "false"}
            )
            await engine.add_user_message("Hi")
            await engine.advance()

        assert engine.current_node == "verify"
        assert offered == []

    @pytest.mark.asyncio
    async def test_equation_only_global_node_is_not_offered_to_the_llm(self):
        offered: list[str] = []
        with patch("voicetest.engine.conversation.call_llm", side_effect=self._llm(offered)):
            engine = ConversationEngine(
                self._graph(), model="openai/gpt-4o-mini", dynamic_variables={"verified": "true"}
            )
            await engine.add_user_message("Hi")
            await engine.advance()

        assert engine.current_node == "main"
        assert "verify" not in offered

    @pytest.mark.asyncio
    async def test_equation_go_back_returns_to_the_originating_node(self):
        offered: list[str] = []
        variables = {"verified": "false"}
        with patch("voicetest.engine.conversation.call_llm", side_effect=self._llm(offered)):
            engine = ConversationEngine(
                self._graph(go_back=True), model="openai/gpt-4o-mini", dynamic_variables=variables
            )
            await engine.add_user_message("Hi")
            await engine.advance()
            assert engine.current_node == "verify"
            engine._dynamic_variables["verified"] = "true"
            await engine.add_user_message("My date of birth is in March.")
            await engine.advance()

        assert engine.current_node == "main"

    @staticmethod
    async def _verify_and_return(engine: ConversationEngine) -> None:
        await engine.add_user_message("Hi")
        await engine.advance()
        engine._dynamic_variables["verified"] = "true"
        await engine.add_user_message("My date of birth is in March.")
        await engine.advance()
        assert engine.current_node == "main"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("cool_down", "expected"), [(None, "verify"), (2, "main")])
    async def test_cool_down_blocks_reentering_a_global_node(self, cool_down, expected):
        offered: list[str] = []
        with patch("voicetest.engine.conversation.call_llm", side_effect=self._llm(offered)):
            engine = ConversationEngine(
                self._graph(go_back=True, cool_down=cool_down),
                model="openai/gpt-4o-mini",
                dynamic_variables={"verified": "false"},
            )
            await self._verify_and_return(engine)
            engine._dynamic_variables["verified"] = "false"
            await engine.add_user_message("Actually, check again.")
            await engine.advance()

        assert engine.current_node == expected

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("cool_down", "offered_again"), [(None, True), (2, False)])
    async def test_cooling_global_node_is_not_offered_to_the_llm(self, cool_down, offered_again):
        offered: list[str] = []
        with patch("voicetest.engine.conversation.call_llm", side_effect=self._llm(offered)):
            engine = ConversationEngine(
                self._graph(go_back=True, cool_down=cool_down, condition="Caller asks to verify"),
                model="openai/gpt-4o-mini",
                dynamic_variables={"verified": "false"},
            )
            await self._verify_and_return(engine)
            offered.clear()
            await engine.add_user_message("Can you check my details?")
            await engine.advance()

        assert ("verify" in offered) is offered_again
