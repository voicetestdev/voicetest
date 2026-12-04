"""Repository classes for CRUD operations on each entity."""

from collections.abc import Collection
from collections.abc import Generator
import contextlib
from datetime import UTC
from datetime import datetime
import json
import logging
from pathlib import Path
import secrets
import threading
import time
from uuid import NAMESPACE_URL
from uuid import UUID
from uuid import uuid4
from uuid import uuid5
import zlib

from pydantic import ValidationError
from sqlalchemy import case
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from voicetest.exceptions import StaleGraphSchemaError
from voicetest.models.agent import AgentGraph
from voicetest.models.agent import MetricsConfig
from voicetest.models.agent import Transition
from voicetest.models.agent import VariableExtraction
from voicetest.models.agent import infer_node_type
from voicetest.models.results import TestResult
from voicetest.models.test_case import TestCase
from voicetest.rsi.metrics import dynamic_variables_hash
from voicetest.storage.duckdb import SESSION_LOCK
from voicetest.storage.linked_file import read_json
from voicetest.storage.linked_file import write_json
from voicetest.storage.models import Agent
from voicetest.storage.models import AgentVersion
from voicetest.storage.models import Call
from voicetest.storage.models import Finding
from voicetest.storage.models import FindingAnchor
from voicetest.storage.models import FindingEvidence
from voicetest.storage.models import FixAttempt
from voicetest.storage.models import FixLoop
from voicetest.storage.models import Guideline
from voicetest.storage.models import GuidelineEvidence
from voicetest.storage.models import GuidelineUse
from voicetest.storage.models import Result
from voicetest.storage.models import Run
from voicetest.storage.models import SkillRevision
from voicetest.storage.models import TestCase as TestCaseModel
from voicetest.util.pathutil import resolve_path


logger = logging.getLogger(__name__)

FIX_RUN_PURPOSES = ("fix_baseline", "fix_attempt")
UNFINISHED_RESULT_ERROR = "Run ended before this call finished"
_NOT_FIX_RUN = Run.purpose.is_(None) | Run.purpose.notin_(FIX_RUN_PURPOSES)


def _is_missing_node_type(err: ValidationError) -> bool:
    """True iff every validation error is a missing `node_type` field."""
    errs = err.errors()
    return bool(errs) and all(e["type"] == "missing" and e["loc"][-1] == "node_type" for e in errs)


def _serialize_datetime(dt: datetime | None) -> str | None:
    """Convert datetime to ISO string."""
    return dt.isoformat() if dt else None


def backfill_node_types(graph_data: dict) -> int:
    """Infer `node_type` in place on raw graph JSON nodes missing it; return how many."""
    touched = 0
    for node in (graph_data.get("nodes") or {}).values():
        if "node_type" in node:
            continue
        transitions = [Transition.model_validate(t) for t in node.get("transitions", [])]
        variables = [
            VariableExtraction.model_validate(v) for v in node.get("variables_to_extract", [])
        ]
        node["node_type"] = infer_node_type(transitions, variables).value
        touched += 1
    return touched


class AgentRepository:
    """CRUD operations for agents."""

    def __init__(self, session: Session):
        self.session = session

    def list_all(self, user_id: str | None = None) -> list[dict]:
        """List all agents, optionally filtered by user_id."""
        query = self.session.query(Agent)
        if user_id is not None:
            query = query.filter(Agent.user_id == user_id)
        agents = query.order_by(Agent.created_at.desc()).all()
        return [self._to_dict(a) for a in agents]

    def get(self, agent_id: str, user_id: str | None = None) -> dict | None:
        """Get agent by ID, optionally checking ownership."""
        agent = self.session.get(Agent, agent_id)
        if not agent:
            return None
        if user_id is not None and agent.user_id != user_id:
            return None
        return self._to_dict(agent)

    def create(
        self,
        name: str,
        source_type: str,
        source_path: str | None = None,
        tests_paths: list[str] | None = None,
        graph_json: str | None = None,
        metrics_config: MetricsConfig | None = None,
        user_id: str | None = None,
    ) -> dict:
        """Create a new agent."""
        agent_id = str(uuid4())
        now = datetime.now(UTC)

        agent = Agent(
            id=agent_id,
            user_id=user_id,
            name=name,
            source_type=source_type,
            source_path=source_path,
            tests_paths=tests_paths,
            graph_json=graph_json,
            metrics_config=None,
            created_at=now,
            updated_at=now,
        )
        self.session.add(agent)
        self.session.commit()

        if metrics_config:
            return self.update_metrics_config(agent_id, metrics_config)

        return self.get(agent_id)

    def update(
        self,
        agent_id: str,
        name: str | None = None,
        source_path: str | None = None,
        tests_paths: list[str] | None = None,
        graph_json: str | None = None,
    ) -> dict | None:
        """Update an agent."""
        agent = self.session.get(Agent, agent_id)
        if not agent:
            return None

        if name is not None:
            agent.name = name
        if source_path is not None:
            agent.source_path = source_path
        if tests_paths is not None:
            agent.tests_paths = tests_paths
        if graph_json is not None:
            agent.graph_json = graph_json

        agent.updated_at = datetime.now(UTC)
        self.session.commit()

        return self.get(agent_id)

    def update_metrics_config(
        self,
        agent_id: str,
        metrics_config: MetricsConfig,
    ) -> dict | None:
        """Update an agent's metrics configuration."""
        agent = self.session.get(Agent, agent_id)
        if not agent:
            return None

        agent.metrics_config = json.loads(metrics_config.model_dump_json())
        agent.updated_at = datetime.now(UTC)
        self.session.commit()
        return self.get(agent_id)

    def get_metrics_config(self, agent_id: str) -> MetricsConfig:
        """Get an agent's metrics configuration."""
        agent = self.session.get(Agent, agent_id)
        if not agent:
            return MetricsConfig()

        if agent.metrics_config:
            return MetricsConfig.model_validate(agent.metrics_config)

        return MetricsConfig()

    def update_start_speaker(self, agent_id: str, start_speaker: str | None) -> dict | None:
        agent = self.session.get(Agent, agent_id)
        if not agent:
            return None

        agent.start_speaker = start_speaker
        agent.updated_at = datetime.now(UTC)
        self.session.commit()
        return self.get(agent_id)

    def delete(self, agent_id: str) -> None:
        """Delete an agent and everything that belongs to it.

        DuckDB enforces foreign keys eagerly and has no cascades, so each layer
        is deleted and committed before the layer it references."""
        if not self.session.get(Agent, agent_id):
            return
        try:
            guideline_ids = self._ids(Guideline.id, Guideline.agent_id == agent_id)
            loop_ids = self._ids(FixLoop.id, FixLoop.agent_id == agent_id)
            finding_ids = self._ids(Finding.id, Finding.agent_id == agent_id)
            run_ids = self._ids(Run.id, Run.agent_id == agent_id)
            self._delete_layers(
                [
                    [
                        GuidelineUse.guideline_id.in_(guideline_ids),
                        GuidelineEvidence.guideline_id.in_(guideline_ids),
                        FixAttempt.fix_loop_id.in_(loop_ids),
                        Result.run_id.in_(run_ids),
                    ],
                    [
                        Guideline.agent_id == agent_id,
                        SkillRevision.agent_id == agent_id,
                        FixLoop.agent_id == agent_id,
                        Run.agent_id == agent_id,
                    ],
                    [
                        FindingEvidence.finding_id.in_(finding_ids),
                        FindingAnchor.finding_id.in_(finding_ids),
                    ],
                    [
                        Finding.agent_id == agent_id,
                        TestCaseModel.agent_id == agent_id,
                        Call.agent_id == agent_id,
                        AgentVersion.agent_id == agent_id,
                    ],
                    [Agent.id == agent_id],
                ]
            )
        except Exception:
            self.session.rollback()
            raise

    def _ids(self, column, criterion) -> list[str]:
        return [row[0] for row in self.session.query(column).filter(criterion).all()]

    def _delete_layers(self, layers: list[list]) -> None:
        for layer in layers:
            for criterion in layer:
                table = criterion.left.table
                self.session.execute(table.delete().where(criterion))
            self.session.commit()

    def load_graph(self, agent_id: str) -> AgentGraph | Path:
        """Load the AgentGraph for an agent.

        For linked agents (source_path set), returns Path for caller to import.
        For imported agents (graph_json set), parses the stored JSON."""
        agent = self.session.get(Agent, agent_id)
        if not agent:
            raise ValueError(f"Agent not found: {agent_id}")

        if agent.graph_json:
            try:
                return AgentGraph.model_validate_json(agent.graph_json)
            except ValidationError as e:
                if _is_missing_node_type(e):
                    raise StaleGraphSchemaError(
                        f"Agent {agent_id} stored graph predates the required "
                        "`node_type` field. Run `voicetest migrate-node-types` "
                        "to update stored graphs."
                    ) from e
                raise

        if agent.source_path:
            path = resolve_path(agent.source_path)
            if not path.exists():
                raise FileNotFoundError(f"Agent file not found: {path}")
            return path

        raise ValueError(f"Agent {agent_id} has neither source_path nor graph_json")

    def get_graph_json(self, agent_id: str) -> str | None:
        """Return the raw stored graph_json column for an agent, or None."""
        agent = self.session.get(Agent, agent_id)
        return agent.graph_json if agent else None

    def list_stored_graphs(self) -> list[tuple[str, str]]:
        """Return `(agent_id, graph_json)` for every agent whose graph lives in the database."""
        rows = (
            self.session.query(Agent.id, Agent.graph_json)
            .filter(Agent.graph_json.isnot(None), Agent.source_path.is_(None))
            .all()
        )
        return [(row[0], row[1]) for row in rows]

    def _to_dict(self, agent: Agent) -> dict:
        """Convert Agent model to dictionary for API responses.

        The graph payload is intentionally excluded — clients fetch it from
        `GET /api/agents/{id}/graph`, which handles linked-file re-import and
        ETag caching as a single source of truth."""
        return {
            "id": agent.id,
            "user_id": agent.user_id,
            "name": agent.name,
            "source_type": agent.source_type,
            "source_path": agent.source_path,
            "tests_paths": agent.tests_paths,
            "metrics_config": agent.metrics_config,
            "start_speaker": agent.start_speaker,
            "current_version_id": agent.current_version_id,
            "created_at": _serialize_datetime(agent.created_at),
            "updated_at": _serialize_datetime(agent.updated_at),
        }


