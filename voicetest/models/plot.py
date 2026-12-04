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
    mid: str
    id: str | None = None
    type: PlotNodeType
    is_global: bool = False
    is_entry: bool = False


class PlotEdge(BaseModel):
    mid: str
    id: str | None = None
    source: str | None = None
    target: str | None = None
    kind: PlotEdgeKind


class GraphPlot(BaseModel):
    mermaid: str
    nodes: list[PlotNode] = Field(default_factory=list)
    edges: list[PlotEdge] = Field(default_factory=list)


class AgentPlot(GraphPlot):
    agent_id: str
    version_id: str | None = None
    version_number: int | None = None


class ElementCoverage(BaseModel):
    results: int = 0
    tests: int = 0
    calls: int = 0
    open_findings: int = 0
    stale_findings: int = 0


class AgentCoverage(BaseModel):
    agent_id: str
    version_id: str | None = None
    runs: int = 0
    results: int = 0
    nodes: dict[str, ElementCoverage] = Field(default_factory=dict)
    edges: dict[str, ElementCoverage] = Field(default_factory=dict)
    unplaced_findings: int = 0
