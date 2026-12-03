"""Agent version service: every agent graph write becomes an immutable version."""

from collections.abc import Callable
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

from voicetest.exceptions import PromoteRefusedError
from voicetest.exceptions import ReadOnlyAgentError
from voicetest.exceptions import RoundTripError
from voicetest.exceptions import VersionConflictError
from voicetest.exporters.graph_viz import build_plot
from voicetest.exporters.registry import ExporterRegistry
from voicetest.importers.registry import ImporterRegistry
from voicetest.models.agent import AgentGraph
from voicetest.models.diagnosis import PromptChange
from voicetest.models.plot import AgentPlot
from voicetest.rsi.apply import apply_changes
from voicetest.rsi.diff import graph_diff
from voicetest.storage.repositories import AgentRepository
from voicetest.storage.repositories import AgentVersionRepository
from voicetest.storage.repositories import backfill_node_types
from voicetest.util.pathutil import resolve_path


KIND_SAVED = "saved"
KIND_CANDIDATE = "candidate"

ORIGIN_IMPORT = "import"
ORIGIN_EDIT = "edit"
ORIGIN_FILE = "file"
ORIGIN_FIX = "fix"
ORIGIN_REVERT = "revert"
ORIGIN_MIGRATION = "migration"

CREATED_BY_API = "api"
CREATED_BY_CLI = "cli"
CREATED_BY_FIX_LOOP = "fix_loop"
CREATED_BY_UI = "ui"

ACTOR: ContextVar[str] = ContextVar("voicetest_actor", default=CREATED_BY_API)

_SOURCE_TYPE_TO_FORMAT: dict[str, str] = {"retell": "retell-cf"}

GraphMutation = Callable[[AgentGraph], AgentGraph | None]


