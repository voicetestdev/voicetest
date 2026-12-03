"""Guidelines: agent-specific rules for improving an agent, learned from closed findings."""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel
from pydantic import Field

from voicetest.models.anchor import Anchor


class GuidelineKind(StrEnum):
    """Which closing event a guideline was proposed from."""

    JUDGE_CAUTION = "judge_caution"
    FIX_PATTERN = "fix_pattern"
    REPLAY_GAP = "replay_gap"
    AVOID = "avoid"


class GuidelineStatus(StrEnum):
    """Only active guidelines are rendered into the skill and given to prompts."""

    PROPOSED = "proposed"
    ACTIVE = "active"
    RETIRED = "retired"


class GuidelineDecision(StrEnum):
    """A person's decision on guidelines: accept a proposal, reject it, or retire one."""

    ACCEPT = "accept"
    REJECT = "reject"
    RETIRE = "retire"


class GuidelineUseMode(StrEnum):
    """Whether a guideline was given to a prompt, or only logged as matching."""

    USED = "used"
    SHADOW = "shadow"


ScopeType = Literal["agent", "metric", "anchor"]


class GuidelineScope(BaseModel):
    """Where a guideline applies: the whole agent, one metric, or one anchor."""

    type: ScopeType
    metric_key: str | None = None
    metric: str | None = None
    anchor: Anchor | None = None

    @property
    def label(self) -> str:
        """A short description of the scope."""
        if self.type == "metric":
            return f"metric {self.metric or self.metric_key}"
        if self.type == "anchor" and self.anchor is not None:
            return self.anchor.label
        return "agent"


class GuidelineEvidenceRecord(BaseModel):
    """A finding, and the attempt if any, that a guideline was learned from."""

    id: str
    finding_id: str | None = None
    fix_attempt_id: str | None = None
    withdrawn_at: str | None = None


class OutcomeStats(BaseModel):
    """How the fix attempts that saw a guideline turned out."""

    findings: int = 0
    attempts: int = 0
    verdicts: dict[str, int] = Field(default_factory=dict)
    regressions: int = 0
    mean_iterations_to_fixed: float | None = None


class GuidelineStats(BaseModel):
    """Outcomes of the attempts a guideline was used in, and of those it only matched."""

    used: OutcomeStats = Field(default_factory=OutcomeStats)
    shadow: OutcomeStats = Field(default_factory=OutcomeStats)


class GuidelineRecord(BaseModel):
    """A stored guideline with its evidence and outcome stats."""

    id: str
    agent_id: str
    kind: GuidelineKind
    scope: GuidelineScope
    cue: str
    action: str
    metric_wording: str | None = None
    status: GuidelineStatus
    created_at: str | None = None
    updated_at: str | None = None
    evidence: list[GuidelineEvidenceRecord] = Field(default_factory=list)
    stats: GuidelineStats = Field(default_factory=GuidelineStats)
    used_in_findings: list[str] = Field(default_factory=list)

    @property
    def live_evidence(self) -> list[GuidelineEvidenceRecord]:
        """Evidence rows not withdrawn."""
        return [e for e in self.evidence if e.withdrawn_at is None]


class SkillRevisionRecord(BaseModel):
    """One rendering of an agent's improvement skill."""

    id: str
    agent_id: str
    number: int
    content_hash: str
    created_at: str | None = None


class SkillRecord(BaseModel):
    """An agent's improvement skill: its current revision and rendered files."""

    name: str
    revision: SkillRevisionRecord
    files: dict[str, str]
    notes: str = ""
