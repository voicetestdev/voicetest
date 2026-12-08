"""Snippet service: CRUD and DRY analysis for agent prompt snippets."""

from typing import Any

from voicetest.models.agent import AgentGraph
from voicetest.services.agents import AgentService
from voicetest.services.versions import AgentVersionService
from voicetest.util.snippets import suggest_snippets


class SnippetService:
    """Manages snippets and DRY analysis for agent prompts."""

    def __init__(self, agent_service: AgentService, version_service: AgentVersionService):
        self._agents = agent_service
        self._versions = version_service

    def get_snippets(self, agent_id: str) -> dict[str, str]:
        """Get all snippets defined for an agent."""
        _agent, graph = self._agents.load_graph(agent_id)
        return graph.snippets

    def update_all_snippets(self, agent_id: str, snippets: dict[str, str]) -> dict[str, str]:
        """Replace all snippets for an agent."""

        def edit(graph: AgentGraph) -> AgentGraph:
            graph.snippets = snippets
            return graph

        graph, _version = self._versions.commit(agent_id, None, edit)
        return graph.snippets

    def update_snippet(self, agent_id: str, name: str, text: str) -> dict[str, str]:
        """Create or update a single snippet."""

        def edit(graph: AgentGraph) -> AgentGraph:
            graph.snippets[name] = text
            return graph

        graph, _version = self._versions.commit(agent_id, None, edit)
        return graph.snippets

    def delete_snippet(self, agent_id: str, name: str) -> dict[str, str]:
        """Delete a single snippet."""

        def edit(graph: AgentGraph) -> AgentGraph:
            if name not in graph.snippets:
                raise ValueError(f"Snippet not found: {name}")
            del graph.snippets[name]
            return graph

        graph, _version = self._versions.commit(agent_id, None, edit)
        return graph.snippets

    def analyze_dry(self, agent_id: str) -> dict[str, Any]:
        """Run auto-DRY analysis on an agent's prompts."""
        _agent, graph = self._agents.load_graph(agent_id)
        result = suggest_snippets(graph)
        return {
            "exact": [{"text": m.text, "locations": m.locations} for m in result.exact],
            "fuzzy": [
                {"texts": m.texts, "locations": m.locations, "similarity": m.similarity}
                for m in result.fuzzy
            ],
        }

    def apply_snippets(self, agent_id: str, snippets: list[dict[str, str]]) -> AgentGraph:
        """Apply snippets: add to graph and replace occurrences in prompts with {%name%} refs."""

        def edit(graph: AgentGraph) -> AgentGraph:
            for snippet in snippets:
                name = snippet["name"]
                text = snippet["text"]
                graph.snippets[name] = text

                ref = "{%" + name + "%}"

                general_prompt = graph.source_metadata.get("general_prompt", "")
                if text in general_prompt:
                    graph.source_metadata["general_prompt"] = general_prompt.replace(text, ref)

                for node in graph.nodes.values():
                    if text in node.state_prompt:
                        node.state_prompt = node.state_prompt.replace(text, ref)
            return graph

        graph, _version = self._versions.commit(agent_id, None, edit)
        return graph
