"""Fix loop: check proposed fixes for a finding against replays of recorded calls.

`FixLoop` replays the evaluation set against the base version for a baseline, then
for each iteration proposes a fix (the diagnosis's suggestion first, revisions
after), applies it to the base version as a candidate, replays the evaluation set
against the candidate, and compares each call with its own baseline. Storage goes
through a `FixStore`, so the same loop runs on agent files (`MemoryFixStore`) and on
stored agents."""

from collections.abc import Collection
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from dataclasses import replace
import hashlib
import json
import logging
import random
from typing import Any
from typing import Protocol
from uuid import uuid4

from pydantic import BaseModel
from pydantic import Field

from voicetest.exceptions import InvalidTransitionError
from voicetest.exceptions import NotRejudgeableError
from voicetest.exceptions import PromoteRefusedError
from voicetest.exceptions import ReadOnlyAgentError
from voicetest.exceptions import RoundTripError
from voicetest.exceptions import VersionConflictError
from voicetest.llm.usage import PHASE_DIAGNOSE
from voicetest.llm.usage import PHASE_REVISE
from voicetest.llm.usage import PhaseUsage
from voicetest.llm.usage import UsageMeter
from voicetest.llm.usage import UsageReport
from voicetest.models.agent import AgentGraph
from voicetest.models.agent import MetricsConfig
from voicetest.models.diagnosis import AppliedChange
from voicetest.models.diagnosis import AttemptVerdict
from voicetest.models.diagnosis import Diagnosis
from voicetest.models.diagnosis import FixAttemptResult
from voicetest.models.diagnosis import FixSuggestion
from voicetest.models.diagnosis import PromptChange
from voicetest.models.diagnosis import SkippedChange
from voicetest.models.finding import FindingStatus
from voicetest.models.finding import check_transition
from voicetest.models.fix_loop import CallOutcome
from voicetest.models.fix_loop import EvaluationSet
from voicetest.models.fix_loop import FixAttemptRecord
from voicetest.models.fix_loop import FixLoopParams
from voicetest.models.fix_loop import FixLoopStatus
from voicetest.models.fix_loop import LoopVerdict
from voicetest.models.fix_loop import StopReason
from voicetest.models.results import Message
from voicetest.models.results import MetricResult
from voicetest.models.results import TestResult
from voicetest.rsi.apply import apply_changes
from voicetest.rsi.compare import attempt_verdict
from voicetest.rsi.compare import compare_call
from voicetest.rsi.divergence import Divergence
from voicetest.rsi.divergence import divergence
from voicetest.rsi.formatting import DynamicVariableContext
from voicetest.rsi.metrics import is_rejudgeable
from voicetest.rsi.metrics import with_identity


_logger = logging.getLogger(__name__)

_SAVE_ERRORS = (
    PromoteRefusedError,
    ReadOnlyAgentError,
    RoundTripError,
    VersionConflictError,
    OSError,
    ValueError,
)

PURPOSE_FIX_BASELINE = "fix_baseline"
PURPOSE_FIX_ATTEMPT = "fix_attempt"

SKIP_DUPLICATE = "duplicate"

_VERDICT_RANK = {
    AttemptVerdict.FIXED: 0,
    AttemptVerdict.IMPROVED: 1,
    AttemptVerdict.NO_CHANGE: 2,
    AttemptVerdict.REGRESSED: 3,
}


class LoopReplayer(Protocol):
    """Replays recorded calls against a graph; see `voicetest.services.replay.Replayer`."""

    async def replay(self, graph: AgentGraph, calls: list[dict], params: Any, on_outcome=None):
        """Replay and judge each call, returning one outcome per call in order."""
        ...


