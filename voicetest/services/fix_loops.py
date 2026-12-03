"""Fix loop service: start, inspect, cancel and save server-side fix loops for findings."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from datetime import timedelta
import logging
from typing import Any
from uuid import uuid4

from voicetest.exceptions import InvalidTransitionError
from voicetest.exceptions import NotFoundError
from voicetest.llm.usage import UsageReport
from voicetest.models.agent import AgentGraph
from voicetest.models.diagnosis import AttemptVerdict
from voicetest.models.diagnosis import Diagnosis
from voicetest.models.diagnosis import EvidenceQuote
from voicetest.models.diagnosis import FaultLocation
from voicetest.models.diagnosis import FixSuggestion
from voicetest.models.diagnosis import PromptChange
from voicetest.models.finding import FindingStatus
from voicetest.models.fix_loop import ACTIVE_STATUSES
from voicetest.models.fix_loop import EvaluationSet
from voicetest.models.fix_loop import FixAttemptRecord
from voicetest.models.fix_loop import FixLoopEstimate
from voicetest.models.fix_loop import FixLoopParams
from voicetest.models.fix_loop import FixLoopRecord
from voicetest.models.fix_loop import FixLoopStatus
from voicetest.models.fix_loop import SavedAttempt
from voicetest.models.results import Message
from voicetest.models.results import MetricResult
from voicetest.models.test_case import RunOptions
from voicetest.rsi.formatting import DynamicVariableContext
from voicetest.rsi.formatting import variable_values
from voicetest.rsi.loop import EvaluationCall
from voicetest.rsi.loop import LoopInput
from voicetest.rsi.loop import build_evaluation_set
from voicetest.rsi.loop import check_targets_rejudgeable
from voicetest.rsi.loop import reply_turn
from voicetest.rsi.metrics import is_rejudgeable
from voicetest.rsi.metrics import with_identity
from voicetest.services.agents import AgentService
from voicetest.services.findings import FindingService
from voicetest.services.findings import failed_metrics
from voicetest.services.findings import finding_anchors
from voicetest.services.guidelines import GuidelineSelection
from voicetest.services.guidelines import GuidelineService
from voicetest.services.replay import ReplayParams
from voicetest.services.runs import RunService
from voicetest.services.settings import SettingsService
from voicetest.services.testing.execution import resolve_run_options
from voicetest.services.versions import CREATED_BY_FIX_LOOP
from voicetest.services.versions import AgentVersionService
from voicetest.storage.repositories import FixAttemptRepository
from voicetest.storage.repositories import FixLoopRepository
from voicetest.storage.repositories import RunRepository
from voicetest.web.coordinator import RunCoordinator
from voicetest.web.run_feed import RunFeed


_logger = logging.getLogger(__name__)

STALE_AFTER = timedelta(minutes=10)
ORPHAN_ERROR = "Fix loop orphaned - backend stopped"
EVENT_FIX_LOOP_UPDATED = "fix_loop_updated"

_ACTIVE = [s.value for s in ACTIVE_STATUSES]
_STARTABLE = [FixLoopStatus.QUEUED.value, FixLoopStatus.RUNNING.value]


def loop_params(settings_service: SettingsService, **overrides: Any) -> FixLoopParams:
    """Fix loop parameters, with score tolerance and max calls defaulting to settings."""
    diagnosis = settings_service.get_settings().diagnosis
    values = {
        "score_tolerance": diagnosis.score_tolerance,
        "max_calls": diagnosis.max_calls,
        **{k: v for k, v in overrides.items() if v is not None},
    }
    return FixLoopParams(**values)


@dataclass
class FixLoopJob:
    """A queued fix loop and everything its runner needs."""

    loop_id: str
    agent_id: str
    finding_id: str
    input: LoopInput
    guidelines: GuidelineSelection | None = None


def _now() -> datetime:
    return datetime.now(UTC)


def _replies(call: dict) -> int:
    return sum(1 for m in call.get("transcript_json") or [] if m.get("role") == "assistant")


def _rejudgeable_count(call: dict, snapshot) -> int:
    metrics = [MetricResult.model_validate(m) for m in call.get("metrics_json") or []]
    return sum(1 for m in metrics if is_rejudgeable(m, snapshot))


def _target(result: dict, keys: set[str], quotes: list[dict]) -> EvaluationCall:
    transcript = result.get("transcript_json") or []
    turns = [
        reply_turn(transcript, q["turn_index"]) for q in quotes if q.get("turn_index") is not None
    ]
    judged = {key: max(turns) for key in keys} if turns else {}
    return EvaluationCall(call=result, target_keys=frozenset(keys), judged_turns=judged)


def _loop_record(
    row: dict, attempts: list[dict] | None = None, finding: dict | None = None
) -> FixLoopRecord:
    return FixLoopRecord.model_validate(
        {
            **row,
            "params": row.get("params") or {},
            "evaluation_set": row.get("evaluation_set") or {},
            "attempts": [_attempt_record(a) for a in attempts or []],
            "finding": finding,
        }
    )


def _attempt_record(row: dict) -> FixAttemptRecord:
    return FixAttemptRecord.model_validate(
        {
            **row,
            "changes_proposed": row.get("changes_proposed") or [],
            "changes_applied": row.get("changes_applied") or [],
            "changes_skipped": row.get("changes_skipped") or [],
            "outcomes": row.get("outcomes") or [],
            "needs_recheck": bool(row.get("needs_recheck")),
        }
    )


class DbFixStore:
    """Records a fix loop in the database: loop row, attempts, versions and replay runs.

    Replay runs are registered with the RunCoordinator while they fill, so opening
    one mid-flight doesn't mark it orphaned. Progress is published on the agent's
    runs feed as `fix_loop_updated` events."""

    def __init__(
        self,
        loop: dict,
        loop_repo: FixLoopRepository,
        attempt_repo: FixAttemptRepository,
        run_service: RunService,
        version_service: AgentVersionService,
        finding_service: FindingService,
        coordinator: RunCoordinator,
        run_feed: RunFeed,
        on_new_attempt: Callable[[str], None] | None = None,
    ):
        self._loop_id = loop["id"]
        self._agent_id = loop["agent_id"]
        self._finding_id = loop["finding_id"]
        self._status = loop["status"]
        self._verdict = loop.get("verdict")
        self._max_iterations = (loop.get("params") or {}).get("max_iterations")
        self._loops = loop_repo
        self._attempts = attempt_repo
        self._runs = run_service
        self._versions = version_service
        self._findings = finding_service
        self._coordinator = coordinator
        self._feed = run_feed
        self._open_runs: dict[str, list[str]] = {}
        self._attempt_ids: set[str] = set()
        self._on_new_attempt = on_new_attempt

    def publish(self) -> None:
        """Tell the agent's runs feed that this loop changed."""
        self._feed.publish(
            self._agent_id,
            {
                "type": EVENT_FIX_LOOP_UPDATED,
                "fix_loop_id": self._loop_id,
                "finding_id": self._finding_id,
                "status": self._status,
                "verdict": self._verdict,
                "attempts": len(self._attempt_ids),
                "max_iterations": self._max_iterations,
            },
        )

    def update_loop(self, **fields: Any) -> None:
        values: dict[str, Any] = {}
        for key, value in fields.items():
            if key == "completed":
                if value:
                    values["completed_at"] = _now()
            elif hasattr(value, "model_dump"):
                values[key] = value.model_dump(mode="json")
            elif hasattr(value, "value"):
                values[key] = value.value
            else:
                values[key] = value
        statuses = _STARTABLE if values.get("status") == FixLoopStatus.RUNNING.value else None
        updated = self._loops.update_where(self._loop_id, statuses, **values)
        if updated is not None:
            self._status = updated["status"]
            self._verdict = updated["verdict"]
        self.publish()

    def heartbeat(self) -> None:
        self._loops.update(self._loop_id, heartbeat_at=_now())

    def cancel_requested(self) -> bool:
        if self._coordinator.is_fix_loop_cancelled(self._loop_id):
            return True
        return self._loops.get_status(self._loop_id) == FixLoopStatus.CANCELLING.value

    def new_attempt_id(self) -> str:
        return str(uuid4())

    def create_candidate(
        self, base_version_id: str | None, graph: AgentGraph, attempt_id: str
    ) -> str | None:
        version = self._versions.create_candidate(
            self._agent_id, base_version_id, graph, fix_attempt_id=attempt_id
        )
        return version["id"]

    def start_run(self, purpose: str, version_id: str | None, calls: list[dict]) -> str | None:
        run = self._runs.create_run(self._agent_id, purpose=purpose, agent_version_id=version_id)
        self._coordinator.start(run["id"])
        self._open_runs[run["id"]] = [
            self._runs.create_pending_result(
                run["id"], call.get("test_case_id"), f"Replay of {call.get('test_name') or 'call'}"
            )
            for call in calls
        ]
        return run["id"]

    def record_outcome(self, run_id: str | None, index: int, outcome: Any) -> str | None:
        result_id = self._open_runs[run_id][index]
        self._runs.complete_result(result_id, outcome.result)
        return result_id

    def finish_run(self, run_id: str | None) -> None:
        self._open_runs.pop(run_id, None)
        try:
            self._runs.complete(run_id)
        finally:
            self._coordinator.end(run_id)

    def close_open_runs(self, error: str) -> None:
        """Complete any run left filling when the loop stopped, erroring unfinished results."""
        for run_id in list(self._open_runs):
            try:
                run = self._runs.get_run(run_id) or {"results": []}
                for result in run["results"]:
                    if result["status"] == "running":
                        self._runs.mark_result_error(result["id"], error)
            finally:
                self.finish_run(run_id)

    def save_attempt(self, attempt: FixAttemptRecord) -> None:
        data = attempt.model_dump(mode="json")
        self._attempts.save(
            attempt.id,
            self._loop_id,
            **{
                **{k: v for k, v in data.items() if k not in ("id", "fix_loop_id", "created_at")},
                "finding_id": self._finding_id,
            },
        )
        if attempt.id not in self._attempt_ids and self._on_new_attempt is not None:
            self._on_new_attempt(attempt.id)
        self._attempt_ids.add(attempt.id)
        self.publish()

    def advance_finding(self, status: str, fixed_by_version_id: str | None = None) -> None:
        self._findings.advance(self._finding_id, status, fixed_by_version_id)

    def promote(
        self, base_version_id: str | None, changes: list[PromptChange], attempt_id: str
    ) -> str | None:
        _graph, version = self._versions.promote(
            self._agent_id,
            base_version_id,
            changes,
            fix_attempt_id=attempt_id,
            created_by=CREATED_BY_FIX_LOOP,
        )
        return version["id"]


