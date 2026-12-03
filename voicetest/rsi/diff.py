"""Text-level differences between two agent graphs."""

from pydantic import BaseModel

from voicetest.models.agent import AgentGraph
from voicetest.models.anchor import AnchorKind


NODE_ADDED = "node_added"
NODE_REMOVED = "node_removed"
EDGE_ADDED = "edge_added"
EDGE_REMOVED = "edge_removed"


class GraphChange(BaseModel):
    kind: str
    node_id: str | None = None
    edge_id: str | None = None
    go_back_id: str | None = None
    snippet_name: str | None = None
    before: str | None = None
    after: str | None = None

    @property
    def key(self) -> tuple:
        return (self.kind, self.node_id, self.edge_id, self.go_back_id, self.snippet_name)


def _texts(graph: AgentGraph) -> dict[tuple, str]:
    texts: dict[tuple, str] = {
        (AnchorKind.GENERAL_PROMPT.value, None, None, None, None): graph.source_metadata.get(
            "general_prompt", ""
        )
    }
    for name, body in graph.snippets.items():
        texts[(AnchorKind.SNIPPET.value, None, None, None, name)] = body
    for node_id, node in graph.nodes.items():
        texts[(AnchorKind.NODE_PROMPT.value, node_id, None, None, None)] = node.state_prompt
        for transition in node.transitions:
            key = (AnchorKind.EDGE_CONDITION.value, node_id, transition.id, None, None)
            texts[key] = transition.condition.value
        setting = node.global_node_setting
        if setting is not None:
            texts[(AnchorKind.GLOBAL_ENTRY.value, node_id, None, None, None)] = setting.condition
            for go_back in setting.go_back_conditions:
                key = (AnchorKind.GO_BACK.value, node_id, None, go_back.id, None)
                texts[key] = go_back.condition.value
    return texts


def _edges(graph: AgentGraph) -> dict[tuple[str, str | None], str]:
    return {
        (node_id, t.id): t.target_node_id
        for node_id, node in graph.nodes.items()
        for t in node.transitions
    }


def _change(key: tuple, before: str | None, after: str | None) -> GraphChange:
    kind, node_id, edge_id, go_back_id, snippet_name = key
    return GraphChange(
        kind=kind,
        node_id=node_id,
        edge_id=edge_id,
        go_back_id=go_back_id,
        snippet_name=snippet_name,
        before=before,
        after=after,
    )


def graph_diff(before: AgentGraph, after: AgentGraph) -> list[GraphChange]:
    """List changed prompts, conditions and snippets, and added or removed nodes and edges."""
    changes: list[GraphChange] = []
    for node_id in after.nodes.keys() - before.nodes.keys():
        changes.append(GraphChange(kind=NODE_ADDED, node_id=node_id))
    for node_id in before.nodes.keys() - after.nodes.keys():
        changes.append(GraphChange(kind=NODE_REMOVED, node_id=node_id))

    before_edges, after_edges = _edges(before), _edges(after)
    for node_id, edge_id in after_edges.keys() - before_edges.keys():
        changes.append(
            GraphChange(
                kind=EDGE_ADDED,
                node_id=node_id,
                edge_id=edge_id,
                after=after_edges[(node_id, edge_id)],
            )
        )
    for node_id, edge_id in before_edges.keys() - after_edges.keys():
        changes.append(
            GraphChange(
                kind=EDGE_REMOVED,
                node_id=node_id,
                edge_id=edge_id,
                before=before_edges[(node_id, edge_id)],
            )
        )

    before_texts, after_texts = _texts(before), _texts(after)
    for key in before_texts.keys() | after_texts.keys():
        old, new = before_texts.get(key), after_texts.get(key)
        if old != new:
            changes.append(_change(key, old, new))

    return sorted(changes, key=lambda c: tuple(part or "" for part in c.key))
