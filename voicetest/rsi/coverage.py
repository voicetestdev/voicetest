"""Which nodes and edges of an agent graph results reached, and where findings sit on it."""

from collections.abc import Iterable

from pydantic import BaseModel

from voicetest.models.agent import AgentGraph
from voicetest.models.anchor import Anchor
from voicetest.models.anchor import AnchorKind
from voicetest.models.plot import ElementCoverage
from voicetest.rsi.anchors import resolve


class Visit(BaseModel):
    """The nodes one result passed through, in order, and whether it was a test."""

    nodes_visited: list[str]
    is_test: bool


class Placement(BaseModel):
    """Where an anchor is drawn: on a node, on an edge, or nowhere."""

    node_id: str | None = None
    edge_id: str | None = None
    stale: bool = False


def traversed_edges(graph: AgentGraph, nodes_visited: list[str]) -> list[str]:
    """Edge IDs walked between consecutive visited nodes.

    A step counts for a transition when exactly one of the source's transitions
    leads to the next node, and for a go-back condition when the source is a
    global node with exactly one go-back condition and no transition to that node.
    Ambiguous steps and entries into global nodes count for no edge."""
    edges: list[str] = []
    for source_id, target_id in zip(nodes_visited, nodes_visited[1:], strict=False):
        source = graph.get_node(source_id)
        if source is None:
            continue
        candidates = [t.id for t in source.transitions if t.target_node_id == target_id]
        if len(candidates) == 1:
            edges.append(candidates[0])
            continue
        setting = source.global_node_setting
        if not candidates and setting is not None and len(setting.go_back_conditions) == 1:
            edges.append(setting.go_back_conditions[0].id)
    return edges


def visit_coverage(
    graph: AgentGraph, visits: Iterable[Visit]
) -> tuple[dict[str, ElementCoverage], dict[str, ElementCoverage]]:
    """Count, per node and per edge, the results that reached it at least once."""
    nodes: dict[str, ElementCoverage] = {}
    edges: dict[str, ElementCoverage] = {}
    for visit in visits:
        reached_nodes = {n for n in visit.nodes_visited if n in graph.nodes}
        reached_edges = set(traversed_edges(graph, visit.nodes_visited))
        for table, keys in ((nodes, reached_nodes), (edges, reached_edges)):
            for key in keys:
                entry = table.setdefault(key, ElementCoverage())
                entry.results += 1
                if visit.is_test:
                    entry.tests += 1
                else:
                    entry.calls += 1
    return nodes, edges


def place(anchor: Anchor, graph: AgentGraph) -> Placement:
    """Where an anchor is drawn on the plot of graph, marked stale when it no longer resolves."""
    stale = resolve(anchor, graph).status == "stale"
    match anchor.kind:
        case AnchorKind.EDGE_CONDITION:
            if not stale and anchor.edge_id:
                return Placement(edge_id=anchor.edge_id)
            return _on_node(anchor.node_id, graph, stale)
        case AnchorKind.GO_BACK:
            if not stale and anchor.go_back_id:
                return Placement(edge_id=anchor.go_back_id)
            return _on_node(anchor.node_id, graph, stale)
        case AnchorKind.NODE_PROMPT | AnchorKind.GLOBAL_ENTRY | AnchorKind.MISSING_EDGE:
            return _on_node(anchor.node_id, graph, stale)
        case _:
            return Placement(stale=stale)


def _on_node(node_id: str | None, graph: AgentGraph, stale: bool) -> Placement:
    if node_id and node_id in graph.nodes:
        return Placement(node_id=node_id, stale=stale)
    return Placement(stale=stale)
