"""Graph visualization exporters."""

from voicetest.exporters.base import ExporterInfo
from voicetest.models.agent import AgentGraph
from voicetest.models.agent import AgentNode
from voicetest.models.agent import NodeType
from voicetest.models.plot import GraphPlot
from voicetest.models.plot import PlotEdge
from voicetest.models.plot import PlotEdgeKind
from voicetest.models.plot import PlotNode


CONDITION_EDGE_KINDS: dict[str, PlotEdgeKind] = {
    "llm_prompt": "prompt",
    "tool_call": "prompt",
    "equation": "equation",
    "always": "always",
}

_SHAPES: dict[NodeType, tuple[str, str]] = {
    NodeType.CONVERSATION: ("[", "]"),
    NodeType.LOGIC: ("{", "}"),
    NodeType.EXTRACT: ("{{", "}}"),
    NodeType.FUNCTION: ("[[", "]]"),
    NodeType.END: ("([", "])"),
    NodeType.TRANSFER: ("[/", "/]"),
}


def _escape_mermaid_text(text: str) -> str:
    """Escape special characters for Mermaid labels."""
    return (
        text.replace('"', "'").replace("\n", " ").replace("{", "#lbrace;").replace("}", "#rbrace;")
    )


def _truncate(text: str, limit: int) -> str:
    return text[:limit] + "..." if len(text) > limit else text[:limit]


def _node_label(node_id: str, node: AgentNode) -> str:
    if node.is_extract_node():
        name = _escape_mermaid_text(str(node.metadata.get("name", node_id)))
        var_names = _escape_mermaid_text(", ".join(v.name for v in node.variables_to_extract))
        return f"Extract<br/>{name}<br/>[{var_names}]"
    if node.is_logic_node():
        name = _escape_mermaid_text(str(node.metadata.get("name", node_id)))
        return f"Logic Split<br/>{name}"
    label = _escape_mermaid_text(_truncate(node.state_prompt, 50))
    return f"{_escape_mermaid_text(node_id)}<br/>{label}"


def _end_call_description(node: AgentNode) -> str | None:
    for tool in node.tools:
        if tool.name == "end_call" or getattr(tool, "type", "") == "end_call":
            return _escape_mermaid_text(_truncate(tool.description or "End call", 30))
    return None


def _condition_label(text: str) -> str:
    return _escape_mermaid_text(_truncate(text.strip(), 30))


class MermaidExporter:
    """Exports AgentGraph to Mermaid flowchart format."""

    format_id = "mermaid"

    def get_info(self) -> ExporterInfo:
        return ExporterInfo(
            format_id=self.format_id,
            name="Mermaid",
            description="Flowchart diagram for documentation and visualization",
            ext="md",
        )

    def export(self, graph: AgentGraph) -> str:
        return export_mermaid(graph)


def export_mermaid(graph: AgentGraph) -> str:
    """Export AgentGraph to Mermaid flowchart format."""
    lines = ["flowchart TD"]

    nodes_with_end_call: list[tuple[str, str]] = []

    for node_id, node in graph.nodes.items():
        label = _node_label(node_id, node)
        if node.is_extract_node():
            lines.append(f'    {node_id}{{{{"{label}"}}}}')
        elif node.is_logic_node():
            lines.append(f'    {node_id}{{"{label}"}}')
        else:
            lines.append(f'    {node_id}["{label}"]')

        description = _end_call_description(node)
        if description is not None:
            nodes_with_end_call.append((node_id, description))

    for node_id, node in graph.nodes.items():
        for transition in node.transitions:
            if transition.condition.value.strip():
                condition_label = _condition_label(transition.condition.value)
                lines.append(f'    {node_id} -->|"{condition_label}"| {transition.target_node_id}')
            else:
                lines.append(f"    {node_id} --> {transition.target_node_id}")

    if nodes_with_end_call:
        lines.append('    end_call(("End Call"))')
        for node_id, description in nodes_with_end_call:
            lines.append(f'    {node_id} -->|"{description}"| end_call')
        lines.append("    style end_call fill:#dc2626,color:#ffffff")

    for global_node in graph.global_nodes:
        lines.append(f"    style {global_node.id} stroke:#7c3aed,stroke-width:3px")

    lines.append(f"    style {graph.entry_node_id} fill:#16a34a,color:#ffffff")

    return "\n".join(lines)


