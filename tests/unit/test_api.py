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
from voicetest.settings import HOSTED_DEFAULT_MODEL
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


class _SettingsService:
    def __init__(self, settings: Settings):
        self._settings = settings

    def get_settings(self) -> Settings:
        return self._settings


def _run_with(agent=None, simulator=None, judge=None, precedence=False):
    settings = Settings.model_validate(
        {
            "models": {"agent": agent, "simulator": simulator, "judge": judge},
            "run": {"global_model_precedence": precedence},
        }
    )
    return TestExecutionService(cast(SettingsService, _SettingsService(settings))).run_test


def _override(result, role):
    return next((o for o in result.model_overrides if o.role == role), None)


class TestMissingKeyHint:
    @pytest.fixture
    def failing_run(self, simple_graph, simple_test_case):
        simple_graph.default_model = "openai/gpt-4o"

        async def run():
            with patch(
                "voicetest.services.testing.execution.ConversationRunner.run",
                AsyncMock(side_effect=RuntimeError("provider rejected the call")),
            ):
                return await run_test(simple_graph, simple_test_case, RunOptions())

        return run

    async def test_error_names_the_key_the_agents_own_model_needs(self, failing_run):
        result = await failing_run()

        assert result.status == "error"
        assert "provider rejected the call" in result.error_message
        assert "OPENAI_API_KEY" in result.error_message
        assert "global_model_precedence" in result.error_message

    async def test_no_hint_when_the_key_is_present(self, failing_run, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "test-key")

        result = await failing_run()

        assert result.error_message == "provider rejected the call"


