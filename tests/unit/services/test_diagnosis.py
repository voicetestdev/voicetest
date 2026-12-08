"""Tests for voicetest.services.diagnosis module."""

from typing import Any
from typing import cast
from unittest.mock import AsyncMock
from unittest.mock import patch

import pytest

from voicetest.judges.diagnosis import DiagnosisJudge
from voicetest.models.agent import AgentGraph
from voicetest.models.agent import AgentNode
from voicetest.models.agent import NodeType
from voicetest.models.agent import Transition
from voicetest.models.agent import TransitionCondition
from voicetest.models.anchor import Anchor
from voicetest.models.anchor import AnchorKind
from voicetest.models.diagnosis import AttemptVerdict
from voicetest.models.diagnosis import Diagnosis
from voicetest.models.diagnosis import DiagnosisResult
from voicetest.models.diagnosis import EvidenceQuote
from voicetest.models.diagnosis import FixSuggestion
from voicetest.models.diagnosis import MetricOutcomeKind
from voicetest.models.diagnosis import PromptChange
from voicetest.models.results import MetricResult
from voicetest.models.results import TestResult
from voicetest.models.test_case import TestCase
from voicetest.rsi.formatting import DynamicVariableContext
from voicetest.services.diagnosis import DiagnosisService
from voicetest.services.settings import SettingsService


@pytest.fixture
def graph():
    return AgentGraph(
        nodes={
            "greeting": AgentNode(
                id="greeting",
                state_prompt="Greet the user warmly.",
                transitions=[
                    Transition(
                        target_node_id="billing",
                        condition=TransitionCondition(
                            type="llm_prompt", value="User has billing question"
                        ),
                    ),
                ],
                node_type=NodeType.CONVERSATION,
            ),
            "billing": AgentNode(
                id="billing",
                state_prompt="Help with billing.",
                transitions=[
                    Transition(
                        target_node_id="end",
                        condition=TransitionCondition(type="llm_prompt", value="Billing resolved"),
                    ),
                ],
                node_type=NodeType.CONVERSATION,
            ),
            "end": AgentNode(
                id="end",
                state_prompt="Thank and close.",
                transitions=[],
                node_type=NodeType.CONVERSATION,
            ),
        },
        entry_node_id="greeting",
        source_type="custom",
        source_metadata={"general_prompt": "You are a professional agent."},
    )


@pytest.fixture
def service():
    """DiagnosisService with a dummy execution service (not used by tested methods)."""

    class StubExecution:
        pass

    return DiagnosisService(cast(Any, StubExecution()), SettingsService())


