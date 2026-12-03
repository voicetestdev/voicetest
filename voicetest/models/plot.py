"""The plot of an agent graph and the overlays drawn on it."""

from typing import Literal

from pydantic import BaseModel
from pydantic import Field


PlotNodeType = Literal[
    "conversation",
    "logic",
    "extract",
    "function",
    "end",
    "transfer",
    "end_call",
    "global_entry",
    "go_back",
]

PlotEdgeKind = Literal["prompt", "equation", "always", "go_back", "global_entry", "end_call"]


class PlotNode(BaseModel):
    """A drawn node: mid is its mermaid ID, id the agent graph node ID (None for markers)."""

    mid: str
    id: str | None = None
    type: PlotNodeType
    is_global: bool = False
    is_entry: bool = False


class PlotEdge(BaseModel):
    """A drawn edge: id is the transition or go-back condition ID, None when it has none."""

    mid: str
    id: str | None = None
    source: str | None = None
    target: str | None = None
    kind: PlotEdgeKind


class GraphPlot(BaseModel):
    """Mermaid text for an agent graph and what each drawn element stands for."""

    mermaid: str
    nodes: list[PlotNode] = Field(default_factory=list)
    edges: list[PlotEdge] = Field(default_factory=list)


class AgentPlot(GraphPlot):
    """The plot of one version of an agent."""

    agent_id: str
    version_id: str | None = None
    version_number: int | None = None


class ElementCoverage(BaseModel):
    """How many results reached a node or edge, and the findings anchored to it."""

    results: int = 0
    tests: int = 0
    calls: int = 0
    open_findings: int = 0
    stale_findings: int = 0


class AgentCoverage(BaseModel):
    """Node and edge visits across the runs of one agent version, with open-finding counts.

    Edges are keyed by transition ID or go-back condition ID. Findings anchored to
    the general prompt, a snippet or a dynamic variable have no place on the plot
    and are counted in unplaced_findings."""

    agent_id: str
    version_id: str | None = None
    runs: int = 0
    results: int = 0
    nodes: dict[str, ElementCoverage] = Field(default_factory=dict)
    edges: dict[str, ElementCoverage] = Field(default_factory=dict)
    unplaced_findings: int = 0
