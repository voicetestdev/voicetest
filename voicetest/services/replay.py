"""Judged replay of recorded calls against an agent graph.

A recorded call (imported, live or replayed) is replayed by sending its recorded user
turns to the agent with a `ScriptedUserSimulator`, using the call's dynamic variables,
then judged again with the call's re-judgeable metrics. A simulated test result is
rerun from its test case instead."""

from collections.abc import Awaitable
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
import logging

from pydantic import BaseModel

from voicetest.engine.session import ConversationRunner
from voicetest.judges.metric import MetricJudge
from voicetest.judges.metric import conversation_for_judge
from voicetest.llm.usage import PHASE_JUDGE
from voicetest.llm.usage import PHASE_REPLAY
from voicetest.llm.usage import UsageMeter
from voicetest.models.agent import AgentGraph
from voicetest.models.agent import MetricsConfig
from voicetest.models.results import Message
from voicetest.models.results import MetricResult
from voicetest.models.results import TestResult
from voicetest.models.test_case import RunOptions
from voicetest.models.test_case import StartSpeaker
from voicetest.models.test_case import TestCase
from voicetest.rsi.divergence import DivergencePoint
from voicetest.rsi.divergence import first_tool_call
from voicetest.rsi.metrics import MetricKind
from voicetest.rsi.metrics import judged_status
from voicetest.rsi.metrics import rejudge_criterion
from voicetest.rsi.metrics import with_identity
from voicetest.services.testing.cases import TestCaseService
from voicetest.services.testing.execution import TestExecutionService
from voicetest.settings import resolve_model
from voicetest.simulator.scripted import ScriptedUserSimulator
from voicetest.util.concurrency import run_bounded


_logger = logging.getLogger(__name__)

DEFAULT_THRESHOLD = 0.7

TestCaseFinder = Callable[[str], TestCase | None]
OnTurn = Callable[[list[Message]], Awaitable[None] | None]


@dataclass
class ReplayParams:
    """How to replay and judge calls.

    `metrics_snapshot` resolves global metric criteria and default thresholds;
    `start_speaker` is the agent's override, used when the recording doesn't show
    who spoke first. Audio evaluation is always off for replays."""

    options: RunOptions
    metrics_snapshot: MetricsConfig | None = None
    start_speaker: StartSpeaker | None = None
    meter: UsageMeter | None = None


class ReplayOutcome(BaseModel):
    """One call's replay: the new result and what can be said about it.

    `judged` is false when the source had no re-judgeable metric, so the result's
    status is the source's unjudged status. `tool_call` is the first turn at which the
    recorded call (or the replay) reached a tool call, past which the replay diverges."""

    source_result_id: str | None
    result: TestResult
    judged: bool
    tool_call: DivergencePoint | None = None
    error: str | None = None


def test_case_finder(test_cases: TestCaseService) -> TestCaseFinder:
    """Look test cases up by ID, in the database or in an agent's linked test files."""

    def find(test_case_id: str) -> TestCase | None:
        record = test_cases.get_test(test_case_id) or test_cases.find_linked_test(test_case_id)
        return test_cases.to_model(record) if record else None

    return find


def _metric_results(raw: list | None) -> list[MetricResult]:
    return [m if isinstance(m, MetricResult) else MetricResult(**m) for m in raw or []]


def _recorded_start_speaker(messages: list[Message]) -> StartSpeaker | None:
    for message in messages:
        if message.role == "user":
            return "user"
        if message.role == "assistant":
            return "agent"
    return None


def _threshold(metric: MetricResult, snapshot: MetricsConfig | None) -> float:
    default = snapshot.threshold if snapshot else DEFAULT_THRESHOLD
    if metric.kind == MetricKind.GLOBAL.value and snapshot is not None:
        name = (metric.key or "").removeprefix("global:")
        configured = next((m for m in snapshot.global_metrics if m.name == name), None)
        if configured is not None:
            return configured.threshold if configured.threshold is not None else default
    return metric.threshold if metric.threshold is not None else default


