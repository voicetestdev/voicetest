"""Agent service for import/export and CRUD operations."""

import json
from pathlib import Path
from typing import Any

from voicetest.exceptions import AnchorNotFoundError
from voicetest.exceptions import InvalidAnchorError
from voicetest.exporters.registry import ExporterRegistry
from voicetest.importers.registry import ImporterRegistry
from voicetest.models.agent import AgentGraph
from voicetest.models.agent import GlobalNodeSetting
from voicetest.models.agent import GoBackCondition
from voicetest.models.agent import MetricsConfig
from voicetest.models.agent import TransitionCondition
from voicetest.models.anchor import Anchor
from voicetest.models.anchor import AnchorKind
from voicetest.models.test_case import StartSpeaker
from voicetest.rsi.anchors import complete_anchor
from voicetest.rsi.anchors import resolve
from voicetest.rsi.anchors import set_text
from voicetest.services.versions import ORIGIN_IMPORT
from voicetest.services.versions import ORIGIN_MIGRATION
from voicetest.services.versions import AgentVersionService
from voicetest.storage.linked_file import check_file
from voicetest.storage.linked_file import compute_etag
from voicetest.storage.repositories import AgentRepository
from voicetest.storage.repositories import backfill_node_types
from voicetest.util.pathutil import resolve_file
from voicetest.util.templating import extract_graph_variables
from voicetest.util.templating import render_graph