_VERSION_COLUMNS = (
    AgentVersion.id,
    AgentVersion.agent_id,
    AgentVersion.number,
    AgentVersion.parent_id,
    AgentVersion.content_hash,
    AgentVersion.source_hash,
    AgentVersion.kind,
    AgentVersion.origin,
    AgentVersion.fix_attempt_id,
    AgentVersion.created_by,
    AgentVersion.created_at,
)

_AGENT_LOCKS: dict[str, threading.RLock] = {}
_PG_LOCK_DEPTH = "voicetest_agent_write_lock_depth"
_AGENT_LOCKS_GUARD = threading.Lock()


def _agent_lock(agent_id: str) -> threading.RLock:
    with _AGENT_LOCKS_GUARD:
        return _AGENT_LOCKS.setdefault(agent_id, threading.RLock())


@contextlib.contextmanager
def _agent_write_lock(session: Session, agent_id: str) -> Generator[None, None, None]:
    if session.get_bind().dialect.name == "postgresql":
        depth = session.info.get(_PG_LOCK_DEPTH, 0)
        if depth:
            session.info[_PG_LOCK_DEPTH] = depth + 1
            try:
                yield
            finally:
                session.info[_PG_LOCK_DEPTH] = depth
            return
        session.info[_PG_LOCK_DEPTH] = 1
        try:
            session.execute(select(Agent.id).where(Agent.id == agent_id).with_for_update())
            yield
            session.commit()
        finally:
            session.info.pop(_PG_LOCK_DEPTH, None)
            session.rollback()
        return
    with _agent_lock(agent_id), SESSION_LOCK:
        yield


class AgentVersionRepository:
    """Stores agent versions and moves each agent's current version."""

    def __init__(self, session: Session):
        self.session = session

    @property
    def _is_postgres(self) -> bool:
        return self.session.get_bind().dialect.name == "postgresql"

    def locked(self, agent_id: str) -> contextlib.AbstractContextManager:
        """Serialise version writes for one agent.

        Postgres locks the agent row for one transaction covering the whole block:
        versions inserted inside it are flushed, and committed together when it
        exits. DuckDB has one shared connection, so the whole read-modify-write
        also holds the session lock."""
        return _agent_write_lock(self.session, agent_id)

    def read_lock(self, agent_id: str) -> contextlib.AbstractContextManager:
        """Hold the DuckDB lock across a multi-query read; Postgres reads need none."""
        return contextlib.nullcontext() if self._is_postgres else self.locked(agent_id)

    def list_for_agent(self, agent_id: str) -> list[dict]:
        """List an agent's versions, newest first, without their graphs or file bytes.

        Each carries the finding its fix attempt was for, if any."""
        rows = (
            self.session.query(*_VERSION_COLUMNS, FixAttempt.finding_id)
            .outerjoin(FixAttempt, FixAttempt.id == AgentVersion.fix_attempt_id)
            .filter(AgentVersion.agent_id == agent_id)
            .order_by(AgentVersion.number.desc())
            .all()
        )
        return [{**self._row_to_dict(row), "finding_id": row.finding_id} for row in rows]

    def get(self, version_id: str) -> dict | None:
        """Get a version's metadata, without its graph or file bytes."""
        row = self.session.query(*_VERSION_COLUMNS).filter(AgentVersion.id == version_id).first()
        return self._row_to_dict(row) if row else None

    def get_current(self, agent_id: str) -> dict | None:
        """Get the metadata of an agent's current version, or None."""
        current_id = (
            self.session.query(Agent.current_version_id).filter(Agent.id == agent_id).scalar()
        )
        return self.get(current_id) if current_id else None

    def find_by_content_hash(self, agent_id: str, content_hash: str) -> dict | None:
        """Find the agent's newest version with this content hash, if any."""
        row = (
            self.session.query(*_VERSION_COLUMNS)
            .filter(AgentVersion.agent_id == agent_id, AgentVersion.content_hash == content_hash)
            .order_by(AgentVersion.number.desc())
            .first()
        )
        return self._row_to_dict(row) if row else None

    def get_graph_json(self, version_id: str) -> str | None:
        """Return a version's graph as a JSON string."""
        blob = (
            self.session.query(AgentVersion.graph_z).filter(AgentVersion.id == version_id).scalar()
        )
        return zlib.decompress(blob).decode() if blob is not None else None

    def get_source(self, version_id: str) -> bytes | None:
        """Return the linked-file bytes recorded with a version, or None."""
        blob = (
            self.session.query(AgentVersion.source_z).filter(AgentVersion.id == version_id).scalar()
        )
        return zlib.decompress(blob) if blob is not None else None

    def insert(
        self,
        agent_id: str,
        *,
        graph_json: str,
        content_hash: str,
        kind: str,
        origin: str,
        created_by: str,
        parent_id: str | None = None,
        source: bytes | None = None,
        source_hash: str | None = None,
        fix_attempt_id: str | None = None,
        make_current: bool = True,
    ) -> dict:
        """Insert a version and, when make_current, point the agent at it, in one commit."""
        number = (
            self.session.query(func.max(AgentVersion.number))
            .filter(AgentVersion.agent_id == agent_id)
            .scalar()
            or 0
        ) + 1
        now = datetime.now(UTC)
        version = AgentVersion(
            id=str(uuid4()),
            agent_id=agent_id,
            number=number,
            parent_id=parent_id,
            graph_z=zlib.compress(graph_json.encode()),
            content_hash=content_hash,
            source_z=zlib.compress(source) if source is not None else None,
            source_hash=source_hash,
            kind=kind,
            origin=origin,
            fix_attempt_id=fix_attempt_id,
            created_by=created_by,
            created_at=now,
        )
        try:
            self.session.add(version)
            if make_current:
                agent = self.session.get(Agent, agent_id)
                agent.current_version_id = version.id
                agent.graph_json = graph_json
                agent.updated_at = now
            if self.session.info.get(_PG_LOCK_DEPTH):
                self.session.flush()
            else:
                self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return self.get(version.id)

    def _row_to_dict(self, row) -> dict:
        return {
            "id": row.id,
            "agent_id": row.agent_id,
            "number": row.number,
            "parent_id": row.parent_id,
            "content_hash": row.content_hash,
            "source_hash": row.source_hash,
            "kind": row.kind,
            "origin": row.origin,
            "fix_attempt_id": row.fix_attempt_id,
            "created_by": row.created_by,
            "created_at": _serialize_datetime(row.created_at),
        }