class Fixer(Protocol):
    """Proposes fixes; see `voicetest.services.diagnosis.DiagnosisService`."""

    async def suggest_fix(
        self,
        graph: AgentGraph,
        diagnosis: Diagnosis,
        failed_metrics: list[MetricResult],
        judge_model: str | None = None,
        dynamic_variables: DynamicVariableContext | None = None,
        guidelines: str | None = None,
    ) -> FixSuggestion:
        """Suggest changes for a diagnosis."""
        ...

    async def revise_fix(
        self,
        graph: AgentGraph,
        diagnosis: Diagnosis,
        attempts: list[FixAttemptResult],
        judge_model: str | None = None,
        dynamic_variables: DynamicVariableContext | None = None,
        guidelines: str | None = None,
    ) -> FixSuggestion:
        """Revise a fix given every previous attempt on the same base graph."""
        ...


class FixStore(Protocol):
    """Where a loop records its progress, versions, runs and attempts."""

    def update_loop(self, **fields: Any) -> None:
        """Record loop fields: status, baseline_run_id, evaluation_set, verdict,
        stop_reason, error, usage, completed."""
        ...

    def heartbeat(self) -> None:
        """Record that the loop is still making progress."""
        ...

    def cancel_requested(self) -> bool:
        """Whether someone asked the loop to stop."""
        ...

    def new_attempt_id(self) -> str:
        """An ID for the next attempt."""
        ...

    def create_candidate(
        self, base_version_id: str | None, graph: AgentGraph, attempt_id: str
    ) -> str | None:
        """Store a candidate version of the agent; returns its ID."""
        ...

    def start_run(self, purpose: str, version_id: str | None, calls: list[dict]) -> str | None:
        """Start a run holding one replay per call; returns its ID."""
        ...

    def record_outcome(self, run_id: str | None, index: int, outcome: Any) -> str | None:
        """Store the replay of the call at index; returns the result ID."""
        ...

    def finish_run(self, run_id: str | None) -> None:
        """Mark a run complete."""
        ...

    def save_attempt(self, attempt: FixAttemptRecord) -> None:
        """Store or update an attempt."""
        ...

    def advance_finding(self, status: str, fixed_by_version_id: str | None = None) -> None:
        """Move the finding as the fix loop; may raise InvalidTransitionError."""
        ...

    def promote(
        self, base_version_id: str | None, changes: list[PromptChange], attempt_id: str
    ) -> str | None:
        """Save changes as the agent's new current version; returns its ID."""
        ...


@dataclass
class EvaluationCall:
    """A recorded call in the evaluation set: the stored result, the target metric keys
    (empty for other calls) and the reply turn each target metric is about, if known."""

    call: dict
    target_keys: frozenset[str] = frozenset()
    judged_turns: dict[str, int] = field(default_factory=dict)

    @property
    def result_id(self) -> str:
        return self.call["id"]


@dataclass
class LoopInput:
    """Everything a loop needs; `replay` is the `ReplayParams` for every replay."""

    loop_id: str
    base_graph: AgentGraph
    base_version_id: str | None
    diagnosis: Diagnosis
    suggestion: FixSuggestion | None
    failed_metrics: list[MetricResult]
    calls: list[EvaluationCall]
    evaluation_set: EvaluationSet
    params: FixLoopParams
    replay: Any
    metrics_snapshot: MetricsConfig | None = None
    judge_model: str | None = None
    dynamic_variables: DynamicVariableContext | None = None
    apply_variables: dict[str, str] = field(default_factory=dict)
    initial_usage: UsageReport | None = None
    guidelines: str | None = None
    skill_revision_id: str | None = None


class LoopOutcome(BaseModel):
    """How a loop ended, with its attempts in order."""

    status: FixLoopStatus
    verdict: LoopVerdict | None = None
    stop_reason: StopReason | None = None
    evaluation_set: EvaluationSet
    baseline_run_id: str | None = None
    attempts: list[FixAttemptRecord] = Field(default_factory=list)
    results: list[FixAttemptResult] = Field(default_factory=list)
    saved_version_id: str | None = None
    usage: UsageReport | None = None


def reply_turn(transcript: Sequence[Message | dict], message_index: int) -> int:
    """The agent reply turn a message is about: the number of replies before it."""
    replies = 0
    for message in transcript[:message_index]:
        role = message.role if isinstance(message, Message) else message.get("role")
        if role == "assistant":
            replies += 1
    return replies


