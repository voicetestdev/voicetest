"""Agent graph text for diagnosis, with an anchor label on every editable piece of text."""

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel
from pydantic import Field

from voicetest.models.agent import AgentGraph
from voicetest.models.agent import AgentNode
from voicetest.models.agent import Transition
from voicetest.models.anchor import Anchor
from voicetest.models.anchor import AnchorKind
from voicetest.models.anchor import VariableOrigin


TEMPLATE_NOTE = (
    "Text is shown raw, as stored. {{name}} placeholders are filled with dynamic variables "
    "at runtime and {%name%} inserts the snippet of that name. Quote prompt text exactly "
    "as written here, with its placeholders and snippet references, never as rendered in "
    "a transcript. Labels in square brackets name each editable piece of text."
)

DYNAMIC_VARIABLES_NOTE = (
    "These values are supplied by the caller at runtime and fill the {{name}} placeholders "
    "above. Their content is defined outside voicetest, in the caller's own systems, and "
    "can't be changed by a fix: when a value causes a failure, attribute it to that "
    "variable's [dynamic_variable <name>] label rather than compensating in a prompt. "
    "static: identical in every call of the run; generated: varies between calls."
)

MAX_VARIABLE_CHARS = 2000


def variable_values(values: Mapping[str, Any] | None) -> dict[str, str]:
    """Dynamic variable values as strings, as they are rendered into prompts."""
    return {k: str(v) for k, v in (values or {}).items() if v is not None}


def classify_dynamic_variables(calls: list[Mapping[str, Any]]) -> dict[str, VariableOrigin]:
    """Classify each variable across calls: static if present with the same value in every call."""
    names = {name for call in calls for name in call}
    origins: dict[str, VariableOrigin] = {}
    for name in sorted(names):
        values = [str(call[name]) if name in call else None for call in calls]
        static = None not in values and len(set(values)) == 1
        origins[name] = "static" if static else "generated"
    return origins


class DynamicVariableContext(BaseModel):
    """A call's dynamic variable values, with each variable's origin across its run."""

    values: dict[str, Any]
    origins: dict[str, VariableOrigin] = Field(default_factory=dict)

    @classmethod
    def for_call(
        cls, values: Mapping[str, Any], run_calls: list[Mapping[str, Any]] | None = None
    ) -> "DynamicVariableContext":
        """Context for one call, classifying its variables across run_calls when given."""
        origins = classify_dynamic_variables(run_calls) if run_calls else {}
        return cls(values=dict(values), origins={k: v for k, v in origins.items() if k in values})


def _truncate(value: str) -> str:
    if len(value) <= MAX_VARIABLE_CHARS:
        return value
    hidden = len(value) - MAX_VARIABLE_CHARS
    return f"{value[:MAX_VARIABLE_CHARS]}\n[... truncated: {hidden} more characters]"


def _format_dynamic_variables(
    values: Mapping[str, Any], origins: Mapping[str, VariableOrigin]
) -> list[str]:
    lines = [
        "=== DYNAMIC VARIABLES (supplied by the caller at runtime) ===",
        DYNAMIC_VARIABLES_NOTE,
    ]
    for name, value in values.items():
        anchor = Anchor(kind=AnchorKind.DYNAMIC_VARIABLE, variable_name=name)
        origin = f" ({origins[name]})" if name in origins else ""
        lines.append(f"{_label(anchor)}{origin}")
        lines.append(_truncate("" if value is None else str(value)))
    return lines


def _label(anchor: Anchor) -> str:
    return f"[{anchor.label}]"


def _format_edge(node: AgentNode, transition: Transition) -> list[str]:
    anchor = Anchor(
        kind=AnchorKind.EDGE_CONDITION,
        node_id=node.id,
        edge_id=transition.id,
        target_node_id=transition.target_node_id,
    )
    condition = transition.condition
    lines = [f"  {_label(anchor)} -> {transition.target_node_id} ({condition.type})"]
    if condition.value and not condition.equations:
        lines.append(f"    condition: {condition.value}")
    if condition.equations:
        lines.append(f"    equations: {condition.equations_text()}")
    if transition.description:
        lines.append(f"    description: {transition.description}")
    return lines


def _format_global_setting(node: AgentNode) -> list[str]:
    setting = node.global_node_setting
    if setting is None:
        return []
    entry = Anchor(kind=AnchorKind.GLOBAL_ENTRY, node_id=node.id)
    lines = [
        "Global node, entered from any conversation node when:",
        f"  {_label(entry)} {setting.condition}",
    ]
    if setting.go_back_conditions:
        lines.append("Returns to the originating node when:")
        for go_back in setting.go_back_conditions:
            anchor = Anchor(kind=AnchorKind.GO_BACK, node_id=node.id, go_back_id=go_back.id)
            lines.append(f"  {_label(anchor)} {go_back.condition.value}")
    return lines


def _format_node(graph: AgentGraph, node: AgentNode) -> list[str]:
    anchor = Anchor(kind=AnchorKind.NODE_PROMPT, node_id=node.id)
    entry = ", entry" if node.id == graph.entry_node_id else ""
    lines = [f"=== NODE {node.id} ({node.node_type.value}{entry}) {_label(anchor)} ==="]
    name = node.metadata.get("name")
    if name and name != node.id:
        lines.append(f"Name: {name}")
    if node.state_prompt:
        lines.append("Prompt:")
        lines.append(node.state_prompt)
    if node.variables_to_extract:
        names = ", ".join(v.name for v in node.variables_to_extract)
        lines.append(f"Extracts variables: {names}")
    lines.extend(_format_global_setting(node))
    if node.transitions:
        lines.append("Edges, evaluated in order:")
        for transition in node.transitions:
            lines.extend(_format_edge(node, transition))
    return lines


def format_graph_for_diagnosis(
    graph: AgentGraph, dynamic_variables: DynamicVariableContext | None = None
) -> str:
    """Format an agent graph for the diagnosis judge, labelling every anchor.

    dynamic_variables holds the target call's variable values, shown in their own
    section with each one's origin."""
    lines = [TEMPLATE_NOTE, ""]

    general_prompt = graph.source_metadata.get("general_prompt")
    if general_prompt:
        lines.append(f"=== GENERAL PROMPT {_label(Anchor(kind=AnchorKind.GENERAL_PROMPT))} ===")
        lines.append(general_prompt)
        lines.append("")

    if graph.snippets:
        lines.append("=== SNIPPETS ===")
        for name, body in graph.snippets.items():
            lines.append(_label(Anchor(kind=AnchorKind.SNIPPET, snippet_name=name)))
            lines.append(body)
        lines.append("")

    for node in graph.nodes.values():
        lines.extend(_format_node(graph, node))
        lines.append("")

    if dynamic_variables and dynamic_variables.values:
        lines.extend(_format_dynamic_variables(dynamic_variables.values, dynamic_variables.origins))
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"
