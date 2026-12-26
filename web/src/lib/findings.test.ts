import { describe, it, expect } from "vitest";
import { DEFAULT_FINDINGS_FILTER } from "./stores";
import type { Finding } from "./types";
import {
  evidenceCount,
  excerpt,
  filterFindings,
  formatTolerance,
  formatUsageTokens,
  groupFindings,
  findingSources,
} from "./findings";

function finding(id: string, overrides: Partial<Finding> = {}): Finding {
  return {
    id,
    agent_id: "a1",
    agent_version_id: null,
    status: "open",
    root_cause: `Cause ${id}`,
    judge_model: null,
    skill_revision_id: null,
    fixed_by_version_id: null,
    created_at: null,
    updated_at: null,
    anchors: [],
    evidence: [],
    ...overrides,
  };
}

const evidence = (id: string, resultId: string | null, extra: object = {}) => ({
  id,
  result_id: resultId,
  run_id: "run-1",
  source_kind: "imported" as const,
  test_name: null,
  metric_key: null,
  quotes: [],
  withdrawn_at: null,
  ...extra,
});

describe("findings helpers", () => {
  it("counts distinct live results as evidence", () => {
    const f = finding("f1", {
      evidence: [
        evidence("e1", "r1"),
        evidence("e2", "r1"),
        evidence("e3", "r2"),
        evidence("e4", "r3", { withdrawn_at: "2026-01-01" }),
        evidence("e5", null),
      ],
    });

    expect(evidenceCount(f)).toBe(2);
    expect(evidenceCount(finding("f2"))).toBe(0);
    expect(findingSources(f)).toEqual(["imported"]);
  });

  it("filters by status, node, anchor kind, run, source and text", () => {
    const a = finding("a", {
      anchors: [{ id: "x", kind: "node_prompt", node_id: "greet", agent_version_id: null }],
      evidence: [evidence("e1", "r1", { quotes: [{ turn_index: 1, quote: "No refunds" }] })],
    });
    const b = finding("b", { status: "fixed" });
    const all = [a, b];

    expect(filterFindings(all, { ...DEFAULT_FINDINGS_FILTER, status: "fixed" })).toEqual([b]);
    expect(filterFindings(all, { ...DEFAULT_FINDINGS_FILTER, nodeId: "greet" })).toEqual([a]);
    expect(filterFindings(all, { ...DEFAULT_FINDINGS_FILTER, anchorKind: "node_prompt" })).toEqual([a]);
    expect(filterFindings(all, { ...DEFAULT_FINDINGS_FILTER, runId: "run-1" })).toEqual([a]);
    expect(filterFindings(all, { ...DEFAULT_FINDINGS_FILTER, source: "live" })).toEqual([]);
    expect(filterFindings(all, { ...DEFAULT_FINDINGS_FILTER, text: "refunds" })).toEqual([a]);
  });

  it("groups by node with agent-wide findings last", () => {
    const a = finding("a", { anchors: [{ id: "x", kind: "node_prompt", node_id: "n1", agent_version_id: null }] });
    const b = finding("b", { anchors: [{ id: "y", kind: "general_prompt", agent_version_id: null }] });

    expect(groupFindings([b, a], "node").map((g) => [g.key, g.findings.map((f) => f.id)])).toEqual([
      ["n1", ["a"]],
      ["", ["b"]],
    ]);
  });

  it("shortens a root cause to its first line", () => {
    expect(excerpt("\nFirst line\nsecond")).toBe("First line");
    expect(excerpt("x".repeat(10), 5)).toBe("xxxx…");
  });

  it("says tokens were not reported when no call reported usage", () => {
    const usage = { calls: 4, cached_calls: 0, unknown_calls: 4, prompt_tokens: 0, completion_tokens: 0, total_tokens: 0 };
    expect(formatUsageTokens(usage)).toBe("tokens not reported");
    expect(formatUsageTokens({ ...usage, unknown_calls: 1, total_tokens: 2500 })).toBe("2.5k+ tokens");
    expect(formatUsageTokens({ ...usage, unknown_calls: 0, total_tokens: 900 })).toBe("900 tokens");
  });

  it("drops single-precision noise from the tolerance", () => {
    expect(formatTolerance(0.10000000149011612)).toBe("0.1");
    expect(formatTolerance(0.25)).toBe("0.25");
  });
});
