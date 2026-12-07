import { describe, it, expect, beforeEach } from "vitest";
import {
  anchorsOverlay,
  applyOverlays,
  clearOverlays,
  coverageOverlay,
  decoratePlot,
  diffOverlay,
  drawBadge,
  findingsOverlay,
  clampPan,
  fitTransform,
  indexPlot,
  plotTarget,
  safeBBox,
} from "./plot-overlay";
import type { AgentCoverage, AgentPlot, ElementCoverage } from "./types";

const FIXTURE_SVG = `
<svg xmlns="http://www.w3.org/2000/svg" id="agent-graph-1">
  <g class="root">
    <g class="edgePaths">
      <path data-edge="true" data-et="edge" data-id="e0" class="edge-thickness-normal flowchart-link" d="M0,0L10,10"></path>
      <path data-edge="true" data-et="edge" data-id="e1" class="edge-thickness-normal flowchart-link" d="M0,0L10,10"></path>
      <path data-edge="true" data-et="edge" data-id="e2" class="edge-pattern-dashed flowchart-link" d="M0,0L10,10"></path>
    </g>
    <g class="edgeLabels">
      <g class="edgeLabel" transform="translate(5, 5)">
        <g class="label" data-id="e0"><foreignObject><div><span class="edgeLabel"><p>Caller speaks</p></span></div></foreignObject></g>
      </g>
      <g class="edgeLabel"><g class="label" data-id="e1"><foreignObject><div></div></foreignObject></g></g>
      <g class="edgeLabel"><g class="label" data-id="e2"><foreignObject><div><p>Changes mind</p></div></foreignObject></g></g>
    </g>
    <g class="nodes">
      <g class="node default nt_conversation nt_entry" id="agent-graph-1-flowchart-n0-0" data-look="classic" transform="translate(50, 20)">
        <rect class="basic label-container" x="-40" y="-15" width="80" height="30"></rect>
        <g class="label"><foreignObject><div><p>greeting</p></div></foreignObject></g>
      </g>
      <g class="node default nt_logic" id="agent-graph-1-flowchart-n1-1" data-look="classic"><polygon points="0,0 1,1"></polygon></g>
      <g class="node default nt_conversation nt_global" id="agent-graph-1-flowchart-n2-12" data-look="classic"><rect></rect></g>
      <g class="node default nt_go_back" id="agent-graph-1-flowchart-gb0-17" data-id="gb0"><rect></rect></g>
    </g>
  </g>
</svg>`;

const PLOT: Pick<AgentPlot, "nodes" | "edges"> = {
  nodes: [
    { mid: "n0", id: "greeting", type: "conversation", is_global: false, is_entry: true },
    { mid: "n1", id: "router", type: "logic", is_global: false, is_entry: false },
    { mid: "n2", id: "cancel", type: "conversation", is_global: true, is_entry: false },
    { mid: "gb0", id: null, type: "go_back", is_global: false, is_entry: false },
  ],
  edges: [
    { mid: "e0", id: "greeting-router", source: "greeting", target: "router", kind: "prompt" },
    { mid: "e1", id: "router-cancel", source: "router", target: "cancel", kind: "always" },
    { mid: "e2", id: "gb-1", source: "cancel", target: null, kind: "go_back" },
  ],
};

function element(selector: string): Element {
  const found = document.querySelector(selector);
  if (!found) throw new Error(`missing ${selector}`);
  return found;
}

function coverage(
  nodes: Record<string, Partial<ElementCoverage>>,
  edges: Record<string, Partial<ElementCoverage>> = {},
): AgentCoverage {
  const fill = (entries: Record<string, Partial<ElementCoverage>>) =>
    Object.fromEntries(
      Object.entries(entries).map(([id, e]) => [
        id,
        { results: 0, tests: 0, calls: 0, open_findings: 0, stale_findings: 0, ...e },
      ]),
    );
  return {
    agent_id: "a1",
    version_id: "v1",
    runs: 1,
    results: 2,
    nodes: fill(nodes),
    edges: fill(edges),
    unplaced_findings: 0,
  };
}