class TestCaseRepository:
    """CRUD operations for test cases."""

    def __init__(self, session: Session):
        self.session = session

    def list_for_agent(self, agent_id: str) -> list[dict]:
        """List all test cases for an agent."""
        test_cases = (
            self.session.query(TestCaseModel)
            .filter(TestCaseModel.agent_id == agent_id)
            .order_by(TestCaseModel.created_at)
            .all()
        )
        results = []
        for index, tc in enumerate(test_cases):
            d = self._to_dict(tc)
            d["source_index"] = index
            results.append(d)
        return results

    def get(self, test_id: str) -> dict | None:
        """Get test case by ID."""
        tc = self.session.get(TestCaseModel, test_id)
        return self._to_dict(tc) if tc else None

    def create(self, agent_id: str, test_case: TestCase) -> dict:
        """Create a new test case."""
        test_id = str(uuid4())
        now = datetime.now(UTC)

        tc = TestCaseModel(
            id=test_id,
            agent_id=agent_id,
            name=test_case.name,
            user_prompt=test_case.user_prompt,
            metrics=test_case.metrics,
            dynamic_variables=test_case.dynamic_variables,
            tool_mocks=test_case.tool_mocks,
            type=test_case.type,
            llm_model=test_case.llm_model,
            includes=test_case.includes,
            excludes=test_case.excludes,
            patterns=test_case.patterns,
            created_at=now,
            updated_at=now,
        )
        self.session.add(tc)
        self.session.commit()

        return self.get(test_id)

    def update(self, test_id: str, test_case: TestCase) -> dict | None:
        """Update a test case."""
        tc = self.session.get(TestCaseModel, test_id)
        if not tc:
            return None

        tc.name = test_case.name
        tc.user_prompt = test_case.user_prompt
        tc.metrics = test_case.metrics
        tc.dynamic_variables = test_case.dynamic_variables
        tc.tool_mocks = test_case.tool_mocks
        tc.type = test_case.type
        tc.llm_model = test_case.llm_model
        tc.includes = test_case.includes
        tc.excludes = test_case.excludes
        tc.patterns = test_case.patterns
        tc.updated_at = datetime.now(UTC)

        self.session.commit()

        return self.get(test_id)

    def delete(self, test_id: str) -> None:
        """Delete a test case."""
        tc = self.session.get(TestCaseModel, test_id)
        if tc:
            self.session.delete(tc)
            self.session.commit()

    def to_model(self, record: dict) -> TestCase:
        """Convert a database record to a TestCase model."""
        return TestCase(
            name=record["name"],
            user_prompt=record["user_prompt"],
            metrics=record["metrics"] if record["metrics"] else [],
            dynamic_variables=record["dynamic_variables"] if record["dynamic_variables"] else {},
            tool_mocks=record["tool_mocks"] if record["tool_mocks"] else [],
            type=record["type"] or "llm",
            llm_model=record["llm_model"],
            includes=record["includes"] if record.get("includes") else [],
            excludes=record["excludes"] if record.get("excludes") else [],
            patterns=record["patterns"] if record.get("patterns") else [],
        )

    def list_for_agent_with_linked(
        self, agent_id: str, tests_paths: list[str] | None
    ) -> list[dict]:
        """List all test cases for an agent, merging DB and file-based tests.

        File-based tests get deterministic IDs via uuid5(NAMESPACE_URL, "{path}:{name}")
        so they are stable across reads."""
        db_tests = self.list_for_agent(agent_id)

        if not tests_paths:
            return db_tests

        linked_tests = []
        for path in tests_paths:
            try:
                entries = read_json(path)
            except (FileNotFoundError, json.JSONDecodeError):
                logger.warning("Skipping unreadable tests file: %s", path)
                continue

            if not isinstance(entries, list):
                logger.warning("Tests file is not a JSON array: %s", path)
                continue

            for index, entry in enumerate(entries):
                test_id = str(uuid5(NAMESPACE_URL, f"{path}:{entry.get('name', index)}"))
                linked_tests.append(
                    self._linked_entry_to_dict(entry, test_id, agent_id, path, index)
                )

        return db_tests + linked_tests

    def update_linked(
        self,
        test_id: str,
        test_case: TestCase,
        source_path: str,
        source_index: int,
    ) -> dict:
        """Update a test case in a linked JSON file by index."""
        entries = read_json(source_path)
        entries[source_index] = self._test_case_to_file_entry(test_case)
        write_json(source_path, entries)

        return self._linked_entry_to_dict(
            entries[source_index], test_id, "", source_path, source_index
        )

    def delete_linked(
        self,
        test_id: str,
        source_path: str,
        source_index: int,
    ) -> None:
        """Delete a test case from a linked JSON file by index."""
        entries = read_json(source_path)
        entries.pop(source_index)
        write_json(source_path, entries)

    def create_in_file(
        self,
        source_path: str,
        agent_id: str,
        test_case: TestCase,
    ) -> dict:
        """Append a test case to a linked JSON file."""
        try:
            entries = read_json(source_path)
        except FileNotFoundError:
            entries = []

        entry = self._test_case_to_file_entry(test_case)
        entries.append(entry)
        write_json(source_path, entries)

        source_index = len(entries) - 1
        test_id = str(uuid5(NAMESPACE_URL, f"{source_path}:{test_case.name}"))
        return self._linked_entry_to_dict(entry, test_id, agent_id, source_path, source_index)

    def _test_case_to_file_entry(self, test_case: TestCase) -> dict:
        """Convert a TestCase model to a file-storable dict."""
        entry = {
            "name": test_case.name,
            "user_prompt": test_case.user_prompt,
            "type": test_case.type,
        }
        if test_case.metrics:
            entry["metrics"] = test_case.metrics
        if test_case.dynamic_variables:
            entry["dynamic_variables"] = test_case.dynamic_variables
        if test_case.tool_mocks:
            entry["tool_mocks"] = test_case.tool_mocks
        if test_case.llm_model:
            entry["llm_model"] = test_case.llm_model
        if test_case.includes:
            entry["includes"] = test_case.includes
        if test_case.excludes:
            entry["excludes"] = test_case.excludes
        if test_case.patterns:
            entry["patterns"] = test_case.patterns
        return entry

    def _linked_entry_to_dict(
        self,
        entry: dict,
        test_id: str,
        agent_id: str,
        source_path: str,
        source_index: int,
    ) -> dict:
        """Convert a file-based test entry to the standard API dict format."""
        return {
            "id": test_id,
            "agent_id": agent_id,
            "name": entry.get("name", ""),
            "user_prompt": entry.get("user_prompt", ""),
            "metrics": entry.get("metrics"),
            "dynamic_variables": entry.get("dynamic_variables"),
            "tool_mocks": entry.get("tool_mocks"),
            "type": entry.get("type", "llm"),
            "llm_model": entry.get("llm_model"),
            "includes": entry.get("includes"),
            "excludes": entry.get("excludes"),
            "patterns": entry.get("patterns"),
            "created_at": None,
            "updated_at": None,
            "source_path": source_path,
            "source_index": source_index,
        }

    def _to_dict(self, tc: TestCaseModel) -> dict:
        """Convert TestCase model to dictionary for API responses."""
        return {
            "id": tc.id,
            "agent_id": tc.agent_id,
            "name": tc.name,
            "user_prompt": tc.user_prompt,
            "metrics": tc.metrics,
            "dynamic_variables": tc.dynamic_variables,
            "tool_mocks": tc.tool_mocks,
            "type": tc.type,
            "llm_model": tc.llm_model,
            "includes": tc.includes,
            "excludes": tc.excludes,
            "patterns": tc.patterns,
            "created_at": _serialize_datetime(tc.created_at),
            "updated_at": _serialize_datetime(tc.updated_at),
            "source_path": None,
            "source_index": None,
        }