class AgentService:
    """Manages agent import/export and persistence."""

    def __init__(
        self,
        agent_repo: AgentRepository,
        importer_registry: ImporterRegistry,
        exporter_registry: ExporterRegistry,
        version_service: AgentVersionService,
    ):
        self._repo = agent_repo
        self._importers = importer_registry
        self._exporters = exporter_registry
        self._versions = version_service

    async def import_agent(
        self,
        config: str | Path | dict,
        source: str | None = None,
    ) -> AgentGraph:
        """Import agent config from any supported source."""
        return self._importers.import_agent(config, source_type=source)

    async def export_agent(
        self,
        graph: AgentGraph,
        format: str,
        output: Path | None = None,
        expanded: bool = False,
    ) -> str:
        """Export agent graph to specified format."""
        if expanded and graph.snippets:
            graph = render_graph(graph)
        content = self._exporters.export(graph, format)

        if output:
            output.write_text(content)

        return content

    def list_agents(self) -> list[dict]:
        """List all agents."""
        return self._repo.list_all()

    def get_agent(self, agent_id: str) -> dict | None:
        """Get agent by ID."""
        return self._repo.get(agent_id)

    def create_agent(
        self,
        name: str,
        config: dict[str, Any] | None = None,
        path: str | None = None,
        source: str | None = None,
    ) -> dict:
        """Create an agent from config dict or file path, with its first version."""
        if not config and not path:
            raise ValueError("Either config or path is required")

        absolute_path: str | None = None
        if path:
            resolved = resolve_file(path)
            resolved.read_text()  # validates access  # nosec - path validated by resolve_file()
            absolute_path = str(resolved)

        import_source = absolute_path if absolute_path else config
        graph = self._importers.import_agent(import_source, source_type=source)

        agent = self._repo.create(
            name=name,
            source_type=graph.source_type,
            source_path=absolute_path,
            graph_json=graph.model_dump_json(),
        )
        return self._record_import(agent["id"])

    def create_agent_from_graph(self, name: str, graph: AgentGraph) -> dict:
        """Create a database agent from an already-imported graph, with its first version."""
        agent = self._repo.create(
            name=name,
            source_type=graph.source_type,
            graph_json=graph.model_dump_json(),
        )
        return self._record_import(agent["id"])

    def register_linked_agent(self, path: Path, tests_paths: list[str] | None = None) -> dict:
        """Register a linked agent file once, keeping its tests paths current."""
        for agent in self._repo.list_all():
            if agent.get("source_path") == str(path):
                if tests_paths and agent.get("tests_paths") != tests_paths:
                    return self._repo.update(agent["id"], tests_paths=tests_paths)
                return agent

        agent = self._repo.create(
            name=path.stem,
            source_type="linked",
            source_path=str(path),
            tests_paths=tests_paths,
        )
        return self._record_import(agent["id"])

    def _record_import(self, agent_id: str) -> dict:
        self._versions.commit(agent_id, None, lambda graph: graph, origin=ORIGIN_IMPORT)
        return self._repo.get(agent_id)

    def update_agent(
        self,
        agent_id: str,
        name: str | None = None,
        default_model: str | None = None,
        graph_json: str | None = None,
        base_version_id: str | None = None,
    ) -> dict:
        """Update an agent's name, model, or graph; graph changes become a new version."""
        agent = self._repo.get(agent_id)
        if not agent:
            raise ValueError(f"Agent not found: {agent_id}")

        if graph_json is not None:
            replacement = AgentGraph.model_validate_json(graph_json)
            self._versions.commit(agent_id, base_version_id, lambda _graph: replacement)
        elif default_model is not None:

            def set_model(graph: AgentGraph) -> AgentGraph:
                graph.default_model = default_model or None
                return graph

            self._versions.commit(agent_id, base_version_id, set_model)

        if name is not None:
            return self._repo.update(agent_id, name=name)
        return self._repo.get(agent_id)

    def delete_agent(self, agent_id: str) -> None:
        """Delete an agent by ID."""
        self._repo.delete(agent_id)

    def migrate_node_types(self) -> dict:
        """Backfill `node_type` on stored graphs that predate the required field.

        Each agent that needed it gets an `origin=migration` version."""
        stored = self._repo.list_stored_graphs()
        agents_updated = 0
        nodes_updated = 0
        for agent_id, graph_json in stored:
            data = json.loads(graph_json)
            touched = backfill_node_types(data)
            if not touched:
                continue
            migrated = AgentGraph.model_validate(data)
            self._versions.commit(
                agent_id, None, lambda _graph, g=migrated: g, origin=ORIGIN_MIGRATION
            )
            agents_updated += 1
            nodes_updated += touched
        return {
            "agents_scanned": len(stored),
            "agents_updated": agents_updated,
            "nodes_updated": nodes_updated,
        }

    def load_graph(self, agent_id: str) -> tuple[dict, AgentGraph]:
        """Load agent record and its current graph."""
        agent, graph, _version = self._versions.load(agent_id)
        return agent, graph

    def get_graph_with_etag(
        self, agent_id: str, if_none_match: str | None = None
    ) -> tuple[AgentGraph | None, str | None, bool]:
        """Get agent graph with ETag support.

        Returns (graph_or_none, etag, not_modified). When not_modified is True,
        graph is None so the client can use its cached version."""
        agent = self._repo.get(agent_id)
        if not agent:
            raise ValueError(f"Agent not found: {agent_id}")

        source_path = agent.get("source_path")
        if source_path:
            _mtime, etag = check_file(source_path, agent_id)
        else:
            etag = compute_etag(agent_id, agent.get("updated_at", ""))

        if if_none_match and if_none_match == etag:
            return None, etag, True

        _agent, graph = self.load_graph(agent_id)
        return graph, etag, False

    def get_variables(self, agent_id: str) -> list[str]:
        """Extract dynamic variable names from the agent's model-facing text."""
        _agent, graph = self.load_graph(agent_id)
        return extract_graph_variables(graph)

    def update_prompt(
        self, agent_id: str, prompt_text: str, anchor: Anchor | None = None
    ) -> AgentGraph:
        """Replace the text an anchor points at; the general prompt when no anchor is given.

        Edge anchors given a source node and target resolve to the first edge between
        them. Anchors that point at nothing editable are rejected."""
        anchor = anchor or Anchor(kind=AnchorKind.GENERAL_PROMPT)

        def edit(graph: AgentGraph) -> AgentGraph:
            completed = complete_anchor(anchor, graph)
            if completed is None:
                raise InvalidAnchorError(f"Incomplete {anchor.kind.value} anchor")
            if not completed.editable:
                raise InvalidAnchorError(f"Anchor is not editable: {completed.label}")
            if resolve(completed, graph).status == "stale":
                raise AnchorNotFoundError(f"Not found: {completed.label}")
            set_text(graph, completed, prompt_text)
            return graph

        graph, _version = self._versions.commit(agent_id, None, edit)
        return graph

    def update_metadata(self, agent_id: str, updates: dict[str, Any]) -> AgentGraph:
        """Merge updates into an agent's source_metadata."""

        def edit(graph: AgentGraph) -> AgentGraph:
            graph.source_metadata.update(updates)
            return graph

        graph, _version = self._versions.commit(agent_id, None, edit)
        return graph

    def update_global_node_setting(
        self,
        agent_id: str,
        node_id: str,
        setting: dict[str, Any] | None,
    ) -> AgentGraph:
        """Set or remove a node's global_node_setting."""

        def edit(graph: AgentGraph) -> AgentGraph:
            node = graph.get_node(node_id)
            if not node:
                raise ValueError(f"Node not found: {node_id}")
            if setting is None:
                node.global_node_setting = None
                return graph
            go_backs = [
                GoBackCondition(
                    id=gb["id"],
                    condition=TransitionCondition(type="llm_prompt", value=gb["condition"]),
                )
                for gb in setting.get("go_back_conditions", [])
            ]
            node.global_node_setting = GlobalNodeSetting(
                condition=setting["condition"],
                go_back_conditions=go_backs,
            )
            return graph

        graph, _version = self._versions.commit(agent_id, None, edit)
        return graph

    def get_metrics_config(self, agent_id: str) -> MetricsConfig:
        """Get an agent's metrics configuration."""
        return self._repo.get_metrics_config(agent_id)

    def update_metrics_config(self, agent_id: str, config: MetricsConfig) -> MetricsConfig:
        """Update an agent's metrics configuration."""
        self._repo.update_metrics_config(agent_id, config)
        return config

    def get_start_speaker(self, agent_id: str) -> StartSpeaker | None:
        agent = self._repo.get(agent_id)
        return agent.get("start_speaker") if agent else None

    def update_start_speaker(
        self, agent_id: str, start_speaker: StartSpeaker | None
    ) -> StartSpeaker | None:
        self._repo.update_start_speaker(agent_id, start_speaker)
        return start_speaker
