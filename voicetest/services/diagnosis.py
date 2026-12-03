"""Diagnosis service: diagnose failures and suggest/apply fixes."""

from voicetest.judges.diagnosis import DiagnosisJudge
from voicetest.models.agent import AgentGraph
from voicetest.models.agent import MetricsConfig
from voicetest.models.diagnosis import AttemptVerdict
from voicetest.models.diagnosis import Diagnosis
from voicetest.models.diagnosis import DiagnosisResult
from voicetest.models.diagnosis import FailureGroup
from voicetest.models.diagnosis import FixAttemptResult
from voicetest.models.diagnosis import FixSuggestion
from voicetest.models.diagnosis import GroupedFailure
from voicetest.models.diagnosis import GroupedFinding
from voicetest.models.diagnosis import PromptChange
from voicetest.models.diagnosis import ProposedGuideline
from voicetest.models.results import MetricResult
from voicetest.models.test_case import RunOptions
from voicetest.models.test_case import TestCase
from voicetest.rsi.apply import apply_changes
from voicetest.rsi.compare import DEFAULT_SCORE_TOLERANCE
from voicetest.rsi.compare import attempt_verdict
from voicetest.rsi.compare import compare_call
from voicetest.rsi.compare import failed_keys
from voicetest.rsi.formatting import DynamicVariableContext
from voicetest.rsi.formatting import variable_values
from voicetest.services.settings import SettingsService
from voicetest.services.testing.execution import TestExecutionService
from voicetest.settings import resolve_model


