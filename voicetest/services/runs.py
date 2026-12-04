"""Run service: persisted test run management."""

from dataclasses import dataclass
from datetime import datetime
import logging

from voicetest.judges.metric import conversation_for_judge
from voicetest.models.agent import AgentGraph
from voicetest.models.events import JUDGE_INPUT_EVENTS
from voicetest.models.fix_loop import ACTIVE_STATUSES
from voicetest.models.results import Message
from voicetest.models.results import MetricResult
from voicetest.models.results import TestResult
from voicetest.models.test_case import RunOptions
from voicetest.models.test_case import TestCase
from voicetest.rsi.metrics import judged_status
from voicetest.rsi.metrics import metrics_config_hash
from voicetest.services.agents import AgentService
from voicetest.services.replay import Replayer
from voicetest.services.replay import ReplayParams
from voicetest.services.settings import SettingsService
from voicetest.services.testing.execution import TestExecutionService
from voicetest.services.testing.execution import resolve_run_options
from voicetest.services.versions import AgentVersionService
from voicetest.storage.repositories import AgentRepository
from voicetest.storage.repositories import RunRepository
from voicetest.storage.repositories import TestCaseRepository
from voicetest.util.concurrency import run_bounded
from voicetest.web.coordinator import RunCoordinator
from voicetest.web.run_feed import RunFeed


_logger = logging.getLogger(__name__)

PURPOSE_TEST = "test"
PURPOSE_IMPORT = "import"
PURPOSE_LIVE = "live"
PURPOSE_REPLAY = "replay"


@dataclass
class ReplayJob:
    """A replay run and the source results it replays, one pending result each."""

    run_id: str
    agent_id: str
    started_at: datetime | str
    graph: AgentGraph
    sources: list[dict]
    result_ids: list[str]
    params: ReplayParams