def _last_reply_turn(transcript: list[Message]) -> int:
    return max(sum(1 for m in transcript if m.role == "assistant") - 1, 0)


def _metrics(call: dict) -> list[MetricResult]:
    return [
        with_identity(m if isinstance(m, MetricResult) else MetricResult.model_validate(m))
        for m in call.get("metrics_json") or []
    ]


def check_targets_rejudgeable(calls: list[EvaluationCall], snapshot: MetricsConfig | None) -> None:
    """Raise NotRejudgeableError if a target metric is missing or can't be re-judged."""
    problems = []
    for call in calls:
        by_key = {m.key: m for m in _metrics(call.call)}
        for key in sorted(call.target_keys):
            metric = by_key.get(key)
            if metric is None:
                problems.append(f"{key} (not on result {call.result_id})")
            elif not is_rejudgeable(metric, snapshot):
                problems.append(f"{metric.metric} ({metric.kind})")
    if problems:
        raise NotRejudgeableError(
            "Target metrics can't be judged again on a replay: " + ", ".join(problems)
        )


def build_evaluation_set(
    loop_id: str,
    targets: list[EvaluationCall],
    others: list[dict],
    max_calls: int,
    snapshot: MetricsConfig | None = None,
) -> tuple[list[EvaluationCall], EvaluationSet]:
    """The calls to check: every target, then the other calls with re-judgeable metrics,
    sampled deterministically (seeded by the loop ID) to fit max_calls."""
    target_ids = {t.result_id for t in targets}
    candidates = [c for c in others if c["id"] not in target_ids]
    judgeable = [c for c in candidates if any(is_rejudgeable(m, snapshot) for m in _metrics(c))]
    unjudgeable = [c["id"] for c in candidates if c not in judgeable]
    room = max(max_calls - len(targets), 0)
    if len(judgeable) > room:
        ids = sorted(c["id"] for c in judgeable)
        kept = set(random.Random(loop_id).sample(ids, room))
    else:
        kept = {c["id"] for c in judgeable}
    included = [c for c in judgeable if c["id"] in kept]
    calls = targets + [EvaluationCall(call=c) for c in included]
    return calls, EvaluationSet(
        target_result_ids=[t.result_id for t in targets],
        included_result_ids=[c.result_id for c in calls],
        sampled_out_result_ids=[c["id"] for c in judgeable if c["id"] not in kept],
        unjudgeable_result_ids=unjudgeable,
    )


