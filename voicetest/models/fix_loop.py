"""Fix loops: a finding's checked fix attempts, and the calls they were checked against."""

from enum import StrEnum

from pydantic import BaseModel
from pydantic import Field

from voicetest.llm.usage import UsageReport
from voicetest.models.diagnosis import AppliedChange
from voicetest.models.diagnosis import AttemptVerdict
from voicetest.models.diagnosis import MetricOutcome
from voicetest.models.diagnosis import PromptChange
from voicetest.models.diagnosis import SkippedChange
from voicetest.rsi.divergence import Divergence


DEFAULT_MAX_ITERATIONS = 3


class FixLoopStatus(StrEnum):
    """Where a fix loop's job stands."""

    QUEUED = "queued"
    RUNNING = "running"
    CANCELLING = "cancelling"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    ERROR = "error"


ACTIVE_STATUSES = frozenset({FixLoopStatus.QUEUED, FixLoopStatus.RUNNING, FixLoopStatus.CANCELLING})


class LoopVerdict(StrEnum):
    """A loop's overall verdict: its best attempt's, or not_reproduced."""

    FIXED = "fixed"
    REGRESSED = "regressed"
    IMPROVED = "improved"
    NO_CHANGE = "no_change"
    NOT_REPRODUCED = "not_reproduced"


class StopReason(StrEnum):
    """Why a loop stopped iterating."""

    FIXED = "fixed"
    NOT_REPRODUCED = "not_reproduced"
    MAX_ITERATIONS = "max_iterations"
    DUPLICATE_CANDIDATE = "duplicate_candidate"
    CANCELLED = "cancelled"


class FixLoopParams(BaseModel):
    """How a fix loop runs.

    result_ids narrows the other calls checked to these results; the finding's
    target calls are always checked."""

    max_iterations: int = Field(default=DEFAULT_MAX_ITERATIONS, ge=1, le=10)
    score_tolerance: float = Field(default=0.1, ge=0.0, le=1.0)
    max_calls: int = Field(default=50, ge=1)
    include_other_calls: bool = True
    result_ids: list[str] | None = None
    save_on_fixed: bool = False


class EvaluationSet(BaseModel):
    """The recorded calls a loop checks fixes against, and the ones it left out."""

    target_result_ids: list[str] = Field(default_factory=list)
    included_result_ids: list[str] = Field(default_factory=list)
    sampled_out_result_ids: list[str] = Field(default_factory=list)
    unjudgeable_result_ids: list[str] = Field(default_factory=list)
    baseline_error_result_ids: list[str] = Field(default_factory=list)


class CallOutcome(BaseModel):
    """One call's comparison between its baseline replay and its patched replay."""

    source_result_id: str
    target: bool = False
    baseline_result_id: str | None = None
    patched_result_id: str | None = None
    patched_status: str | None = None
    error: str | None = None
    retried: bool = False
    divergence: Divergence | None = None
    metrics: list[MetricOutcome] = Field(default_factory=list)


class FixAttemptRecord(BaseModel):
    """One checked fix: its changes, candidate version, patched run and per-call outcomes."""

    id: str
    fix_loop_id: str
    finding_id: str | None = None
    iteration: int
    base_version_id: str | None = None
    candidate_version_id: str | None = None
    run_id: str | None = None
    changes_proposed: list[PromptChange] = Field(default_factory=list)
    changes_applied: list[AppliedChange] = Field(default_factory=list)
    changes_skipped: list[SkippedChange] = Field(default_factory=list)
    summary: str | None = None
    outcomes: list[CallOutcome] = Field(default_factory=list)
    verdict: AttemptVerdict | None = None
    tolerance: float | None = None
    usage: UsageReport | None = None
    skill_revision_id: str | None = None
    saved_version_id: str | None = None
    needs_recheck: bool = False
    created_at: str | None = None

    def metric_outcomes(self) -> list[MetricOutcome]:
        """Every call's metric outcomes, in call order."""
        return [m for call in self.outcomes for m in call.metrics]


class FixLoopRecord(BaseModel):
    """A fix loop with its parameters, evaluation set, baseline run and attempts."""

    id: str
    agent_id: str
    finding_id: str
    status: FixLoopStatus
    params: FixLoopParams
    base_version_id: str | None = None
    baseline_run_id: str | None = None
    metrics_snapshot: dict | None = None
    cache_enabled: bool | None = None
    evaluation_set: EvaluationSet = Field(default_factory=EvaluationSet)
    verdict: LoopVerdict | None = None
    stop_reason: StopReason | None = None
    error: str | None = None
    usage: UsageReport | None = None
    heartbeat_at: str | None = None
    created_at: str | None = None
    completed_at: str | None = None
    attempts: list[FixAttemptRecord] = Field(default_factory=list)
    finding: dict | None = None


class FixLoopEstimate(BaseModel):
    """What a fix loop would check, and roughly how many LLM calls it would make."""

    dry_run: bool = True
    evaluation_set: EvaluationSet
    calls: int
    estimated_llm_calls: int
    cache_enabled: bool


class SavedAttempt(BaseModel):
    """A fix attempt saved as the agent's new current version."""

    attempt: FixAttemptRecord
    version: dict
    rebased: bool
