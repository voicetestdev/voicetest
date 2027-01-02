from collections.abc import Callable
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from datetime import timedelta
import logging
from typing import Any
from typing import cast
from uuid import uuid4

from voicetest.exceptions import InvalidTransitionError
from voicetest.exceptions import NotFoundError
from voicetest.llm.usage import UsageReport
from voicetest.models.agent import AgentGraph
from voicetest.models.agent import MetricsConfig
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
from voicetest.models.test_case import StartSpeaker
from voicetest.rsi.formatting import DynamicVariableContext
from voicetest.rsi.formatting import variable_values
from voicetest.rsi.loop import EvaluationCall
from voicetest.rsi.loop import LoopInput
from voicetest.rsi.loop import build_evaluation_set
from voicetest.rsi.loop import check_targets_rejudgeable
from voicetest.rsi.loop import reply_turn
from voicetest.rsi.loop import target_metrics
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
from voicetest.storage.records import FixAttemptRow
from voicetest.storage.records import FixLoopRow
from voicetest.storage.records import JsonObject
from voicetest.storage.records import ResultRow
from voicetest.storage.records import RunWithResultsRow
from voicetest.storage.repositories import FixAttemptRepository
from voicetest.storage.repositories import FixLoopRepository
from voicetest.storage.repositories import RunRepository
from voicetest.web.coordinator import RunCoordinator
from voicetest.web.feeds import RunFeed


_logger = logging.getLogger(__name__)

STALE_AFTER = timedelta(minutes=10)
ORPHAN_ERROR = "Fix loop orphaned - backend stopped"
EVENT_FIX_LOOP_UPDATED = "fix_loop_updated"

_ACTIVE = [s.value for s in ACTIVE_STATUSES]
_STARTABLE = [FixLoopStatus.QUEUED.value, FixLoopStatus.RUNNING.value]


def loop_params(settings_service: SettingsService, **overrides: Any) -> FixLoopParams:
    diagnosis = settings_service.get_settings().diagnosis
    values: dict[str, Any] = {
        "score_tolerance": diagnosis.score_tolerance,
        "max_calls": diagnosis.max_calls,
        **{k: v for k, v in overrides.items() if v is not None},
    }
    return FixLoopParams(**values)


def loop_input(
    loop_id: str,
    graph: AgentGraph,
    calls: list[EvaluationCall],
    evaluation_set: EvaluationSet,
    diagnosis: Diagnosis,
    *,
    params: FixLoopParams,
    options: RunOptions,
    suggestion: FixSuggestion | None = None,
    base_version_id: str | None = None,
    metrics: MetricsConfig | None = None,
    start_speaker: StartSpeaker | None = None,
    judge_model: str | None = None,
    dynamic_variables: DynamicVariableContext | None = None,
    initial_usage: UsageReport | None = None,
    guidelines: str | None = None,
    skill_revision_id: str | None = None,
) -> LoopInput:
    targets = [c for c in calls if c.target_keys]
    return LoopInput(
        loop_id=loop_id,
        base_graph=graph,
        base_version_id=base_version_id,
        diagnosis=diagnosis,
        suggestion=suggestion,
        failed_metrics=target_metrics(targets),
        calls=calls,
        evaluation_set=evaluation_set,
        params=params,
        replay=ReplayParams(options=options, metrics_snapshot=metrics, start_speaker=start_speaker),
        metrics_snapshot=metrics,
        judge_model=judge_model,
        dynamic_variables=dynamic_variables,
        apply_variables=variable_values(targets[0].call.get("dynamic_variables")),
        initial_usage=initial_usage,
        guidelines=guidelines,
        skill_revision_id=skill_revision_id,
    )


@dataclass
class FixLoopJob:
    loop_id: str
    agent_id: str
    finding_id: str
    input: LoopInput
    guidelines: GuidelineSelection | None = None


def _now() -> datetime:
    return datetime.now(UTC)


def _replies(call: Mapping[str, Any]) -> int:
    transcript: list[JsonObject] = call.get("transcript_json") or []
    return sum(1 for m in transcript if m.get("role") == "assistant")


def _rejudgeable_count(call: Mapping[str, Any], snapshot: MetricsConfig | None) -> int:
    rows: list[JsonObject] = call.get("metrics_json") or []
    metrics = [MetricResult.model_validate(m) for m in rows]
    return sum(1 for m in metrics if is_rejudgeable(m, snapshot))


def _target(
    result: ResultRow | JsonObject, keys: set[str], quotes: list[JsonObject]
) -> EvaluationCall:
    transcript: list[JsonObject] = result.get("transcript_json") or []
    turns = [
        reply_turn(transcript, q["turn_index"]) for q in quotes if q.get("turn_index") is not None
    ]
    judged = {key: max(turns) for key in keys} if turns else {}
    return EvaluationCall(
        call=cast(JsonObject, result), target_keys=frozenset(keys), judged_turns=judged
    )