def content_hash(graph: AgentGraph) -> str:
    """Hash of a graph's canonical JSON, after validation has filled edge IDs."""
    canonical = json.dumps(graph.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _bytes_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _validated(graph: AgentGraph) -> AgentGraph:
    return AgentGraph.model_validate(graph.model_dump())


class _State:
    def __init__(
        self,
        graph: AgentGraph,
        version: dict | None,
        source: bytes | None = None,
        path: Path | None = None,
        previous: dict | None = None,
    ):
        self.graph = graph
        self.version = version
        self.source = source
        self.path = path
        self.previous = previous

    @property
    def source_hash(self) -> str | None:
        return _bytes_hash(self.source) if self.source is not None else None


class AgentVersionService:
    """Loads agents through their versions and records every graph write as a new version."""

    def __init__(
        self,
        agent_repo: AgentRepository,
        version_repo: AgentVersionRepository,
        importer_registry: ImporterRegistry,
        exporter_registry: ExporterRegistry,
    ):
        self._agents = agent_repo
        self._versions = version_repo
        self._importers = importer_registry
        self._exporters = exporter_registry

    def load(self, agent_id: str) -> tuple[dict, AgentGraph, dict]:
        """Return the agent, its current graph and the version that graph came from.

        A linked agent whose file changed outside voicetest gets an `origin=file`
        version first; a database agent with no versions yet gets an
        `origin=migration` version from its stored graph."""
        agent = self._require_agent(agent_id)
        with self._versions.read_lock(agent_id):
            state = self._read_state(agent)
            if state.version is None:
                with self._versions.locked(agent_id):
                    state = self._current_state(agent)
        return agent, state.graph, state.version

    def commit(
        self,
        agent_id: str,
        base_version_id: str | None,
        mutate: GraphMutation,
        origin: str = ORIGIN_EDIT,
        created_by: str | None = None,
        fix_attempt_id: str | None = None,
    ) -> tuple[AgentGraph, dict]:
        """Apply mutate to the current graph and store the result as the new current version.

        Raises VersionConflictError when base_version_id is not current, except
        for fixes, which are re-applied to the current graph. Writes linked files
        atomically. Returns the current version unchanged when content is identical."""
        agent = self._require_agent(agent_id)
        with self._versions.locked(agent_id):
            state = self._current_state(agent, record_missing=origin != ORIGIN_IMPORT)
            current = state.version
            if (
                base_version_id is not None
                and current is not None
                and base_version_id != current["id"]
                and origin != ORIGIN_FIX
            ):
                raise VersionConflictError(
                    f"Agent changed since version {base_version_id}; "
                    f"current version is {current['id']}"
                )

            working = state.graph.model_copy(deep=True)
            mutated = mutate(working)
            graph = _validated(mutated if mutated is not None else working)
            new_hash = content_hash(graph)
            if current is not None and new_hash == current["content_hash"]:
                return graph, current

            source, source_hash = state.source, state.source_hash
            if state.path is not None and new_hash != content_hash(state.graph):
                graph, source = self._write_linked(state, graph)
                source_hash = _bytes_hash(source)
                new_hash = content_hash(graph)

            version = self._versions.insert(
                agent_id,
                graph_json=graph.model_dump_json(),
                content_hash=new_hash,
                kind=KIND_SAVED,
                origin=origin,
                created_by=created_by or ACTOR.get(),
                parent_id=current["id"] if current else None,
                source=source,
                source_hash=source_hash,
                fix_attempt_id=fix_attempt_id,
            )
        return graph, version

    def create_candidate(
        self,
        agent_id: str,
        base_version_id: str,
        graph: AgentGraph,
        fix_attempt_id: str | None = None,
        created_by: str = CREATED_BY_FIX_LOOP,
    ) -> dict:
        """Store a graph as a candidate version that is never current and never written to disk."""
        self._require_agent(agent_id)
        graph = _validated(graph)
        with self._versions.locked(agent_id):
            return self._versions.insert(
                agent_id,
                graph_json=graph.model_dump_json(),
                content_hash=content_hash(graph),
                kind=KIND_CANDIDATE,
                origin=ORIGIN_FIX,
                created_by=created_by,
                parent_id=base_version_id,
                fix_attempt_id=fix_attempt_id,
                make_current=False,
            )

    def promote(
        self,
        agent_id: str,
        base_version_id: str,
        changes: list[PromptChange],
        fix_attempt_id: str | None = None,
        created_by: str | None = None,
    ) -> tuple[AgentGraph, dict]:
        """Save a fix's changes as a new saved version on top of the current version.

        The changes are re-applied to the current graph, so a fix still saves after
        unrelated edits; raises PromoteRefusedError if any change no longer applies."""

        def apply(graph: AgentGraph) -> AgentGraph:
            modified, _applied, skipped = apply_changes(graph, changes)
            if skipped:
                reasons = ", ".join(s.reason for s in skipped)
                raise PromoteRefusedError(
                    f"{len(skipped)} change(s) no longer apply to the current version: {reasons}",
                    skipped,
                )
            return modified

        return self.commit(
            agent_id,
            base_version_id,
            apply,
            origin=ORIGIN_FIX,
            created_by=created_by,
            fix_attempt_id=fix_attempt_id,
        )

    def revert(
        self, agent_id: str, version_id: str, created_by: str | None = None
    ) -> tuple[AgentGraph, dict]:
        """Make an earlier version's content current again, as a new `revert` version.

        Linked agents get that version's recorded file bytes written back verbatim."""
        agent = self._require_agent(agent_id)
        target = self._versions.get(version_id)
        if target is None or target["agent_id"] != agent_id:
            raise ValueError(f"Version not found: {version_id}")
        target_graph = self._version_graph(version_id)

        with self._versions.locked(agent_id):
            state = self._current_state(agent)
            current = state.version
            graph, source = target_graph, None
            if state.path is not None:
                self._require_writable(state)
                recorded = self._versions.get_source(version_id)
                if recorded is None:
                    graph, source = self._write_linked(state, target_graph)
                elif _bytes_hash(recorded) == state.source_hash:
                    return state.graph, current
                else:
                    graph, source = self._replace_file(state, recorded)
            elif target["content_hash"] == current["content_hash"]:
                return state.graph, current

            return graph, self._versions.insert(
                agent_id,
                graph_json=graph.model_dump_json(),
                content_hash=content_hash(graph),
                kind=KIND_SAVED,
                origin=ORIGIN_REVERT,
                created_by=created_by or ACTOR.get(),
                parent_id=current["id"],
                source=source,
                source_hash=_bytes_hash(source) if source is not None else None,
            )

    def find_version(self, agent_id: str, graph: AgentGraph) -> dict | None:
        """Find the agent's newest version whose content matches graph, if any."""
        return self._versions.find_by_content_hash(agent_id, content_hash(_validated(graph)))

    def list_versions(self, agent_id: str) -> list[dict]:
        """List an agent's versions, newest first, without graphs."""
        self._require_agent(agent_id)
        return self._versions.list_for_agent(agent_id)

    def get_version(self, version_id: str) -> dict:
        """Get one version with its graph."""
        version = self._versions.get(version_id)
        if version is None:
            raise ValueError(f"Version not found: {version_id}")
        return {**version, "graph": self._version_graph(version_id).model_dump(mode="json")}

    def graph_at(self, agent_id: str, version_id: str | None = None) -> tuple[dict, AgentGraph]:
        """Return an agent version and its graph; the current version when version_id is None."""
        if version_id is None:
            _agent, graph, version = self.load(agent_id)
            return version, graph
        self._require_agent(agent_id)
        version = self._versions.get(version_id)
        if version is None or version["agent_id"] != agent_id:
            raise ValueError(f"Version not found: {version_id}")
        return version, self._version_graph(version_id)

    def plot(self, agent_id: str, version_id: str | None = None) -> AgentPlot:
        """Mermaid plot of an agent version, with its drawn nodes and edges mapped to the graph."""
        version, graph = self.graph_at(agent_id, version_id)
        return AgentPlot(
            **build_plot(graph).model_dump(),
            agent_id=agent_id,
            version_id=version["id"] if version else None,
            version_number=version["number"] if version else None,
        )

    def diff(self, agent_id: str, from_version_id: str, to_version_id: str) -> list[dict]:
        """List what changed between two of an agent's versions."""
        graphs = []
        for version_id in (from_version_id, to_version_id):
            version = self._versions.get(version_id)
            if version is None or version["agent_id"] != agent_id:
                raise ValueError(f"Version not found: {version_id}")
            graphs.append(self._version_graph(version_id))
        return [change.model_dump() for change in graph_diff(graphs[0], graphs[1])]

    def _require_agent(self, agent_id: str) -> dict:
        agent = self._agents.get(agent_id)
        if not agent:
            raise ValueError(f"Agent not found: {agent_id}")
        return agent

    def _version_graph(self, version_id: str) -> AgentGraph:
        return AgentGraph.model_validate_json(self._versions.get_graph_json(version_id))

    def _linked_path(self, agent: dict) -> Path | None:
        source_path = agent.get("source_path")
        if not source_path:
            return None
        path = resolve_path(source_path)
        if not path.exists():
            raise FileNotFoundError(f"Agent file not found: {path}")
        return path

    def _read_state(self, agent: dict) -> _State:
        current = self._versions.get_current(agent["id"])
        path = self._linked_path(agent)
        if path is None:
            if current is None:
                return _State(self._stored_graph(agent["id"]), None)
            return _State(self._version_graph(current["id"]), current)
        source = path.read_bytes()
        if current is not None and current["source_hash"] == _bytes_hash(source):
            return _State(self._version_graph(current["id"]), current, source, path)
        return _State(self._importers.import_agent(path), None, source, path, previous=current)

    def _current_state(self, agent: dict, record_missing: bool = True) -> _State:
        state = self._read_state(agent)
        if state.version is not None:
            return state
        state.graph = _validated(state.graph)
        if not record_missing and state.previous is None:
            return state
        state.version = self._versions.insert(
            agent["id"],
            graph_json=state.graph.model_dump_json(),
            content_hash=content_hash(state.graph),
            kind=KIND_SAVED,
            origin=ORIGIN_FILE if state.path is not None else ORIGIN_MIGRATION,
            created_by=ACTOR.get(),
            parent_id=state.previous["id"] if state.previous else None,
            source=state.source,
            source_hash=state.source_hash,
        )
        return state

    def _stored_graph(self, agent_id: str) -> AgentGraph:
        stored = self._agents.get_graph_json(agent_id)
        if not stored:
            raise ValueError(f"Agent {agent_id} has neither source_path nor graph_json")
        data = json.loads(stored)
        backfill_node_types(data)
        return AgentGraph.model_validate(data)

    def _require_writable(self, state: _State) -> None:
        if self._linked_format(state.graph) is None:
            raise ReadOnlyAgentError(
                f"Linked agent file {state.path} is read-only in voicetest: there is no JSON "
                f"exporter for its source type {state.graph.source_type!r}. Edit the file directly."
            )

    def _linked_format(self, graph: AgentGraph) -> str | None:
        format_id = _SOURCE_TYPE_TO_FORMAT.get(graph.source_type, graph.source_type)
        exporter = self._exporters.get(format_id)
        if exporter is None or not exporter.get_info().ext.endswith("json"):
            return None
        return format_id

    def _write_linked(self, state: _State, graph: AgentGraph) -> tuple[AgentGraph, bytes]:
        self._require_writable(state)
        exported = json.loads(self._exporters.export(graph, self._linked_format(state.graph)))
        data = (json.dumps(exported, indent=2) + "\n").encode()
        changed = {change.key for change in graph_diff(state.graph, graph)}
        return self._replace_file(state, data, expected=graph, changed=changed)

    def _replace_file(
        self,
        state: _State,
        data: bytes,
        expected: AgentGraph | None = None,
        changed: set[tuple] | None = None,
    ) -> tuple[AgentGraph, bytes]:
        path = state.path
        if not os.access(path, os.W_OK):
            raise ReadOnlyAgentError(f"Cannot write to linked file: {path}")
        temp = path.with_name(f".{path.stem}.{uuid4().hex}.tmp{path.suffix}")
        try:
            try:
                temp.write_bytes(data)
                os.chmod(temp, path.stat().st_mode)
            except PermissionError:
                raise ReadOnlyAgentError(f"Cannot write to linked file: {path}") from None
            reimported = _validated(self._importers.import_agent(temp))
            if expected is not None and changed:
                lost = changed & {c.key for c in graph_diff(expected, reimported)}
                if lost:
                    kinds = ", ".join(sorted({key[0] for key in lost}))
                    raise RoundTripError(
                        f"Changes to {kinds} would not survive saving to {path.name}; "
                        "the file was left unchanged"
                    )
            if _bytes_hash(path.read_bytes()) != state.source_hash:
                raise VersionConflictError(
                    f"Linked file {path} changed on disk while saving; reload and try again"
                )
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
        return reimported, data
