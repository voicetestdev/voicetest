"""Anchors: references to text in an agent graph, a missing edge or a dynamic variable."""

from enum import StrEnum
from typing import Any
from typing import Literal

from pydantic import BaseModel


class AnchorKind(StrEnum):
    """What an anchor points at."""

    GENERAL_PROMPT = "general_prompt"
    NODE_PROMPT = "node_prompt"
    EDGE_CONDITION = "edge_condition"
    GLOBAL_ENTRY = "global_entry"
    GO_BACK = "go_back"
    SNIPPET = "snippet"
    MISSING_EDGE = "missing_edge"
    DYNAMIC_VARIABLE = "dynamic_variable"


VariableOrigin = Literal["static", "generated"]

LEGACY_LOCATION_TYPES = {
    "transition": AnchorKind.EDGE_CONDITION,
    "missing_transition": AnchorKind.MISSING_EDGE,
}

LEGACY_LOCATION_FIELDS = (
    "location_type",
    "node_id",
    "transition_target_id",
    "edge_id",
    "go_back_id",
    "snippet_name",
)


class Anchor(BaseModel):
    """A reference into an agent graph, or to a dynamic variable supplied at runtime."""

    kind: AnchorKind
    node_id: str | None = None
    edge_id: str | None = None
    target_node_id: str | None = None
    go_back_id: str | None = None
    snippet_name: str | None = None
    variable_name: str | None = None
    variable_origin: VariableOrigin | None = None

    @property
    def label(self) -> str:
        """The label used for this anchor in formatted graphs, without brackets."""
        match self.kind:
            case AnchorKind.GENERAL_PROMPT:
                return "general_prompt"
            case AnchorKind.NODE_PROMPT:
                return f"node {self.node_id}"
            case AnchorKind.EDGE_CONDITION:
                if self.edge_id is None:
                    return f"edge {self.node_id} -> {self.target_node_id}"
                return f"edge {self.edge_id}"
            case AnchorKind.GLOBAL_ENTRY:
                return f"global_entry {self.node_id}"
            case AnchorKind.GO_BACK:
                return f"go_back {self.go_back_id}"
            case AnchorKind.SNIPPET:
                return f"snippet {self.snippet_name}"
            case AnchorKind.MISSING_EDGE:
                if self.target_node_id:
                    return f"missing_edge {self.node_id} -> {self.target_node_id}"
                return f"missing_edge {self.node_id}"
            case AnchorKind.DYNAMIC_VARIABLE:
                return f"dynamic_variable {self.variable_name}"

    @property
    def editable(self) -> bool:
        """Whether a fix can change the text this anchor points at."""
        return self.kind not in (AnchorKind.MISSING_EDGE, AnchorKind.DYNAMIC_VARIABLE)


def legacy_anchor_kind(location_type: str) -> AnchorKind | None:
    """Map a deprecated location type, including transition names, to an anchor kind."""
    if location_type in LEGACY_LOCATION_TYPES:
        return LEGACY_LOCATION_TYPES[location_type]
    try:
        return AnchorKind(location_type)
    except ValueError:
        return None


def anchor_from_legacy_fields(data: dict[str, Any]) -> Anchor | None:
    """Build an anchor from the deprecated flat location fields, or None if they name none."""
    location_type = data.get("location_type")
    kind = legacy_anchor_kind(str(location_type)) if location_type else None
    if kind is None:
        return None
    return Anchor(
        kind=kind,
        node_id=data.get("node_id"),
        edge_id=data.get("edge_id"),
        target_node_id=data.get("transition_target_id"),
        go_back_id=data.get("go_back_id"),
        snippet_name=data.get("snippet_name"),
    )


def convert_legacy_location(data: Any) -> Any:
    """Replace the deprecated flat location fields of a raw item with a nested anchor."""
    if not isinstance(data, dict) or "anchor" in data or "location_type" not in data:
        return data
    converted = {k: v for k, v in data.items() if k not in LEGACY_LOCATION_FIELDS}
    anchor = anchor_from_legacy_fields(data)
    if anchor is not None:
        converted["anchor"] = anchor
    return converted