class RunRepository:
    """CRUD operations for runs and results."""

    def __init__(self, session: Session):
        self.session = session

    def _serialize_result_data(self, result: TestResult) -> dict:
        """Serialize TestResult data for storage."""
        return {
            "transcript": [m.model_dump(mode="json") for m in result.transcript],
            "metrics": (
                [m.model_dump() for m in result.metric_results] if result.metric_results else None
            ),
            "audio_metrics": (
                [m.model_dump() for m in result.audio_metric_results]
                if result.audio_metric_results
                else None
            ),
            "tools": (
                [t.model_dump() for t in result.tools_called] if result.tools_called else None
            ),
            "models": result.models_used.model_dump() if result.models_used else None,
            "events": [e.model_dump() for e in result.events] if result.events else None,
        }

    def list_all(self, limit: int = 50, user_id: str | None = None) -> list[dict]:
        """List all runs, optionally filtered by user_id."""
        query = self.session.query(Run)
        if user_id is not None:
            query = query.filter(Run.user_id == user_id)
        runs = query.order_by(Run.started_at.desc()).limit(limit).all()
        return [self._run_to_dict(r) for r in runs]

    def list_for_agent(
        self, agent_id: str, limit: int = 50, user_id: str | None = None
    ) -> list[dict]:
        """List runs for a specific agent, optionally filtered by user_id."""
        query = self.session.query(Run).filter(Run.agent_id == agent_id)
        if user_id is not None:
            query = query.filter(Run.user_id == user_id)
        runs = query.order_by(Run.started_at.desc()).limit(limit).all()
        return [self._run_to_dict(r) for r in runs]

    def count_for_agent(
        self, agent_id: str, user_id: str | None = None, include_fix_runs: bool = True
    ) -> int:
        query = self.session.query(func.count(Run.id)).filter(Run.agent_id == agent_id)
        if not include_fix_runs:
            query = query.filter(_NOT_FIX_RUN)
        if user_id is not None:
            query = query.filter(Run.user_id == user_id)
        return query.scalar() or 0

    def list_for_agent_with_summary(
        self,
        agent_id: str,
        limit: int = 50,
        user_id: str | None = None,
        offset: int = 0,
        include_fix_runs: bool = True,
    ) -> list[dict]:
        """List runs for an agent with per-run result status counts.

        Uses a single grouped query to avoid N+1 on result-status counts. Without
        include_fix_runs, fix-loop baseline and attempt runs are left out."""
        counts = (
            self.session.query(
                Result.run_id,
                func.count().label("total"),
                func.sum(case((Result.status == "pass", 1), else_=0)).label("passed"),
                func.sum(case((Result.status == "fail", 1), else_=0)).label("failed"),
                func.sum(case((Result.status == "error", 1), else_=0)).label("errors"),
                func.sum(case((Result.status == "running", 1), else_=0)).label("running"),
                func.sum(case((Result.status == "imported", 1), else_=0)).label("imported"),
            )
            .group_by(Result.run_id)
            .subquery()
        )

        query = (
            self.session.query(Run, counts)
            .outerjoin(counts, Run.id == counts.c.run_id)
            .filter(Run.agent_id == agent_id)
        )
        if not include_fix_runs:
            query = query.filter(_NOT_FIX_RUN)
        if user_id is not None:
            query = query.filter(Run.user_id == user_id)

        rows = (
            query.order_by(Run.started_at.desc(), Run.id.desc()).offset(offset).limit(limit).all()
        )

        results = []
        run_ids = []
        for row in rows:
            run = row[0]
            d = self._run_to_dict(run)
            d["summary"] = {
                "total": row.total or 0,
                "passed": row.passed or 0,
                "failed": row.failed or 0,
                "errors": row.errors or 0,
                "running": row.running or 0,
                "imported": row.imported or 0,
                "failed_names": [],
            }
            results.append(d)
            run_ids.append(run.id)

        if run_ids:
            failed_rows = (
                self.session.query(Result.run_id, Result.test_name)
                .filter(
                    Result.run_id.in_(run_ids),
                    Result.status.in_(["fail", "error"]),
                )
                .all()
            )
            failed_by_run: dict[str, list[str]] = {}
            for run_id, test_name in failed_rows:
                failed_by_run.setdefault(run_id, []).append(test_name or "Unnamed test")
            for d in results:
                d["summary"]["failed_names"] = failed_by_run.get(d["id"], [])

        return results

    def get_with_results(self, run_id: str, user_id: str | None = None) -> dict | None:
        """Get a run with all its results, optionally checking ownership."""
        run = self.session.get(Run, run_id)
        if not run:
            return None
        if user_id is not None and run.user_id != user_id:
            return None

        result = self._run_to_dict(run)
        results = [self._result_to_dict(r) for r in run.results]
        result["results"] = results
        return result

    def create(
        self,
        agent_id: str,
        user_id: str | None = None,
        *,
        agent_version_id: str | None = None,
        metrics_config_hash: str | None = None,
        purpose: str | None = None,
    ) -> dict:
        """Create a new run."""
        run_id = str(uuid4())
        now = datetime.now(UTC)

        run = Run(
            id=run_id,
            user_id=user_id,
            agent_id=agent_id,
            agent_version_id=agent_version_id,
            metrics_config_hash=metrics_config_hash,
            purpose=purpose,
            started_at=now,
            completed_at=None,
        )
        self.session.add(run)
        self.session.commit()

        return {
            "id": run_id,
            "user_id": user_id,
            "agent_id": agent_id,
            "agent_version_id": agent_version_id,
            "metrics_config_hash": metrics_config_hash,
            "purpose": purpose,
            "started_at": now,
            "completed_at": None,
        }

    def set_agent_version(self, run_id: str, agent_version_id: str | None) -> None:
        run = self.session.get(Run, run_id)
        if run:
            run.agent_version_id = agent_version_id
            self.session.commit()

    def add_result(
        self,
        run_id: str,
        result: TestResult,
        *,
        test_case_id: str | None = None,
        call_id: str | None = None,
    ) -> str:
        """Add a result to a run.

        At most one of `test_case_id` or `call_id` is set per result:
          - test runs: pass `test_case_id`
          - live calls: pass `call_id`
          - imported transcripts: pass neither (both columns null)"""
        result_id = str(uuid4())
        now = datetime.now(UTC)
        data = self._serialize_result_data(result)

        db_result = Result(
            id=result_id,
            run_id=run_id,
            test_case_id=test_case_id,
            call_id=call_id,
            test_name=result.test_name,
            status=result.status,
            source_kind=result.source_kind,
            duration_ms=result.duration_ms,
            turn_count=result.turn_count,
            end_reason=result.end_reason,
            error_message=result.error_message,
            transcript_json=data["transcript"],
            metrics_json=data["metrics"],
            audio_metrics_json=data["audio_metrics"],
            nodes_visited=result.nodes_visited,
            tools_called=data["tools"],
            models_used=data["models"],
            judge_input=result.judge_input,
            events_json=data["events"],
            dynamic_variables=result.dynamic_variables or None,
            dynamic_variables_hash=dynamic_variables_hash(result.dynamic_variables),
            source_result_id=result.source_result_id,
            call_ref=result.call_ref,
            source_metadata=result.source_metadata or None,
            created_at=now,
        )
        self.session.add(db_result)
        self.session.commit()
        return result_id

    def add_result_from_call(
        self,
        run_id: str,
        call_id: str,
        result: TestResult,
    ) -> str:
        """Back-compat alias — prefer add_result(run_id, result, call_id=...)."""
        return self.add_result(run_id, result, call_id=call_id)

    def find_run_id_by_call_id(self, call_id: str) -> str | None:
        """Return the run id already holding a result for this call, or None."""
        row = self.session.query(Result.run_id).filter(Result.call_id == call_id).first()
        return row[0] if row else None

    def find_run_ref(
        self, *, run_id: str | None = None, result_id: str | None = None
    ) -> tuple[str, str] | None:
        """Return `(agent_id, run_id)` for a run, or for the run holding a result."""
        query = self.session.query(Run.agent_id, Run.id)
        if result_id is not None:
            query = query.join(Result, Result.run_id == Run.id).filter(Result.id == result_id)
        else:
            query = query.filter(Run.id == run_id)
        row = query.first()
        return (row[0], row[1]) if row else None

    def create_pending_result(self, run_id: str, test_case_id: str, test_name: str) -> str:
        """Create a pending result for an in-progress test."""
        result_id = str(uuid4())
        now = datetime.now(UTC)

        db_result = Result(
            id=result_id,
            run_id=run_id,
            test_case_id=test_case_id,
            test_name=test_name,
            status="running",
            transcript_json=[],
            created_at=now,
        )
        self.session.add(db_result)
        self.session.commit()
        return result_id

    def update_transcript(self, result_id: str, transcript: list) -> None:
        """Update the transcript for an in-progress result."""
        result = self.session.get(Result, result_id)
        if result:
            result.transcript_json = [m.model_dump(mode="json") for m in transcript]
            self.session.commit()

    def mark_result_error(self, result_id: str, error_message: str) -> None:
        """Mark a result as error with a message."""
        result = self.session.get(Result, result_id)
        if result:
            result.status = "error"
            result.error_message = error_message
            self.session.commit()

    def mark_result_cancelled(self, result_id: str) -> None:
        """Mark a result as cancelled before it started."""
        result = self.session.get(Result, result_id)
        if result:
            result.status = "cancelled"
            result.error_message = "Cancelled before starting"
            self.session.commit()

    def complete_result(self, result_id: str, result: TestResult) -> None:
        """Update a pending result with final data."""
        db_result = self.session.get(Result, result_id)
        if not db_result:
            return

        data = self._serialize_result_data(result)

        db_result.status = result.status
        db_result.source_kind = result.source_kind
        db_result.duration_ms = result.duration_ms
        db_result.turn_count = result.turn_count
        db_result.end_reason = result.end_reason
        db_result.error_message = result.error_message
        db_result.transcript_json = data["transcript"]
        db_result.metrics_json = data["metrics"]
        db_result.audio_metrics_json = data["audio_metrics"]
        db_result.nodes_visited = result.nodes_visited
        db_result.tools_called = data["tools"]
        db_result.models_used = data["models"]
        db_result.judge_input = result.judge_input
        db_result.events_json = data["events"]
        db_result.dynamic_variables = result.dynamic_variables or None
        db_result.dynamic_variables_hash = dynamic_variables_hash(result.dynamic_variables)
        db_result.source_result_id = result.source_result_id
        db_result.call_ref = result.call_ref
        db_result.source_metadata = result.source_metadata or None

        self.session.commit()

    def get_result(self, result_id: str) -> dict | None:
        """Get one result as a dict, or None."""
        db_result = self.session.get(Result, result_id)
        return self._result_to_dict(db_result) if db_result else None

    def list_node_visits(self, agent_id: str, agent_version_id: str) -> tuple[int, list[dict]]:
        """The run count and each result's visited nodes across an agent version's runs.

        Fix-loop runs are left out: they replay calls already counted."""
        rows = (
            self.session.query(Result.run_id, Result.nodes_visited, Result.test_case_id)
            .join(Run, Run.id == Result.run_id)
            .filter(
                Run.agent_id == agent_id,
                Run.agent_version_id == agent_version_id,
                _NOT_FIX_RUN,
            )
            .all()
        )
        visits = [
            {
                "nodes_visited": row.nodes_visited or [],
                "test_case_id": row.test_case_id,
            }
            for row in rows
        ]
        return len({row.run_id for row in rows}), visits

    def list_dynamic_variables(self, run_id: str) -> list[dict]:
        """The dynamic variables of each result in a run that has any."""
        rows = self.session.query(Result.dynamic_variables).filter(Result.run_id == run_id).all()
        return [row[0] for row in rows if row[0]]

    def set_metrics(self, result_id: str, metrics: list, status: str) -> dict | None:
        """Replace a result's metric results and status; None if the result is missing."""
        db_result = self.session.get(Result, result_id)
        if not db_result:
            return None
        db_result.metrics_json = [m.model_dump() for m in metrics] or None
        db_result.status = status
        self.session.commit()
        return self._result_to_dict(db_result)

    def update_audio_eval(
        self,
        result_id: str,
        transcript: list,
        audio_metrics: list,
    ) -> None:
        """Update a result with audio evaluation data."""
        db_result = self.session.get(Result, result_id)
        if not db_result:
            return

        db_result.transcript_json = [m.model_dump(mode="json") for m in transcript]
        db_result.audio_metrics_json = (
            [m.model_dump() for m in audio_metrics] if audio_metrics else None
        )
        self.session.commit()

    def complete(self, run_id: str) -> None:
        """Mark a run as completed, erroring any result still running."""
        run = self.session.get(Run, run_id)
        if run:
            self.session.query(Result).filter(
                Result.run_id == run_id, Result.status == "running"
            ).update(
                {Result.status: "error", Result.error_message: UNFINISHED_RESULT_ERROR},
                synchronize_session=False,
            )
            run.completed_at = datetime.now(UTC)
            self.session.commit()

    def delete(self, run_id: str) -> None:
        """Delete a run, its results, and the fix runs replayed from it."""
        if not self.session.get(Run, run_id):
            return
        run_ids = self._with_fix_runs(run_id)
        result_ids = [
            row[0] for row in self.session.query(Result.id).filter(Result.run_id.in_(run_ids))
        ]
        try:
            self.session.query(FindingEvidence).filter(
                FindingEvidence.result_id.in_(result_ids)
            ).delete(synchronize_session=False)
            self.session.query(FixAttempt).filter(FixAttempt.run_id.in_(run_ids)).update(
                {FixAttempt.run_id: None}, synchronize_session=False
            )
            self.session.query(FixLoop).filter(FixLoop.baseline_run_id.in_(run_ids)).update(
                {FixLoop.baseline_run_id: None}, synchronize_session=False
            )
            self.session.commit()
            self.session.query(Result).filter(Result.run_id.in_(run_ids)).delete(
                synchronize_session=False
            )
            self.session.commit()
            self.session.query(Run).filter(Run.id.in_(run_ids)).delete(synchronize_session=False)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise

    def with_fix_runs(self, run_id: str) -> list[str]:
        """The run and every fix run replayed from it, directly or through other fix runs."""
        return self._with_fix_runs(run_id)

    def has_active_fix_loop(self, run_id: str, statuses: Collection[str]) -> bool:
        """Whether a fix loop in one of `statuses` uses this run or a fix run replayed from it."""
        run_ids = self._with_fix_runs(run_id)
        result_ids = select(Result.id).where(Result.run_id.in_(run_ids))
        evidence_findings = select(FindingEvidence.finding_id).where(
            FindingEvidence.result_id.in_(result_ids)
        )
        attempt_loops = select(FixAttempt.fix_loop_id).where(FixAttempt.run_id.in_(run_ids))
        row = (
            self.session.query(FixLoop.id)
            .filter(
                FixLoop.status.in_(list(statuses)),
                FixLoop.baseline_run_id.in_(run_ids)
                | FixLoop.finding_id.in_(evidence_findings)
                | FixLoop.id.in_(attempt_loops),
            )
            .first()
        )
        return row is not None

    def _with_fix_runs(self, run_id: str) -> list[str]:
        run_ids = [run_id]
        frontier = [run_id]
        while frontier:
            source_results = self.session.query(Result.id).filter(Result.run_id.in_(frontier))
            derived = (
                self.session.query(Run.id)
                .join(Result, Result.run_id == Run.id)
                .filter(
                    Run.purpose.in_(FIX_RUN_PURPOSES),
                    Result.source_result_id.in_(source_results.scalar_subquery()),
                )
                .distinct()
                .all()
            )
            frontier = [row[0] for row in derived if row[0] not in run_ids]
            run_ids.extend(frontier)
        return run_ids

    def _run_to_dict(self, run: Run) -> dict:
        """Convert Run model to dictionary."""
        return {
            "id": run.id,
            "user_id": run.user_id,
            "agent_id": run.agent_id,
            "agent_version_id": run.agent_version_id,
            "metrics_config_hash": run.metrics_config_hash,
            "purpose": run.purpose,
            "started_at": _serialize_datetime(run.started_at),
            "completed_at": _serialize_datetime(run.completed_at),
        }

    def _result_to_dict(self, result: Result) -> dict:
        """Convert Result model to dictionary."""
        return {
            "id": result.id,
            "run_id": result.run_id,
            "test_case_id": result.test_case_id,
            "call_id": result.call_id,
            "test_name": result.test_name,
            "status": result.status,
            "source_kind": result.source_kind,
            "duration_ms": result.duration_ms,
            "turn_count": result.turn_count,
            "end_reason": result.end_reason,
            "error_message": result.error_message,
            "transcript_json": result.transcript_json,
            "metrics_json": result.metrics_json,
            "audio_metrics_json": result.audio_metrics_json,
            "nodes_visited": result.nodes_visited,
            "tools_called": result.tools_called,
            "models_used": result.models_used,
            "judge_input": result.judge_input,
            "events_json": result.events_json,
            "dynamic_variables": result.dynamic_variables,
            "dynamic_variables_hash": result.dynamic_variables_hash,
            "source_result_id": result.source_result_id,
            "call_ref": result.call_ref,
            "source_metadata": result.source_metadata,
            "voicetest_version": result.voicetest_version,
            "created_at": _serialize_datetime(result.created_at),
        }


