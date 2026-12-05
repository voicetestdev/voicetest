import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { render, screen, fireEvent, waitFor, cleanup, within } from "@testing-library/svelte";
import { get } from "svelte/store";

const apiMock = vi.hoisted(() => ({
  listFindings: vi.fn(),
  setFindingsStatus: vi.fn(),
  estimateFixLoop: vi.fn(),
  startFixLoop: vi.fn(),
  listFixLoops: vi.fn(),
  getFinding: vi.fn(),
  getFixLoop: vi.fn(),
  listGuidelines: vi.fn(),
  listAgentVersions: vi.fn(),
  getWebSocketUrl: vi.fn(() => "ws://localhost/x"),
}));

vi.mock("../lib/api", () => ({ api: apiMock, ApiError: class extends Error {} }));

import {
  currentAgentId,
  currentView,
  findingsFilter,
  plotFocus,
  selectedFindingId,
  DEFAULT_FINDINGS_FILTER,
} from "../lib/stores";
import type { Finding } from "../lib/types";
import FindingsView from "./FindingsView.svelte";

function finding(id: string, overrides: Partial<Finding> = {}): Finding {
  return {
    id,
    agent_id: "agent-1",
    agent_version_id: null,
    status: "open",
    root_cause: `Root cause ${id}`,
    judge_model: null,
    skill_revision_id: null,
    fixed_by_version_id: null,
    created_at: "2026-11-01T10:00:00Z",
    updated_at: null,
    anchors: [],
    evidence: [],
    ...overrides,
  };
}

const withEvidence = finding("f1", {
  anchors: [
    { id: "a1", kind: "node_prompt", node_id: "greet", agent_version_id: null },
    {
      id: "a2",
      kind: "edge_condition",
      node_id: "greet",
      edge_id: "e1",
      target_node_id: "gone",
      agent_version_id: null,
      resolution: { version_id: "v1", status: "stale", text: null, editable: false },
    },
  ],
  evidence: [
    {
      id: "e1",
      result_id: "r1",
      run_id: "run-1",
      source_kind: "imported",
      test_name: "Call 1",
      metric_key: "k",
      quotes: [],
      withdrawn_at: null,
    },
  ],
});
const fixed = finding("f2", { status: "fixed" });

describe("FindingsView", () => {
  beforeEach(() => {
    HTMLDialogElement.prototype.showModal = vi.fn(function (this: HTMLDialogElement) {
      this.setAttribute("open", "");
    });
    HTMLDialogElement.prototype.close = vi.fn(function (this: HTMLDialogElement) {
      this.removeAttribute("open");
    });
    findingsFilter.set({ ...DEFAULT_FINDINGS_FILTER });
    selectedFindingId.set(null);
    currentAgentId.set("agent-1");
    apiMock.listFindings.mockResolvedValue([withEvidence, fixed]);
    apiMock.listFixLoops.mockResolvedValue([]);
  });

  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
    currentAgentId.set(null);
  });

  it("lists findings with anchors, stale styling and evidence counts", async () => {
    render(FindingsView);

    const row = (await screen.findByText("Root cause f1")).closest("[role=row]") as HTMLElement;
    expect(within(row).getByText("greet → gone").classList.contains("stale")).toBe(true);
    expect(within(row).getByText("Evidence: 1").classList.contains("muted-chip")).toBe(false);
    const other = screen.getByText("Root cause f2").closest("[role=row]") as HTMLElement;
    expect(within(other).getByText("Evidence: 0").classList.contains("muted-chip")).toBe(true);
  });

  it("filters by clicking a summary card and remembers the filter", async () => {
    render(FindingsView);
    await screen.findByText("Root cause f1");

    const card = document.querySelector('.summary-card[data-status="fixed"]') as HTMLElement;
    await fireEvent.click(card);

    expect(screen.queryByText("Root cause f1")).toBeNull();
    expect(screen.getByText("Root cause f2")).toBeTruthy();
    expect(get(findingsFilter).status).toBe("fixed");
  });

  it("changes the status of selected findings in bulk", async () => {
    apiMock.setFindingsStatus.mockResolvedValue([{ ...withEvidence, status: "wont_fix" }]);
    render(FindingsView);
    await screen.findByText("Root cause f1");

    const row = screen.getByText("Root cause f1").closest("[role=row]") as HTMLElement;
    await fireEvent.click(within(row).getByRole("checkbox"));
    const bar = screen.getByRole("toolbar", { name: "Bulk actions" });
    await fireEvent.click(within(bar).getByRole("button", { name: "Won't fix" }));

    await waitFor(() =>
      expect(apiMock.setFindingsStatus).toHaveBeenCalledWith("agent-1", ["f1"], "wont_fix"),
    );
  });

  it("confirms Retest with the evaluation set size before starting a loop", async () => {
    apiMock.estimateFixLoop.mockResolvedValue({
      dry_run: true,
      evaluation_set: {
        target_result_ids: ["r1"],
        included_result_ids: ["r1", "r2", "r3"],
        sampled_out_result_ids: [],
        unjudgeable_result_ids: [],
        baseline_error_result_ids: [],
      },
      calls: 3,
      estimated_llm_calls: 21,
      cache_enabled: false,
    });
    render(FindingsView);
    const row = (await screen.findByText("Root cause f1")).closest("[role=row]") as HTMLElement;

    await fireEvent.click(within(row).getByRole("button", { name: /Retest/ }));

    expect((await screen.findByTestId("evaluation-set-size")).textContent).toContain("3 calls");
    expect(screen.getByTestId("estimated-llm-calls").textContent).toBe("21");
    expect(screen.getByText(/cache is off/)).toBeTruthy();
    expect(apiMock.estimateFixLoop).toHaveBeenCalledWith("agent-1", { finding_id: "f1" });
    expect(apiMock.startFixLoop).not.toHaveBeenCalled();
  });

  it("opens a finding's anchors on the plot", async () => {
    render(FindingsView);
    const row = (await screen.findByText("Root cause f1")).closest("[role=row]") as HTMLElement;

    await fireEvent.click(within(row).getByRole("button", { name: /Open on plot/ }));

    expect(get(currentView)).toBe("config");
    expect(get(plotFocus)?.anchors.map((a) => a.id)).toEqual(["a1", "a2"]);
  });

  it("shows an empty state", async () => {
    apiMock.listFindings.mockResolvedValue([]);
    render(FindingsView);

    expect(await screen.findByText("No findings yet.")).toBeTruthy();
  });
});
