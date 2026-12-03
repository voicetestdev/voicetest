"""Background fix-loop runner: drives a queued `FixLoopJob` through `FixLoop`.

Scheduled by the REST endpoint on FastAPI BackgroundTasks, and run in the foreground
by `voicetest fix-loop`. Not a *Service: like RunRunner it owns a job, not a surface."""

import asyncio
import logging

from sqlalchemy.orm import Session

from voicetest.models.fix_loop import FixLoopStatus
from voicetest.models.fix_loop import StopReason
from voicetest.rsi.loop import FixLoop
from voicetest.rsi.loop import LoopOutcome
from voicetest.services.diagnosis import DiagnosisService
from voicetest.services.findings import FindingService
from voicetest.services.fix_loops import DbFixStore
from voicetest.services.fix_loops import FixLoopJob
from voicetest.services.guidelines import GuidelineService
from voicetest.services.replay import Replayer
from voicetest.services.runs import RunService
from voicetest.services.versions import AgentVersionService
from voicetest.storage.repositories import FixAttemptRepository
from voicetest.storage.repositories import FixLoopRepository
from voicetest.web.coordinator import RunCoordinator
from voicetest.web.run_feed import RunFeed


_logger = logging.getLogger(__name__)

CANCELLED_ERROR = "Fix loop cancelled"


class FixLoopRunner:
    """Runs one fix loop job to its end, recording errors and cancellation on the loop."""

    def __init__(
        self,
        loop_repo: FixLoopRepository,
        attempt_repo: FixAttemptRepository,
        run_service: RunService,
        version_service: AgentVersionService,
        finding_service: FindingService,
        diagnosis_service: DiagnosisService,
        replayer: Replayer,
        coordinator: RunCoordinator,
        run_feed: RunFeed,
        session: Session,
        guideline_service: GuidelineService,
    ):
        self._loops = loop_repo
        self._attempts = attempt_repo
        self._runs = run_service
        self._versions = version_service
        self._findings = finding_service
        self._diagnosis = diagnosis_service
        self._replayer = replayer
        self._coordinator = coordinator
        self._feed = run_feed
        self._session = session
        self._guidelines = guideline_service

    async def execute(self, job: FixLoopJob) -> LoopOutcome | None:
        """Run the job. Returns the loop's outcome, or None when it failed."""
        if not self._coordinator.is_fix_loop_active(job.loop_id):
            self._coordinator.start_fix_loop(job.loop_id)
        loop = self._loops.get(job.loop_id)
        store = DbFixStore(
            loop,
            self._loops,
            self._attempts,
            self._runs,
            self._versions,
            self._findings,
            self._coordinator,
            self._feed,
            on_new_attempt=lambda attempt_id: self._guidelines.record_uses(
                job.guidelines, finding_id=job.finding_id, fix_attempt_id=attempt_id
            ),
        )
        try:
            outcome = await FixLoop(self._replayer, self._diagnosis, store).run(job.input)
        except asyncio.CancelledError:
            self._end(store, FixLoopStatus.CANCELLED, CANCELLED_ERROR)
            raise
        except Exception as e:
            _logger.exception("Fix loop %s failed", job.loop_id)
            self._end(store, FixLoopStatus.ERROR, str(e) or type(e).__name__)
            return None
        finally:
            self._coordinator.end_fix_loop(job.loop_id)
        await self._propose_guidelines(job)
        return outcome

    async def _propose_guidelines(self, job: FixLoopJob) -> None:
        try:
            await self._guidelines.propose_for_findings([job.finding_id], job.input.judge_model)
        except Exception:
            _logger.exception("Proposing guidelines for finding %s failed", job.finding_id)

    def _end(self, store: DbFixStore, status: FixLoopStatus, error: str) -> None:
        self._session.rollback()
        try:
            store.close_open_runs(error)
        finally:
            fields = {"status": status, "completed": True}
            if status == FixLoopStatus.CANCELLED:
                fields["stop_reason"] = StopReason.CANCELLED
            else:
                fields["error"] = error
            store.update_loop(**fields)