class Replayer:
    """Replays recorded calls against a graph and judges each replay."""

    def __init__(
        self,
        test_execution_service: TestExecutionService,
        find_test_case: TestCaseFinder | None = None,
    ):
        self._exec = test_execution_service
        self._find_test_case = find_test_case

    async def replay(
        self,
        graph: AgentGraph,
        calls: list[dict],
        params: ReplayParams,
        on_outcome: Callable[[int, ReplayOutcome], Awaitable[None]] | None = None,
    ) -> list[ReplayOutcome]:
        """Replay each call (a stored result dict), in source order."""
        outcomes: list[ReplayOutcome | None] = [None] * len(calls)

        async def one(indexed: tuple[int, dict]) -> tuple[int, ReplayOutcome]:
            index, call = indexed
            return index, await self.replay_call(graph, call, params)

        async for _, (index, outcome) in run_bounded(
            list(enumerate(calls)), one, params.options.concurrency
        ):
            outcomes[index] = outcome
            if on_outcome is not None:
                await on_outcome(index, outcome)
        return [o for o in outcomes if o is not None]

    async def replay_call(
        self,
        graph: AgentGraph,
        call: dict,
        params: ReplayParams,
        on_turn: OnTurn | None = None,
    ) -> ReplayOutcome:
        """Replay one call and judge it; a failure becomes an `error` result."""
        name = f"Replay of {call.get('test_name') or 'call'}"
        options = params.options.model_copy(update={"audio_eval": False})
        try:
            test_case = self._rerunnable_test_case(call)
            if test_case is not None:
                return await self._rerun_test(graph, call, test_case, name, options, params)
            return await self._replay_scripted(graph, call, name, options, params, on_turn)
        except Exception as e:
            _logger.exception("Replay of result %s failed", call.get("id"))
            result = TestResult(
                test_id=call.get("id"),
                test_name=name,
                status="error",
                source_kind="replay",
                error_message=str(e),
                dynamic_variables=call.get("dynamic_variables") or {},
                source_result_id=call.get("id"),
                call_ref=call.get("call_ref"),
            )
            return ReplayOutcome(
                source_result_id=call.get("id"), result=result, judged=False, error=str(e)
            )

    def _rerunnable_test_case(self, call: dict) -> TestCase | None:
        if call.get("source_kind") != "simulated" or not call.get("test_case_id"):
            return None
        if self._find_test_case is None:
            return None
        return self._find_test_case(call["test_case_id"])

    async def _rerun_test(
        self,
        graph: AgentGraph,
        call: dict,
        test_case: TestCase,
        name: str,
        options: RunOptions,
        params: ReplayParams,
    ) -> ReplayOutcome:
        if params.start_speaker and not options.start_speaker:
            options = options.model_copy(update={"start_speaker": params.start_speaker})
        with _phase(params.meter, PHASE_REPLAY):
            result = await self._exec.run_test(
                graph, test_case, options=options, metrics_config=params.metrics_snapshot
            )
        result = result.model_copy(
            update={
                "test_id": call.get("id"),
                "test_name": name,
                "source_kind": "replay",
                "source_result_id": call.get("id"),
            }
        )
        return ReplayOutcome(
            source_result_id=call.get("id"),
            result=result,
            judged=bool(result.metric_results),
            tool_call=first_tool_call(result.transcript),
            error=result.error_message if result.status == "error" else None,
        )

    async def _replay_scripted(
        self,
        graph: AgentGraph,
        call: dict,
        name: str,
        options: RunOptions,
        params: ReplayParams,
        on_turn: OnTurn | None,
    ) -> ReplayOutcome:
        recorded = [Message(**m) for m in call.get("transcript_json") or []]
        dynamic_variables = call.get("dynamic_variables") or {}
        start_speaker = (
            _recorded_start_speaker(recorded) or params.start_speaker or options.start_speaker
        )
        runner = ConversationRunner(
            graph,
            options.model_copy(update={"start_speaker": start_speaker}),
            dynamic_variables=dynamic_variables,
        )
        placeholder = TestCase(name=name, user_prompt="")
        with _phase(params.meter, PHASE_REPLAY):
            state = await runner.run(placeholder, ScriptedUserSimulator(recorded), on_turn=on_turn)

        judge_input = call.get("judge_input") or options.judge_input
        with _phase(params.meter, PHASE_JUDGE):
            metrics = await self._judge(state.transcript, call, judge_input, options, params)

        if metrics:
            status = judged_status(metrics)
        else:
            status = "imported" if call.get("status") == "imported" else "pass"
        result = TestResult(
            test_id=call.get("id"),
            test_name=name,
            status=status,
            source_kind="replay",
            transcript=state.transcript,
            metric_results=metrics,
            turn_count=state.turn_count,
            end_reason=state.end_reason,
            nodes_visited=state.nodes_visited,
            tools_called=state.tools_called,
            judge_input=judge_input,
            dynamic_variables=dynamic_variables,
            source_result_id=call.get("id"),
            call_ref=call.get("call_ref"),
        )
        return ReplayOutcome(
            source_result_id=call.get("id"),
            result=result,
            judged=bool(metrics),
            tool_call=first_tool_call(recorded) or first_tool_call(state.transcript),
        )

    async def _judge(
        self,
        transcript: list[Message],
        call: dict,
        judge_input: str,
        options: RunOptions,
        params: ReplayParams,
    ) -> list[MetricResult]:
        snapshot = params.metrics_snapshot
        to_judge = []
        for metric in _metric_results(call.get("metrics_json")):
            criterion = rejudge_criterion(metric, snapshot)
            if criterion:
                to_judge.append((with_identity(metric), criterion))
        if not to_judge:
            return []

        judge = MetricJudge(resolve_model(options.judge_model))
        conversation = conversation_for_judge(transcript, judge_input)
        judged = []
        for metric, criterion in to_judge:
            verdict = await judge.evaluate(
                conversation, criterion, threshold=_threshold(metric, snapshot)
            )
            judged.append(
                verdict.model_copy(
                    update={
                        "metric": metric.metric,
                        "kind": metric.kind,
                        "key": metric.key,
                        "criterion": criterion,
                    }
                )
            )
        return judged


def _phase(meter: UsageMeter | None, name: str):
    return meter.phase(name) if meter is not None else nullcontext()
