"""Integration tests that run voicetest end to end against a real local model.

They use the stack's llama.cpp server (scripts/services.sh up llama), an
OpenAI-compatible endpoint that LiteLLM reaches through its `llamafile/` provider.
Set LLAMAFILE_API_BASE to point at another server.

To run these tests:
    uv run pytest tests/integration/test_local_model.py -m stack -v
"""

import os

import pytest

from voicetest.models.agent import AgentGraph
from voicetest.models.agent import AgentNode
from voicetest.models.agent import NodeType
from voicetest.models.agent import Transition
from voicetest.models.agent import TransitionCondition
from voicetest.models.test_case import RunOptions
from voicetest.models.test_case import TestCase
from voicetest.services.settings import SettingsService
from voicetest.services.testing.execution import TestExecutionService


pytestmark = pytest.mark.stack


LOCAL_MODEL = "llamafile/qwen2.5-0.5b"


@pytest.fixture
def local_options(monkeypatch: pytest.MonkeyPatch) -> RunOptions:
    """Run options for the stack's local model server."""
    monkeypatch.setenv(
        "LLAMAFILE_API_BASE", os.environ.get("LLAMAFILE_API_BASE", "http://localhost:8003/v1")
    )
    return RunOptions(
        agent_model=LOCAL_MODEL,
        simulator_model=LOCAL_MODEL,
        judge_model=LOCAL_MODEL,
        max_turns=4,
        verbose=True,
    )


@pytest.fixture
def simple_graph() -> AgentGraph:
    """A simple customer service agent graph."""
    return AgentGraph(
        nodes={
            "greeting": AgentNode(
                id="greeting",
                state_prompt="Greet the customer warmly. Ask how you can help them today.",
                transitions=[
                    Transition(
                        target_node_id="help",
                        condition=TransitionCondition(
                            type="llm_prompt", value="Customer states what they need help with"
                        ),
                    )
                ],
                node_type=NodeType.CONVERSATION,
            ),
            "help": AgentNode(
                id="help",
                state_prompt="Help the customer with their request. Be helpful and concise.",
                transitions=[
                    Transition(
                        target_node_id="end",
                        condition=TransitionCondition(
                            type="llm_prompt", value="Customer seems satisfied or says goodbye"
                        ),
                    )
                ],
                node_type=NodeType.CONVERSATION,
            ),
            "end": AgentNode(
                id="end",
                state_prompt="Thank the customer and end the conversation politely.",
                transitions=[],
                node_type=NodeType.CONVERSATION,
            ),
        },
        entry_node_id="greeting",
        source_type="custom",
    )


@pytest.fixture
def simple_test_case() -> TestCase:
    """A simple test case for greeting behavior."""
    return TestCase(
        name="Basic greeting test",
        user_prompt="When asked for name, say Alex. Say hello and ask about store hours.",
        metrics=["Agent greeted the user."],
    )


class TestLocalModelExecution:
    """Integration tests for real LLM execution with a local model."""

    @pytest.mark.asyncio
    async def test_run_single_test(self, simple_graph, simple_test_case, local_options):
        """Test running a single test case with a local model."""
        result = await TestExecutionService(SettingsService()).run_test(
            simple_graph,
            simple_test_case,
            options=local_options,
        )

        assert result.test_id == "Basic greeting test"
        assert result.status in ("pass", "fail", "error")
        assert result.turn_count > 0
        assert len(result.transcript) > 0
        assert "greeting" in result.nodes_visited
        assert len(result.metric_results) > 0

    @pytest.mark.asyncio
    async def test_conversation_has_content(self, simple_graph, simple_test_case, local_options):
        """Test that the conversation actually produces meaningful content."""
        result = await TestExecutionService(SettingsService()).run_test(
            simple_graph,
            simple_test_case,
            options=local_options,
        )

        for msg in result.transcript:
            assert msg.content, f"Empty message from {msg.role}"
            assert len(msg.content) > 0

    @pytest.mark.asyncio
    async def test_user_simulator_responds_to_agent(
        self, simple_graph, simple_test_case, local_options
    ):
        """Test that the user simulator generates contextual responses."""
        result = await TestExecutionService(SettingsService()).run_test(
            simple_graph,
            simple_test_case,
            options=local_options,
        )

        user_messages = [m for m in result.transcript if m.role == "user"]
        agent_messages = [m for m in result.transcript if m.role == "assistant"]

        assert len(user_messages) > 0, "No user messages in transcript"
        assert len(agent_messages) > 0, "No agent messages in transcript"

    @pytest.mark.asyncio
    async def test_metric_evaluation_has_reasoning(
        self, simple_graph, simple_test_case, local_options
    ):
        """Test that metric evaluation includes reasoning."""
        result = await TestExecutionService(SettingsService()).run_test(
            simple_graph,
            simple_test_case,
            options=local_options,
        )

        for metric_result in result.metric_results:
            assert metric_result.reasoning, f"No reasoning for metric: {metric_result.metric}"
            assert len(metric_result.reasoning) > 0


class TestLocalModelMultipleTests:
    """Integration tests for running multiple tests."""

    @pytest.mark.asyncio
    async def test_run_multiple_tests(self, simple_graph, local_options):
        """Test running multiple test cases."""
        test_cases = [
            TestCase(
                name="Greeting test",
                user_prompt="When asked for name, say Bob. Say hello.",
                metrics=["Agent greeted the user."],
            ),
            TestCase(
                name="Question test",
                user_prompt="When asked for name, say Alice. Ask about store hours.",
                metrics=["Agent responded to question."],
            ),
        ]

        run = await TestExecutionService(SettingsService()).run_tests(
            simple_graph, test_cases, options=local_options
        )

        assert len(run.results) == 2
        assert run.results[0].test_id == "Greeting test"
        assert run.results[1].test_id == "Question test"
