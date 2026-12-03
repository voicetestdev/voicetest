"""Resolving, editing and parsing anchors against an agent graph."""

from typing import Literal

from pydantic import BaseModel

from voicetest.models.agent import AgentGraph
from voicetest.models.agent import AgentNode
from voicetest.models.agent import GoBackCondition
from voicetest.models.agent import Transition
from voicetest.models.anchor import Anchor
from voicetest.models.anchor import AnchorKind


class Resolution(BaseModel):
    """An anchor resolved against a graph: its current text, or stale.

    A resolution that is not editable can be diagnosed but never changed by a fix."""

    status: Literal["resolved", "stale"]
    text: str | None = None
    editable: bool = True


STALE = Resolution(status="stale")


def _find_edge(graph: AgentGraph, anchor: Anchor) -> tuple[AgentNode, Transition] | None:
    if anchor.edge_id is None:
        return None
    if anchor.node_id is None:
        return graph.find_transition(anchor.edge_id)
    node = graph.get_node(anchor.node_id)
    if node is None:
        return None
    transition = next((t for t in node.transitions if t.id == anchor.edge_id), None)
    return (node, transition) if transition else None


def _find_go_back(graph: AgentGraph, anchor: Anchor) -> GoBackCondition | None:
    nodes = [graph.get_node(anchor.node_id)] if anchor.node_id else graph.global_nodes
    for node in nodes:
        if node is None or node.global_node_setting is None:
            continue
        for go_back in node.global_node_setting.go_back_conditions:
            if go_back.id == anchor.go_back_id:
                return go_back
    return None


def resolve(
    anchor: Anchor, graph: AgentGraph, dynamic_variables: dict[str, str] | None = None
) -> Resolution:
    """Resolve an anchor to its current text, or stale if what it points at is gone.

    A dynamic variable resolves to its value in dynamic_variables, when given, and is
    never editable: its content is defined outside voicetest."""
    match anchor.kind:
        case AnchorKind.GENERAL_PROMPT:
            return Resolution(
                status="resolved", text=graph.source_metadata.get("general_prompt") or ""
            )
        case AnchorKind.NODE_PROMPT:
            node = graph.get_node(anchor.node_id) if anchor.node_id else None
            return Resolution(status="resolved", text=node.state_prompt) if node else STALE
        case AnchorKind.EDGE_CONDITION:
            found = _find_edge(graph, anchor)
            if found is None:
                return STALE
            _node, transition = found
            if anchor.target_node_id and transition.target_node_id != anchor.target_node_id:
                return STALE
            return Resolution(status="resolved", text=transition.condition.value)
        case AnchorKind.GLOBAL_ENTRY:
            node = graph.get_node(anchor.node_id) if anchor.node_id else None
            if node is None or node.global_node_setting is None:
                return STALE
            return Resolution(status="resolved", text=node.global_node_setting.condition)
        case AnchorKind.GO_BACK:
            go_back = _find_go_back(graph, anchor)
            return Resolution(status="resolved", text=go_back.condition.value) if go_back else STALE
        case AnchorKind.SNIPPET:
            if anchor.snippet_name not in graph.snippets:
                return STALE
            return Resolution(status="resolved", text=graph.snippets[anchor.snippet_name])
        case AnchorKind.MISSING_EDGE:
            node = graph.get_node(anchor.node_id) if anchor.node_id else None
            return Resolution(status="resolved", editable=False) if node else STALE
        case AnchorKind.DYNAMIC_VARIABLE:
            value = (dynamic_variables or {}).get(anchor.variable_name or "")
            text = str(value) if value is not None else None
            return Resolution(status="resolved", text=text, editable=False)


def set_text(graph: AgentGraph, anchor: Anchor, text: str) -> None:
    """Replace the text an anchor points at, in place."""
    resolution = resolve(anchor, graph)
    if resolution.status == "stale":
        raise ValueError(f"Stale anchor: {anchor.label}")
    if not resolution.editable:
        raise ValueError(f"Anchor is not editable: {anchor.label}")
    match anchor.kind:
        case AnchorKind.GENERAL_PROMPT:
            graph.source_metadata["general_prompt"] = text
        case AnchorKind.NODE_PROMPT:
            graph.nodes[anchor.node_id].state_prompt = text
        case AnchorKind.EDGE_CONDITION:
            _node, transition = _find_edge(graph, anchor)
            transition.condition.value = text
        case AnchorKind.GLOBAL_ENTRY:
            graph.nodes[anchor.node_id].global_node_setting.condition = text
        case AnchorKind.GO_BACK:
            _find_go_back(graph, anchor).condition.value = text
        case AnchorKind.SNIPPET:
            graph.snippets[anchor.snippet_name] = text


