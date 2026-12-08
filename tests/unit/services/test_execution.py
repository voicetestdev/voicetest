"""Tests for voicetest.services.testing.execution module."""

import pytest

from voicetest.models.agent import AgentGraph
from voicetest.models.agent import AgentNode
from voicetest.models.agent import GlobalMetric
from voicetest.models.agent import MetricsConfig
from voicetest.models.agent import NodeType
from voicetest.models.events import JUDGE_INPUT_EVENTS
from voicetest.models.events import JUDGE_INPUT_TRANSCRIPT
from voicetest.models.events import JudgeEvent
from voicetest.models.events import events_from_messages
from voicetest.models.results import Message
from voicetest.models.results import TestResult
from voicetest.models.results import TestRun
from voicetest.models.test_case import RunOptions
from voicetest.models.test_case import TestCase
from voicetest.services.settings import SettingsService
from voicetest.services.testing.execution import TestExecutionService
from voicetest.services.testing.execution import resolve_run_options


@pytest.fixture
def svc():
    return TestExecutionService(SettingsService())


@pytest.fixture
def graph():
    return AgentGraph(
        nodes={
            "main": AgentNode(
                id="main",
                state_prompt="You are a helpful assistant.",
                transitions=[],
                node_type=NodeType.CONVERSATION,
            ),
        },
        entry_node_id="main",
        source_type="custom",
        source_metadata={"general_prompt": "Be helpful."},
    )


@pytest.fixture
def test_case():
    return TestCase(
        name="basic_test",
        user_prompt="I need help with my account.",
        metrics=["Was the agent helpful?"],
    )


class TestRunTest:
    @pytest.mark.asyncio
    async def test_returns_test_result(self, svc, graph, test_case):
        result = await svc.run_test(graph, test_case, _mock_mode=True)
        assert isinstance(result, TestResult)

    @pytest.mark.asyncio
    async def test_pass_status(self, svc, graph, test_case):
        result = await svc.run_test(graph, test_case, _mock_mode=True)
        assert result.status == "pass"

    @pytest.mark.asyncio
    async def test_records_dynamic_variables(self, svc, graph, test_case):
        case = test_case.model_copy(update={"dynamic_variables": {"caller": "Ann"}})

        result = await svc.run_test(graph, case, _mock_mode=True)

        assert result.dynamic_variables == {"caller": "Ann"}

    @pytest.mark.asyncio
    async def test_has_transcript(self, svc, graph, test_case):
        result = await svc.run_test(graph, test_case, _mock_mode=True)
        assert len(result.transcript) > 0

    @pytest.mark.asyncio
    async def test_has_metric_results(self, svc, graph, test_case):
        result = await svc.run_test(graph, test_case, _mock_mode=True)
        assert len(result.metric_results) >= 1

    @pytest.mark.asyncio
    async def test_tracks_nodes_visited(self, svc, graph, test_case):
        result = await svc.run_test(graph, test_case, _mock_mode=True)
        assert "main" in result.nodes_visited

    @pytest.mark.asyncio
    async def test_models_used_populated(self, svc, graph, test_case):
        result = await svc.run_test(graph, test_case, _mock_mode=True)
        assert result.models_used is not None
        assert result.models_used.agent is not None

    @pytest.mark.asyncio
    async def test_judges_transcript_by_default(self, svc, graph, test_case, judge_prompts):
        result = await svc.run_test(graph, test_case, options=RunOptions(max_turns=2))

        assert result.status == "pass"
        assert result.judge_input == JUDGE_INPUT_TRANSCRIPT
        assert result.events == []
        prompt = judge_prompts()[0]
        assert "[[ ## transcript ## ]]" in prompt
        assert "USER: I need help with my account." in prompt

    @pytest.mark.asyncio
    async def test_judges_and_records_events_under_events(
        self, svc, graph, test_case, judge_prompts
    ):
        options = RunOptions(max_turns=2, judge_input=JUDGE_INPUT_EVENTS)

        result = await svc.run_test(graph, test_case, options=options)

        assert result.status == "pass"
        assert result.judge_input == JUDGE_INPUT_EVENTS
        assert result.events == events_from_messages(result.transcript)
        assert all(isinstance(e, JudgeEvent) for e in result.events)
        prompt = judge_prompts()[0]
        assert "[[ ## events ## ]]" in prompt
        assert '"kind": "speech", "speaker": "user"' in prompt