class CallRepository:
    """CRUD operations for live calls."""

    def __init__(self, session: Session):
        self.session = session

    def get(self, call_id: str) -> dict | None:
        """Get call by ID."""
        call = self.session.get(Call, call_id)
        return self._to_dict(call) if call else None

    def list_for_agent(self, agent_id: str, limit: int = 50) -> list[dict]:
        """List calls for a specific agent."""
        calls = (
            self.session.query(Call)
            .filter(Call.agent_id == agent_id)
            .order_by(Call.started_at.desc())
            .limit(limit)
            .all()
        )
        return [self._to_dict(c) for c in calls]

    def create(
        self,
        agent_id: str,
        room_name: str,
        test_id: str | None = None,
        agent_version_id: str | None = None,
    ) -> dict:
        """Create a new call."""
        call_id = str(uuid4())
        now = datetime.now(UTC)

        call = Call(
            id=call_id,
            agent_id=agent_id,
            room_name=room_name,
            status="pending",
            transcript_json=[],
            test_id=test_id,
            agent_version_id=agent_version_id,
            started_at=now,
            ended_at=None,
        )
        self.session.add(call)
        self.session.commit()

        return self.get(call_id)

    def update_status(self, call_id: str, status: str) -> dict | None:
        """Update call status."""
        call = self.session.get(Call, call_id)
        if not call:
            return None

        call.status = status
        self.session.commit()
        return self.get(call_id)

    def update_transcript(self, call_id: str, transcript: list) -> None:
        """Update the transcript for a call."""
        call = self.session.get(Call, call_id)
        if call:
            call.transcript_json = transcript
            self.session.commit()

    def end_call(self, call_id: str) -> dict | None:
        """Mark a call as ended."""
        call = self.session.get(Call, call_id)
        if not call:
            return None

        call.status = "ended"
        call.ended_at = datetime.now(UTC)
        self.session.commit()
        return self.get(call_id)

    def delete(self, call_id: str) -> None:
        """Delete a call."""
        call = self.session.get(Call, call_id)
        if call:
            self.session.delete(call)
            self.session.commit()

    def _to_dict(self, call: Call) -> dict:
        """Convert Call model to dictionary."""
        return {
            "id": call.id,
            "agent_id": call.agent_id,
            "room_name": call.room_name,
            "status": call.status,
            "transcript_json": call.transcript_json,
            "test_id": call.test_id,
            "agent_version_id": call.agent_version_id,
            "started_at": _serialize_datetime(call.started_at),
            "ended_at": _serialize_datetime(call.ended_at),
        }