def _loop_record(
    row: FixLoopRow,
    attempts: list[FixAttemptRow] | None = None,
    finding: JsonObject | None = None,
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


def _attempt_record(row: FixAttemptRow) -> FixAttemptRecord:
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
    def __init__(
        self,
        loop: FixLoopRow,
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
        self._open_runs: dict[str | None, list[str]] = {}
        self._attempt_ids: set[str] = set()
        self._on_new_attempt = on_new_attempt

    def publish(self) -> None:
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
    ) -> str:
        version = self._versions.create_candidate(
            self._agent_id, base_version_id, graph, fix_attempt_id=attempt_id
        )
        return version["id"]

    def start_run(
        self, purpose: str, version_id: str | None, calls: Sequence[Mapping[str, Any]]
    ) -> str:
        run = self._runs.create_run(self._agent_id, purpose=purpose, agent_version_id=version_id)
        self._coordinator.start(run["id"])
        self._open_runs[run["id"]] = [
            self._runs.create_pending_result(
                run["id"],
                call.get("test_case_id"),
                f"Replay of {call.get('test_name') or 'call'}",
            )
            for call in calls
        ]
        return run["id"]

    def record_outcome(self, run_id: str, index: int, outcome: Any) -> str:
        result_id = self._open_runs[run_id][index]
        self._runs.complete_result(result_id, outcome.result)
        return result_id

    def finish_run(self, run_id: str) -> None:
        self._open_runs.pop(run_id, None)
        try:
            self._runs.complete(run_id)
        finally:
            self._coordinator.end(run_id)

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
        diagnose: dict[str, Any] | None = None,
        params: FixLoopParams | None = None,
        options: RunOptions | None = None,
        judge_model: str | None = None,
        dry_run: bool = False,
    ) -> "FixLoopJob | FixLoopEstimate":
        if (finding_id is None) == (diagnose is None):
            raise ValueError("Give either finding_id or a diagnose request")
        params = params or loop_params(self._settings)
        options = resolve_run_options(options, self._settings).model_copy(
            update={"audio_eval": False}
        )
        snapshot = self._agents.get_metrics_config(agent_id)

        if finding_id is not None:
            finding: JsonObject = self._require_finding(agent_id, finding_id)
            targets = self._finding_targets(finding)
        else:
            targets = self._request_targets(agent_id, cast(dict[str, Any], diagnose))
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
            diagnosis = _finding_diagnosis(finding)  # pyright: ignore[reportPossiblyUnboundVariable]

        _agent, graph, version = self._versions.load(agent_id)
        failed = target_metrics(targets)
        selection = self._guidelines.select(
            agent_id,
            metric_keys=cast(list[str], [m.key for m in failed]),
            anchors=finding_anchors(finding),  # pyright: ignore[reportPossiblyUnboundVariable]
        )
        revision = self._guidelines.current_revision(agent_id, graph)
        first = targets[0].call
        values = variable_values(first.get("dynamic_variables"))
        loop = self._loops.create(
            loop_id,
            agent_id,
            finding["id"],  # pyright: ignore[reportPossiblyUnboundVariable, reportUnknownArgumentType]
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
            finding_id=finding["id"],  # pyright: ignore[reportPossiblyUnboundVariable, reportUnknownArgumentType]
            guidelines=selection,
            input=loop_input(
                loop_id,
                graph,
                calls,
                evaluation,
                diagnosis,
                params=params,
                options=options,
                suggestion=suggestion,
                base_version_id=version["id"],
                metrics=snapshot,
                start_speaker=self._agents.get_start_speaker(agent_id),
                judge_model=judge_model,
                dynamic_variables=self._variable_context(first["run_id"], values),
                initial_usage=usage,
                guidelines=selection.text,
                skill_revision_id=revision["id"],
            ),
        )

    def get(self, loop_id: str) -> FixLoopRecord:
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
        rows = [self._detect_orphan(r) for r in self._loops.list_for_agent(agent_id)]
        if statuses:
            rows = [r for r in rows if r["status"] in statuses]
        return [_loop_record(r) for r in rows]

    def cancel(self, loop_id: str) -> FixLoopRecord:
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
        row = self._attempts.get(attempt_id)
        if row is None:
            raise NotFoundError(f"Fix attempt not found: {attempt_id}")
        loop = cast(FixLoopRow, self._loops.get(row["fix_loop_id"]))
        attempt = _attempt_record(row)
        _agent, _graph, current = self._versions.load(loop["agent_id"])
        rebased = current["id"] != attempt.base_version_id
        _graph, version = self._versions.promote(
            loop["agent_id"],
            cast(str, attempt.base_version_id),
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
        self._publish(cast(FixLoopRow, self._loops.get(loop["id"])))
        return SavedAttempt(
            attempt=_attempt_record(saved), version=cast(JsonObject, version), rebased=rebased
        )

    def _publish(self, loop: FixLoopRow) -> None:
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

    def _detect_orphan(self, row: FixLoopRow) -> FixLoopRow:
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

    def _require_finding(self, agent_id: str, finding_id: str) -> JsonObject:
        finding = self._findings.get(finding_id)
        if finding["agent_id"] != agent_id:
            raise NotFoundError(f"Finding not found: {finding_id}")
        return finding

    def _finding_targets(self, finding: Mapping[str, Any]) -> list[EvaluationCall]:
        grouped: dict[str, tuple[set[str], list[JsonObject]]] = {}
        evidence_rows: list[JsonObject] = finding.get("evidence") or []
        for evidence in evidence_rows:
            if evidence.get("withdrawn_at") or not evidence.get("result_id"):
                continue
            keys, quotes = grouped.setdefault(evidence["result_id"], (set(), []))
            if evidence.get("metric_key"):
                keys.add(evidence["metric_key"])
            quotes.extend(evidence.get("quotes") or [])
        targets: list[EvaluationCall] = []
        for result_id, (keys, quotes) in grouped.items():
            result = self._runs.get_result(result_id)
            if result is not None and keys:
                targets.append(_target(result, keys, quotes))
        if not targets:
            raise ValueError(f"Finding {finding['id']} has no evidence left to check a fix against")
        return targets

    def _request_targets(self, agent_id: str, diagnose: Mapping[str, Any]) -> list[EvaluationCall]:
        result: ResultRow | JsonObject | None
        if diagnose.get("result_id"):
            ref = self._runs.find_run_ref(result_id=diagnose["result_id"])
            result = self._runs.get_result(diagnose["result_id"]) if ref else None
            if result is None or cast(tuple[str, str], ref)[0] != agent_id:
                raise NotFoundError(f"Result not found: {diagnose['result_id']}")
        else:
            given_metrics: list[MetricResult | JsonObject] = diagnose.get("metric_results") or []
            metrics = [
                with_identity(m if isinstance(m, MetricResult) else MetricResult.model_validate(m))
                for m in given_metrics
            ]
            given_transcript: list[Message | JsonObject] = diagnose.get("transcript") or []
            transcript = [
                m.model_dump(mode="json") if isinstance(m, Message) else m for m in given_transcript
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
        metric_rows: list[JsonObject] = result.get("metrics_json") or []
        metrics = [MetricResult.model_validate(m) for m in metric_rows]
        keys = cast(set[str], {m.key for m in failed_metrics(metrics)})
        if not keys:
            raise ValueError("No failed metrics to diagnose")
        return [_target(result, keys, [])]

    def _other_calls(self, targets: list[EvaluationCall], params: FixLoopParams) -> list[ResultRow]:
        if not params.include_other_calls:
            return []
        wanted = set(params.result_ids) if params.result_ids is not None else None
        run_ids = cast(
            list[str],
            list(dict.fromkeys(t.call.get("run_id") for t in targets if t.call.get("run_id"))),
        )
        others: list[ResultRow] = []
        for run_id in run_ids:
            run: RunWithResultsRow | dict[str, list[ResultRow]] = self._runs.get_with_results(
                run_id
            ) or {"results": []}
            for result in run["results"]:
                if result["status"] in ("running", "cancelled", "error"):
                    continue
                if wanted is None or result["id"] in wanted:
                    others.append(result)
        return others

    def _variable_context(
        self, run_id: str | None, values: dict[str, str]
    ) -> DynamicVariableContext | None:
        if not values:
            return None
        run_calls: list[Mapping[str, Any]] = (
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
        snapshot: MetricsConfig | None,
        options: RunOptions,
        diagnose: Mapping[str, Any] | None,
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


def _finding_diagnosis(finding: Mapping[str, Any]) -> Diagnosis:
    stored_anchors: list[JsonObject] = finding.get("anchors") or []
    locations = [
        FaultLocation(
            anchor=anchor,
            relevant_text=(cast(JsonObject, stored.get("resolution") or {}).get("text") or ""),
            explanation=finding.get("root_cause") or "",
        )
        for stored, anchor in zip(stored_anchors, finding_anchors(finding), strict=True)
    ]
    quotes: list[EvidenceQuote] = []
    evidence_rows: list[JsonObject] = finding.get("evidence") or []
    for evidence in evidence_rows:
        if evidence.get("withdrawn_at"):
            continue
        evidence_quotes: list[JsonObject] = evidence.get("quotes") or []
        for quote in evidence_quotes:
            parsed = EvidenceQuote.model_validate(quote)
            if parsed not in quotes:
                quotes.append(parsed)
    return Diagnosis(
        fault_locations=locations,
        root_cause=finding.get("root_cause") or "",
        transcript_evidence=quotes,
    )
