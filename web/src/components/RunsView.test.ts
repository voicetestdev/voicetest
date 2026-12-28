import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";
import { render, screen, fireEvent, waitFor, cleanup, within } from "@testing-library/svelte";
import { tick } from "svelte";

const apiMock = vi.hoisted(() => ({
  diagnoseResult: vi.fn(),
  diagnoseRun: vi.fn(),
  estimateFixLoop: vi.fn(),
  startFixLoop: vi.fn(),
  listFixLoops: vi.fn(),
  listFindings: vi.fn(),
  replayRun: vi.fn(),
  startRun: vi.fn(),
  listRunsForAgent: vi.fn(),
  countRunsForAgent: vi.fn(),
  getRun: vi.fn(),
  getWebSocketUrl: vi.fn(() => "ws://localhost/api/runs/replay-1/ws"),
}));

vi.mock("../lib/api", () => ({ api: apiMock }));

import {
  activeFixLoops,
  currentRunWithResults,
  selectedResultId,
  currentAgentId,
  currentRunId,
  concurrencyByRunId,
  currentView,
  findingsFilter,
  settings,
} from "../lib/stores";
import { get } from "svelte/store";
import type { DiagnoseResponse, RunResultRecord } from "../lib/types";
import RunsView from "./RunsView.svelte";

function failedResult(id: string, name: string): RunResultRecord {
  return {
    id,
    run_id: "run-1",
    test_case_id: `tc-${id}`,
    test_name: name,
    status: "fail",
    duration_ms: 10,
    turn_count: 2,
    end_reason: "max_turns",
    error_message: null,
    transcript_json: "[]",
    metrics_json: JSON.stringify([
      { metric: "Greets the caller", passed: false, reasoning: "no greeting", score: 0.2, threshold: 0.7 },
    ]),
    audio_metrics_json: null,
    nodes_visited: "[]",
    tools_called: "[]",
    models_used: null,
    created_at: new Date().toISOString(),
  };
}

const diagnosis: DiagnoseResponse = {
  diagnosis: { fault_locations: [], root_cause: "First result's root cause", transcript_evidence: [] },
  fix: {
    changes: [
      {
        anchor: { kind: "node_prompt", node_id: "greeting" },
        original_text: "Hi",
        proposed_text: "Hello",
        rationale: "warmer",
      },
    ],
    summary: "First result's fix",
    confidence: 0.8,
  },
  finding_id: "f1",
  finding: {
    id: "f1",
    agent_id: "agent-1",
    agent_version_id: null,
    status: "open",
    root_cause: "First result's root cause",
    judge_model: null,
    skill_revision_id: null,
    fixed_by_version_id: null,
    created_at: null,
    updated_at: null,
    anchors: [],
    evidence: [],
  },
  result_id: "r1",
  run_id: "run-1",
  usage: {
    phases: {},
    total: {
      calls: 0,
      cached_calls: 0,
      unknown_calls: 0,
      prompt_tokens: 0,
      completion_tokens: 0,
      total_tokens: 0,
    },
  },
};

