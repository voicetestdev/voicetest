import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { render, screen, cleanup, fireEvent, waitFor } from "@testing-library/svelte";
import { get } from "svelte/store";

vi.mock("../lib/api", () => ({
  api: {
    deleteAgent: vi.fn(() => Promise.resolve()),
    getSyncStatus: vi.fn(() => Promise.resolve(null)),
    listAgents: vi.fn(() => Promise.resolve([])),
    getAgentModel: vi.fn(() => Promise.resolve(null)),
    getAgentPlot: vi.fn(),
    getAgentCoverage: vi.fn(),
    listAgentVersions: vi.fn(() => Promise.resolve([])),
    diffAgentVersions: vi.fn(() => Promise.resolve([])),
    listExporters: vi.fn(() => Promise.resolve([])),
    listPlatforms: vi.fn(() => Promise.resolve([])),
  },
}));

const mermaidRender = vi.hoisted(() => vi.fn());
vi.mock("mermaid", () => ({ default: { initialize: vi.fn(), render: mermaidRender } }));

import AgentView from "./AgentView.svelte";
import { api } from "../lib/api";
import {
  agents,
  currentAgentId,
  agentGraph,
  agentGraphError,
  agentGraphLoading,
} from "../lib/stores";

describe("AgentView with an unavailable graph", () => {
  beforeEach(() => {
    vi.mocked(api.getSyncStatus).mockClear();
    agents.set([
      {
        id: "a1",
        name: "Pharmacy Agent",
        source_type: "retell",
        source_path: "/moved/agent.json",
      } as never,
    ]);
    currentAgentId.set("a1");
    agentGraph.set(null);
    agentGraphError.set("File not found: /moved/agent.json");
    agentGraphLoading.set(false);
  });

  afterEach(() => {
    cleanup();
    agents.set([]);
    currentAgentId.set(null);
    agentGraph.set(null);
    agentGraphError.set(null);
    agentGraphLoading.set(false);
  });

  it("renders a degraded view that still exposes Delete Agent", () => {
    render(AgentView);

    expect(screen.getByText("Pharmacy Agent")).toBeTruthy();
    expect(screen.getByText("Graph unavailable")).toBeTruthy();
    expect(screen.getByText("Delete Agent")).toBeTruthy();
    expect(screen.getAllByText(/\/moved\/agent\.json/).length).toBeGreaterThan(0);
  });

  it("shows the actual error, not only the moved/deleted hint, for a linked agent", () => {
    render(AgentView);

    expect(screen.getByText("File not found: /moved/agent.json")).toBeTruthy();
  });

  it("shows a loading state, not 'Graph unavailable', while the graph loads", () => {
    agentGraphError.set(null);
    agentGraphLoading.set(true);
    render(AgentView);

    expect(screen.queryByText("Graph unavailable")).toBeNull();
    expect(screen.getByText(/Loading/)).toBeTruthy();
  });

  it("clears agentGraphError when the agent is deleted", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    render(AgentView);

    await fireEvent.click(screen.getByText("Delete Agent"));

    await waitFor(() => expect(get(agentGraphError)).toBeNull());
  });

  it("does not fetch sync status for a degraded agent (no graph)", async () => {
    render(AgentView);
    await new Promise((r) => setTimeout(r, 0));

    expect(vi.mocked(api.getSyncStatus)).not.toHaveBeenCalled();
  });
});

const PLOT_GRAPH = {
  entry_node_id: "greeting",
  source_type: "custom",
  source_metadata: {},
  snippets: {},
  nodes: {
    greeting: {
      id: "greeting",
      state_prompt: "Greet the caller.",
      node_type: "conversation",
      tools: [],
      metadata: {},
      variables_to_extract: [],
      transitions: [
        {
          id: "greeting-router",
          target_node_id: "router",
          condition: { type: "llm_prompt", value: "The caller has said what they want to order today", equations: [] },
        },
      ],
    },
    router: {
      id: "router",
      state_prompt: "Route.",
      node_type: "conversation",
      tools: [],
      metadata: {},
      variables_to_extract: [],
      transitions: [],
    },
  },
};

const PLOT = {
  agent_id: "a1",
  version_id: "v2",
  version_number: 2,
  mermaid: "flowchart TD",
  nodes: [
    { mid: "n0", id: "greeting", type: "conversation", is_global: false, is_entry: true },
    { mid: "n1", id: "router", type: "conversation", is_global: false, is_entry: false },
  ],
  edges: [{ mid: "e0", id: "greeting-router", source: "greeting", target: "router", kind: "prompt" }],
};

