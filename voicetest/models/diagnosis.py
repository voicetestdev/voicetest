"""Diagnosis models for post-run failure analysis and auto-fix."""

from enum import StrEnum
from typing import Any

from pydantic import BaseModel
from pydantic import Field
from pydantic import model_validator

from voicetest.models.anchor import Anchor
from voicetest.models.anchor import convert_legacy_location


class FaultLocation(BaseModel):
    anchor: Anchor
    relevant_text: str
    explanation: str

    @model_validator(mode="before")
    @classmethod
    def _convert_legacy(cls, data: Any) -> Any:
        return convert_legacy_location(data)


class EvidenceQuote(BaseModel):
    turn_index: int | None = None
    quote: str


class Diagnosis(BaseModel):
    """Root cause analysis of a test failure."""

    fault_locations: list[FaultLocation]
    root_cause: str
    transcript_evidence: list[EvidenceQuote] = Field(default_factory=list)


class PromptChange(BaseModel):
    anchor: Anchor
    original_text: str
    proposed_text: str
    rationale: str

    @model_validator(mode="before")
    @classmethod
    def _convert_legacy(cls, data: Any) -> Any:
        return convert_legacy_location(data)


class FixSuggestion(BaseModel):
    """A set of proposed changes with summary and confidence."""

    changes: list[PromptChange]
    summary: str
    confidence: float


class DiagnosisResult(BaseModel):
    """Combined diagnosis and fix suggestion."""

    diagnosis: Diagnosis
    fix: FixSuggestion


class AppliedChange(BaseModel):
    change: PromptChange
    normalised: bool = False


class SkippedChange(BaseModel):
    change: PromptChange
    reason: str
    detail: str | None = None


class MetricOutcomeKind(StrEnum):
    REGRESSED = "regressed"
    IMPROVED = "improved"
    UNCHANGED = "unchanged"
    ERROR = "error"
    NOT_REJUDGEABLE = "not_rejudgeable"


class AttemptVerdict(StrEnum):
    REGRESSED = "regressed"
    FIXED = "fixed"
    IMPROVED = "improved"
    NO_CHANGE = "no_change"


class MetricOutcome(BaseModel):
    source_result_id: str | None = None
    key: str
    metric: str
    target: bool = False
    outcome: MetricOutcomeKind
    baseline_passed: bool | None = None
    baseline_score: float | None = None
    new_passed: bool | None = None
    new_score: float | None = None
    threshold: float | None = None
    diverged: bool = False


class FixAttemptResult(BaseModel):
    """Result of applying a fix and re-running the test."""

    iteration: int
    changes_applied: list[PromptChange]
    changes_skipped: list[SkippedChange] = Field(default_factory=list)
    test_passed: bool
    metric_results: list[dict[str, Any]]
    verdict: AttemptVerdict | None = None
    outcomes: list[MetricOutcome] = Field(default_factory=list)
    improved: bool
    original_scores: dict[str, float]
    new_scores: dict[str, float] = Field(default_factory=dict)


class GroupedFailure(BaseModel):
    root_cause: str
    anchors: list[str] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=list)


class GroupedFinding(BaseModel):
    label: str
    root_cause: str
    anchors: list[str] = Field(default_factory=list)


class FailureGroup(BaseModel):
    failures: list[int]
    finding: str | None = None
    root_cause: str


class ProposedGuideline(BaseModel):
    cue: str
    action: str
    metric_wording: str | None = None
