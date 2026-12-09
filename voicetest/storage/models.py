"""SQLAlchemy ORM models for voicetest storage."""

from datetime import UTC
from datetime import datetime
from importlib.metadata import version as package_version
from typing import Any

from sqlalchemy import Boolean
from sqlalchemy import DateTime
from sqlalchemy import Float
from sqlalchemy import ForeignKey
from sqlalchemy import Integer
from sqlalchemy import LargeBinary
from sqlalchemy import String
from sqlalchemy import Text
from sqlalchemy import TypeDecorator
from sqlalchemy.dialects.sqlite import JSON
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import relationship

from voicetest.models.events import JUDGE_INPUT_TRANSCRIPT


class UTCDateTime(TypeDecorator[datetime]):
    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is not None and value.tzinfo is not None:
            value = value.astimezone(UTC).replace(tzinfo=None)
        return value

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is not None and value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value


class Base(DeclarativeBase):
    """Base class for all models."""

    pass


class Agent(Base):
    """Agent model representing a voice agent configuration."""

    __tablename__ = "agents"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    source_type: Mapped[str] = mapped_column(String, nullable=False)
    source_path: Mapped[str | None] = mapped_column(String, nullable=True)
    tests_paths: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    graph_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    metrics_config: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    start_speaker: Mapped[str | None] = mapped_column(String, nullable=True)
    current_version_id: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=lambda: datetime.now(UTC))

    test_cases: Mapped[list["TestCase"]] = relationship(
        back_populates="agent", cascade="all, delete-orphan"
    )
    runs: Mapped[list["Run"]] = relationship(back_populates="agent", cascade="all, delete-orphan")
    calls: Mapped[list["Call"]] = relationship(back_populates="agent", cascade="all, delete-orphan")

    def to_dict(self) -> dict[str, Any]:
        """Convert model to dictionary for API responses."""
        return {
            "id": self.id,
            "user_id": self.user_id,
            "name": self.name,
            "source_type": self.source_type,
            "source_path": self.source_path,
            "tests_paths": self.tests_paths,
            "graph_json": self.graph_json,
            "metrics_config": self.metrics_config,
            "start_speaker": self.start_speaker,
            "current_version_id": self.current_version_id,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class TestCase(Base):
    """TestCase model representing a test definition for an agent."""

    __tablename__ = "test_cases"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"), nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False)
    user_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    metrics: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    dynamic_variables: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    tool_mocks: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True)
    type: Mapped[str] = mapped_column(String, default="llm")
    llm_model: Mapped[str | None] = mapped_column(String, nullable=True)
    includes: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    excludes: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    patterns: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=lambda: datetime.now(UTC))

    agent: Mapped["Agent"] = relationship(back_populates="test_cases")

    def to_dict(self) -> dict[str, Any]:
        """Convert model to dictionary for API responses."""
        return {
            "id": self.id,
            "agent_id": self.agent_id,
            "name": self.name,
            "user_prompt": self.user_prompt,
            "metrics": self.metrics,
            "dynamic_variables": self.dynamic_variables,
            "tool_mocks": self.tool_mocks,
            "type": self.type,
            "llm_model": self.llm_model,
            "includes": self.includes,
            "excludes": self.excludes,
            "patterns": self.patterns,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class Run(Base):
    """Run model representing a test execution session."""

    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"), nullable=False)
    agent_version_id: Mapped[str | None] = mapped_column(String, nullable=True)
    metrics_config_hash: Mapped[str | None] = mapped_column(String, nullable=True)
    purpose: Mapped[str | None] = mapped_column(String, nullable=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=lambda: datetime.now(UTC))
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    agent: Mapped["Agent"] = relationship(back_populates="runs")
    results: Mapped[list["Result"]] = relationship(
        back_populates="run", cascade="all, delete-orphan"
    )

    def to_dict(self) -> dict[str, Any]:
        """Convert model to dictionary for API responses."""
        return {
            "id": self.id,
            "user_id": self.user_id,
            "agent_id": self.agent_id,
            "agent_version_id": self.agent_version_id,
            "metrics_config_hash": self.metrics_config_hash,
            "purpose": self.purpose,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
        }


class Call(Base):
    """Call model representing a live voice call session."""

    __tablename__ = "calls"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"), nullable=False)
    room_name: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, default="pending")
    transcript_json: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    test_id: Mapped[str | None] = mapped_column(String, nullable=True)
    agent_version_id: Mapped[str | None] = mapped_column(String, nullable=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=lambda: datetime.now(UTC))
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    agent: Mapped["Agent"] = relationship(back_populates="calls")

    def to_dict(self) -> dict[str, Any]:
        """Convert model to dictionary for API responses."""
        return {
            "id": self.id,
            "agent_id": self.agent_id,
            "room_name": self.room_name,
            "status": self.status,
            "transcript_json": self.transcript_json,
            "test_id": self.test_id,
            "agent_version_id": self.agent_version_id,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "ended_at": self.ended_at.isoformat() if self.ended_at else None,
        }


