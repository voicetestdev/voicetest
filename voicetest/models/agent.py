"""Agent graph models representing the unified internal representation (IR)."""

from enum import StrEnum
from typing import Any
from typing import Literal
from typing import Protocol
from typing import cast

from pydantic import BaseModel
from pydantic import Field
from pydantic import model_validator


class NodeType(StrEnum):
    """Type of node in the agent workflow graph."""

    CONVERSATION = "conversation"
    LOGIC = "logic"
    EXTRACT = "extract"
    END = "end"
    TRANSFER = "transfer"
    FUNCTION = "function"


def infer_node_type(
    transitions: list["Transition"],
    variables_to_extract: list["VariableExtraction"] | None = None,
) -> NodeType:
    """Guess a node's type from the shape of its transitions.

    Equation-shaped routing (all edges are equation or always, with at least
    one equation) maps to EXTRACT when there are variables to extract first,
    LOGIC otherwise. Anything else is CONVERSATION. Importers whose source
    format lacks an explicit type field call this to choose."""
    if not transitions:
        return NodeType.CONVERSATION
    types = {t.condition.type for t in transitions}
    if not types <= {"equation", "always"} or "equation" not in types:
        return NodeType.CONVERSATION
    return NodeType.EXTRACT if variables_to_extract else NodeType.LOGIC


class EquationClause(BaseModel):
    """Single comparison clause in a deterministic equation condition."""

    left: str  # Variable name (e.g., "account_type")
    operator: str  # ==, !=, >, >=, <, <=, contains, not_contains, exists, not_exist
    right: str = ""  # Comparison value (empty for exists/not_exist)


class TransitionCondition(BaseModel):
    """Condition that triggers a transition between nodes."""

    type: Literal["llm_prompt", "equation", "tool_call", "always"]
    value: str
    equations: list[EquationClause] = Field(default_factory=list)
    logical_operator: Literal["and", "or"] = "and"

    def equations_text(self) -> str:
        clauses: list[str] = []
        for eq in self.equations:
            if eq.operator in ("exists", "not_exist"):
                clauses.append(f"{eq.left} {eq.operator}")
            else:
                clauses.append(f"{eq.left} {eq.operator} {eq.right}")
        joiner = " OR " if self.logical_operator == "or" else " AND "
        return joiner.join(clauses)


class Transition(BaseModel):
    """Edge from one node to another in the agent graph."""

    target_node_id: str
    condition: TransitionCondition
    description: str | None = None
    id: str | None = None


class TransitionOption(BaseModel):
    """Structured transition option for LLM signature input."""

    target: str
    condition: str
    condition_type: Literal["llm_prompt", "equation", "tool_call", "always"]
    description: str | None = None


class VariableExtraction(BaseModel):
    """Variable to extract from conversation context via LLM."""

    name: str
    description: str
    type: str = "string"
    choices: list[str] = Field(default_factory=list)


class ToolDefinition(BaseModel):
    """Definition of a tool/function available to the agent."""

    name: str
    description: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    type: str = "custom"
    url: str | None = None
    tool_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class GoBackCondition(BaseModel):
    """Condition that returns from a global node to the originating node."""

    id: str
    condition: TransitionCondition


class GlobalNodeSetting(BaseModel):
    """Settings for a global node reachable from any conversation node."""

    condition: str = ""
    equations: list[EquationClause] = Field(default_factory=list)
    logical_operator: Literal["and", "or"] = "and"
    go_back_conditions: list[GoBackCondition] = Field(default_factory=list)
    cool_down: int | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class AgentNode(BaseModel):
    """Single node (state) in the agent workflow graph."""

    id: str
    state_prompt: str
    node_type: NodeType
    instruction_type: Literal["prompt", "static_text"] = "prompt"
    tools: list[ToolDefinition] = Field(default_factory=list)
    transitions: list[Transition] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    variables_to_extract: list[VariableExtraction] = Field(default_factory=list)
    global_node_setting: GlobalNodeSetting | None = None

    def is_logic_node(self) -> bool:
        """Check if this is a logic/branch node."""
        return self.node_type == NodeType.LOGIC

    def is_end_node(self) -> bool:
        """Check if this node ends the call."""
        return self.node_type == NodeType.END

    def is_transfer_node(self) -> bool:
        """Check if this node transfers the call."""
        return self.node_type == NodeType.TRANSFER

    def is_extract_node(self) -> bool:
        """Check if this is an extract-then-branch node."""
        return self.node_type == NodeType.EXTRACT

    def is_function_node(self) -> bool:
        """Check if this is a tool-call (function) node."""
        return self.node_type == NodeType.FUNCTION