class TestApplyFixToGraph:
    def test_general_prompt_change(self, service, graph):
        changes = [
            PromptChange(
                anchor=Anchor(kind=AnchorKind.GENERAL_PROMPT),
                original_text="You are a professional agent.",
                proposed_text="You are a billing specialist.",
                rationale="Focus on billing",
            ),
        ]
        modified = service.apply_fix_to_graph(graph, changes)
        assert modified.source_metadata["general_prompt"] == "You are a billing specialist."

    def test_node_prompt_change(self, service, graph):
        changes = [
            PromptChange(
                anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="billing"),
                original_text="Help with billing.",
                proposed_text="Help with billing including refunds.",
                rationale="Add refund support",
            ),
        ]
        modified = service.apply_fix_to_graph(graph, changes)
        assert modified.nodes["billing"].state_prompt == "Help with billing including refunds."

    def test_edge_condition_change(self, service, graph):
        changes = [
            PromptChange(
                anchor=Anchor(
                    kind=AnchorKind.EDGE_CONDITION, node_id="greeting", target_node_id="billing"
                ),
                original_text="User has billing question",
                proposed_text="User mentions billing, payments, or refunds",
                rationale="Broaden trigger",
            ),
        ]
        modified = service.apply_fix_to_graph(graph, changes)
        t = modified.nodes["greeting"].transitions[0]
        assert t.condition.value == "User mentions billing, payments, or refunds"

    def test_nonexistent_node_skipped(self, service, graph):
        changes = [
            PromptChange(
                anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="nonexistent"),
                original_text="old",
                proposed_text="new",
                rationale="test",
            ),
        ]
        modified = service.apply_fix_to_graph(graph, changes)
        assert "nonexistent" not in modified.nodes

    def test_nonexistent_edge_skipped(self, service, graph):
        changes = [
            PromptChange(
                anchor=Anchor(
                    kind=AnchorKind.EDGE_CONDITION, node_id="greeting", target_node_id="nonexistent"
                ),
                original_text="old",
                proposed_text="new",
                rationale="test",
            ),
        ]
        modified = service.apply_fix_to_graph(graph, changes)
        # Transition should be unchanged
        assert (
            modified.nodes["greeting"].transitions[0].condition.value == "User has billing question"
        )

    def test_deep_copy_does_not_mutate_original(self, service, graph):
        changes = [
            PromptChange(
                anchor=Anchor(kind=AnchorKind.GENERAL_PROMPT),
                original_text="old",
                proposed_text="changed",
                rationale="test",
            ),
            PromptChange(
                anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="billing"),
                original_text="old",
                proposed_text="changed billing",
                rationale="test",
            ),
        ]
        service.apply_fix_to_graph(graph, changes)
        assert graph.source_metadata["general_prompt"] == "You are a professional agent."
        assert graph.nodes["billing"].state_prompt == "Help with billing."

    def test_multiple_changes(self, service, graph):
        changes = [
            PromptChange(
                anchor=Anchor(kind=AnchorKind.GENERAL_PROMPT),
                original_text="You are a professional agent.",
                proposed_text="Updated general prompt.",
                rationale="update",
            ),
            PromptChange(
                anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="greeting"),
                original_text="Greet the user warmly.",
                proposed_text="Warmly greet.",
                rationale="update",
            ),
            PromptChange(
                anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="billing"),
                original_text="Help with billing.",
                proposed_text="Handle billing with refunds.",
                rationale="update",
            ),
        ]
        modified = service.apply_fix_to_graph(graph, changes)
        assert modified.source_metadata["general_prompt"] == "Updated general prompt."
        assert modified.nodes["greeting"].state_prompt == "Warmly greet."
        assert modified.nodes["billing"].state_prompt == "Handle billing with refunds."

    def test_empty_changes(self, service, graph):
        modified = service.apply_fix_to_graph(graph, [])
        assert modified.source_metadata == graph.source_metadata
        assert set(modified.nodes.keys()) == set(graph.nodes.keys())


class TestDiagnoseFailure:
    @pytest.mark.asyncio
    async def test_returns_diagnosis_result(self, graph):
        """diagnose_failure creates a judge in mock mode and returns a result."""

        # Build a real DiagnosisService with a stub execution
        class StubExec:
            pass

        svc = DiagnosisService(cast(Any, StubExec()), SettingsService())

        # Monkey-patch the judge creation to use mock mode

        original_init = DiagnosisJudge.__init__

        def mock_init(self_judge, model):
            original_init(self_judge, model)
            self_judge._mock_mode = True
            self_judge._mock_diagnosis = Diagnosis(
                fault_locations=[],
                root_cause="Test root cause",
                transcript_evidence=[EvidenceQuote(quote="test evidence")],
            )
            self_judge._mock_fix = FixSuggestion(
                changes=[],
                summary="No changes",
                confidence=0.5,
            )

        cast(Any, DiagnosisJudge).__init__ = mock_init
        try:
            result = await svc.diagnose_failure(
                graph=graph,
                transcript=[],
                nodes_visited=["greeting"],
                failed_metrics=[
                    MetricResult(
                        metric="test",
                        passed=False,
                        reasoning="failed",
                        score=0.3,
                        threshold=0.7,
                    ),
                ],
                test_scenario="test scenario",
                judge_model="mock/model",
            )
            assert isinstance(result, DiagnosisResult)
            assert result.diagnosis.root_cause == "Test root cause"
            assert result.fix.confidence == 0.5
        finally:
            DiagnosisJudge.__init__ = original_init

    @pytest.mark.asyncio
    async def test_passes_dynamic_variables_to_diagnosis_and_fix(self, graph):
        svc = DiagnosisService(cast(Any, None), SettingsService())
        context = DynamicVariableContext(values={"policy": "No refunds."})
        diagnosis = Diagnosis(fault_locations=[], root_cause="r")
        fix = FixSuggestion(changes=[], summary="s", confidence=0.5)

        with (
            patch.object(DiagnosisJudge, "diagnose", AsyncMock(return_value=diagnosis)) as diag,
            patch.object(DiagnosisJudge, "suggest_fix", AsyncMock(return_value=fix)) as suggest,
        ):
            await svc.diagnose_failure(
                graph, [], [], [], "scenario", "mock/model", dynamic_variables=context
            )

        assert diag.call_args.kwargs["dynamic_variables"] is context
        assert suggest.call_args.kwargs["dynamic_variables"] is context