class TestAgentModelPrecedence:
    async def test_no_global_no_agent_default_uses_system_default(
        self, simple_graph, simple_test_case
    ):
        result = await run_test(simple_graph, simple_test_case, RunOptions(), _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.agent == HOSTED_DEFAULT_MODEL

    async def test_no_global_with_agent_default_uses_agent_default(
        self, simple_graph, simple_test_case
    ):
        simple_graph.default_model = "openai/gpt-4o"

        result = await run_test(simple_graph, simple_test_case, RunOptions(), _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.agent == "openai/gpt-4o"
        agent_override = _override(result, "agent")
        assert agent_override is not None
        assert agent_override.actual == "openai/gpt-4o"
        assert "own model used" in agent_override.reason

    async def test_agent_default_wins_over_global(self, simple_graph, simple_test_case):
        simple_graph.default_model = "openai/gpt-4o"
        run = _run_with(agent="anthropic/claude-3-sonnet")

        result = await run(simple_graph, simple_test_case, RunOptions(), _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.agent == "openai/gpt-4o"
        agent_override = _override(result, "agent")
        assert agent_override is not None
        assert agent_override.requested == "anthropic/claude-3-sonnet"
        assert agent_override.actual == "openai/gpt-4o"
        assert "own model takes precedence" in agent_override.reason

    async def test_global_precedence_overrides_agent_default(self, simple_graph, simple_test_case):
        simple_graph.default_model = "openai/gpt-4o"
        run = _run_with(agent="anthropic/claude-3-sonnet", precedence=True)

        result = await run(simple_graph, simple_test_case, RunOptions(), _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.agent == "anthropic/claude-3-sonnet"
        agent_override = _override(result, "agent")
        assert agent_override is not None
        assert agent_override.actual == "anthropic/claude-3-sonnet"
        assert "global_model_precedence enabled" in agent_override.reason

    async def test_run_option_precedence_replaces_the_setting(self, simple_graph, simple_test_case):
        simple_graph.default_model = "openai/gpt-4o"
        run = _run_with(agent="anthropic/claude-3-sonnet")

        result = await run(
            simple_graph,
            simple_test_case,
            RunOptions(global_model_precedence=True),
            _mock_mode=True,
        )

        assert result.models_used is not None
        assert result.models_used.agent == "anthropic/claude-3-sonnet"

    async def test_global_matches_agent_default_no_override(self, simple_graph, simple_test_case):
        simple_graph.default_model = "openai/gpt-4o"
        run = _run_with(agent="openai/gpt-4o")

        result = await run(simple_graph, simple_test_case, RunOptions(), _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.agent == "openai/gpt-4o"
        assert _override(result, "agent") is None

    @pytest.mark.parametrize("precedence", [False, True])
    async def test_run_model_overrides_agent_default_and_global(
        self, simple_graph, simple_test_case, precedence
    ):
        simple_graph.default_model = "openai/gpt-4o"
        run = _run_with(agent="anthropic/claude-3-sonnet", precedence=precedence)

        result = await run(
            simple_graph,
            simple_test_case,
            RunOptions(agent_model="llamafile/qwen2.5-3b"),
            _mock_mode=True,
        )

        assert result.models_used is not None
        assert result.models_used.agent == "llamafile/qwen2.5-3b"
        agent_override = _override(result, "agent")
        assert agent_override is not None
        assert agent_override.actual == "llamafile/qwen2.5-3b"
        assert "chosen for this run" in agent_override.reason


class TestSimulatorModelPrecedence:
    async def test_no_global_no_test_model_uses_system_default(
        self, simple_graph, simple_test_case
    ):
        result = await run_test(simple_graph, simple_test_case, RunOptions(), _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.simulator == HOSTED_DEFAULT_MODEL

    async def test_no_global_with_test_model_uses_test_model(self, simple_graph, simple_test_case):
        simple_test_case.llm_model = "openai/gpt-4o-mini"

        result = await run_test(simple_graph, simple_test_case, RunOptions(), _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.simulator == "openai/gpt-4o-mini"
        sim_override = _override(result, "simulator")
        assert sim_override is not None
        assert sim_override.actual == "openai/gpt-4o-mini"
        assert "own model used" in sim_override.reason

    async def test_test_model_wins_over_global(self, simple_graph, simple_test_case):
        simple_test_case.llm_model = "openai/gpt-4o-mini"
        run = _run_with(simulator="anthropic/claude-3-haiku")

        result = await run(simple_graph, simple_test_case, RunOptions(), _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.simulator == "openai/gpt-4o-mini"
        sim_override = _override(result, "simulator")
        assert sim_override is not None
        assert sim_override.actual == "openai/gpt-4o-mini"
        assert "own model takes precedence" in sim_override.reason

    async def test_global_precedence_overrides_test_model(self, simple_graph, simple_test_case):
        simple_test_case.llm_model = "openai/gpt-4o-mini"
        run = _run_with(simulator="anthropic/claude-3-haiku", precedence=True)

        result = await run(simple_graph, simple_test_case, RunOptions(), _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.simulator == "anthropic/claude-3-haiku"
        sim_override = _override(result, "simulator")
        assert sim_override is not None
        assert sim_override.actual == "anthropic/claude-3-haiku"
        assert "global_model_precedence enabled" in sim_override.reason

    async def test_global_matches_test_model_no_override(self, simple_graph, simple_test_case):
        simple_test_case.llm_model = "openai/gpt-4o-mini"
        run = _run_with(simulator="openai/gpt-4o-mini")

        result = await run(simple_graph, simple_test_case, RunOptions(), _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.simulator == "openai/gpt-4o-mini"
        assert _override(result, "simulator") is None


class TestJudgeModel:
    async def test_no_global_uses_system_default(self, simple_graph, simple_test_case):
        result = await run_test(simple_graph, simple_test_case, RunOptions(), _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.judge == HOSTED_DEFAULT_MODEL

    async def test_global_set_uses_global(self, simple_graph, simple_test_case):
        run = _run_with(judge="anthropic/claude-3-opus")

        result = await run(simple_graph, simple_test_case, RunOptions(), _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.judge == "anthropic/claude-3-opus"

    async def test_run_model_overrides_global(self, simple_graph, simple_test_case):
        run = _run_with(judge="anthropic/claude-3-opus")

        result = await run(
            simple_graph,
            simple_test_case,
            RunOptions(judge_model="llamafile/qwen2.5-3b"),
            _mock_mode=True,
        )

        assert result.models_used is not None
        assert result.models_used.judge == "llamafile/qwen2.5-3b"


class TestCombinedPrecedence:
    async def test_all_models_from_defaults_when_none_configured(
        self, simple_graph, simple_test_case
    ):
        result = await run_test(simple_graph, simple_test_case, RunOptions(), _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.agent == HOSTED_DEFAULT_MODEL
        assert result.models_used.simulator == HOSTED_DEFAULT_MODEL
        assert result.models_used.judge == HOSTED_DEFAULT_MODEL

    async def test_agent_and_test_models_win_over_global(self, simple_graph, simple_test_case):
        simple_graph.default_model = "openai/gpt-4o"
        simple_test_case.llm_model = "openai/gpt-4o-mini"
        run = _run_with(agent="anthropic/claude-3-sonnet", simulator="anthropic/claude-3-haiku")

        result = await run(simple_graph, simple_test_case, RunOptions(), _mock_mode=True)

        assert result.models_used is not None
        assert result.models_used.agent == "openai/gpt-4o"
        assert result.models_used.simulator == "openai/gpt-4o-mini"

    async def test_global_precedence_overrides_agent_and_test_models(
        self, simple_graph, simple_test_case
    ):
        simple_graph.default_model = "openai/gpt-4o"
        simple_test_case.llm_model = "openai/gpt-4o-mini"
        run = _run_with(
            agent="anthropic/claude-3-sonnet",
            simulator="anthropic/claude-3-haiku",
            precedence=True,
        )

        result = await run(simple_graph, simple_test_case, RunOptions(), _mock_mode=True)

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