describe("plot overlay", () => {
  beforeEach(() => {
    document.body.innerHTML = FIXTURE_SVG;
  });

  it("maps a clicked element inside a node or edge label to its graph IDs", () => {
    const index = indexPlot(PLOT);

    expect(plotTarget(element('#agent-graph-1 .node[id*="flowchart-n0-"] p'), index)).toEqual({ kind: "node", node: PLOT.nodes[0] });
    expect(plotTarget(element('[data-id="e0"] p'), index)).toEqual({ kind: "edge", edge: PLOT.edges[0] });
    expect(plotTarget(element('path[data-id="e2"]'), index)).toEqual({ kind: "edge", edge: PLOT.edges[2] });
    expect(plotTarget(element(".root"), index)).toBeNull();
  });

  it("indexes graph IDs to mermaid IDs, skipping markers", () => {
    const index = indexPlot(PLOT);

    expect(index.nodeMids.get("cancel")).toBe("n2");
    expect(index.edgeMids.get("gb-1")).toEqual(["e2"]);
    expect([...index.nodeMids.keys()]).not.toContain(null);
  });

  it("tags nodes by type and edges, paths and labels, by kind", () => {
    decoratePlot(document, PLOT);

    expect(element('#agent-graph-1 .node[id*="flowchart-n1-"]').classList).toContain("pt-logic");
    expect(element('path[data-id="e2"]').classList).toContain("ek-go_back");
    expect(element('g[data-id="e2"]').classList).toContain("ek-go_back");
  });

  it("marks coverage with counts and uncovered elements", () => {
    const overlay = coverageOverlay(
      PLOT,
      coverage({ greeting: { results: 2, tests: 1, calls: 1 } }, { "greeting-router": { results: 1, calls: 1 } }),
    );

    applyOverlays(document, PLOT, [overlay]);

    expect(element('#agent-graph-1 .node[id*="flowchart-n0-"]').classList).toContain("ov-covered");
    expect(element('#agent-graph-1 .node[id*="flowchart-n1-"]').classList).toContain("ov-uncovered");
    expect(element('[data-id="gb0"]').classList).not.toContain("ov-uncovered");
    expect(element('#agent-graph-1 .node[id*="flowchart-n0-"] .plot-badge text').textContent).toBe("2");
    expect(element('#agent-graph-1 .node[id*="flowchart-n0-"] .plot-badge title').textContent).toBe("1 test, 1 call");
    expect(element('path[data-id="e0"]').classList).toContain("ov-covered");
    expect(element('g[data-id="e0"] .plot-badge text').textContent).toBe("1");
  });

  it("marks open findings and stale anchors", () => {
    const overlay = findingsOverlay(
      coverage(
        { greeting: { open_findings: 2 }, router: { stale_findings: 1 }, cancel: { results: 3 } },
        { "gb-1": { open_findings: 1, stale_findings: 1 } },
      ),
    );

    applyOverlays(document, PLOT, [overlay]);

    expect(element('#agent-graph-1 .node[id*="flowchart-n0-"]').classList).toContain("ov-finding");
    expect(element('#agent-graph-1 .node[id*="flowchart-n1-"]').classList).toContain("ov-stale");
    expect(element('#agent-graph-1 .node[id*="flowchart-n2-"]').classList).not.toContain("ov-findings");
    expect(element('path[data-id="e2"]').classList).toContain("ov-finding");
    expect(element('path[data-id="e2"]').classList).toContain("ov-stale");
    expect(element('g[data-id="e2"] .plot-badge text').textContent).toBe("2");
  });

  it("marks diff changes and keeps changes with no place on the plot", () => {
    const base = { node_id: null, edge_id: null, go_back_id: null, snippet_name: null, before: null, after: null };
    const overlay = diffOverlay([
      { ...base, kind: "node_added", node_id: "cancel" },
      { ...base, kind: "node_prompt", node_id: "greeting", before: "a", after: "b" },
      { ...base, kind: "go_back", node_id: "cancel", go_back_id: "gb-1" },
      { ...base, kind: "general_prompt", before: "a", after: "b" },
    ]);

    applyOverlays(document, PLOT, [overlay]);

    expect(element('#agent-graph-1 .node[id*="flowchart-n2-"]').classList).toContain("ov-added");
    expect(element('#agent-graph-1 .node[id*="flowchart-n0-"]').classList).toContain("ov-changed");
    expect(element('path[data-id="e2"]').classList).toContain("ov-changed");
    expect(overlay.unplaced.map((c) => c.kind)).toEqual(["general_prompt"]);
    expect(document.querySelectorAll(".plot-badge")).toHaveLength(0);
  });

  it("stacks one badge per layer and clears everything on reapply", () => {
    const data = coverage({ greeting: { results: 1, open_findings: 1 } });
    applyOverlays(document, PLOT, [coverageOverlay(PLOT, data), findingsOverlay(data)]);
    expect(document.querySelectorAll('#agent-graph-1 .node[id*="flowchart-n0-"] .plot-badge')).toHaveLength(2);

    applyOverlays(document, PLOT, []);

    expect(document.querySelectorAll(".plot-badge")).toHaveLength(0);
    expect(Array.from(element('#agent-graph-1 .node[id*="flowchart-n0-"]').classList).some((c) => c.startsWith("ov-"))).toBe(false);
    expect(element('#agent-graph-1 .node[id*="flowchart-n0-"]').classList).toContain("nt_entry");
  });

  it("clearOverlays leaves mermaid classes alone", () => {
    element('#agent-graph-1 .node[id*="flowchart-n0-"]').classList.add("ov-covered");
    clearOverlays(document);
    expect(element('#agent-graph-1 .node[id*="flowchart-n0-"]').getAttribute("class")).toBe("node default nt_conversation nt_entry");
  });

  it("guards getBBox where the DOM has no layout", () => {
    const host = element('#agent-graph-1 .node[id*="flowchart-n0-"]');
    expect(safeBBox(host)).toEqual({ x: 0, y: 0, width: 0, height: 0 });

    Object.defineProperty(host, "getBBox", { value: () => ({ x: -40, y: -15, width: 80, height: 30 }) });
    const badge = drawBadge(host, "12", "covered", 0);

    expect(safeBBox(host)).toEqual({ x: -40, y: -15, width: 80, height: 30 });
    expect(badge.getAttribute("transform")).toBe("translate(28, -23)");

    Object.defineProperty(element('#agent-graph-1 .node[id*="flowchart-n1-"]'), "getBBox", {
      value: () => {
        throw new Error("not rendered");
      },
    });
    expect(safeBBox(element('#agent-graph-1 .node[id*="flowchart-n1-"]'))).toEqual({ x: 0, y: 0, width: 0, height: 0 });
  });

  it("fits content into the viewport within zoom limits", () => {
    expect(fitTransform({ width: 800, height: 600 }, { width: 1536, height: 284 })).toEqual({
      zoom: 0.5,
      panX: 16,
      panY: 229,
    });
    expect(fitTransform({ width: 800, height: 600 }, { width: 10, height: 10 }).zoom).toBe(3);
    expect(fitTransform({ width: 800, height: 600 }, { width: 0, height: 0 })).toEqual({ zoom: 1, panX: 0, panY: 0 });
  });

  it("keeps a larger graph covering the viewport and a smaller one inside it", () => {
    const viewport = { width: 800, height: 600 };
    expect(clampPan(viewport, { width: 1600, height: 300 }, { panX: 50, panY: -20 })).toEqual({ panX: 0, panY: 0 });
    expect(clampPan(viewport, { width: 1600, height: 300 }, { panX: -2000, panY: 900 })).toEqual({ panX: -800, panY: 300 });
    expect(clampPan(viewport, { width: 1600, height: 300 }, { panX: -400, panY: 100 })).toEqual({ panX: -400, panY: 100 });
  });
});

describe("anchorsOverlay", () => {
  it("marks a finding's nodes and edges, stale ones distinctly", () => {
    const overlay = anchorsOverlay([
      { id: "a", kind: "node_prompt", node_id: "greet", agent_version_id: null },
      { id: "b", kind: "edge_condition", node_id: "greet", edge_id: "e1", agent_version_id: null },
      {
        id: "c",
        kind: "go_back",
        go_back_id: "gb1",
        agent_version_id: null,
        resolution: { version_id: null, status: "stale", text: null, editable: false },
      },
      { id: "d", kind: "general_prompt", agent_version_id: null },
    ]);

    expect(overlay.layer).toBe("findings");
    expect(Object.keys(overlay.nodes)).toEqual(["greet"]);
    expect(overlay.edges.e1.tone).toBe("finding");
    expect(overlay.edges.gb1).toMatchObject({ tone: "stale", stale: true });
  });
});