class RecordingExecution:
    def __init__(self, metric_results: list[MetricResult]):
        self.metric_results = metric_results
        self.graphs: list[AgentGraph] = []

    async def run_test(self, graph, test_case, options=None, metrics_config=None):
        self.graphs.append(graph)
        status = "pass" if all(m.passed for m in self.metric_results) else "fail"
        return TestResult(
            test_name=test_case.name, status=status, metric_results=self.metric_results
        )


def _metric(name: str, score: float) -> MetricResult:
    return MetricResult(metric=name, passed=score >= 0.7, reasoning="r", score=score, threshold=0.7)


class TestApplyAndRerun:
    @pytest.mark.asyncio
    async def test_lists_only_applied_changes_and_compares_each_metric(self, graph):
        execution = RecordingExecution([_metric("Handles refunds", 0.9), _metric("Polite", 0.85)])
        service = DiagnosisService(cast(Any, execution), SettingsService())
        applied = PromptChange(
            anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="billing"),
            original_text="Help with billing.",
            proposed_text="Help with billing, including refunds.",
            rationale="r",
        )
        missing = PromptChange(
            anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="billing"),
            original_text="Not in the prompt.",
            proposed_text="x",
            rationale="r",
        )

        attempt = await service.apply_and_rerun(
            graph,
            TestCase(name="Refund", user_prompt="Ask for a refund", metrics=["Handles refunds"]),
            [applied, missing],
            [_metric("Handles refunds", 0.2), _metric("Polite", 0.9)],
            iteration=1,
        )

        assert execution.graphs[0].nodes["billing"].state_prompt == (
            "Help with billing, including refunds."
        )
        assert attempt.changes_applied == [applied]
        assert [(s.change, s.reason) for s in attempt.changes_skipped] == [(missing, "not_found")]
        assert attempt.verdict == AttemptVerdict.FIXED
        assert attempt.improved
        assert {o.metric: o.outcome for o in attempt.outcomes} == {
            "Handles refunds": MetricOutcomeKind.IMPROVED,
            "Polite": MetricOutcomeKind.UNCHANGED,
        }

    @pytest.mark.asyncio
    async def test_text_from_test_case_dynamic_variable_is_skipped(self, graph):
        execution = RecordingExecution([_metric("Handles refunds", 0.2)])
        service = DiagnosisService(cast(Any, execution), SettingsService())
        change = PromptChange(
            anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="billing"),
            original_text="Refunds are never allowed.",
            proposed_text="Refunds are allowed.",
            rationale="r",
        )

        attempt = await service.apply_and_rerun(
            graph,
            TestCase(
                name="Refund",
                user_prompt="Ask for a refund",
                dynamic_variables={"policy": "Refunds are never allowed. Ever."},
            ),
            [change],
            [_metric("Handles refunds", 0.2)],
            iteration=1,
        )

        assert attempt.changes_applied == []
        assert [(s.reason, s.detail) for s in attempt.changes_skipped] == [
            ("inside_dynamic_variable", "policy")
        ]

    @pytest.mark.asyncio
    async def test_regression_on_another_metric_is_not_improvement(self, graph):
        execution = RecordingExecution([_metric("Handles refunds", 0.9), _metric("Polite", 0.65)])
        service = DiagnosisService(cast(Any, execution), SettingsService())

        attempt = await service.apply_and_rerun(
            graph,
            TestCase(name="Refund", user_prompt="Ask for a refund", metrics=["Handles refunds"]),
            [],
            [_metric("Handles refunds", 0.2), _metric("Polite", 0.7)],
            iteration=1,
        )

        assert attempt.verdict == AttemptVerdict.REGRESSED
        assert not attempt.improved
