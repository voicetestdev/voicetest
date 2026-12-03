"""Diagnosis models for post-run failure analysis and auto-fix."""

from enum import StrEnum
from typing import Any

from pydantic import BaseModel
from pydantic import Field
from pydantic import model_validator

from voicetest.models.anchor import Anchor
from voicetest.models.anchor import convert_legacy_location


class FaultLocation(BaseModel):
    """Where in the agent graph, or in which dynamic variable, a failure originates.

    The deprecated flat location fields (location_type, node_id,
    transition_target_id, edge_id, go_back_id, snippet_name) are accepted as input
    and converted to an anchor."""

    anchor: Anchor
    relevant_text: str
    explanation: str

    @model_validator(mode="before")
    @classmethod
    def _convert_legacy(cls, data: Any) -> Any:
        return convert_legacy_location(data)


class EvidenceQuote(BaseModel):
    """A quote from a transcript turn that demonstrates a failure."""

    turn_index: int | None = None
    quote: str


class Diagnosis(BaseModel):
    """Root cause analysis of a test failure."""

    fault_locations: list[FaultLocation]
    root_cause: str
    transcript_evidence: list[EvidenceQuote] = Field(default_factory=list)


class PromptChange(BaseModel):
    """A proposed replacement of original_text with proposed_text at one anchor.

    The deprecated flat location fields are accepted as input and converted to an
    anchor."""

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
    """A change that was applied, and whether it matched only after normalising whitespace."""

    change: PromptChange
    normalised: bool = False


class SkippedChange(BaseModel):
    """A change that was not applied, with the reason."""

    change: PromptChange
    reason: str
    detail: str | None = None


class MetricOutcomeKind(StrEnum):
    """How one metric on one call compares between baseline and patched runs."""

    REGRESSED = "regressed"
    IMPROVED = "improved"
    UNCHANGED = "unchanged"
    ERROR = "error"
    NOT_REJUDGEABLE = "not_rejudgeable"


class AttemptVerdict(StrEnum):
    """Overall verdict of a fix attempt."""

    REGRESSED = "regressed"
    FIXED = "fixed"
    IMPROVED = "improved"
    NO_CHANGE = "no_change"


class MetricOutcome(BaseModel):
    """Comparison of one metric on one call between baseline and patched runs."""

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
    metric_results: list[dict]
    verdict: AttemptVerdict | None = None
    outcomes: list[MetricOutcome] = Field(default_factory=list)
    improved: bool
    original_scores: dict[str, float]
    new_scores: dict[str, float] = Field(default_factory=dict)


class GroupedFailure(BaseModel):
    """A diagnosed failure as the grouping judge sees it."""

    root_cause: str
    anchors: list[str] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=list)


class GroupedFinding(BaseModel):
    """An open finding the grouping judge can match failures to, by its label."""

    label: str
    root_cause: str
    anchors: list[str] = Field(default_factory=list)


class FailureGroup(BaseModel):
    """Failures (by index) with one root cause, and the open finding they match, if any."""

    failures: list[int]
    finding: str | None = None
    root_cause: str


class ProposedGuideline(BaseModel):
    """A guideline's wording as written by the judge model."""

    cue: str
    action: str
    metric_wording: str | None = None