def _graph_hash(graph: AgentGraph) -> str:
    canonical = json.dumps(graph.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def merge_usage(*reports: UsageReport | None) -> UsageReport:
    """Sum usage reports phase by phase."""
    phases: dict[str, PhaseUsage] = {}
    for report in reports:
        if report is None:
            continue
        for name, usage in report.phases.items():
            phases[name] = phases.get(name, PhaseUsage()).add(usage)
    total = PhaseUsage()
    for usage in phases.values():
        total = total.add(usage)
    return UsageReport(phases=phases, total=total)


def compare_replays(
    call: EvaluationCall,
    baseline: TestResult,
    patched: Any | None,
    *,
    tolerance: float,
    snapshot: MetricsConfig | None = None,
) -> CallOutcome:
    """Compare one call's patched replay (None or errored: failed) with its baseline replay.

    A metric counts as diverged when the replay departed from its baseline before the
    reply turn the metric is about: the evidence's turn for a target metric, else the
    call's last reply."""
    failed = patched is None or patched.error is not None
    point = None
    if not failed:
        point = divergence(baseline.transcript, patched.result.transcript)
        if patched.tool_call is not None and (
            point.tool_call is None or patched.tool_call.turn < point.tool_call.turn
        ):
            point = point.model_copy(update={"tool_call": patched.tool_call})
    diverged = _diverged_keys(call, baseline, point)
    metrics = compare_call(
        baseline.metric_results,
        None if failed else patched.result.metric_results,
        source_result_id=call.result_id,
        target_keys=call.target_keys,
        diverged_keys=diverged,
        tolerance=tolerance,
        snapshot=snapshot,
    )
    return CallOutcome(
        source_result_id=call.result_id,
        target=bool(call.target_keys),
        patched_status=None if patched is None else patched.result.status,
        error=None if patched is None else patched.error,
        divergence=point,
        metrics=metrics,
    )


def _diverged_keys(
    call: EvaluationCall, baseline: TestResult, point: Divergence | None
) -> set[str]:
    first = point.structural if point is not None else None
    if first is None:
        return set()
    default_turn = _last_reply_turn(baseline.transcript)
    keys = {with_identity(m).key for m in baseline.metric_results}
    return {key for key in keys if first.turn < call.judged_turns.get(key, default_turn)}


def _best_verdict(attempts: Collection[FixAttemptRecord]) -> LoopVerdict | None:
    verdicts = [a.verdict for a in attempts if a.verdict is not None]
    if not verdicts:
        return None
    return LoopVerdict(min(verdicts, key=lambda v: _VERDICT_RANK[v]).value)


def _scores(metrics: list[MetricResult]) -> dict[str, float]:
    return {
        m.metric: (m.score if m.score is not None else (1.0 if m.passed else 0.0)) for m in metrics
    }


def attempt_result(
    record: FixAttemptRecord, baseline: list[TestResult], patched: list[TestResult | None]
) -> FixAttemptResult:
    """Summarise an attempt for revision prompts and CLI output, from its target calls."""
    targets = [i for i, call in enumerate(record.outcomes) if call.target]
    base_metrics = [m for i in targets for m in baseline[i].metric_results]
    new_metrics = [m for i in targets if patched[i] is not None for m in patched[i].metric_results]
    passed = all(patched[i] is not None and patched[i].status == "pass" for i in targets)
    return FixAttemptResult(
        iteration=record.iteration,
        changes_applied=[a.change for a in record.changes_applied],
        changes_skipped=record.changes_skipped,
        test_passed=bool(targets) and passed,
        metric_results=[m.model_dump() for m in new_metrics],
        verdict=record.verdict,
        outcomes=record.metric_outcomes(),
        improved=record.verdict in (AttemptVerdict.FIXED, AttemptVerdict.IMPROVED),
        original_scores=_scores(base_metrics),
        new_scores=_scores(new_metrics),
    )


def _duplicate_attempt(
    iteration: int, changes: list[PromptChange], applied: list[AppliedChange]
) -> FixAttemptResult:
    return FixAttemptResult(
        iteration=iteration,
        changes_applied=[],
        changes_skipped=[
            SkippedChange(
                change=a.change,
                reason=SKIP_DUPLICATE,
                detail="produces the same agent as the base version or an earlier attempt",
            )
            for a in applied
        ]
        or [
            SkippedChange(change=c, reason=SKIP_DUPLICATE, detail="changes nothing")
            for c in changes
        ],
        test_passed=False,
        metric_results=[],
        improved=False,
        original_scores={},
    )


class _Stop(Exception):
    def __init__(self, reason: StopReason):
        self.reason = reason


class FixLoop:
    """Runs the fix loop for one finding over a replayer, a fixer and a store."""

    def __init__(self, replayer: LoopReplayer, fixer: Fixer, store: FixStore):
        self._replayer = replayer
        self._fixer = fixer
        self._store = store

    async def run(self, inp: LoopInput) -> LoopOutcome:
        """Run the loop to its end: not reproduced, fixed, max iterations, a repeated
        candidate, or cancellation. Exceptions propagate; the caller records them."""
        store = self._store
        evaluation = inp.evaluation_set.model_copy(deep=True)
        loop_meter = UsageMeter()
        outcome = LoopOutcome(status=FixLoopStatus.RUNNING, evaluation_set=evaluation)
        store.update_loop(status=FixLoopStatus.RUNNING)
        try:
            self._check_cancel()
            calls, baseline = await self._baseline(inp, loop_meter, outcome)
            if self._reproduced(calls, baseline):
                await self._iterate(inp, calls, baseline, outcome)
            else:
                outcome.verdict = LoopVerdict.NOT_REPRODUCED
                outcome.stop_reason = StopReason.NOT_REPRODUCED
                self._advance(FindingStatus.NOT_REPRODUCED)
        except _Stop as stop:
            outcome.stop_reason = stop.reason
        outcome.usage = merge_usage(inp.initial_usage, loop_meter.report())
        if outcome.verdict is None:
            outcome.verdict = _best_verdict(outcome.attempts)
        outcome.status = (
            FixLoopStatus.CANCELLED
            if outcome.stop_reason == StopReason.CANCELLED
            else FixLoopStatus.COMPLETED
        )
        store.update_loop(
            status=outcome.status,
            verdict=outcome.verdict,
            stop_reason=outcome.stop_reason,
            evaluation_set=outcome.evaluation_set,
            usage=outcome.usage,
            completed=True,
        )
        return outcome

    def _check_cancel(self) -> None:
        if self._store.cancel_requested():
            raise _Stop(StopReason.CANCELLED)

    def _advance(self, status: FindingStatus, fixed_by_version_id: str | None = None) -> None:
        try:
            self._store.advance_finding(status.value, fixed_by_version_id)
        except InvalidTransitionError as e:
            _logger.info("Finding not moved to %s: %s", status.value, e)

    async def _replay(
        self, graph: AgentGraph, calls: list[EvaluationCall], params: Any, run_id: str | None
    ) -> tuple[list[Any], list[str | None]]:
        result_ids: list[str | None] = [None] * len(calls)

        async def on_outcome(index: int, replayed: Any) -> None:
            result_ids[index] = self._store.record_outcome(run_id, index, replayed)
            self._store.heartbeat()

        outcomes = await self._replayer.replay(
            graph, [c.call for c in calls], params, on_outcome=on_outcome
        )
        return outcomes, result_ids

    async def _baseline(
        self, inp: LoopInput, meter: UsageMeter, outcome: LoopOutcome
    ) -> tuple[list[EvaluationCall], list[tuple[TestResult, str | None]]]:
        store = self._store
        run_id = store.start_run(
            PURPOSE_FIX_BASELINE, inp.base_version_id, [c.call for c in inp.calls]
        )
        outcome.baseline_run_id = run_id
        store.update_loop(baseline_run_id=run_id)
        try:
            replayed, result_ids = await self._replay(
                inp.base_graph, inp.calls, replace(inp.replay, meter=meter), run_id
            )
        finally:
            store.finish_run(run_id)
        kept_calls, kept = [], []
        for call, replay, result_id in zip(inp.calls, replayed, result_ids, strict=True):
            if replay.error is not None or replay.result.status == "error":
                outcome.evaluation_set.baseline_error_result_ids.append(call.result_id)
                continue
            kept_calls.append(call)
            kept.append((replay.result, result_id))
        store.update_loop(evaluation_set=outcome.evaluation_set)
        if not any(c.target_keys for c in kept_calls):
            raise RuntimeError("The baseline replay of every target call failed")
        return kept_calls, kept

    def _reproduced(
        self, calls: list[EvaluationCall], baseline: list[tuple[TestResult, str | None]]
    ) -> bool:
        for call, (result, _) in zip(calls, baseline, strict=True):
            passed = {with_identity(m).key: m.passed for m in result.metric_results}
            if any(not passed.get(key, False) for key in call.target_keys):
                return True
        return False

    async def _propose(
        self,
        inp: LoopInput,
        iteration: int,
        history: list[FixAttemptResult],
        meter: UsageMeter,
    ) -> FixSuggestion:
        if iteration == 1 and inp.suggestion is not None:
            return inp.suggestion
        if iteration == 1:
            with meter.phase(PHASE_DIAGNOSE):
                return await self._fixer.suggest_fix(
                    inp.base_graph,
                    inp.diagnosis,
                    inp.failed_metrics,
                    judge_model=inp.judge_model,
                    dynamic_variables=inp.dynamic_variables,
                    guidelines=inp.guidelines,
                )
        return await self._revise(inp, history, meter)

    async def _revise(
        self, inp: LoopInput, history: list[FixAttemptResult], meter: UsageMeter
    ) -> FixSuggestion:
        with meter.phase(PHASE_REVISE):
            return await self._fixer.revise_fix(
                inp.base_graph,
                inp.diagnosis,
                history,
                judge_model=inp.judge_model,
                dynamic_variables=inp.dynamic_variables,
                guidelines=inp.guidelines,
            )

    async def _iterate(
        self,
        inp: LoopInput,
        calls: list[EvaluationCall],
        baseline: list[tuple[TestResult, str | None]],
        outcome: LoopOutcome,
    ) -> None:
        seen = {_graph_hash(inp.base_graph)}
        history: list[FixAttemptResult] = []
        for iteration in range(1, inp.params.max_iterations + 1):
            self._check_cancel()
            meter = UsageMeter()
            proposal = await self._propose(inp, iteration, history, meter)
            graph, applied, skipped = apply_changes(
                inp.base_graph, proposal.changes, inp.apply_variables
            )
            graph_hash = _graph_hash(graph)
            if graph_hash in seen:
                duplicate = _duplicate_attempt(iteration, proposal.changes, applied)
                proposal = await self._revise(inp, [*history, duplicate], meter)
                graph, applied, skipped = apply_changes(
                    inp.base_graph, proposal.changes, inp.apply_variables
                )
                graph_hash = _graph_hash(graph)
                if graph_hash in seen:
                    raise _Stop(StopReason.DUPLICATE_CANDIDATE)
            seen.add(graph_hash)

            record, patched = await self._attempt(
                inp, iteration, calls, baseline, proposal, graph, applied, skipped, meter
            )
            outcome.attempts.append(record)
            history.append(attempt_result(record, [b for b, _ in baseline], patched))
            outcome.results.append(history[-1])
            if iteration == 1:
                self._advance(FindingStatus.FIX_PROPOSED)
            if record.verdict == AttemptVerdict.FIXED:
                if inp.params.save_on_fixed:
                    outcome.saved_version_id = self._save(inp, record)
                raise _Stop(StopReason.FIXED)
        raise _Stop(StopReason.MAX_ITERATIONS)

    async def _attempt(
        self,
        inp: LoopInput,
        iteration: int,
        calls: list[EvaluationCall],
        baseline: list[tuple[TestResult, str | None]],
        proposal: FixSuggestion,
        graph: AgentGraph,
        applied: list[AppliedChange],
        skipped: list[SkippedChange],
        meter: UsageMeter,
    ) -> tuple[FixAttemptRecord, list[TestResult | None]]:
        store = self._store
        attempt_id = store.new_attempt_id()
        candidate_id = store.create_candidate(inp.base_version_id, graph, attempt_id)
        self._check_cancel()
        params = replace(inp.replay, meter=meter)
        run_id = store.start_run(PURPOSE_FIX_ATTEMPT, candidate_id, [c.call for c in calls])
        try:
            replayed, result_ids = await self._replay(graph, calls, params, run_id)
            retried = [i for i, r in enumerate(replayed) if r.error is not None]
            if retried:
                again = await self._replayer.replay(graph, [calls[i].call for i in retried], params)
                for index, replay in zip(retried, again, strict=True):
                    replayed[index] = replay
                    result_ids[index] = store.record_outcome(run_id, index, replay)
        finally:
            store.finish_run(run_id)

        outcomes = []
        for index, call in enumerate(calls):
            baseline_result, baseline_id = baseline[index]
            compared = compare_replays(
                call,
                baseline_result,
                replayed[index],
                tolerance=inp.params.score_tolerance,
                snapshot=inp.metrics_snapshot,
            )
            outcomes.append(
                compared.model_copy(
                    update={
                        "baseline_result_id": baseline_id,
                        "patched_result_id": result_ids[index],
                        "retried": index in retried,
                    }
                )
            )
        record = FixAttemptRecord(
            id=attempt_id,
            fix_loop_id=inp.loop_id,
            iteration=iteration,
            base_version_id=inp.base_version_id,
            candidate_version_id=candidate_id,
            run_id=run_id,
            changes_proposed=proposal.changes,
            changes_applied=applied,
            changes_skipped=skipped,
            summary=proposal.summary,
            outcomes=outcomes,
            verdict=attempt_verdict([m for o in outcomes for m in o.metrics]),
            tolerance=inp.params.score_tolerance,
            usage=meter.report(),
            skill_revision_id=inp.skill_revision_id,
        )
        store.save_attempt(record)
        patched = [None if r.error is not None else r.result for r in replayed]
        return record, patched

    def _save(self, inp: LoopInput, record: FixAttemptRecord) -> str | None:
        try:
            version_id = self._store.promote(
                inp.base_version_id, [a.change for a in record.changes_applied], record.id
            )
        except _SAVE_ERRORS as e:
            _logger.warning("Fixed attempt %s was not saved: %s", record.id, e)
            return None
        record.saved_version_id = version_id
        self._store.save_attempt(record)
        self._advance(FindingStatus.FIXED, version_id)
        return version_id


class MemoryFixStore:
    """Keeps a loop's progress in memory, for fixing agent files without a database.

    `promote` applies changes to the held graph, which becomes `saved_graph`."""

    def __init__(self, graph: AgentGraph, finding_status: str = FindingStatus.OPEN.value):
        self.graph = graph
        self.saved_graph: AgentGraph | None = None
        self.loop: dict[str, Any] = {}
        self.attempts: dict[str, FixAttemptRecord] = {}
        self.candidates: dict[str, AgentGraph] = {}
        self.runs: dict[str, dict[str, Any]] = {}
        self.finding_status = finding_status
        self.finding_history: list[str] = []
        self.heartbeats = 0
        self.cancelled = False

    def cancel(self) -> None:
        """Ask the loop to stop at its next check."""
        self.cancelled = True

    def update_loop(self, **fields: Any) -> None:
        self.loop.update(fields)

    def heartbeat(self) -> None:
        self.heartbeats += 1

    def cancel_requested(self) -> bool:
        return self.cancelled

    def new_attempt_id(self) -> str:
        return str(uuid4())

    def create_candidate(
        self, base_version_id: str | None, graph: AgentGraph, attempt_id: str
    ) -> str | None:
        version_id = str(uuid4())
        self.candidates[version_id] = graph
        return version_id

    def start_run(self, purpose: str, version_id: str | None, calls: list[dict]) -> str | None:
        run_id = str(uuid4())
        self.runs[run_id] = {"purpose": purpose, "version_id": version_id, "results": {}}
        return run_id

    def record_outcome(self, run_id: str | None, index: int, outcome: Any) -> str | None:
        result_id = f"{run_id}:{index}"
        self.runs[run_id]["results"][index] = outcome.result
        return result_id

    def finish_run(self, run_id: str | None) -> None:
        self.runs[run_id]["completed"] = True

    def save_attempt(self, attempt: FixAttemptRecord) -> None:
        self.attempts[attempt.id] = attempt.model_copy(deep=True)

    def advance_finding(self, status: str, fixed_by_version_id: str | None = None) -> None:
        self.finding_status = check_transition(self.finding_status, status, "system").value
        self.finding_history.append(self.finding_status)

    def promote(
        self, base_version_id: str | None, changes: list[PromptChange], attempt_id: str
    ) -> str | None:
        graph, _applied, skipped = apply_changes(self.graph, changes)
        if skipped:
            raise PromoteRefusedError(f"{len(skipped)} change(s) no longer apply", skipped)
        self.graph = graph
        self.saved_graph = graph
        return str(uuid4())