_ANCHOR_FIELDS = (
    "kind",
    "node_id",
    "edge_id",
    "target_node_id",
    "go_back_id",
    "snippet_name",
    "variable_name",
    "variable_origin",
)

_UNSET = object()

_ORDERED_ID_LOCK = threading.Lock()
_LAST_ORDERED_NS = [0]


def _ordered_id() -> str:
    """A UUID-formatted ID that sorts in creation order within this process."""
    with _ORDERED_ID_LOCK:
        stamp = max(time.time_ns(), _LAST_ORDERED_NS[0] + 1)
        _LAST_ORDERED_NS[0] = stamp
    return str(UUID(int=(stamp << 64) | secrets.randbits(64)))


class FindingRepository:
    """Stores findings with their anchors and evidence rows."""

    def __init__(self, session: Session):
        self.session = session

    def create(
        self,
        agent_id: str,
        *,
        status: str,
        root_cause: str | None,
        anchors: list[dict],
        evidence: list[dict],
        agent_version_id: str | None = None,
        judge_model: str | None = None,
        skill_revision_id: str | None = None,
    ) -> dict:
        """Insert a finding, its anchors and its evidence rows in one commit.

        Each anchor is a dict of anchor fields; each evidence row has result_id,
        metric_key and quotes."""
        now = datetime.now(UTC)
        finding = Finding(
            id=_ordered_id(),
            agent_id=agent_id,
            agent_version_id=agent_version_id,
            status=status,
            root_cause=root_cause,
            judge_model=judge_model,
            skill_revision_id=skill_revision_id,
            created_at=now,
            updated_at=now,
        )
        try:
            self.session.add(finding)
            self.session.flush()
            self._add_anchors(finding.id, anchors, agent_version_id)
            self._add_evidence(finding.id, evidence)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return self.get(finding.id)

    def add_anchors(
        self, finding_id: str, anchors: list[dict], agent_version_id: str | None
    ) -> dict | None:
        """Add anchors to a finding; None if the finding is missing."""
        if not self.session.get(Finding, finding_id):
            return None
        try:
            self._add_anchors(finding_id, anchors, agent_version_id)
            self._touch(finding_id)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return self.get(finding_id)

    def add_evidence(self, finding_id: str, evidence: list[dict]) -> dict | None:
        """Add evidence rows to a finding; None if the finding is missing."""
        if not self.session.get(Finding, finding_id):
            return None
        try:
            self._add_evidence(finding_id, evidence)
            self._touch(finding_id)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return self.get(finding_id)

    def get(self, finding_id: str) -> dict | None:
        """Get a finding with its anchors and evidence, or None."""
        finding = self.session.get(Finding, finding_id)
        return self._to_dicts([finding])[0] if finding else None

    def get_many(self, finding_ids: list[str]) -> list[dict]:
        """Get the findings with these IDs, in the order given, skipping missing ones."""
        findings = self.session.query(Finding).filter(Finding.id.in_(finding_ids)).all()
        by_id = {d["id"]: d for d in self._to_dicts(findings)}
        return [by_id[i] for i in finding_ids if i in by_id]

    def list_for_agent(
        self,
        agent_id: str,
        *,
        statuses: list[str] | None = None,
        node_id: str | None = None,
        run_id: str | None = None,
        source_kind: str | None = None,
        anchor_kind: str | None = None,
    ) -> list[dict]:
        """List an agent's findings, newest first, filtered by status, anchor and evidence."""
        query = self.session.query(Finding).filter(Finding.agent_id == agent_id)
        if statuses:
            query = query.filter(Finding.status.in_(statuses))
        anchor_criteria = []
        if node_id is not None:
            anchor_criteria.append(FindingAnchor.node_id == node_id)
        if anchor_kind is not None:
            anchor_criteria.append(FindingAnchor.kind == anchor_kind)
        if anchor_criteria:
            query = query.filter(
                Finding.id.in_(select(FindingAnchor.finding_id).where(*anchor_criteria))
            )
        evidence_criteria = []
        if run_id is not None:
            evidence_criteria.append(Result.run_id == run_id)
        if source_kind is not None:
            evidence_criteria.append(Result.source_kind == source_kind)
        if evidence_criteria:
            query = query.filter(
                Finding.id.in_(
                    select(FindingEvidence.finding_id)
                    .join(Result, Result.id == FindingEvidence.result_id)
                    .where(*evidence_criteria)
                )
            )
        findings = query.order_by(Finding.created_at.desc(), Finding.id.desc()).all()
        return self._to_dicts(findings)

    def set_status(
        self,
        finding_ids: list[str],
        status: str,
        *,
        fixed_by_version_id: str | None | object = _UNSET,
    ) -> list[dict]:
        """Set the status of these findings in one commit, returning those found.

        fixed_by_version_id, when given, is stored too; None clears it."""
        now = datetime.now(UTC)
        values: dict = {Finding.status: status, Finding.updated_at: now}
        if fixed_by_version_id is not _UNSET:
            values[Finding.fixed_by_version_id] = fixed_by_version_id
        try:
            self.session.query(Finding).filter(Finding.id.in_(finding_ids)).update(
                values, synchronize_session=False
            )
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        self.session.expire_all()
        return self.get_many(finding_ids)

    def split(
        self, finding_id: str, evidence_ids: list[str], root_cause: str | None = None
    ) -> dict | None:
        """Move evidence rows to a new open finding with a copy of the finding's anchors.

        Returns the new finding; None if the finding is missing."""
        source = self.session.get(Finding, finding_id)
        if source is None:
            return None
        now = datetime.now(UTC)
        finding = Finding(
            id=_ordered_id(),
            agent_id=source.agent_id,
            agent_version_id=source.agent_version_id,
            status="open",
            root_cause=root_cause if root_cause is not None else source.root_cause,
            judge_model=source.judge_model,
            skill_revision_id=source.skill_revision_id,
            created_at=now,
            updated_at=now,
        )
        anchors = (
            self.session.query(FindingAnchor)
            .filter(FindingAnchor.finding_id == finding_id)
            .order_by(FindingAnchor.id)
            .all()
        )
        try:
            self.session.add(finding)
            self.session.flush()
            for anchor in anchors:
                self.session.add(
                    FindingAnchor(
                        id=_ordered_id(),
                        finding_id=finding.id,
                        agent_version_id=anchor.agent_version_id,
                        **{field: getattr(anchor, field) for field in _ANCHOR_FIELDS},
                    )
                )
            self.session.query(FindingEvidence).filter(
                FindingEvidence.finding_id == finding_id, FindingEvidence.id.in_(evidence_ids)
            ).update({FindingEvidence.finding_id: finding.id}, synchronize_session=False)
            source.updated_at = now
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        self.session.expire_all()
        return self.get(finding.id)

    def _touch(self, finding_id: str) -> None:
        self.session.get(Finding, finding_id).updated_at = datetime.now(UTC)

    def _add_anchors(
        self, finding_id: str, anchors: list[dict], agent_version_id: str | None
    ) -> None:
        for anchor in anchors:
            self.session.add(
                FindingAnchor(
                    id=_ordered_id(),
                    finding_id=finding_id,
                    agent_version_id=agent_version_id,
                    **{field: anchor.get(field) for field in _ANCHOR_FIELDS},
                )
            )

    def _add_evidence(self, finding_id: str, evidence: list[dict]) -> None:
        for row in evidence:
            self.session.add(
                FindingEvidence(
                    id=_ordered_id(),
                    finding_id=finding_id,
                    result_id=row.get("result_id"),
                    metric_key=row.get("metric_key"),
                    quotes=row.get("quotes") or [],
                )
            )

    def _to_dicts(self, findings: list[Finding]) -> list[dict]:
        if not findings:
            return []
        ids = [f.id for f in findings]
        anchors: dict[str, list[dict]] = {i: [] for i in ids}
        for anchor in (
            self.session.query(FindingAnchor)
            .filter(FindingAnchor.finding_id.in_(ids))
            .order_by(FindingAnchor.id)
            .all()
        ):
            anchors[anchor.finding_id].append(self._anchor_to_dict(anchor))
        evidence: dict[str, list[dict]] = {i: [] for i in ids}
        rows = (
            self.session.query(FindingEvidence, Result.run_id, Result.source_kind, Result.test_name)
            .outerjoin(Result, Result.id == FindingEvidence.result_id)
            .filter(FindingEvidence.finding_id.in_(ids))
            .order_by(FindingEvidence.id)
            .all()
        )
        for row, run_id, source_kind, test_name in rows:
            evidence[row.finding_id].append(
                {
                    "id": row.id,
                    "result_id": row.result_id,
                    "run_id": run_id,
                    "source_kind": source_kind,
                    "test_name": test_name,
                    "metric_key": row.metric_key,
                    "quotes": row.quotes or [],
                    "withdrawn_at": _serialize_datetime(row.withdrawn_at),
                }
            )
        return [
            {
                "id": f.id,
                "agent_id": f.agent_id,
                "agent_version_id": f.agent_version_id,
                "status": f.status,
                "root_cause": f.root_cause,
                "judge_model": f.judge_model,
                "skill_revision_id": f.skill_revision_id,
                "fixed_by_version_id": f.fixed_by_version_id,
                "created_at": _serialize_datetime(f.created_at),
                "updated_at": _serialize_datetime(f.updated_at),
                "anchors": anchors[f.id],
                "evidence": evidence[f.id],
            }
            for f in findings
        ]

    def _anchor_to_dict(self, anchor: FindingAnchor) -> dict:
        return {
            "id": anchor.id,
            "agent_version_id": anchor.agent_version_id,
            **{field: getattr(anchor, field) for field in _ANCHOR_FIELDS},
        }


