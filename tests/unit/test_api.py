"""Tests for model precedence logic in run_test."""

from typing import cast
from unittest.mock import AsyncMock
from unittest.mock import patch

import pytest

from voicetest.models.agent import AgentGraph
from voicetest.models.agent import AgentNode
from voicetest.models.agent import GlobalMetric
from voicetest.models.agent import MetricsConfig
from voicetest.models.agent import NodeType
from voicetest.models.agent import Transition
from voicetest.models.agent import TransitionCondition
from voicetest.models.results import Message
from voicetest.models.results import MetricResult
from voicetest.models.test_case import RunOptions
from voicetest.models.test_case import TestCase
from voicetest.services.settings import SettingsService
from voicetest.services.testing.execution import TestExecutionService
from voicetest.settings import DEFAULT_MODEL
from voicetest.settings import Settings


class _EmptySettingsService:
    """SettingsService stub: precedence tests assume no global config."""

    def get_settings(self) -> Settings:
        return Settings()


_exec_svc = TestExecutionService(cast(SettingsService, _EmptySettingsService()))
run_test = _exec_svc.run_test
evaluate_global_metrics = _exec_svc.evaluate_global_metrics


@pytest.fixture
def simple_graph() -> AgentGraph:
    """Create a simple agent graph for testing."""
    return AgentGraph(
        nodes={
            "greeting": AgentNode(
                id="greeting",
                state_prompt="Greet the user.",
                transitions=[
                    Transition(
                        target_node_id="end",
                        condition=TransitionCondition(type="llm_prompt", value="done"),
                    )
                ],
                node_type=NodeType.CONVERSATION,
            ),
            "end": AgentNode(
                id="end",
                state_prompt="End conversation.",
                transitions=[],
                node_type=NodeType.CONVERSATION,
            ),
        },
        entry_node_id="greeting",
        source_type="test",
    )


@pytest.fixture
def simple_test_case() -> TestCase:
    """Create a simple test case for testing."""
    return TestCase(
        name="test1",
        user_prompt="Test the agent.",
        metrics=["responds politely"],
    )