const PLOT_SVG = `<svg id="agent-graph-1">
  <path data-edge="true" data-id="e0" class="flowchart-link"></path>
  <g class="edgeLabel"><g class="label" data-id="e0"><foreignObject><div><p>The caller has said what...</p></div></foreignObject></g></g>
  <g class="node default nt_conversation nt_entry" id="agent-graph-1-flowchart-n0-0"><rect class="label-container"></rect></g>
  <g class="node default nt_conversation" id="agent-graph-1-flowchart-n1-1"><rect class="label-container"></rect></g>
</svg>`;

describe("AgentView plot", () => {
  beforeEach(() => {
    mermaidRender.mockReset();
    mermaidRender.mockResolvedValue({ svg: PLOT_SVG });
    vi.mocked(api.getAgentPlot).mockReset();
    vi.mocked(api.getAgentPlot).mockResolvedValue(PLOT as never);
    vi.mocked(api.getAgentCoverage).mockReset();
    agents.set([{ id: "a1", name: "Pizza Agent", source_type: "custom", source_path: null } as never]);
    currentAgentId.set("a1");
    agentGraph.set(PLOT_GRAPH as never);
    agentGraphError.set(null);
    agentGraphLoading.set(false);
  });

  afterEach(() => {
    cleanup();
    agents.set([]);
    currentAgentId.set(null);
    agentGraph.set(null);
  });

  async function renderedPlot(): Promise<HTMLElement> {
    const { container } = render(AgentView);
    await waitFor(() => expect(container.querySelector("#agent-plot svg")).toBeTruthy());
    return container;
  }

  it("shows the current version on the History button", async () => {
    agents.set([{ id: "a1", name: "Pizza Agent", source_type: "custom", source_path: null, current_version_id: "ver-2" } as never]);
    vi.mocked(api.listAgentVersions).mockResolvedValueOnce([
      { id: "ver-1", number: 1, kind: "saved" },
      { id: "ver-2", number: 2, kind: "saved" },
    ] as never);

    render(AgentView);

    await waitFor(() => {
      expect(screen.getByRole("button", { name: /History/ }).textContent).toContain("v2");
    });
  });

  it("draws the plot from the plot endpoint and maps edge labels by data-id", async () => {
    const container = await renderedPlot();

    expect(api.getAgentPlot).toHaveBeenCalledWith("a1", null);
    expect(container.querySelector('path[data-id="e0"]')?.classList).toContain("ek-prompt");
    await fireEvent.mouseEnter(container.querySelector("g.edgeLabel")!);

    expect(screen.getByText("greeting → router")).toBeTruthy();
    expect(screen.getByText("The caller has said what they want to order today")).toBeTruthy();
  });

  it("shows an error state when mermaid cannot render, and retries", async () => {
    mermaidRender.mockRejectedValueOnce(new Error("Maximum text size in diagram exceeded"));
    const { container } = render(AgentView);

    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("Maximum text size"));
    expect(container.querySelector("#agent-plot svg")).toBeNull();

    await fireEvent.click(screen.getByText("Try again"));

    await waitFor(() => expect(container.querySelector("#agent-plot svg")).toBeTruthy());
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("the coverage toggle loads coverage for the plotted version and draws badges", async () => {
    vi.mocked(api.getAgentCoverage).mockResolvedValue({
      agent_id: "a1",
      version_id: "v2",
      runs: 1,
      results: 3,
      nodes: { greeting: { results: 3, tests: 2, calls: 1, open_findings: 0, stale_findings: 0 } },
      edges: {},
      unplaced_findings: 0,
    });
    const container = await renderedPlot();

    await fireEvent.click(screen.getByRole("button", { name: "Coverage" }));

    await waitFor(() => expect(container.querySelector('[id$="flowchart-n0-0"] .plot-badge text')?.textContent).toBe("3"));
    expect(api.getAgentCoverage).toHaveBeenCalledWith("a1", "v2");
    expect(container.querySelector('[id$="flowchart-n1-1"]')?.classList).toContain("ov-uncovered");
    expect(screen.getByText("3 results from 1 runs of this version.")).toBeTruthy();
  });
});