class _PlotBuilder:
    def __init__(self, graph: AgentGraph):
        self.graph = graph
        self.lines = ["flowchart TD"]
        self.nodes: list[PlotNode] = []
        self.edges: list[PlotEdge] = []
        self.node_mids: dict[str, str] = {}
        self.classes: dict[str, list[str]] = {}

    def node(self, plot_node: PlotNode, shape: str) -> str:
        self.nodes.append(plot_node)
        self.lines.append(f"    {plot_node.mid}{shape}")
        self.tag(plot_node.mid, f"nt_{plot_node.type}")
        if plot_node.is_global:
            self.tag(plot_node.mid, "nt_global")
        if plot_node.is_entry:
            self.tag(plot_node.mid, "nt_entry")
        return plot_node.mid

    def edge(
        self,
        source_mid: str,
        target_mid: str,
        label: str,
        *,
        kind: PlotEdgeKind,
        edge_id: str | None = None,
        source: str | None = None,
        target: str | None = None,
    ) -> None:
        mid = f"e{len(self.edges)}"
        arrow = "-.->" if kind in ("go_back", "global_entry") else "-->"
        text = f'|"{label}"| ' if label else " "
        self.lines.append(f"    {source_mid} {mid}@{arrow}{text}{target_mid}".rstrip())
        self.edges.append(PlotEdge(mid=mid, id=edge_id, source=source, target=target, kind=kind))
        self.tag(mid, f"ek_{kind}")

    def tag(self, mid: str, class_name: str) -> None:
        self.classes.setdefault(class_name, []).append(mid)

    def build(self) -> GraphPlot:
        graph = self.graph
        for index, (node_id, node) in enumerate(graph.nodes.items()):
            mid = f"n{index}"
            self.node_mids[node_id] = mid
            opening, closing = _SHAPES.get(node.node_type, _SHAPES[NodeType.CONVERSATION])
            self.node(
                PlotNode(
                    mid=mid,
                    id=node_id,
                    type=node.node_type.value,
                    is_global=node.global_node_setting is not None,
                    is_entry=node_id == graph.entry_node_id,
                ),
                f'{opening}"{_node_label(node_id, node)}"{closing}',
            )

        for node_id, node in graph.nodes.items():
            for transition in node.transitions:
                target_mid = self.node_mids.get(transition.target_node_id)
                if target_mid is None:
                    continue
                self.edge(
                    self.node_mids[node_id],
                    target_mid,
                    _condition_label(transition.condition.value),
                    kind=CONDITION_EDGE_KINDS[transition.condition.type],
                    edge_id=transition.id,
                    source=node_id,
                    target=transition.target_node_id,
                )

        for index, global_node in enumerate(graph.global_nodes):
            setting = global_node.global_node_setting
            node_mid = self.node_mids[global_node.id]
            entry_mid = self.node(
                PlotNode(mid=f"ge{index}", type="global_entry"), '(("Global entry"))'
            )
            self.edge(
                entry_mid,
                node_mid,
                _condition_label(setting.condition),
                kind="global_entry",
                target=global_node.id,
            )
            if setting.go_back_conditions:
                back_mid = self.node(
                    PlotNode(mid=f"gb{index}", type="go_back"), '(["Back to previous node"])'
                )
                for go_back in setting.go_back_conditions:
                    self.edge(
                        node_mid,
                        back_mid,
                        _condition_label(go_back.condition.value),
                        kind="go_back",
                        edge_id=go_back.id,
                        source=global_node.id,
                    )

        end_call_sources = [
            (node_id, description)
            for node_id, node in graph.nodes.items()
            if (description := _end_call_description(node)) is not None
        ]
        if end_call_sources:
            end_mid = self.node(PlotNode(mid="x_end", type="end_call"), '(("End Call"))')
            for node_id, description in end_call_sources:
                self.edge(
                    self.node_mids[node_id], end_mid, description, kind="end_call", source=node_id
                )

        for class_name, mids in self.classes.items():
            self.lines.append(f"    class {','.join(mids)} {class_name}")
        return GraphPlot(mermaid="\n".join(self.lines), nodes=self.nodes, edges=self.edges)


def build_plot(graph: AgentGraph) -> GraphPlot:
    """Mermaid text for the UI plot, with generated node and edge IDs mapped to the graph.

    Nodes and edges get safe mermaid IDs (`n0`, `e0`, ...) and a class per node
    type and edge kind. Each global node gets a dashed edge from a global-entry
    marker and, per go-back condition, a dashed edge to a back marker, since the
    node it returns to is whichever node the call left."""
    return _PlotBuilder(graph).build()