class TestResolveRunOptions:
    def test_judge_input_from_settings(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".voicetest").mkdir()
        settings_svc = SettingsService()
        settings = settings_svc.get_settings()
        settings.run.judge_input = JUDGE_INPUT_EVENTS
        settings_svc.update_settings(settings)

        assert resolve_run_options(None, settings_svc).judge_input == JUDGE_INPUT_EVENTS

    def test_explicit_options_keep_judge_input(self):
        options = RunOptions(judge_input=JUDGE_INPUT_EVENTS)

        assert resolve_run_options(options, SettingsService()).judge_input == JUDGE_INPUT_EVENTS

    def test_options_without_judge_input_use_settings(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".voicetest").mkdir()
        settings_svc = SettingsService()
        settings = settings_svc.get_settings()
        settings.run.judge_input = JUDGE_INPUT_EVENTS
        settings_svc.update_settings(settings)

        options = RunOptions(no_cache=True)

        assert resolve_run_options(options, settings_svc).judge_input == JUDGE_INPUT_EVENTS

    def test_explicit_judge_input_overrides_settings(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".voicetest").mkdir()
        settings_svc = SettingsService()
        settings = settings_svc.get_settings()
        settings.run.judge_input = JUDGE_INPUT_EVENTS
        settings_svc.update_settings(settings)

        options = RunOptions(judge_input=JUDGE_INPUT_TRANSCRIPT)

        assert resolve_run_options(options, settings_svc).judge_input == JUDGE_INPUT_TRANSCRIPT

    def test_no_cache_from_settings(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".voicetest").mkdir()
        settings_svc = SettingsService()
        settings = settings_svc.get_settings()
        settings.run.no_cache = True
        settings_svc.update_settings(settings)

        assert resolve_run_options(None, settings_svc).no_cache is True
        assert resolve_run_options(RunOptions(max_turns=3), settings_svc).no_cache is True

    def test_explicit_no_cache_overrides_settings(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".voicetest").mkdir()
        settings_svc = SettingsService()
        settings = settings_svc.get_settings()
        settings.run.no_cache = True
        settings_svc.update_settings(settings)

        options = RunOptions(no_cache=False)

        assert resolve_run_options(options, settings_svc).no_cache is False

    def test_unset_run_params_come_from_settings(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".voicetest").mkdir()
        settings_svc = SettingsService()
        settings = settings_svc.get_settings()
        settings.run.max_turns = 7
        settings.run.turn_timeout_seconds = 5.0
        settings.run.flow_judge = True
        settings_svc.update_settings(settings)

        resolved = resolve_run_options(RunOptions.model_validate({"concurrency": 4}), settings_svc)

        assert resolved.concurrency == 4
        assert resolved.max_turns == 7
        assert resolved.turn_timeout_seconds == 5.0
        assert resolved.flow_judge is True

    def test_explicit_run_params_override_settings(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".voicetest").mkdir()
        settings_svc = SettingsService()
        settings = settings_svc.get_settings()
        settings.run.max_turns = 7
        settings_svc.update_settings(settings)

        resolved = resolve_run_options(RunOptions(max_turns=3), settings_svc)

        assert resolved.max_turns == 3
        assert resolve_run_options(resolved, settings_svc).max_turns == 3


class TestRunTests:
    @pytest.mark.asyncio
    async def test_returns_test_run(self, svc, graph, test_case):
        run = await svc.run_tests(graph, [test_case], _mock_mode=True)
        assert isinstance(run, TestRun)

    @pytest.mark.asyncio
    async def test_multiple_test_cases(self, svc, graph):
        cases = [
            TestCase(name="test1", user_prompt="Help me", metrics=["Was it helpful?"]),
            TestCase(name="test2", user_prompt="Billing question", metrics=["Billing resolved?"]),
        ]
        run = await svc.run_tests(graph, cases, _mock_mode=True)
        assert len(run.results) == 2

    @pytest.mark.asyncio
    async def test_empty_test_cases(self, svc, graph):
        run = await svc.run_tests(graph, [], _mock_mode=True)
        assert len(run.results) == 0


class TestEvaluateGlobalMetrics:
    @pytest.mark.asyncio
    async def test_no_enabled_global_metrics(self, svc):
        """evaluate_global_metrics returns empty when no metrics are enabled."""

        transcript = [
            Message(role="user", content="Hello"),
            Message(role="assistant", content="Hi there!"),
        ]
        config = MetricsConfig(
            threshold=0.7,
            global_metrics=[
                GlobalMetric(name="Off", criteria="Unused", enabled=False),
            ],
        )
        results = await svc.evaluate_global_metrics(transcript, config, judge_model="mock/model")
        assert results == []

    @pytest.mark.asyncio
    async def test_empty_global_metrics(self, svc):
        """evaluate_global_metrics returns empty for empty global_metrics list."""

        transcript = [
            Message(role="user", content="Hello"),
            Message(role="assistant", content="Hi there!"),
        ]
        config = MetricsConfig(threshold=0.7, global_metrics=[])
        results = await svc.evaluate_global_metrics(transcript, config, judge_model="mock/model")
        assert results == []


class TestGlobalMetricIdentity:
    @pytest.mark.asyncio
    async def test_global_results_record_kind_key_and_criterion(self, svc, scripted_lm):
        config = MetricsConfig(
            threshold=0.7, global_metrics=[GlobalMetric(name="Politeness", criteria="Be polite")]
        )
        (result,) = await svc.evaluate_global_metrics(
            [Message(role="assistant", content="Hi there!")], config, judge_model="mock/model"
        )
        assert (result.metric, result.kind, result.key, result.criterion) == (
            "[Politeness]",
            "global",
            "global:Politeness",
            "Be polite",
        )