def parse_label(label: str, graph: AgentGraph) -> Anchor | None:
    """Parse an anchor label such as `edge e1` or `[node greeting]` against a graph."""
    text = label.strip().strip("[]").strip()
    head, _, rest = text.partition(" ")
    rest = rest.strip()
    match head:
        case "general_prompt":
            return Anchor(kind=AnchorKind.GENERAL_PROMPT)
        case "node" if rest:
            return Anchor(kind=AnchorKind.NODE_PROMPT, node_id=rest)
        case "edge" if "->" in rest:
            source, _, target = rest.partition("->")
            anchor = Anchor(
                kind=AnchorKind.EDGE_CONDITION,
                node_id=source.strip(),
                target_node_id=target.strip(),
            )
            return complete_anchor(anchor, graph) or anchor
        case "edge" if rest:
            found = graph.find_transition(rest)
            if found is None:
                return Anchor(kind=AnchorKind.EDGE_CONDITION, edge_id=rest)
            node, transition = found
            return Anchor(
                kind=AnchorKind.EDGE_CONDITION,
                node_id=node.id,
                edge_id=rest,
                target_node_id=transition.target_node_id,
            )
        case "global_entry" if rest:
            return Anchor(kind=AnchorKind.GLOBAL_ENTRY, node_id=rest)
        case "go_back" if rest:
            node_id = next(
                (
                    node.id
                    for node in graph.global_nodes
                    if any(gb.id == rest for gb in node.global_node_setting.go_back_conditions)
                ),
                None,
            )
            return Anchor(kind=AnchorKind.GO_BACK, node_id=node_id, go_back_id=rest)
        case "snippet" if rest:
            return Anchor(kind=AnchorKind.SNIPPET, snippet_name=rest)
        case "missing_edge" if rest:
            source, _, target = rest.partition("->")
            return Anchor(
                kind=AnchorKind.MISSING_EDGE,
                node_id=source.strip(),
                target_node_id=target.strip() or None,
            )
        case "dynamic_variable" if rest:
            return Anchor(kind=AnchorKind.DYNAMIC_VARIABLE, variable_name=rest)
    return None


def complete_anchor(anchor: Anchor, graph: AgentGraph) -> Anchor | None:
    """Fill in an anchor's edge or node from the graph, or None if it lacks a required field.

    An edge anchor given only a source node and target resolves to the first edge
    between them."""
    match anchor.kind:
        case AnchorKind.EDGE_CONDITION:
            return _complete_edge_anchor(anchor, graph)
        case AnchorKind.GO_BACK:
            return anchor if anchor.go_back_id else None
        case AnchorKind.SNIPPET:
            return anchor if anchor.snippet_name else None
        case AnchorKind.DYNAMIC_VARIABLE:
            return anchor if anchor.variable_name else None
        case AnchorKind.NODE_PROMPT | AnchorKind.GLOBAL_ENTRY | AnchorKind.MISSING_EDGE:
            return anchor if anchor.node_id else None
    return anchor


def _complete_edge_anchor(anchor: Anchor, graph: AgentGraph) -> Anchor | None:
    if anchor.edge_id is not None:
        found = _find_edge(graph, anchor)
        if found is None or anchor.node_id is not None:
            return anchor
        node, _transition = found
        return anchor.model_copy(update={"node_id": node.id})
    if anchor.node_id is None or anchor.target_node_id is None:
        return None
    node = graph.get_node(anchor.node_id)
    transition = (
        next((t for t in node.transitions if t.target_node_id == anchor.target_node_id), None)
        if node
        else None
    )
    if transition is None:
        return anchor
    return anchor.model_copy(update={"edge_id": transition.id})