class FixLoopService:
    """Starts fix loops for findings and reports on them; FixLoopRunner runs them."""

    def __init__(
        self,
        loop_repo: FixLoopRepository,
        attempt_repo: FixAttemptRepository,
        run_repo: RunRepository,
        run_service: RunService,
        finding_service: FindingService,
        version_service: AgentVersionService,
        agent_service: AgentService,
        settings_service: SettingsService,
        coordinator: RunCoordinator,
        run_feed: RunFeed,
        guideline_service: GuidelineService,
    ):
        self._loops = loop_repo
        self._attempts = attempt_repo
        self._runs = run_repo
        self._run_service = run_service
        self._findings = finding_service
        self._versions = version_service
        self._agents = agent_service
        self._settings = settings_service
        self._coordinator = coordinator
        self._feed = run_feed
        self._guidelines = guideline_service

    async def start(
        self,
        agent_id: str,
        *,
        finding_id: str | None = None,
        diagnose: dict | None = None,
        params: FixLoopParams | None = None,
        options: RunOptions | None = None,
        judge_model: str | None = None,
        dry_run: bool = False,
    ) -> "FixLoopJob | FixLoopEstimate":
        """Queue a fix loop for a stored finding, or for a diagnose request (R2).

        A diagnose request (`result_id`, or `transcript` with `metric_results`) is
        diagnosed into a finding first. Raises NotRejudgeableError when a target metric
        can't be judged again. With dry_run, nothing is stored or run: returns the
        evaluation set and an estimate of LLM calls."""
        if (finding_id is None) == (diagnose is None):
            raise ValueError("Give either finding_id or a diagnose request")
        params = params or loop_params(self._settings)
        options = resolve_run_options(options, self._settings).model_copy(
            update={"audio_eval": False}
        )
        snapshot = self._agents.get_metrics_config(agent_id)

        if finding_id is not None:
            finding = self._require_finding(agent_id, finding_id)
            targets = self._finding_targets(finding)
        else:
            targets = self._request_targets(agent_id, diagnose)
        check_targets_rejudgeable(targets, snapshot)

        loop_id = str(uuid4())
        calls, evaluation = build_evaluation_set(
            loop_id, targets, self._other_calls(targets, params), params.max_calls, snapshot
        )
        if dry_run:
            return self._estimate(calls, evaluation, params, snapshot, options, diagnose)

        suggestion: FixSuggestion | None = None
        usage: UsageReport | None = None
        if diagnose is not None:
            outcome = await self._findings.diagnose(agent_id, **diagnose, judge_model=judge_model)
            finding = self._findings.get(outcome.finding["id"])
            diagnosis, suggestion, usage = outcome.diagnosis, outcome.fix, outcome.usage
            targets = self._finding_targets(finding)
            calls, evaluation = build_evaluation_set(
                loop_id, targets, self._other_calls(targets, params), params.max_calls, snapshot
            )
        else:
            diagnosis = _finding_diagnosis(finding)

        _agent, graph, version = self._versions.load(agent_id)
        failed = self._target_metrics(targets)
        selection = self._guidelines.select(
            agent_id,
            metric_keys=[m.key for m in failed],
            anchors=finding_anchors(finding),
        )
        revision = self._guidelines.current_revision(agent_id, graph)
        first = targets[0].call
        values = variable_values(first.get("dynamic_variables"))
        loop = self._loops.create(
            loop_id,
            agent_id,
            finding["id"],
            status=FixLoopStatus.QUEUED.value,
            params=params.model_dump(mode="json"),
            base_version_id=version["id"],
            metrics_snapshot=snapshot.model_dump(mode="json"),
            cache_enabled=not options.no_cache,
            evaluation_set=evaluation.model_dump(mode="json"),
            diagnosis={
                "diagnosis": diagnosis.model_dump(mode="json"),
                "fix": suggestion.model_dump(mode="json") if suggestion else None,
            },
            usage=usage.model_dump(mode="json") if usage else None,
        )
        self._coordinator.start_fix_loop(loop_id)
        self._publish(loop)
        return FixLoopJob(
            loop_id=loop_id,
            agent_id=agent_id,
            finding_id=finding["id"],
            guidelines=selection,
            input=LoopInput(
                loop_id=loop_id,
                base_graph=graph,
                base_version_id=version["id"],
                diagnosis=diagnosis,
                suggestion=suggestion,
                failed_metrics=failed,
                calls=calls,
                evaluation_set=evaluation,
                params=params,
                replay=ReplayParams(
                    options=options,
                    metrics_snapshot=snapshot,
                    start_speaker=self._agents.get_start_speaker(agent_id),
                ),
                metrics_snapshot=snapshot,
                judge_model=judge_model,
                dynamic_variables=self._variable_context(first["run_id"], values),
                apply_variables=values,
                initial_usage=usage,
                guidelines=selection.text,
                skill_revision_id=revision["id"],
            ),
        )

    def get(self, loop_id: str) -> FixLoopRecord:
        """Get a loop with its finding and attempts; a stale in-flight loop becomes `error`."""
        row = self._loops.get(loop_id)
        if row is None:
            raise NotFoundError(f"Fix loop not found: {loop_id}")
        row = self._detect_orphan(row)
        try:
            finding = self._findings.get(row["finding_id"])
        except NotFoundError:
            finding = None
        return _loop_record(row, self._attempts.list_for_loop(loop_id), finding)

    def list_for_agent(
        self, agent_id: str, statuses: list[str] | None = None
    ) -> list[FixLoopRecord]:
        """List an agent's loops, newest first, without attempts, optionally by status."""
        rows = [self._detect_orphan(r) for r in self._loops.list_for_agent(agent_id)]
        if statuses:
            rows = [r for r in rows if r["status"] in statuses]
        return [_loop_record(r) for r in rows]

    def cancel(self, loop_id: str) -> FixLoopRecord:
        """Ask a queued or running loop to stop; stored as `cancelling` so every process sees it.

        A loop that already finished is returned unchanged."""
        row = self._loops.get(loop_id)
        if row is None:
            raise NotFoundError(f"Fix loop not found: {loop_id}")
        updated = self._loops.update_where(
            loop_id, _STARTABLE, status=FixLoopStatus.CANCELLING.value
        )
        self._coordinator.cancel_fix_loop(loop_id)
        if updated is not None:
            self._publish(updated)
        return self.get(loop_id)

    def save_attempt(self, attempt_id: str, created_by: str | None = None) -> SavedAttempt:
        """Save an attempt's applied changes as the agent's new current version.

        When the agent moved on from the attempt's base version, the changes are
        re-applied to the current version and the attempt is marked as needing a
        recheck; raises PromoteRefusedError with the changes that no longer apply."""
        row = self._attempts.get(attempt_id)
        if row is None:
            raise NotFoundError(f"Fix attempt not found: {attempt_id}")
        loop = self._loops.get(row["fix_loop_id"])
        attempt = _attempt_record(row)
        _agent, _graph, current = self._versions.load(loop["agent_id"])
        rebased = current["id"] != attempt.base_version_id
        _graph, version = self._versions.promote(
            loop["agent_id"],
            attempt.base_version_id,
            [a.change for a in attempt.changes_applied],
            fix_attempt_id=attempt_id,
            created_by=created_by,
        )
        saved = self._attempts.save(
            attempt_id, loop["id"], saved_version_id=version["id"], needs_recheck=rebased
        )
        if attempt.verdict == AttemptVerdict.FIXED:
            try:
                self._findings.advance(loop["finding_id"], FindingStatus.FIXED.value, version["id"])
            except InvalidTransitionError as e:
                _logger.info("Finding %s not marked fixed: %s", loop["finding_id"], e)
        self._publish(self._loops.get(loop["id"]))
        return SavedAttempt(attempt=_attempt_record(saved), version=version, rebased=rebased)

    def _publish(self, loop: dict) -> None:
        self._feed.publish(
            loop["agent_id"],
            {
                "type": EVENT_FIX_LOOP_UPDATED,
                "fix_loop_id": loop["id"],
                "finding_id": loop["finding_id"],
                "status": loop["status"],
                "verdict": loop.get("verdict"),
                "attempts": len(self._attempts.list_for_loop(loop["id"])),
                "max_iterations": (loop.get("params") or {}).get("max_iterations"),
            },
        )

    def _detect_orphan(self, row: dict) -> dict:
        if row["status"] not in _ACTIVE or self._coordinator.is_fix_loop_active(row["id"]):
            return row
        seen = row.get("heartbeat_at") or row.get("created_at")
        if seen and _now() - datetime.fromisoformat(seen).replace(tzinfo=UTC) < STALE_AFTER:
            return row
        updated = self._loops.update_where(
            row["id"],
            _ACTIVE,
            status=FixLoopStatus.ERROR.value,
            error=ORPHAN_ERROR,
            completed_at=_now(),
        )
        if updated is None:
            return self._loops.get(row["id"]) or row
        self._publish(updated)
        return updated

    def _require_finding(self, agent_id: str, finding_id: str) -> dict:
        finding = self._findings.get(finding_id)
        if finding["agent_id"] != agent_id:
            raise NotFoundError(f"Finding not found: {finding_id}")
        return finding

    def _finding_targets(self, finding: dict) -> list[EvaluationCall]:
        grouped: dict[str, tuple[set[str], list[dict]]] = {}
        for evidence in finding.get("evidence") or []:
            if evidence.get("withdrawn_at") or not evidence.get("result_id"):
                continue
            keys, quotes = grouped.setdefault(evidence["result_id"], (set(), []))
            if evidence.get("metric_key"):
                keys.add(evidence["metric_key"])
            quotes.extend(evidence.get("quotes") or [])
        targets = []
        for result_id, (keys, quotes) in grouped.items():
            result = self._runs.get_result(result_id)
            if result is not None and keys:
                targets.append(_target(result, keys, quotes))
        if not targets:
            raise ValueError(f"Finding {finding['id']} has no evidence left to check a fix against")
        return targets

    def _request_targets(self, agent_id: str, diagnose: dict) -> list[EvaluationCall]:
        if diagnose.get("result_id"):
            ref = self._runs.find_run_ref(result_id=diagnose["result_id"])
            result = self._runs.get_result(diagnose["result_id"]) if ref else None
            if result is None or ref[0] != agent_id:
                raise NotFoundError(f"Result not found: {diagnose['result_id']}")
        else:
            metrics = [
                with_identity(m if isinstance(m, MetricResult) else MetricResult.model_validate(m))
                for m in diagnose.get("metric_results") or []
            ]
            transcript = [
                m.model_dump(mode="json") if isinstance(m, Message) else m
                for m in diagnose.get("transcript") or []
            ]
            result = {
                "id": "inline",
                "run_id": None,
                "status": "fail",
                "source_kind": "imported",
                "transcript_json": transcript,
                "metrics_json": [m.model_dump() for m in metrics],
                "dynamic_variables": diagnose.get("dynamic_variables") or {},
            }
        metrics = [MetricResult.model_validate(m) for m in result.get("metrics_json") or []]
        keys = {m.key for m in failed_metrics(metrics)}
        if not keys:
            raise ValueError("No failed metrics to diagnose")
        return [_target(result, keys, [])]

    def _other_calls(self, targets: list[EvaluationCall], params: FixLoopParams) -> list[dict]:
        if not params.include_other_calls:
            return []
        wanted = set(params.result_ids) if params.result_ids is not None else None
        run_ids = list(dict.fromkeys(t.call.get("run_id") for t in targets if t.call.get("run_id")))
        others = []
        for run_id in run_ids:
            run = self._runs.get_with_results(run_id) or {"results": []}
            for result in run["results"]:
                if result["status"] in ("running", "cancelled", "error"):
                    continue
                if wanted is None or result["id"] in wanted:
                    others.append(result)
        return others

    def _target_metrics(self, targets: list[EvaluationCall]) -> list[MetricResult]:
        metrics = []
        for target in targets:
            for raw in target.call.get("metrics_json") or []:
                metric = with_identity(MetricResult.model_validate(raw))
                if metric.key in target.target_keys:
                    metrics.append(metric)
        return metrics

    def _variable_context(
        self, run_id: str | None, values: dict[str, str]
    ) -> DynamicVariableContext | None:
        if not values:
            return None
        run_calls = (
            [variable_values(v) for v in self._runs.list_dynamic_variables(run_id)]
            if run_id
            else []
        )
        return DynamicVariableContext.for_call(values, run_calls or [values])

    def _estimate(
        self,
        calls: list[EvaluationCall],
        evaluation: EvaluationSet,
        params: FixLoopParams,
        snapshot,
        options: RunOptions,
        diagnose: dict | None,
    ) -> FixLoopEstimate:
        per_replay = sum(_replies(c.call) + _rejudgeable_count(c.call, snapshot) for c in calls)
        estimate = per_replay + params.max_iterations * (per_replay + 1)
        if diagnose is not None:
            estimate += 1
        return FixLoopEstimate(
            evaluation_set=evaluation,
            calls=len(calls),
            estimated_llm_calls=estimate,
            cache_enabled=not options.no_cache,
        )


def _finding_diagnosis(finding: dict) -> Diagnosis:
    """Rebuild a diagnosis from a stored finding: its root cause, anchors and quotes."""
    locations = [
        FaultLocation(
            anchor=anchor,
            relevant_text=((stored.get("resolution") or {}).get("text") or ""),
            explanation=finding.get("root_cause") or "",
        )
        for stored, anchor in zip(
            finding.get("anchors") or [], finding_anchors(finding), strict=True
        )
    ]
    quotes: list[EvidenceQuote] = []
    for evidence in finding.get("evidence") or []:
        if evidence.get("withdrawn_at"):
            continue
        for quote in evidence.get("quotes") or []:
            parsed = EvidenceQuote.model_validate(quote)
            if parsed not in quotes:
                quotes.append(parsed)
    return Diagnosis(
        fault_locations=locations,
        root_cause=finding.get("root_cause") or "",
        transcript_evidence=quotes,
    )