class TestAgentModelPrecedence:
    """Tests for agent model resolution with graph.default_model."""

    @pytest.mark.asyncio
    async def test_no_global_no_agent_default_uses_system_default(
        self, simple_graph, simple_test_case
    ):
        """When neither global nor agent default is set, use DEFAULT_MODEL."""
        options = RunOptions()  # agent_model = None

        result = await run_test(simple_graph, simple_test_case, options, _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.agent == DEFAULT_MODEL

    @pytest.mark.asyncio
    async def test_no_global_with_agent_default_uses_agent_default(
        self, simple_graph, simple_test_case
    ):
        """When global not set but agent has default, use agent's default."""
        simple_graph.default_model = "openai/gpt-4o"
        options = RunOptions()  # agent_model = None

        result = await run_test(simple_graph, simple_test_case, options, _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.agent == "openai/gpt-4o"
        assert len(result.model_overrides) >= 1
        agent_override = next((o for o in result.model_overrides if o.role == "agent"), None)
        assert agent_override is not None
        assert agent_override.actual == "openai/gpt-4o"
        assert "role default used" in agent_override.reason

    @pytest.mark.asyncio
    async def test_agent_default_wins_over_global(self, simple_graph, simple_test_case):
        simple_graph.default_model = "openai/gpt-4o"
        options = RunOptions(agent_model="anthropic/claude-3-sonnet")

        result = await run_test(simple_graph, simple_test_case, options, _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.agent == "openai/gpt-4o"
        agent_override = next((o for o in result.model_overrides if o.role == "agent"), None)
        assert agent_override is not None
        assert agent_override.actual == "openai/gpt-4o"
        assert "agent default takes precedence" in agent_override.reason

    @pytest.mark.asyncio
    async def test_global_precedence_overrides_agent_default(self, simple_graph, simple_test_case):
        simple_graph.default_model = "openai/gpt-4o"
        options = RunOptions(agent_model="anthropic/claude-3-sonnet", global_model_precedence=True)

        result = await run_test(simple_graph, simple_test_case, options, _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.agent == "anthropic/claude-3-sonnet"
        agent_override = next((o for o in result.model_overrides if o.role == "agent"), None)
        assert agent_override is not None
        assert agent_override.actual == "anthropic/claude-3-sonnet"
        assert "global_model_precedence enabled" in agent_override.reason

    @pytest.mark.asyncio
    async def test_global_matches_agent_default_no_override(self, simple_graph, simple_test_case):
        """When global equals agent default, no override is logged."""
        simple_graph.default_model = "openai/gpt-4o"
        options = RunOptions(agent_model="openai/gpt-4o")

        result = await run_test(simple_graph, simple_test_case, options, _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.agent == "openai/gpt-4o"
        agent_override = next((o for o in result.model_overrides if o.role == "agent"), None)
        assert agent_override is None


class TestSimulatorModelPrecedence:
    """Tests for simulator model resolution with test_case.llm_model."""

    @pytest.mark.asyncio
    async def test_no_global_no_test_model_uses_system_default(
        self, simple_graph, simple_test_case
    ):
        """When neither global nor test model is set, use DEFAULT_MODEL."""
        options = RunOptions()  # simulator_model = None

        result = await run_test(simple_graph, simple_test_case, options, _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.simulator == DEFAULT_MODEL

    @pytest.mark.asyncio
    async def test_no_global_with_test_model_uses_test_model(self, simple_graph, simple_test_case):
        """When global not set but test has llm_model, use test's model."""
        simple_test_case.llm_model = "openai/gpt-4o-mini"
        options = RunOptions()  # simulator_model = None

        result = await run_test(simple_graph, simple_test_case, options, _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.simulator == "openai/gpt-4o-mini"
        sim_override = next((o for o in result.model_overrides if o.role == "simulator"), None)
        assert sim_override is not None
        assert sim_override.actual == "openai/gpt-4o-mini"
        assert "role default used" in sim_override.reason

    @pytest.mark.asyncio
    async def test_test_model_wins_over_global(self, simple_graph, simple_test_case):
        simple_test_case.llm_model = "openai/gpt-4o-mini"
        options = RunOptions(simulator_model="anthropic/claude-3-haiku")

        result = await run_test(simple_graph, simple_test_case, options, _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.simulator == "openai/gpt-4o-mini"
        sim_override = next((o for o in result.model_overrides if o.role == "simulator"), None)
        assert sim_override is not None
        assert sim_override.actual == "openai/gpt-4o-mini"
        assert "simulator default takes precedence" in sim_override.reason

    @pytest.mark.asyncio
    async def test_global_precedence_overrides_test_model(self, simple_graph, simple_test_case):
        simple_test_case.llm_model = "openai/gpt-4o-mini"
        options = RunOptions(
            simulator_model="anthropic/claude-3-haiku", global_model_precedence=True
        )

        result = await run_test(simple_graph, simple_test_case, options, _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.simulator == "anthropic/claude-3-haiku"
        sim_override = next((o for o in result.model_overrides if o.role == "simulator"), None)
        assert sim_override is not None
        assert sim_override.actual == "anthropic/claude-3-haiku"
        assert "global_model_precedence enabled" in sim_override.reason

    @pytest.mark.asyncio
    async def test_global_matches_test_model_no_override(self, simple_graph, simple_test_case):
        """When global equals test model, no override is logged."""
        simple_test_case.llm_model = "openai/gpt-4o-mini"
        options = RunOptions(simulator_model="openai/gpt-4o-mini")

        result = await run_test(simple_graph, simple_test_case, options, _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.simulator == "openai/gpt-4o-mini"
        sim_override = next((o for o in result.model_overrides if o.role == "simulator"), None)
        assert sim_override is None


class TestJudgeModel:
    """Tests for judge model resolution."""

    @pytest.mark.asyncio
    async def test_no_global_uses_system_default(self, simple_graph, simple_test_case):
        """When global judge not set, use DEFAULT_MODEL."""
        options = RunOptions()  # judge_model = None

        result = await run_test(simple_graph, simple_test_case, options, _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.judge == DEFAULT_MODEL

    @pytest.mark.asyncio
    async def test_global_set_uses_global(self, simple_graph, simple_test_case):
        """When global judge is set, use it."""
        options = RunOptions(judge_model="anthropic/claude-3-opus")

        result = await run_test(simple_graph, simple_test_case, options, _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.judge == "anthropic/claude-3-opus"


class TestCombinedPrecedence:
    """Tests for combined agent and simulator model precedence."""

    @pytest.mark.asyncio
    async def test_all_models_from_defaults_when_none_configured(
        self, simple_graph, simple_test_case
    ):
        """When nothing configured, all models use DEFAULT_MODEL."""
        options = RunOptions()

        result = await run_test(simple_graph, simple_test_case, options, _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.agent == DEFAULT_MODEL
        assert result.models_used.simulator == DEFAULT_MODEL
        assert result.models_used.judge == DEFAULT_MODEL

    @pytest.mark.asyncio
    async def test_agent_and_test_models_both_override_when_global_not_set(
        self, simple_graph, simple_test_case
    ):
        """Agent default_model and test llm_model both apply when globals not set."""
        simple_graph.default_model = "openai/gpt-4o"
        simple_test_case.llm_model = "openai/gpt-4o-mini"
        options = RunOptions()

        result = await run_test(simple_graph, simple_test_case, options, _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.agent == "openai/gpt-4o"
        assert result.models_used.simulator == "openai/gpt-4o-mini"

    @pytest.mark.asyncio
    async def test_agent_and_test_models_win_over_global(self, simple_graph, simple_test_case):
        simple_graph.default_model = "openai/gpt-4o"
        simple_test_case.llm_model = "openai/gpt-4o-mini"
        options = RunOptions(
            agent_model="anthropic/claude-3-sonnet",
            simulator_model="anthropic/claude-3-haiku",
        )

        result = await run_test(simple_graph, simple_test_case, options, _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.agent == "openai/gpt-4o"
        assert result.models_used.simulator == "openai/gpt-4o-mini"

    @pytest.mark.asyncio
    async def test_global_precedence_overrides_agent_and_test_models(
        self, simple_graph, simple_test_case
    ):
        simple_graph.default_model = "openai/gpt-4o"
        simple_test_case.llm_model = "openai/gpt-4o-mini"
        options = RunOptions(
            agent_model="anthropic/claude-3-sonnet",
            simulator_model="anthropic/claude-3-haiku",
            global_model_precedence=True,
        )

        result = await run_test(simple_graph, simple_test_case, options, _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.agent == "anthropic/claude-3-sonnet"
        assert result.models_used.simulator == "anthropic/claude-3-haiku"


class TestEvaluateGlobalMetrics:
    """Tests for evaluate_global_metrics standalone function."""

    @pytest.mark.asyncio
    async def test_empty_metrics_returns_empty(self):
        """No global metrics configured returns empty list."""
        transcript = [Message(role="user", content="Hello")]
        config = MetricsConfig()

        results = await evaluate_global_metrics(
            transcript, config, judge_model="openai/gpt-4o-mini"
        )
        assert results == []

    @pytest.mark.asyncio
    async def test_disabled_metrics_are_skipped(self):
        """Disabled global metrics are not evaluated."""
        transcript = [Message(role="user", content="Hello")]
        config = MetricsConfig(
            global_metrics=[
                GlobalMetric(name="Politeness", criteria="Be polite", enabled=False),
            ]
        )

        results = await evaluate_global_metrics(
            transcript, config, judge_model="openai/gpt-4o-mini"
        )
        assert results == []

    @pytest.mark.asyncio
    async def test_enabled_metric_is_evaluated(self):
        """Enabled global metric produces a result."""

        transcript = [
            Message(role="user", content="Hello"),
            Message(role="assistant", content="Hi there"),
        ]
        config = MetricsConfig(
            threshold=0.7,
            global_metrics=[
                GlobalMetric(name="Politeness", criteria="Agent is polite", enabled=True),
            ],
        )

        mock_result = MetricResult(
            metric="Agent is polite",
            score=0.9,
            passed=True,
            reasoning="Very polite",
            threshold=0.7,
        )

        with patch(
            "voicetest.services.testing.execution.MetricJudge.evaluate", new_callable=AsyncMock
        ) as mock_eval:
            mock_eval.return_value = mock_result
            results = await evaluate_global_metrics(
                transcript, config, judge_model="openai/gpt-4o-mini"
            )

        assert len(results) == 1
        assert results[0].metric == "[Politeness]"
        assert results[0].passed is True

    @pytest.mark.asyncio
    async def test_metric_uses_own_threshold_over_global(self):
        """Per-metric threshold overrides the global threshold."""

        transcript = [Message(role="user", content="Hello")]
        config = MetricsConfig(
            threshold=0.7,
            global_metrics=[
                GlobalMetric(name="Strict", criteria="Be strict", enabled=True, threshold=0.9),
            ],
        )

        mock_result = MetricResult(
            metric="Be strict",
            score=0.85,
            passed=False,
            reasoning="Below strict threshold",
            threshold=0.9,
        )

        with patch(
            "voicetest.services.testing.execution.MetricJudge.evaluate", new_callable=AsyncMock
        ) as mock_eval:
            mock_eval.return_value = mock_result
            results = await evaluate_global_metrics(
                transcript, config, judge_model="openai/gpt-4o-mini"
            )

        assert len(results) == 1
        mock_eval.assert_called_once()
        call_kwargs = mock_eval.call_args
        assert call_kwargs.kwargs["threshold"] == 0.9