class RunService:
    """Manages persisted test runs (CRUD, result tracking)."""

    def __init__(
        self,
        run_repo: RunRepository,
        agent_repo: AgentRepository,
        test_case_repo: TestCaseRepository,
        agent_service: AgentService,
        test_execution_service: TestExecutionService,
        settings_service: SettingsService,
        run_feed: RunFeed,
        version_service: AgentVersionService,
        coordinator: RunCoordinator,
        replayer: Replayer,
    ):
        self._runs = run_repo
        self._agents = agent_repo
        self._tests = test_case_repo
        self._agent_service = agent_service
        self._test_execution = test_execution_service
        self._settings = settings_service
        self._feed = run_feed
        self._versions = version_service
        self._coordinator = coordinator
        self._replayer = replayer

    def _publish(self, *, run_id: str | None = None, result_id: str | None = None) -> None:
        if not self._feed.watched:
            return
        ref = self._runs.find_run_ref(run_id=run_id, result_id=result_id)
        if ref:
            self._feed.publish(ref[0], {"type": "run_updated", "run_id": ref[1]})

    def create_run(
        self,
        agent_id: str,
        *,
        purpose: str | None = None,
        agent_version_id: str | None = None,
    ) -> dict:
        """Create a new run, recording why it ran, the agent version and the metrics in force."""
        run = self._runs.create(
            agent_id,
            agent_version_id=agent_version_id,
            metrics_config_hash=metrics_config_hash(
                self._agent_service.get_metrics_config(agent_id)
            ),
            purpose=purpose,
        )
        self._feed.publish(agent_id, {"type": "run_updated", "run_id": run["id"]})
        return run

    def set_agent_version(self, run_id: str, agent_version_id: str | None) -> None:
        """Record the agent version a run's graph was loaded from."""
        self._runs.set_agent_version(run_id, agent_version_id)

    def list_runs(
        self, agent_id: str, limit: int = 50, offset: int = 0, include_fix_runs: bool = False
    ) -> list[dict]:
        """List runs for an agent with result summary counts, newest first.

        Fix-loop baseline and attempt runs are left out unless include_fix_runs."""
        return self._runs.list_for_agent_with_summary(
            agent_id, limit, offset=offset, include_fix_runs=include_fix_runs
        )

    def count_runs(self, agent_id: str, include_fix_runs: bool = False) -> int:
        """Count an agent's runs, leaving out fix-loop runs unless include_fix_runs."""
        return self._runs.count_for_agent(agent_id, include_fix_runs=include_fix_runs)

    def get_run(self, run_id: str) -> dict | None:
        """Get a run with all results, enriched with dynamic variables."""
        run = self._runs.get_with_results(run_id)
        if not run:
            return None

        tc_ids = {r.get("test_case_id") for r in run["results"] if r.get("test_case_id")}
        if tc_ids:
            agent_id = run["agent_id"]
            agent = self._agents.get(agent_id)
            tests_paths = agent.get("tests_paths") if agent else None
            all_tests = self._tests.list_for_agent_with_linked(agent_id, tests_paths)
            dv_map = {}
            for tc in all_tests:
                if tc["id"] in tc_ids and tc.get("dynamic_variables"):
                    dv_map[tc["id"]] = tc["dynamic_variables"]
            for r in run["results"]:
                dv = dv_map.get(r.get("test_case_id"))
                if dv and not r.get("dynamic_variables"):
                    r["dynamic_variables"] = dv

        return run

    def add_result(
        self,
        run_id: str,
        result,
        *,
        test_case_id: str | None = None,
        call_id: str | None = None,
    ) -> str:
        """Add a completed result to a run.

        Pass `test_case_id` for test runs, `call_id` for live calls, or neither
        for imported transcripts. Returns the new result id."""
        result_id = self._runs.add_result(
            run_id, result, test_case_id=test_case_id, call_id=call_id
        )
        self._publish(run_id=run_id)
        return result_id

    def run_in_use(self, run_id: str) -> bool:
        """Whether deleting this run would pull runs out from under an active run or fix loop."""
        if any(self._coordinator.is_active(rid) for rid in self._runs.with_fix_runs(run_id)):
            return True
        return self._runs.has_active_fix_loop(run_id, [s.value for s in ACTIVE_STATUSES])

    def delete_run(self, run_id: str) -> None:
        """Delete a run and all its results."""
        ref = self._runs.find_run_ref(run_id=run_id) if self._feed.watched else None
        self._runs.delete(run_id)
        if ref:
            self._feed.publish(ref[0], {"type": "run_deleted", "run_id": run_id})

    def create_pending_result(self, run_id: str, test_case_id: str, test_name: str) -> str:
        """Create a pending result placeholder for a test."""
        result_id = self._runs.create_pending_result(run_id, test_case_id, test_name)
        self._publish(run_id=run_id)
        return result_id

    def complete_result(self, result_id: str, result) -> None:
        """Mark a result as complete with test data."""
        self._runs.complete_result(result_id, result)
        self._publish(result_id=result_id)

    def mark_result_error(self, result_id: str, error: str) -> None:
        """Mark a result as errored."""
        self._runs.mark_result_error(result_id, error)
        self._publish(result_id=result_id)

    def mark_result_cancelled(self, result_id: str) -> None:
        """Mark a result as cancelled."""
        self._runs.mark_result_cancelled(result_id)
        self._publish(result_id=result_id)

    def complete(self, run_id: str) -> None:
        """Mark a run as completed."""
        self._runs.complete(run_id)
        self._publish(run_id=run_id)

    def update_transcript(self, result_id: str, transcript) -> None:
        """Update a result's transcript."""
        self._runs.update_transcript(result_id, transcript)

    def result_to_dict(self, db_result) -> dict:
        """Render an ORM Result row as a plain dict (transport-shaped)."""
        return self._runs._result_to_dict(db_result)

    def update_audio_eval(self, result_id: str, transformed, audio_metrics) -> None:
        """Update a result with audio eval data."""
        self._runs.update_audio_eval(result_id, transformed, audio_metrics)
        self._publish(result_id=result_id)

    async def save_call_as_run(self, call: dict, test_case: TestCase | None = None) -> str | None:
        """Convert a completed call into a Run with a single Result.

        Judges the test case's metrics (when known) plus the agent's global
        metrics against the transcript. The test case is taken from the argument
        when the caller already holds it (the CLI's file-loaded test), else
        resolved from the call's test_id in the database. Returns the new run_id,
        or None if the call has no transcript."""
        transcript_data = call.get("transcript_json") or []
        if not transcript_data:
            return None

        agent_id = call["agent_id"]
        call_id = call["id"]

        # A call can be ended (and saved) by both the caller-done watcher and an
        # explicit end request; save once and return the existing run either time.
        existing_run_id = self._runs.find_run_id_by_call_id(call_id)
        if existing_run_id is not None:
            return existing_run_id

        transcript = [Message(**m) for m in transcript_data]

        duration_ms = None
        if call.get("started_at") and call.get("ended_at"):
            started = datetime.fromisoformat(call["started_at"])
            ended = datetime.fromisoformat(call["ended_at"])
            duration_ms = int((ended - started).total_seconds() * 1000)

        turn_count = len(transcript) // 2

        metrics_config = self._agent_service.get_metrics_config(agent_id)
        threshold = metrics_config.threshold if metrics_config else 0.7

        if test_case is None:
            test_id = call.get("test_id")
            if test_id:
                record = self._tests.get(test_id)
                if record:
                    test_case = self._tests.to_model(record)

        # The observer put heard-on-the-wire text alongside the intended content,
        # so audio metrics judge the same criteria against what was actually heard
        # (no TTS/STT round-trip needed for a live call).
        metric_results: list[MetricResult] = []
        audio_metric_results: list[MetricResult] = []
        has_heard = any(m.audio().heard for m in transcript)
        judge_input = self._settings.get_settings().run.judge_input
        conversation = conversation_for_judge(transcript, judge_input)
        evaluation_failed = False
        try:
            if test_case and test_case.metrics:
                metric_results.extend(
                    await self._test_execution.evaluate_metrics(
                        conversation, test_case.metrics, threshold=threshold
                    )
                )
                if has_heard:
                    audio_metric_results = await self._test_execution.evaluate_metrics(
                        conversation_for_judge(transcript, judge_input, use_heard=True),
                        test_case.metrics,
                        threshold=threshold,
                        use_heard=True,
                    )
            if metrics_config and metrics_config.global_metrics:
                metric_results.extend(
                    await self._test_execution.evaluate_global_metrics(conversation, metrics_config)
                )
        except Exception:
            evaluation_failed = True
            _logger.exception("Failed to evaluate metrics for call %s", call_id)

        if evaluation_failed:
            # Metrics were configured but could not be judged (e.g. the judge LLM
            # failed); the outcome is unknown, not a pass.
            status = "error"
        else:
            # A call with no metrics to evaluate has nothing to fail, so it is a
            # pass, matching how replayed and imported (passive-capture) runs are
            # recorded. Audio metrics judge what the caller actually heard, so a
            # failure there fails the call.
            judged = metric_results + audio_metric_results
            status = "pass" if all(r.passed for r in judged) else "fail"

        test_result = TestResult(
            test_name=test_case.name if test_case else "Live Call",
            status=status,
            source_kind="live",
            transcript=transcript,
            metric_results=metric_results,
            audio_metric_results=audio_metric_results,
            turn_count=turn_count,
            duration_ms=duration_ms or 0,
            end_reason="user_ended",
            judge_input=judge_input,
            events=conversation if judge_input == JUDGE_INPUT_EVENTS else [],
        )

        run = self.create_run(
            agent_id, purpose=PURPOSE_LIVE, agent_version_id=call.get("agent_version_id")
        )
        self.add_result(run["id"], test_result, call_id=call_id)
        self.complete(run["id"])
        return run["id"]

    def add_result_from_call(self, run_id: str, call_id: str, test_result) -> str:
        """Back-compat alias — prefer add_result(run_id, result, call_id=...)."""
        return self.add_result(run_id, test_result, call_id=call_id)

    def import_calls(
        self,
        agent_id: str,
        results: list[TestResult],
        metrics: dict[str, list[MetricResult]] | None = None,
    ) -> dict:
        """Persist a batch of imported call transcripts as a single Run.

        Creates one Run with N Results — each Result holds one call's transcript
        with no test_case_id/call_id linkage. `metrics` holds externally judged
        metric results keyed by call ID; a call with metrics is `pass` or `fail`,
        one without stays `imported`. The Run is marked complete immediately since
        imports are historical, not running.

        Returns the created Run record."""
        metrics = metrics or {}
        unknown = set(metrics) - {r.call_ref for r in results if r.call_ref}
        if unknown:
            raise ValueError(f"Metrics given for unknown call IDs: {sorted(unknown)}")
        results = [
            r.model_copy(
                update={
                    "metric_results": metrics[r.call_ref],
                    "status": judged_status(metrics[r.call_ref]),
                }
            )
            if r.call_ref in metrics and metrics[r.call_ref]
            else r
            for r in results
        ]
        try:
            _agent, _graph, version = self._versions.load(agent_id)
        except FileNotFoundError:
            version = None
        run = self.create_run(
            agent_id,
            purpose=PURPOSE_IMPORT,
            agent_version_id=version["id"] if version else None,
        )
        for result in results:
            self.add_result(run["id"], result)
        self.complete(run["id"])
        return self.get_run(run["id"])

    def set_result_metrics(self, result_id: str, metrics: list[MetricResult]) -> dict:
        """Store externally judged metric results on a result, replacing its metrics.

        The result becomes `pass` or `fail` from the metrics, or `imported` when
        given none and it was imported."""
        result = self._runs.get_result(result_id)
        if result is None:
            raise ValueError(f"Result not found: {result_id}")
        if metrics:
            status = judged_status(metrics)
        elif result.get("source_kind") == "imported":
            status = "imported"
        else:
            status = result["status"]
        updated = self._runs.set_metrics(result_id, metrics, status)
        self._publish(result_id=result_id)
        return updated

    def start_replay(self, source_run_id: str, options: RunOptions | None = None) -> ReplayJob:
        """Create a replay run for a source run and register it as active.

        The new run has one pending result per source result; `execute_replay`
        fills them in. Raises ValueError when the source is missing or empty."""
        source = self.get_run(source_run_id)
        if not source:
            raise ValueError(f"Source run not found: {source_run_id}")
        if not source["results"]:
            raise ValueError(f"Source run has no results to replay: {source_run_id}")

        agent_id = source["agent_id"]
        _agent, graph, version = self._versions.load(agent_id)
        options = resolve_run_options(options, self._settings).model_copy(
            update={"audio_eval": False}
        )
        run = self.create_run(agent_id, purpose=PURPOSE_REPLAY, agent_version_id=version["id"])
        result_ids = [
            self._runs.create_pending_result(
                run["id"],
                source_result.get("test_case_id"),
                f"Replay of {source_result.get('test_name') or 'call'}",
            )
            for source_result in source["results"]
        ]
        self._coordinator.start(run["id"])
        return ReplayJob(
            run_id=run["id"],
            agent_id=agent_id,
            started_at=run["started_at"],
            graph=graph,
            sources=source["results"],
            result_ids=result_ids,
            params=ReplayParams(
                options=options,
                metrics_snapshot=self._agent_service.get_metrics_config(agent_id),
                start_speaker=self._agent_service.get_start_speaker(agent_id),
            ),
        )

    async def execute_replay(self, job: ReplayJob) -> None:
        """Replay and judge every source result of a job, broadcasting progress.

        Each call's failure becomes an error result; the run is always completed and
        unregistered, even if the job itself fails."""
        try:

            async def run_one(index: int) -> None:
                await self._replay_one(job, index)

            async for _ in run_bounded(
                list(range(len(job.sources))), run_one, job.params.options.concurrency
            ):
                pass
        finally:
            self.complete(job.run_id)
            try:
                await self._coordinator.broadcast(job.run_id, {"type": "run_completed"})
            finally:
                self._coordinator.end(job.run_id)

    async def _replay_one(self, job: ReplayJob, index: int) -> None:
        source = job.sources[index]
        result_id = job.result_ids[index]
        if self._coordinator.is_run_cancelled(job.run_id) or self._coordinator.is_test_cancelled(
            job.run_id, result_id
        ):
            self.mark_result_cancelled(result_id)
            await self._coordinator.broadcast(
                job.run_id, {"type": "test_cancelled", "result_id": result_id}
            )
            return
        await self._coordinator.broadcast(
            job.run_id,
            {
                "type": "test_started",
                "result_id": result_id,
                "test_case_id": source.get("test_case_id"),
                "test_name": f"Replay of {source.get('test_name') or 'call'}",
            },
        )

        async def on_turn(transcript: list[Message]) -> None:
            self.update_transcript(result_id, transcript)
            await self._coordinator.broadcast(
                job.run_id,
                {
                    "type": "transcript_update",
                    "result_id": result_id,
                    "transcript": [m.model_dump(mode="json") for m in transcript],
                },
            )

        outcome = await self._replayer.replay_call(job.graph, source, job.params, on_turn=on_turn)
        self.complete_result(result_id, outcome.result)
        if outcome.error is not None:
            event = {"type": "test_error", "result_id": result_id, "error": outcome.error}
        else:
            event = {
                "type": "test_completed",
                "result_id": result_id,
                "status": outcome.result.status,
            }
        await self._coordinator.broadcast(job.run_id, event)

    async def replay_run(self, source_run_id: str, options: RunOptions | None = None) -> dict:
        """Replay a source run against the agent's current version and wait for it.

        Each recorded call's user turns are sent to the agent with the call's dynamic
        variables, and the replay is judged with the call's re-judgeable metrics.
        Returns the new run with its results."""
        job = self.start_replay(source_run_id, options)
        await self.execute_replay(job)
        return self.get_run(job.run_id)