_FIX_LOOP_FIELDS = (
    "status",
    "params",
    "base_version_id",
    "baseline_run_id",
    "metrics_snapshot",
    "cache_enabled",
    "evaluation_set",
    "diagnosis",
    "usage",
    "verdict",
    "stop_reason",
    "error",
    "heartbeat_at",
    "completed_at",
)

_FIX_ATTEMPT_FIELDS = (
    "finding_id",
    "iteration",
    "base_version_id",
    "candidate_version_id",
    "run_id",
    "changes_proposed",
    "changes_applied",
    "changes_skipped",
    "summary",
    "outcomes",
    "verdict",
    "tolerance",
    "usage",
    "skill_revision_id",
    "saved_version_id",
    "needs_recheck",
)


class FixLoopRepository:
    """Stores fix loops: their status, parameters, evaluation set and verdict."""

    def __init__(self, session: Session):
        self.session = session

    def create(self, loop_id: str, agent_id: str, finding_id: str, **fields) -> dict:
        """Insert a fix loop with the given columns."""
        loop = FixLoop(
            id=loop_id,
            agent_id=agent_id,
            finding_id=finding_id,
            created_at=datetime.now(UTC),
            **{k: v for k, v in fields.items() if k in _FIX_LOOP_FIELDS},
        )
        try:
            self.session.add(loop)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return self.get(loop_id)

    def get(self, loop_id: str) -> dict | None:
        """Get a fix loop, or None."""
        loop = self.session.get(FixLoop, loop_id)
        if loop is None:
            return None
        self.session.refresh(loop)
        return self._to_dict(loop)

    def get_status(self, loop_id: str) -> str | None:
        """Read a loop's status from the database, bypassing the session's cache."""
        row = self.session.execute(select(FixLoop.status).where(FixLoop.id == loop_id)).first()
        return row[0] if row else None

    def list_for_agent(self, agent_id: str, statuses: list[str] | None = None) -> list[dict]:
        """List an agent's fix loops, newest first, optionally only those with these statuses."""
        query = self.session.query(FixLoop).filter(FixLoop.agent_id == agent_id)
        if statuses:
            query = query.filter(FixLoop.status.in_(statuses))
        loops = query.order_by(FixLoop.created_at.desc(), FixLoop.id.desc()).all()
        return [self._to_dict(loop) for loop in loops]

    def update(self, loop_id: str, **fields) -> dict | None:
        """Set columns on a loop; None if it is missing."""
        return self.update_where(loop_id, None, **fields)

    def update_where(self, loop_id: str, statuses: list[str] | None, **fields) -> dict | None:
        """Set columns on a loop if its status is one of statuses (any, when None).

        Returns the updated loop, or None if it is missing or not in those statuses."""
        values = {getattr(FixLoop, k): v for k, v in fields.items() if k in _FIX_LOOP_FIELDS}
        query = self.session.query(FixLoop).filter(FixLoop.id == loop_id)
        if statuses is not None:
            query = query.filter(FixLoop.status.in_(statuses))
        try:
            updated = query.update(values, synchronize_session=False) if values else query.count()
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        self.session.expire_all()
        return self.get(loop_id) if updated else None

    def _to_dict(self, loop: FixLoop) -> dict:
        return {
            "id": loop.id,
            "agent_id": loop.agent_id,
            "finding_id": loop.finding_id,
            **{k: getattr(loop, k) for k in _FIX_LOOP_FIELDS},
            "heartbeat_at": _serialize_datetime(loop.heartbeat_at),
            "completed_at": _serialize_datetime(loop.completed_at),
            "created_at": _serialize_datetime(loop.created_at),
        }


class FixAttemptRepository:
    """Stores fix attempts: changes, candidate version, patched run and outcomes."""

    def __init__(self, session: Session):
        self.session = session

    def save(self, attempt_id: str, fix_loop_id: str, **fields) -> dict:
        """Insert an attempt, or update the columns of an existing one."""
        values = {k: v for k, v in fields.items() if k in _FIX_ATTEMPT_FIELDS}
        try:
            attempt = self.session.get(FixAttempt, attempt_id)
            if attempt is None:
                attempt = FixAttempt(
                    id=attempt_id,
                    fix_loop_id=fix_loop_id,
                    created_at=datetime.now(UTC),
                    **values,
                )
                self.session.add(attempt)
            else:
                for key, value in values.items():
                    setattr(attempt, key, value)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return self.get(attempt_id)

    def get(self, attempt_id: str) -> dict | None:
        """Get an attempt, or None."""
        attempt = self.session.get(FixAttempt, attempt_id)
        return self._to_dict(attempt) if attempt else None

    def list_for_loop(self, fix_loop_id: str) -> list[dict]:
        """A loop's attempts in iteration order."""
        attempts = (
            self.session.query(FixAttempt)
            .filter(FixAttempt.fix_loop_id == fix_loop_id)
            .order_by(FixAttempt.iteration, FixAttempt.created_at)
            .all()
        )
        return [self._to_dict(a) for a in attempts]

    def list_for_finding(self, finding_id: str) -> list[dict]:
        """A finding's attempts across its loops, oldest first."""
        attempts = (
            self.session.query(FixAttempt)
            .filter(FixAttempt.finding_id == finding_id)
            .order_by(FixAttempt.created_at, FixAttempt.iteration)
            .all()
        )
        return [self._to_dict(a) for a in attempts]

    def _to_dict(self, attempt: FixAttempt) -> dict:
        return {
            "id": attempt.id,
            "fix_loop_id": attempt.fix_loop_id,
            **{k: getattr(attempt, k) for k in _FIX_ATTEMPT_FIELDS},
            "created_at": _serialize_datetime(attempt.created_at),
        }


