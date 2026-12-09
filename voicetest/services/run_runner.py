"""Background test-run orchestrator.

Owns the per-test loop that drives `TestExecutionService` and broadcasts
lifecycle events through `RunCoordinator`. Lives behind the container so
`rest.py` only has to schedule `RunRunner.execute(job)` on a background
task.
"""

import asyncio
from collections.abc import Awaitable
from collections.abc import Callable
from dataclasses import dataclass

from voicetest.exceptions import QuotaExhaustedError
from voicetest.models.agent import AgentGraph
from voicetest.models.agent import MetricsConfig
from voicetest.models.results import Message
from voicetest.models.results import TestResult
from voicetest.models.test_case import RunOptions
from voicetest.services.agents import AgentService
from voicetest.services.runs import RunService
from voicetest.services.testing.cases import TestCaseService
from voicetest.services.testing.execution import TestExecutionService
from voicetest.services.versions import AgentVersionService
from voicetest.storage.records import TestCaseRow
from voicetest.util.concurrency import run_bounded
from voicetest.util.retry import RetryError
from voicetest.web.coordinator import RunCoordinator


@dataclass(frozen=True)
class RunItem:
    test_record: TestCaseRow
    result_id: str
    repeat_index: int | None = None


@dataclass
class RunJob:
    """Job data for executing a test run."""

    run_id: str
    agent_id: str
    items: list[RunItem]
    options: RunOptions

    @classmethod
    def create(
        cls,
        runs: RunService,
        run_id: str,
        agent_id: str,
        test_records: list[TestCaseRow],
        options: RunOptions,
    ) -> "RunJob":
        repeats = range(1, options.repeat + 1) if options.repeat > 1 else [None]
        items = [
            RunItem(
                test_record=record,
                result_id=runs.create_pending_result(
                    run_id, record["id"], record["name"], repeat_index
                ),
                repeat_index=repeat_index,
            )
            for repeat_index in repeats
            for record in test_records
        ]
        return cls(run_id=run_id, agent_id=agent_id, items=items, options=options)