def assign_transition_ids(node: AgentNode) -> None:
    used = {t.id for t in node.transitions if t.id}
    ordinals: dict[str, int] = {}
    for transition in node.transitions:
        k = ordinals.get(transition.target_node_id, 0)
        ordinals[transition.target_node_id] = k + 1
        if transition.id:
            continue
        candidate = f"{node.id}__{transition.target_node_id}__{k}"
        while candidate in used:
            k += 1
            candidate = f"{node.id}__{transition.target_node_id}__{k}"
        transition.id = candidate
        used.add(candidate)


class GlobalMetric(BaseModel):
    """A metric that runs on all tests for an agent."""

    name: str
    criteria: str
    threshold: float | None = None
    enabled: bool = True


class MetricsConfig(BaseModel):
    """Configuration for metric evaluation on an agent."""

    threshold: float = 0.7
    global_metrics: list[GlobalMetric] = Field(default_factory=list)


class GlobalAgentNode(Protocol):
    @property
    def id(self) -> str: ...

    @property
    def metadata(self) -> dict[str, Any]: ...

    @property
    def global_node_setting(self) -> GlobalNodeSetting: ...


class AgentGraph(BaseModel):
    """Complete agent workflow graph."""

    nodes: dict[str, AgentNode]
    entry_node_id: str
    source_type: str
    source_metadata: dict[str, Any] = Field(default_factory=dict)
    snippets: dict[str, str] = Field(
        default_factory=dict,
        description="Named text snippets referenced via {%name%} in prompts",
    )
    default_model: str | None = Field(
        default=None, description="Default LLM model for this agent (from import)"
    )

    @model_validator(mode="after")
    def _fill_transition_ids(self) -> "AgentGraph":
        for node in self.nodes.values():
            assign_transition_ids(node)
        return self

    def find_transition(self, edge_id: str) -> tuple[AgentNode, Transition] | None:
        for node in self.nodes.values():
            for transition in node.transitions:
                if transition.id == edge_id:
                    return node, transition
        return None

    @property
    def global_nodes(self) -> list[GlobalAgentNode]:
        """Return all nodes that have a global_node_setting."""
        return cast(
            list[GlobalAgentNode],
            [n for n in self.nodes.values() if n.global_node_setting is not None],
        )

    def get_entry_node(self) -> AgentNode:
        """Return the entry node of the graph."""
        return self.nodes[self.entry_node_id]

    def get_node(self, node_id: str) -> AgentNode | None:
        """Return a node by ID, or None if not found."""
        return self.nodes.get(node_id)

    def format_graph(self) -> str:
        """Format the agent graph as a human-readable string for LLM input."""
        lines: list[str] = []

        general_prompt = self.source_metadata.get("general_prompt")
        if general_prompt:
            lines.append("=== GENERAL PROMPT ===")
            lines.append(general_prompt)
            lines.append("")

        for node_id, node in self.nodes.items():
            if node.is_logic_node():
                name = node.metadata.get("name", node_id)
                lines.append(f"=== NODE: {node_id} (Logic Split: {name}) ===")
                lines.append(
                    "This node routes deterministically based on variable "
                    "conditions — no LLM prompt is used."
                )
                lines.append("Routes:")
                for t in node.transitions:
                    if t.condition.type == "always":
                        lines.append(f"  -> {t.target_node_id}: [else/fallback]")
                    elif t.condition.equations:
                        lines.append(f"  -> {t.target_node_id}: {t.condition.equations_text()}")
                    else:
                        lines.append(f"  -> {t.target_node_id}: {t.condition.value}")
            else:
                lines.append(f"=== NODE: {node_id} ===")
                lines.append(f"State Prompt: {node.state_prompt}")
                if node.transitions:
                    lines.append("Transitions:")
                    for t in node.transitions:
                        condition = t.condition.value or "unconditional"
                        lines.append(f"  -> {t.target_node_id}: {condition}")
            lines.append("")

        return "\n".join(lines)
