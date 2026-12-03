"""Findings: stored diagnoses, their statuses and the transitions between them."""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel
from pydantic import Field

from voicetest.exceptions import InvalidTransitionError
from voicetest.llm.usage import UsageReport
from voicetest.models.anchor import Anchor
from voicetest.models.diagnosis import EvidenceQuote


class FindingStatus(StrEnum):
    """Where a finding stands."""

    OPEN = "open"
    FIX_PROPOSED = "fix_proposed"
    FIXED = "fixed"
    NOT_REPRODUCED = "not_reproduced"
    FALSE_POSITIVE = "false_positive"
    WONT_FIX = "wont_fix"


Actor = Literal["person", "system"]

PERSON_STATUSES = frozenset(
    {FindingStatus.OPEN, FindingStatus.FALSE_POSITIVE, FindingStatus.WONT_FIX}
)

_SYSTEM_SOURCES = frozenset(
    {FindingStatus.OPEN, FindingStatus.FIX_PROPOSED, FindingStatus.NOT_REPRODUCED}
)

SYSTEM_TRANSITIONS: dict[FindingStatus, frozenset[FindingStatus]] = {
    FindingStatus.FIX_PROPOSED: _SYSTEM_SOURCES,
    FindingStatus.FIXED: _SYSTEM_SOURCES,
    FindingStatus.NOT_REPRODUCED: _SYSTEM_SOURCES,
}


def check_transition(current: str, target: str, actor: Actor) -> FindingStatus:
    """The target status if the actor may move a finding there from current.

    A person can mark any finding false_positive or wont_fix, and reopen any
    finding. The fix loop moves open, fix_proposed and not_reproduced findings to
    fix_proposed, fixed or not_reproduced, and never overrides a person's decision
    or a fix."""
    try:
        source = FindingStatus(current)
        status = FindingStatus(target)
    except ValueError:
        raise InvalidTransitionError(f"Unknown finding status: {target!r}") from None
    if actor == "person":
        if status not in PERSON_STATUSES:
            raise InvalidTransitionError(
                f"Status {status.value!r} is set by the fix loop; a person can set "
                f"{sorted(s.value for s in PERSON_STATUSES)}"
            )
        return status
    if source not in SYSTEM_TRANSITIONS.get(status, frozenset()):
        raise InvalidTransitionError(
            f"A finding that is {source.value!r} cannot become {status.value!r}"
        )
    return status


class AnchorResolution(BaseModel):
    """An anchor resolved against an agent version: its text there, or stale."""

    version_id: str | None = None
    status: Literal["resolved", "stale"]
    text: str | None = None
    editable: bool = True


class FindingAnchorRecord(Anchor):
    """A stored anchor, with the version it was made against."""

    id: str
    agent_version_id: str | None = None
    resolution: AnchorResolution | None = None


class FindingEvidenceRecord(BaseModel):
    """One result's failed metric, with the quoted turns that show the failure."""

    id: str
    result_id: str | None = None
    run_id: str | None = None
    source_kind: str | None = None
    test_name: str | None = None
    metric_key: str | None = None
    quotes: list[EvidenceQuote] = Field(default_factory=list)
    withdrawn_at: str | None = None


class FindingRecord(BaseModel):
    """A stored diagnosis of one problem."""

    id: str
    agent_id: str
    agent_version_id: str | None = None
    status: FindingStatus
    root_cause: str | None = None
    judge_model: str | None = None
    skill_revision_id: str | None = None
    fixed_by_version_id: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    anchors: list[FindingAnchorRecord] = Field(default_factory=list)
    evidence: list[FindingEvidenceRecord] = Field(default_factory=list)


class FindingMerge(BaseModel):
    """Failing results of a run diagnosis stored as evidence of one finding.

    created is false when they were merged into an existing open finding."""

    finding_id: str
    created: bool
    result_ids: list[str]
    root_cause: str | None = None


class RunDiagnosisError(BaseModel):
    """A failing result whose diagnosis failed."""

    result_id: str
    error: str


class RunDiagnosis(BaseModel):
    """The findings a run's failing results were diagnosed into."""

    run_id: str
    agent_id: str
    diagnosed_result_ids: list[str] = Field(default_factory=list)
    skipped_result_ids: list[str] = Field(default_factory=list)
    errors: list[RunDiagnosisError] = Field(default_factory=list)
    merges: list[FindingMerge] = Field(default_factory=list)
    findings: list[FindingRecord] = Field(default_factory=list)
    usage: UsageReport


class FindingSplit(BaseModel):
    """A finding after some of its evidence moved to a new finding."""

    source: FindingRecord
    finding: FindingRecord