class RunRunner:
    """Drives a `RunJob` through `TestExecutionService` and broadcasts progress."""

    def __init__(
        self,
        agent_service: AgentService,
        test_case_service: TestCaseService,
        run_service: RunService,
        test_execution_service: TestExecutionService,
        coordinator: RunCoordinator,
        version_service: AgentVersionService,
    ):
        self._agents = agent_service
        self._tests = test_case_service
        self._runs = run_service
        self._exec = test_execution_service
        self._coordinator = coordinator
        self._versions = version_service

    async def execute(self, job: RunJob) -> None:
        """Execute the tests in `job`. Caller has already called `coordinator.start(run_id)`."""
        try:
            _agent, graph, version = self._versions.load(job.agent_id)
        except (FileNotFoundError, ValueError) as e:
            await self._fail_run(job, f"Could not load agent: {e}")
            return
        self._runs.set_agent_version(job.run_id, version["id"])

        metrics_config = self._agents.get_metrics_config(job.agent_id)
        options = job.options.model_copy(
            update={
                "start_speaker": job.options.start_speaker
                or self._agents.get_start_speaker(job.agent_id)
            }
        )
        quota_exhausted = asyncio.Event()

        async def run_one(item: RunItem) -> None:
            await self._run_one(job, item, graph, options, metrics_config, quota_exhausted)

        try:
            async for _ in run_bounded(job.items, run_one, job.options.concurrency):
                pass

            self._runs.complete(job.run_id)
            await self._coordinator.broadcast(job.run_id, {"type": "run_completed"})
        finally:
            # `broadcast()` awaits each subscriber's `send_text` under the
            # per-channel lock before returning, so by the time we reach here
            # every attached client has received `run_completed`. `end()` only
            # drops in-memory channel state — it doesn't close sockets or
            # affect in-flight TCP — so no flush window is needed. A late-
            # connecting WS hits the endpoint's early-exit path (sees
            # `completed_at` in the DB + inactive coordinator, sends
            # `run_completed`, closes).
            self._coordinator.end(job.run_id)

    async def _fail_run(self, job: RunJob, message: str) -> None:
        try:
            for item in job.items:
                self._runs.mark_result_error(item.result_id, message)
                await self._coordinator.broadcast(
                    job.run_id,
                    {"type": "test_error", "result_id": item.result_id, "error": message},
                )
            self._runs.complete(job.run_id)
            await self._coordinator.broadcast(job.run_id, {"type": "run_completed"})
        finally:
            self._coordinator.end(job.run_id)

    async def _run_one(
        self,
        job: RunJob,
        item: RunItem,
        graph: AgentGraph,
        options: RunOptions,
        metrics_config: MetricsConfig | None,
        quota_exhausted: asyncio.Event,
    ) -> None:
        test_record = item.test_record
        result_id = item.result_id

        if (
            quota_exhausted.is_set()
            or self._coordinator.is_run_cancelled(job.run_id)
            or self._coordinator.is_test_cancelled(job.run_id, result_id)
        ):
            self._runs.mark_result_cancelled(result_id)
            await self._coordinator.broadcast(
                job.run_id,
                {"type": "test_cancelled", "result_id": result_id},
            )
            return

        test_case = self._tests.to_model(test_record)

        await self._coordinator.broadcast(
            job.run_id,
            {
                "type": "test_started",
                "result_id": result_id,
                "test_case_id": test_record["id"],
                "test_name": test_case.name,
                "repeat_index": item.repeat_index,
            },
        )

        last_transcript: list[Message] = []
        try:
            result = await self._exec.run_test(
                graph,
                test_case,
                options=options,
                metrics_config=metrics_config,
                on_turn=self._make_on_turn(job.run_id, result_id, last_transcript),
                on_token=self._make_on_token(job.run_id, result_id)
                if job.options.streaming
                else None,
                on_error=self._make_on_error(job.run_id, result_id),
            )
            self._runs.complete_result(result_id, result)
            await self._coordinator.broadcast(
                job.run_id,
                {
                    "type": "test_completed",
                    "result_id": result_id,
                    "status": result.status,
                },
            )
        except asyncio.CancelledError:
            cancelled_result = TestResult(
                test_name=test_case.name,
                status="error",
                transcript=last_transcript,
                error_message="Cancelled by user",
            )
            self._runs.complete_result(result_id, cancelled_result)
            await self._coordinator.broadcast(
                job.run_id,
                {"type": "test_cancelled", "result_id": result_id},
            )
        except QuotaExhaustedError as e:
            # Quota won't reset for hours: stop starting queued tests; in-flight ones record theirs.
            quota_exhausted.set()
            error_result = TestResult(
                test_name=test_case.name,
                status="error",
                transcript=last_transcript,
                error_message=str(e),
            )
            self._runs.complete_result(result_id, error_result)
            await self._coordinator.broadcast(
                job.run_id,
                {
                    "type": "quota_exhausted",
                    "result_id": result_id,
                    "message": str(e),
                    "reset_message": e.reset_message,
                },
            )
        except Exception as e:
            error_result = TestResult(
                test_name=test_case.name,
                status="error",
                transcript=last_transcript,
                error_message=str(e),
            )
            self._runs.complete_result(result_id, error_result)
            await self._coordinator.broadcast(
                job.run_id,
                {
                    "type": "test_error",
                    "result_id": result_id,
                    "error": str(e),
                },
            )

    def _make_on_turn(
        self, run_id: str, result_id: str, transcript_ref: list[Message]
    ) -> Callable[[list[Message]], Awaitable[None]]:
        async def on_turn(transcript: list[Message]) -> None:
            if self._coordinator.is_run_cancelled(run_id) or self._coordinator.is_test_cancelled(
                run_id, result_id
            ):
                raise asyncio.CancelledError("Test cancelled by user")
            transcript_ref.clear()
            transcript_ref.extend(transcript)
            self._runs.update_transcript(result_id, transcript)
            await self._coordinator.broadcast(
                run_id,
                {
                    "type": "transcript_update",
                    "result_id": result_id,
                    "transcript": [m.model_dump() for m in transcript],
                },
            )

        return on_turn

    def _make_on_token(self, run_id: str, result_id: str) -> Callable[[str, str], Awaitable[None]]:
        async def on_token(token: str, source: str) -> None:
            await self._coordinator.broadcast(
                run_id,
                {
                    "type": "token_update",
                    "result_id": result_id,
                    "token": token,
                    "source": source,
                },
            )

        return on_token

    def _make_on_error(
        self, run_id: str, result_id: str
    ) -> Callable[[RetryError], Awaitable[None]]:
        async def on_error(error: RetryError) -> None:
            await self._coordinator.broadcast(
                run_id,
                {
                    "type": "retry_error",
                    "result_id": result_id,
                    "error_type": error.error_type,
                    "message": error.message,
                    "attempt": error.attempt,
                    "max_attempts": error.max_attempts,
                    "retry_after": error.retry_after,
                },
            )

        return on_error
