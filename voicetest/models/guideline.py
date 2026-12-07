from enum import StrEnum
from typing import Literal

from pydantic import BaseModel
from pydantic import Field

from voicetest.models.anchor import Anchor


class GuidelineKind(StrEnum):
    JUDGE_CAUTION = "judge_caution"
    FIX_PATTERN = "fix_pattern"
    REPLAY_GAP = "replay_gap"
    AVOID = "avoid"


class GuidelineStatus(StrEnum):
    PROPOSED = "proposed"
    ACTIVE = "active"
    RETIRED = "retired"


class GuidelineDecision(StrEnum):
    ACCEPT = "accept"
    REJECT = "reject"
    RETIRE = "retire"


class GuidelineUseMode(StrEnum):
    USED = "used"
    SHADOW = "shadow"


ScopeType = Literal["agent", "metric", "anchor"]


class GuidelineScope(BaseModel):
    type: ScopeType
    metric_key: str | None = None
    metric: str | None = None
    anchor: Anchor | None = None

    @property
    def label(self) -> str:
        if self.type == "metric":
            return f"metric {self.metric or self.metric_key}"
        if self.type == "anchor" and self.anchor is not None:
            return self.anchor.label
        return "agent"


class GuidelineEvidenceRecord(BaseModel):
    id: str
    finding_id: str | None = None
    fix_attempt_id: str | None = None
    withdrawn_at: str | None = None


class OutcomeStats(BaseModel):
    findings: int = 0
    attempts: int = 0
    verdicts: dict[str, int] = Field(default_factory=dict)
    regressions: int = 0
    mean_iterations_to_fixed: float | None = None


class GuidelineStats(BaseModel):
    used: OutcomeStats = Field(default_factory=OutcomeStats)
    shadow: OutcomeStats = Field(default_factory=OutcomeStats)


class GuidelineRecord(BaseModel):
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
        return [e for e in self.evidence if e.withdrawn_at is None]


class SkillRevisionRecord(BaseModel):
    id: str
    agent_id: str
    number: int
    content_hash: str
    created_at: str | None = None


class SkillRecord(BaseModel):
    name: str
    revision: SkillRevisionRecord
    files: dict[str, str]
    notes: str = ""