class DiagnosisService:
    """Diagnoses test failures and suggests prompt fixes. Stateless."""

    def __init__(
        self,
        test_execution_service: TestExecutionService,
        settings_service: SettingsService,
    ):
        self._execution = test_execution_service
        self._settings = settings_service

    def _resolve_judge_model(self, judge_model: str | None) -> str:
        if judge_model is not None:
            return judge_model
        return resolve_model(self._settings.get_settings().models.judge)

    async def diagnose_failure(
        self,
        graph: AgentGraph,
        transcript: list,
        nodes_visited: list[str],
        failed_metrics: list[MetricResult],
        test_scenario: str,
        judge_model: str | None = None,
        dynamic_variables: DynamicVariableContext | None = None,
        guidelines: str | None = None,
    ) -> DiagnosisResult:
        """Diagnose a test failure and suggest a fix.

        dynamic_variables, when the result has any, are shown to the judge so it can
        attribute a failure to a value supplied by the caller. guidelines are the
        agent's improvement guidelines matching this failure."""
        judge = DiagnosisJudge(self._resolve_judge_model(judge_model))
        diagnosis = await judge.diagnose(
            graph,
            transcript,
            nodes_visited,
            failed_metrics,
            test_scenario,
            dynamic_variables=dynamic_variables,
            guidelines=guidelines,
        )
        fix = await judge.suggest_fix(
            graph,
            diagnosis,
            failed_metrics,
            dynamic_variables=dynamic_variables,
            guidelines=guidelines,
        )
        return DiagnosisResult(diagnosis=diagnosis, fix=fix)

    async def diagnose(
        self,
        graph: AgentGraph,
        transcript: list,
        nodes_visited: list[str],
        failed_metrics: list[MetricResult],
        test_scenario: str,
        judge_model: str | None = None,
        dynamic_variables: DynamicVariableContext | None = None,
        guidelines: str | None = None,
    ) -> Diagnosis:
        """Diagnose a test failure without suggesting a fix."""
        judge = DiagnosisJudge(self._resolve_judge_model(judge_model))
        return await judge.diagnose(
            graph,
            transcript,
            nodes_visited,
            failed_metrics,
            test_scenario,
            dynamic_variables=dynamic_variables,
            guidelines=guidelines,
        )

    async def group_failures(
        self,
        place: str,
        failures: list[GroupedFailure],
        open_findings: list[GroupedFinding],
        judge_model: str | None = None,
    ) -> list[FailureGroup]:
        """Partition failures at one place by root cause, matched to open findings there."""
        judge = DiagnosisJudge(self._resolve_judge_model(judge_model))
        return await judge.group_failures(place, failures, open_findings)

    async def propose_guideline(
        self,
        kind: str,
        finding: str,
        anchors: list[str],
        evidence: str,
        attempts: str,
        judge_model: str | None = None,
    ) -> ProposedGuideline:
        """Write a proposed guideline's cue, action and metric wording."""
        judge = DiagnosisJudge(self._resolve_judge_model(judge_model))
        return await judge.propose_guideline(kind, finding, anchors, evidence, attempts)

    async def suggest_fix(
        self,
        graph: AgentGraph,
        diagnosis: Diagnosis,
        failed_metrics: list[MetricResult],
        judge_model: str | None = None,
        dynamic_variables: DynamicVariableContext | None = None,
        guidelines: str | None = None,
    ) -> FixSuggestion:
        """Suggest changes to graph for a stored diagnosis."""
        judge = DiagnosisJudge(self._resolve_judge_model(judge_model))
        return await judge.suggest_fix(
            graph,
            diagnosis,
            failed_metrics,
            dynamic_variables=dynamic_variables,
            guidelines=guidelines,
        )

    async def apply_and_rerun(
        self,
        graph: AgentGraph,
        test_case: TestCase,
        changes: list[PromptChange],
        original_metrics: list[MetricResult],
        iteration: int,
        options: RunOptions | None = None,
        metrics_config: MetricsConfig | None = None,
        score_tolerance: float = DEFAULT_SCORE_TOLERANCE,
    ) -> FixAttemptResult:
        """Apply changes to a copy of graph, rerun the test, and compare each metric.

        original_metrics are all the metrics of the result being fixed; its failed
        metrics are the targets."""
        modified_graph, applied, skipped = apply_changes(
            graph, changes, variable_values(test_case.dynamic_variables)
        )
        result = await self._execution.run_test(modified_graph, test_case, options, metrics_config)

        outcomes = compare_call(
            original_metrics,
            result.metric_results,
            target_keys=failed_keys(original_metrics),
            tolerance=score_tolerance,
        )
        verdict = attempt_verdict(outcomes)

        return FixAttemptResult(
            iteration=iteration,
            changes_applied=[a.change for a in applied],
            changes_skipped=skipped,
            test_passed=result.status == "pass",
            metric_results=[m.model_dump() for m in result.metric_results],
            verdict=verdict,
            outcomes=outcomes,
            improved=verdict in (AttemptVerdict.FIXED, AttemptVerdict.IMPROVED),
            original_scores=_scores(original_metrics),
            new_scores=_scores(result.metric_results),
        )

    async def revise_fix(
        self,
        graph: AgentGraph,
        diagnosis: Diagnosis,
        attempts: list[FixAttemptResult],
        judge_model: str | None = None,
        dynamic_variables: DynamicVariableContext | None = None,
        guidelines: str | None = None,
    ) -> FixSuggestion:
        """Revise a fix given every previous attempt, each applied to the base graph."""
        judge = DiagnosisJudge(self._resolve_judge_model(judge_model))
        return await judge.revise_fix(
            graph, diagnosis, attempts, dynamic_variables=dynamic_variables, guidelines=guidelines
        )

    def apply_fix_to_graph(
        self,
        graph: AgentGraph,
        changes: list[PromptChange],
        dynamic_variables: dict[str, str] | None = None,
    ) -> AgentGraph:
        """Apply proposed text changes to a deep copy of the agent graph.

        Each change replaces its original_text within the anchored text; changes
        that can't be applied unambiguously, or that target text supplied by
        dynamic_variables, are skipped. Does NOT persist anything."""
        modified, _applied, _skipped = apply_changes(graph, changes, dynamic_variables)
        return modified


def _scores(metrics: list[MetricResult]) -> dict[str, float]:
    return {
        m.metric: (m.score if m.score is not None else (1.0 if m.passed else 0.0)) for m in metrics
    }