class Result(Base):
    """Result model representing an individual test result."""

    __tablename__ = "results"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), nullable=False)
    test_case_id: Mapped[str | None] = mapped_column(String, nullable=True)
    call_id: Mapped[str | None] = mapped_column(String, nullable=True)
    test_name: Mapped[str | None] = mapped_column(String, nullable=True)
    status: Mapped[str | None] = mapped_column(String, nullable=True)
    source_kind: Mapped[str | None] = mapped_column(String, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    turn_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    transcript_json: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    metrics_json: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    audio_metrics_json: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    nodes_visited: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    tools_called: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    models_used: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    judge_input: Mapped[str | None] = mapped_column(
        String, default=JUDGE_INPUT_TRANSCRIPT, nullable=True
    )
    events_json: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    dynamic_variables: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    dynamic_variables_hash: Mapped[str | None] = mapped_column(String, nullable=True)
    source_result_id: Mapped[str | None] = mapped_column(String, nullable=True)
    call_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    source_metadata: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    repeat_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    voicetest_version: Mapped[str | None] = mapped_column(
        String, default=lambda: package_version("voicetest"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=lambda: datetime.now(UTC))

    run: Mapped["Run"] = relationship(back_populates="results")

    def to_dict(self) -> dict[str, Any]:
        """Convert model to dictionary for API responses."""
        return {
            "id": self.id,
            "run_id": self.run_id,
            "test_case_id": self.test_case_id,
            "call_id": self.call_id,
            "test_name": self.test_name,
            "status": self.status,
            "source_kind": self.source_kind,
            "duration_ms": self.duration_ms,
            "turn_count": self.turn_count,
            "end_reason": self.end_reason,
            "error_message": self.error_message,
            "transcript_json": self.transcript_json,
            "metrics_json": self.metrics_json,
            "audio_metrics_json": self.audio_metrics_json,
            "nodes_visited": self.nodes_visited,
            "tools_called": self.tools_called,
            "models_used": self.models_used,
            "judge_input": self.judge_input,
            "events_json": self.events_json,
            "dynamic_variables": self.dynamic_variables,
            "dynamic_variables_hash": self.dynamic_variables_hash,
            "source_result_id": self.source_result_id,
            "call_ref": self.call_ref,
            "source_metadata": self.source_metadata,
            "repeat_index": self.repeat_index,
            "voicetest_version": self.voicetest_version,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


def _now() -> datetime:
    return datetime.now(UTC)


class AgentVersion(Base):
    __tablename__ = "agent_versions"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"), nullable=False, index=True)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    parent_id: Mapped[str | None] = mapped_column(String, nullable=True)
    graph_z: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    content_hash: Mapped[str] = mapped_column(String, nullable=False)
    source_z: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    source_hash: Mapped[str | None] = mapped_column(String, nullable=True)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    origin: Mapped[str] = mapped_column(String, nullable=False)
    fix_attempt_id: Mapped[str | None] = mapped_column(String, nullable=True)
    created_by: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now)


class Finding(Base):
    __tablename__ = "findings"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"), nullable=False, index=True)
    agent_version_id: Mapped[str | None] = mapped_column(String, nullable=True)
    status: Mapped[str] = mapped_column(String, nullable=False)
    root_cause: Mapped[str | None] = mapped_column(Text, nullable=True)
    judge_model: Mapped[str | None] = mapped_column(String, nullable=True)
    skill_revision_id: Mapped[str | None] = mapped_column(String, nullable=True)
    fixed_by_version_id: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now)


class FindingAnchor(Base):
    __tablename__ = "finding_anchors"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    finding_id: Mapped[str] = mapped_column(ForeignKey("findings.id"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    node_id: Mapped[str | None] = mapped_column(String, nullable=True)
    edge_id: Mapped[str | None] = mapped_column(String, nullable=True)
    target_node_id: Mapped[str | None] = mapped_column(String, nullable=True)
    go_back_id: Mapped[str | None] = mapped_column(String, nullable=True)
    snippet_name: Mapped[str | None] = mapped_column(String, nullable=True)
    variable_name: Mapped[str | None] = mapped_column(String, nullable=True)
    variable_origin: Mapped[str | None] = mapped_column(String, nullable=True)
    agent_version_id: Mapped[str | None] = mapped_column(String, nullable=True)


class FindingEvidence(Base):
    __tablename__ = "finding_evidence"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    finding_id: Mapped[str] = mapped_column(ForeignKey("findings.id"), nullable=False, index=True)
    result_id: Mapped[str | None] = mapped_column(String, nullable=True)
    metric_key: Mapped[str | None] = mapped_column(String, nullable=True)
    quotes: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    withdrawn_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class FixLoop(Base):
    __tablename__ = "fix_loops"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"), nullable=False, index=True)
    finding_id: Mapped[str] = mapped_column(ForeignKey("findings.id"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String, nullable=False)
    params: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    base_version_id: Mapped[str | None] = mapped_column(String, nullable=True)
    baseline_run_id: Mapped[str | None] = mapped_column(String, nullable=True)
    metrics_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    cache_enabled: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    evaluation_set: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    diagnosis: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    usage: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    verdict: Mapped[str | None] = mapped_column(String, nullable=True)
    stop_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class FixAttempt(Base):
    __tablename__ = "fix_attempts"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    fix_loop_id: Mapped[str] = mapped_column(ForeignKey("fix_loops.id"), nullable=False, index=True)
    finding_id: Mapped[str | None] = mapped_column(String, nullable=True)
    iteration: Mapped[int] = mapped_column(Integer, nullable=False)
    base_version_id: Mapped[str | None] = mapped_column(String, nullable=True)
    candidate_version_id: Mapped[str | None] = mapped_column(String, nullable=True)
    run_id: Mapped[str | None] = mapped_column(String, nullable=True)
    changes_proposed: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    changes_applied: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    changes_skipped: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    outcomes: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    verdict: Mapped[str | None] = mapped_column(String, nullable=True)
    tolerance: Mapped[float | None] = mapped_column(Float, nullable=True)
    usage: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    skill_revision_id: Mapped[str | None] = mapped_column(String, nullable=True)
    saved_version_id: Mapped[str | None] = mapped_column(String, nullable=True)
    needs_recheck: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now)


class Guideline(Base):
    __tablename__ = "guidelines"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    scope: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    cue: Mapped[str | None] = mapped_column(Text, nullable=True)
    action: Mapped[str | None] = mapped_column(Text, nullable=True)
    metric_wording: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now)


class GuidelineEvidence(Base):
    __tablename__ = "guideline_evidence"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    guideline_id: Mapped[str] = mapped_column(
        ForeignKey("guidelines.id"), nullable=False, index=True
    )
    finding_id: Mapped[str | None] = mapped_column(String, nullable=True)
    fix_attempt_id: Mapped[str | None] = mapped_column(String, nullable=True)
    withdrawn_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


class GuidelineUse(Base):
    __tablename__ = "guideline_uses"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    guideline_id: Mapped[str] = mapped_column(
        ForeignKey("guidelines.id"), nullable=False, index=True
    )
    finding_id: Mapped[str | None] = mapped_column(String, nullable=True)
    fix_attempt_id: Mapped[str | None] = mapped_column(String, nullable=True)
    mode: Mapped[str] = mapped_column(String, nullable=False)


class SkillRevision(Base):
    __tablename__ = "skill_revisions"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"), nullable=False, index=True)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    content_hash: Mapped[str] = mapped_column(String, nullable=False)
    files: Mapped[dict[str, str] | None] = mapped_column(JSON, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=_now)