describe("RunsView diagnosis", () => {
  beforeEach(() => {
    HTMLDialogElement.prototype.showModal = vi.fn(function (this: HTMLDialogElement) {
      this.setAttribute("open", "");
    });
    HTMLDialogElement.prototype.close = vi.fn(function (this: HTMLDialogElement) {
      this.removeAttribute("open");
    });
    apiMock.listFixLoops.mockResolvedValue([]);
    apiMock.listFindings.mockResolvedValue([]);
    Object.defineProperty(window, "matchMedia", {
      value: vi.fn().mockImplementation((query) => ({
        matches: false,
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
      writable: true,
    });
    currentAgentId.set("agent-1");
    currentRunWithResults.set({
      id: "run-1",
      agent_id: "agent-1",
      started_at: new Date().toISOString(),
      completed_at: new Date().toISOString(),
      results: [failedResult("r1", "First test"), failedResult("r2", "Second test")],
    } as never);
    selectedResultId.set("r1");
  });

  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
    currentRunWithResults.set(null);
    selectedResultId.set(null);
  });

  it("names the configured judge in the diagnosis model box", () => {
    settings.set({ models: { agent: null, simulator: null, judge: "openai/gpt-4o" } } as never);
    render(RunsView);

    expect(screen.getByPlaceholderText("Judge model (default: openai/gpt-4o)")).toBeTruthy();
    settings.set(null as never);
  });

  it("ignores a diagnosis that finishes after the selected result changes", async () => {
    let resolveDiagnosis: (value: DiagnoseResponse) => void = () => {};
    apiMock.diagnoseResult.mockImplementation(
      () => new Promise<DiagnoseResponse>((resolve) => (resolveDiagnosis = resolve)),
    );

    render(RunsView);
    await fireEvent.click(await screen.findByRole("button", { name: "Diagnose & fix" }));
    expect(apiMock.diagnoseResult).toHaveBeenCalledWith("r1", undefined);

    selectedResultId.set("r2");
    await tick();
    resolveDiagnosis(diagnosis);
    await waitFor(() => expect(screen.getByRole("button", { name: "Diagnose & fix" })).toBeTruthy());
    await tick();

    expect(apiMock.estimateFixLoop).not.toHaveBeenCalled();
    expect(screen.queryByText("First result's root cause")).toBeNull();
  });

  it("offers Diagnose for a failing imported call without a test case", async () => {
    currentRunWithResults.set({
      id: "run-1",
      agent_id: "agent-1",
      started_at: new Date().toISOString(),
      completed_at: new Date().toISOString(),
      results: [{ ...failedResult("r1", "Imported call"), test_case_id: null, source_kind: "imported" }],
    } as never);

    render(RunsView);

    expect(await screen.findByRole("button", { name: "Diagnose" })).toBeTruthy();
  });

  it("shows a summary linking to the finding and starts a server fix loop", async () => {
    apiMock.diagnoseResult.mockResolvedValue(diagnosis);
    apiMock.estimateFixLoop.mockResolvedValue({
      dry_run: true,
      evaluation_set: {
        target_result_ids: ["r1"],
        included_result_ids: ["r1", "r2"],
        sampled_out_result_ids: [],
        unjudgeable_result_ids: [],
        baseline_error_result_ids: [],
      },
      calls: 2,
      estimated_llm_calls: 14,
      cache_enabled: true,
    });
    apiMock.startFixLoop.mockResolvedValue({
      id: "loop-1",
      finding_id: "f1",
      status: "queued",
      verdict: null,
      attempts: [],
      params: { max_iterations: 3 },
    });

    render(RunsView);
    await fireEvent.click(await screen.findByRole("button", { name: "Diagnose & fix" }));

    expect(await screen.findByText("First result's root cause")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Open finding" })).toBeTruthy();
    expect(screen.queryByText("First result's fix")).toBeNull();
    await waitFor(() => expect(apiMock.estimateFixLoop).toHaveBeenCalledWith("agent-1", { finding_id: "f1" }));
    expect((await screen.findByTestId("estimated-llm-calls")).textContent).toBe("14");

    await fireEvent.click(screen.getByRole("button", { name: "Start" }));

    await waitFor(() =>
      expect(apiMock.startFixLoop).toHaveBeenCalledWith("agent-1", { finding_id: "f1", dry_run: false }),
    );
    expect(Object.keys(get(activeFixLoops))).toEqual(["loop-1"]);
  });

  it("diagnoses a run's failures up to the cap and links to its findings", async () => {
    settings.set({ diagnosis: { max_calls: 1, score_tolerance: 0.1, write_skill_to_disk: false } } as never);
    currentRunId.set("run-1");
    apiMock.diagnoseRun.mockResolvedValue({
      run_id: "run-1",
      agent_id: "agent-1",
      diagnosed_result_ids: ["r1"],
      skipped_result_ids: ["r2"],
      errors: [],
      merges: [{ finding_id: "f1", created: true, result_ids: ["r1"], root_cause: "x" }],
      findings: [diagnosis.finding],
      usage: diagnosis.usage,
    });

    render(RunsView);
    await fireEvent.click(await screen.findByRole("button", { name: "Diagnose failures (1 of 2)" }));

    expect(apiMock.diagnoseRun).toHaveBeenCalledWith("run-1", {});
    expect((await screen.findByTestId("run-diagnosis")).textContent).toContain("into 1 finding");
    await fireEvent.click(screen.getByRole("button", { name: "View findings" }));
    expect(get(currentView)).toBe("findings");
    expect(get(findingsFilter).runId).toBe("run-1");
    settings.set(null);
  });

  it("replays in the background and opens the new run", async () => {
    currentRunId.set("run-1");
    apiMock.replayRun.mockResolvedValue({
      id: "replay-1",
      agent_id: "agent-1",
      started_at: new Date().toISOString(),
      test_count: 2,
      concurrency: 2,
    });
    apiMock.listRunsForAgent.mockResolvedValue([]);
    apiMock.countRunsForAgent.mockResolvedValue({ total: 2 });
    apiMock.getRun.mockResolvedValue({
      id: "replay-1",
      agent_id: "agent-1",
      started_at: new Date().toISOString(),
      completed_at: new Date().toISOString(),
      results: [],
    });

    render(RunsView);
    await fireEvent.click(await screen.findByRole("button", { name: "Replay" }));

    await waitFor(() => expect(apiMock.getRun).toHaveBeenCalledWith("replay-1"));
    expect(apiMock.replayRun).toHaveBeenCalledWith("run-1");
    expect(get(currentRunId)).toBe("replay-1");
    expect(get(concurrencyByRunId)["replay-1"]).toBe(2);
  });
});

describe("RunsView stability", () => {
  function repeated(
    id: string,
    testId: string,
    name: string,
    status: RunResultRecord["status"],
    index: number,
  ): RunResultRecord {
    return { ...failedResult(id, name), test_case_id: testId, status, repeat_index: index };
  }

  beforeEach(() => {
    apiMock.listFixLoops.mockResolvedValue([]);
    apiMock.listFindings.mockResolvedValue([]);
    apiMock.startRun.mockResolvedValue({
      id: "run-2",
      agent_id: "agent-1",
      started_at: new Date().toISOString(),
      test_count: 6,
      concurrency: 1,
      repeat: 3,
    });
    currentAgentId.set("agent-1");
    currentRunWithResults.set({
      id: "run-1",
      agent_id: "agent-1",
      started_at: new Date().toISOString(),
      completed_at: new Date().toISOString(),
      results: [
        repeated("a1", "tc-a", "Greets", "pass", 1),
        repeated("b1", "tc-b", "Books", "pass", 1),
        repeated("a2", "tc-a", "Greets", "fail", 2),
        repeated("b2", "tc-b", "Books", "pass", 2),
        repeated("a3", "tc-a", "Greets", "pass", 3),
        repeated("b3", "tc-b", "Books", "pass", 3),
      ],
      stability: [
        {
          key: "tc-a",
          name: "Greets",
          runs: 3,
          passed: 2,
          failed: 1,
          errored: 0,
          pending: 0,
          pass_rate: 2 / 3,
          verdict: "flaky",
          metrics: [
            { key: "Greets the caller", metric: "Greets the caller", runs: 3, passed: 2, mean: 0.6, min: 0.2, max: 0.9, stddev: 0.3 },
            { key: "includes:hello", metric: "includes: hello", runs: 3, passed: 1, mean: null, min: null, max: null, stddev: null },
          ],
        },
        {
          key: "tc-b",
          name: "Books",
          runs: 3,
          passed: 3,
          failed: 0,
          errored: 0,
          pending: 0,
          pass_rate: 1,
          verdict: "stable_pass",
          metrics: [],
        },
      ],
    } as never);
    selectedResultId.set(null);
  });

  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
    currentRunWithResults.set(null);
    selectedResultId.set(null);
  });

  it("summarizes each test's repeats", () => {
    render(RunsView);

    const table = screen.getByRole("table", { name: "Stability" });
    expect(table.textContent).toContain("Greets");
    expect(table.textContent).toContain("2/3");
    expect(table.textContent).toContain("Flaky");
    expect(table.textContent).toContain("Stable pass");
    expect(table.textContent).toContain("0.20–0.90");
  });

  it("shows how many repeats passed each metric, including rules without a score", () => {
    render(RunsView);

    const metrics = Array.from(screen.getByRole("table", { name: "Stability" }).querySelectorAll(".metric")).map(
      (m) => m.textContent?.replace(/\s+/g, " ").trim(),
    );
    expect(metrics).toContain("includes: hello 1/3");
    expect(metrics).toContain("Greets the caller 2/3 · 0.60 (0.20–0.90)");
  });

  it("labels each result with its repeat", () => {
    render(RunsView);

    expect(screen.getAllByText("#2/3")).toHaveLength(2);
  });

  it("filters results to one test when its stability row is chosen", async () => {
    render(RunsView);

    const table = screen.getByRole("table", { name: "Stability" });
    await fireEvent.click(within(table).getByRole("button", { name: "Greets" }));

    const names = Array.from(document.querySelectorAll(".results-list .test-name")).map((n) => n.textContent);
    expect(names).toEqual(["Greets", "Greets", "Greets"]);
  });

  it("re-runs each test once per repeat, with the same repeat count", async () => {
    render(RunsView);

    await fireEvent.click(screen.getByTitle("Re-run tests"));
    await fireEvent.click(screen.getByRole("button", { name: /Re-run all tests \(2\)/ }));

    await waitFor(() => {
      expect(apiMock.startRun).toHaveBeenCalledWith("agent-1", ["tc-a", "tc-b"], { concurrency: 1, repeat: 3 });
    });
  });

  it("checks stability by running each test five times", async () => {
    currentRunWithResults.set({
      id: "run-3",
      agent_id: "agent-1",
      started_at: new Date().toISOString(),
      completed_at: new Date().toISOString(),
      results: [failedResult("r1", "First test"), failedResult("r2", "Second test")],
    } as never);
    render(RunsView);

    await fireEvent.click(screen.getByTitle("Re-run tests"));
    await fireEvent.click(screen.getByRole("button", { name: /Check stability: run failed 5 times/ }));

    await waitFor(() => {
      expect(apiMock.startRun).toHaveBeenCalledWith("agent-1", ["tc-r1", "tc-r2"], { concurrency: 1, repeat: 5 });
    });
  });
});