_GUIDELINE_FIELDS = ("kind", "scope", "cue", "action", "metric_wording", "status")


class GuidelineRepository:
    """Stores guidelines with their evidence rows and the prompts that used them."""

    def __init__(self, session: Session):
        self.session = session

    def create(self, agent_id: str, *, evidence: list[dict], **fields) -> dict:
        """Insert a guideline and its evidence rows (finding_id, fix_attempt_id) in one commit."""
        now = datetime.now(UTC)
        guideline = Guideline(
            id=_ordered_id(),
            agent_id=agent_id,
            created_at=now,
            updated_at=now,
            **{k: v for k, v in fields.items() if k in _GUIDELINE_FIELDS},
        )
        try:
            self.session.add(guideline)
            self.session.flush()
            self._add_evidence(guideline.id, evidence)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return self.get(guideline.id)

    def get(self, guideline_id: str) -> dict | None:
        """Get a guideline with its evidence, or None."""
        guideline = self.session.get(Guideline, guideline_id)
        return self._to_dicts([guideline])[0] if guideline else None

    def get_many(self, guideline_ids: list[str]) -> list[dict]:
        """Get the guidelines with these IDs, in the order given, skipping missing ones."""
        rows = self.session.query(Guideline).filter(Guideline.id.in_(guideline_ids)).all()
        by_id = {d["id"]: d for d in self._to_dicts(rows)}
        return [by_id[i] for i in guideline_ids if i in by_id]

    def list_for_agent(self, agent_id: str, statuses: list[str] | None = None) -> list[dict]:
        """List an agent's guidelines, oldest first, optionally only those with these statuses."""
        query = self.session.query(Guideline).filter(Guideline.agent_id == agent_id)
        if statuses:
            query = query.filter(Guideline.status.in_(statuses))
        return self._to_dicts(query.order_by(Guideline.created_at, Guideline.id).all())

    def update(self, guideline_ids: list[str], **fields) -> list[dict]:
        """Set columns on these guidelines in one commit, returning those found."""
        values = {getattr(Guideline, k): v for k, v in fields.items() if k in _GUIDELINE_FIELDS}
        values[Guideline.updated_at] = datetime.now(UTC)
        try:
            self.session.query(Guideline).filter(Guideline.id.in_(guideline_ids)).update(
                values, synchronize_session=False
            )
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        self.session.expire_all()
        return self.get_many(guideline_ids)

    def add_evidence(self, guideline_id: str, evidence: list[dict]) -> dict | None:
        """Add evidence rows to a guideline; None if it is missing."""
        guideline = self.session.get(Guideline, guideline_id)
        if guideline is None:
            return None
        try:
            self._add_evidence(guideline_id, evidence)
            guideline.updated_at = datetime.now(UTC)
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return self.get(guideline_id)

    def withdraw_evidence(self, finding_ids: list[str]) -> list[str]:
        """Mark the live evidence rows from these findings withdrawn.

        Returns the IDs of the guidelines that lost evidence."""
        rows = (
            self.session.query(GuidelineEvidence)
            .filter(
                GuidelineEvidence.finding_id.in_(finding_ids),
                GuidelineEvidence.withdrawn_at.is_(None),
            )
            .all()
        )
        if not rows:
            return []
        now = datetime.now(UTC)
        try:
            for row in rows:
                row.withdrawn_at = now
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        return list(dict.fromkeys(row.guideline_id for row in rows))

    def add_uses(self, uses: list[dict]) -> None:
        """Record guidelines given to (`used`) or matching (`shadow`) a diagnosis or attempt."""
        if not uses:
            return
        try:
            for use in uses:
                self.session.add(
                    GuidelineUse(
                        id=_ordered_id(),
                        guideline_id=use["guideline_id"],
                        finding_id=use.get("finding_id"),
                        fix_attempt_id=use.get("fix_attempt_id"),
                        mode=use["mode"],
                    )
                )
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise

    def list_uses(self, guideline_ids: list[str]) -> list[dict]:
        """Uses of these guidelines, with the verdict and iteration of each use's attempt."""
        if not guideline_ids:
            return []
        rows = (
            self.session.query(GuidelineUse, FixAttempt.verdict, FixAttempt.iteration)
            .outerjoin(FixAttempt, FixAttempt.id == GuidelineUse.fix_attempt_id)
            .filter(GuidelineUse.guideline_id.in_(guideline_ids))
            .order_by(GuidelineUse.id)
            .all()
        )
        return [
            {
                "guideline_id": use.guideline_id,
                "finding_id": use.finding_id,
                "fix_attempt_id": use.fix_attempt_id,
                "mode": use.mode,
                "verdict": verdict,
                "iteration": iteration,
            }
            for use, verdict, iteration in rows
        ]

    def _add_evidence(self, guideline_id: str, evidence: list[dict]) -> None:
        for row in evidence:
            self.session.add(
                GuidelineEvidence(
                    id=_ordered_id(),
                    guideline_id=guideline_id,
                    finding_id=row.get("finding_id"),
                    fix_attempt_id=row.get("fix_attempt_id"),
                )
            )

    def _to_dicts(self, guidelines: list[Guideline]) -> list[dict]:
        if not guidelines:
            return []
        ids = [g.id for g in guidelines]
        evidence: dict[str, list[dict]] = {i: [] for i in ids}
        for row in (
            self.session.query(GuidelineEvidence)
            .filter(GuidelineEvidence.guideline_id.in_(ids))
            .order_by(GuidelineEvidence.id)
            .all()
        ):
            evidence[row.guideline_id].append(
                {
                    "id": row.id,
                    "finding_id": row.finding_id,
                    "fix_attempt_id": row.fix_attempt_id,
                    "withdrawn_at": _serialize_datetime(row.withdrawn_at),
                }
            )
        return [
            {
                "id": g.id,
                "agent_id": g.agent_id,
                **{k: getattr(g, k) for k in _GUIDELINE_FIELDS},
                "created_at": _serialize_datetime(g.created_at),
                "updated_at": _serialize_datetime(g.updated_at),
                "evidence": evidence[g.id],
            }
            for g in guidelines
        ]


class SkillRevisionRepository:
    """Stores each distinct rendering of an agent's improvement skill."""

    def __init__(self, session: Session):
        self.session = session

    def latest(self, agent_id: str) -> dict | None:
        """The agent's newest revision, or None."""
        row = (
            self.session.query(SkillRevision)
            .filter(SkillRevision.agent_id == agent_id)
            .order_by(SkillRevision.number.desc())
            .first()
        )
        return self._to_dict(row) if row else None

    def get(self, revision_id: str) -> dict | None:
        """Get a revision, or None."""
        row = self.session.get(SkillRevision, revision_id)
        return self._to_dict(row) if row else None

    def create(self, agent_id: str, *, content_hash: str, files: dict, notes: str) -> dict:
        """Insert the agent's next revision, or return the latest if it has this content.

        Numbering holds the agent's write lock, so concurrent renders never share a number."""
        with _agent_write_lock(self.session, agent_id):
            latest = self.latest(agent_id)
            if latest is not None and latest["content_hash"] == content_hash:
                return latest
            revision = SkillRevision(
                id=_ordered_id(),
                agent_id=agent_id,
                number=(latest["number"] if latest else 0) + 1,
                content_hash=content_hash,
                files=files,
                notes=notes,
                created_at=datetime.now(UTC),
            )
            try:
                self.session.add(revision)
                self.session.commit()
            except Exception:
                self.session.rollback()
                raise
            return self._to_dict(revision)

    def _to_dict(self, row: SkillRevision) -> dict:
        return {
            "id": row.id,
            "agent_id": row.agent_id,
            "number": row.number,
            "content_hash": row.content_hash,
            "files": row.files or {},
            "notes": row.notes or "",
            "created_at": _serialize_datetime(row.created_at),
        }
