/**
 * E2E tests for the Findings tab, a fix loop's attempts timeline and the
 * History view, against mocked API routes.
 *
 * Run with:
 *   cd web && npx vite build && npx playwright test --config=e2e/playwright.config.ts findings-history
 */

import { test, expect, type Page, type Route } from "@playwright/test";

const AGENT_ID = "agent-e2e";
const NOW = "2026-11-20T10:00:00Z";

const agent = {
  id: AGENT_ID,
  name: "Clinic bot",
  source_type: "custom",
  source_path: null,
  tests_paths: null,
  metrics_config: null,
  start_speaker: null,
  current_version_id: "v2",
  created_at: NOW,
  updated_at: NOW,
};

const graph = {
  source_type: "custom",
  entry_node_id: "greet",
  nodes: {
    greet: {
      id: "greet",
      state_prompt: "Greet the caller.",
      node_type: "conversation",
      transitions: [
        { id: "to_end", target_node_id: "end", condition: { type: "llm_prompt", value: "Caller is done" } },
      ],
    },
    end: { id: "end", state_prompt: "Say goodbye.", node_type: "end", transitions: [] },
  },
  source_metadata: { general_prompt: "Be kind." },
  snippets: {},
};

const evidence = (id: string, resultId: string, extra: object = {}) => ({
  id,
  result_id: resultId,
  run_id: "run-1",
  source_kind: "imported",
  test_name: `Call ${resultId}`,
  metric_key: "Offers a refund",
  quotes: [{ turn_index: 1, quote: "No refunds for anyone." }],
  withdrawn_at: null,
  ...extra,
});

const openFinding = {
  id: "f-open",
  agent_id: AGENT_ID,
  agent_version_id: "v1",
  status: "fix_proposed",
  root_cause: "The greeting node forbids refunds outright.",
  judge_model: "openai/gpt-4o",
  skill_revision_id: null,
  fixed_by_version_id: null,
  created_at: NOW,
  updated_at: NOW,
  anchors: [
    {
      id: "a1",
      kind: "node_prompt",
      node_id: "greet",
      agent_version_id: "v1",
      resolution: { version_id: "v2", status: "resolved", text: "Greet the caller.", editable: true },
    },
    {
      id: "a2",
      kind: "edge_condition",
      node_id: "greet",
      edge_id: "gone",
      target_node_id: "billing",
      agent_version_id: "v1",
      resolution: { version_id: "v2", status: "stale", text: null, editable: false },
    },
  ],
  evidence: [
    evidence("e1", "r1"),
    evidence("e2", "r2", { withdrawn_at: NOW, quotes: [{ turn_index: 2, quote: "Withdrawn quote" }] }),
  ],
};

const notReproduced = {
  ...openFinding,
  id: "f-nr",
  status: "not_reproduced",
  root_cause: "The judge misread a polite refusal.",
  anchors: [],
  evidence: [],
};

const outcome = (target: boolean, metricOutcome: string, baselinePassed: boolean, newPassed: boolean) => ({
  source_result_id: target ? "r1" : "r3",
  target,
  baseline_result_id: target ? "b1" : "b3",
  patched_result_id: target ? "p1" : "p3",
  patched_status: newPassed ? "pass" : "fail",
  error: null,
  retried: false,
  divergence: target ? { node_path: null, text: { turn: 1, message_index: 2 }, tool_call: null } : null,
  metrics: [
    {
      source_result_id: target ? "r1" : "r3",
      key: "llm:refund",
      metric: "Offers a refund",
      target,
      outcome: metricOutcome,
      baseline_passed: baselinePassed,
      baseline_score: baselinePassed ? 0.9 : 0.2,
      new_passed: newPassed,
      new_score: newPassed ? 0.95 : 0.3,
      threshold: 0.7,
      diverged: false,
    },
  ],
});

const change = {
  anchor: { kind: "node_prompt", node_id: "greet" },
  original_text: "Greet the caller.",
  proposed_text: "Greet the caller and offer refunds when asked.",
  rationale: "Allow refunds",
};

const usage = (tokens: number) => ({
  phases: {},
  total: { calls: 6, cached_calls: 2, unknown_calls: 0, prompt_tokens: tokens, completion_tokens: 0, total_tokens: tokens },
});

const loop = {
  id: "loop-1",
  agent_id: AGENT_ID,
  finding_id: "f-open",
  status: "completed",
  params: {
    max_iterations: 3,
    score_tolerance: 0.1,
    max_calls: 50,
    include_other_calls: true,
    result_ids: null,
    save_on_fixed: false,
  },
  base_version_id: "v1",
  baseline_run_id: "run-base",
  metrics_snapshot: null,
  cache_enabled: false,
  evaluation_set: {
    target_result_ids: ["r1"],
    included_result_ids: ["r1", "r3"],
    sampled_out_result_ids: [],
    unjudgeable_result_ids: [],
    baseline_error_result_ids: [],
  },
  verdict: "fixed",
  stop_reason: "fixed",
  error: null,
  usage: usage(4200),
  heartbeat_at: NOW,
  created_at: NOW,
  completed_at: NOW,
  finding: null,
  attempts: [
    {
      id: "att-1",
      fix_loop_id: "loop-1",
      finding_id: "f-open",
      iteration: 1,
      base_version_id: "v1",
      candidate_version_id: "c1",
      run_id: "run-att-1",
      changes_proposed: [change],
      changes_applied: [],
      changes_skipped: [{ change, reason: "not_found", detail: "text not in node greet" }],
      summary: "First try",
      outcomes: [outcome(true, "unchanged", false, false)],
      verdict: "no_change",
      tolerance: 0.1,
      usage: usage(1500),
      skill_revision_id: null,
      saved_version_id: null,
      needs_recheck: false,
      created_at: NOW,
    },
    {
      id: "att-2",
      fix_loop_id: "loop-1",
      finding_id: "f-open",
      iteration: 2,
      base_version_id: "v1",
      candidate_version_id: "c2",
      run_id: "run-att-2",
      changes_proposed: [change],
      changes_applied: [{ change, normalised: false }],
      changes_skipped: [],
      summary: "Allow refunds",
      outcomes: [outcome(true, "improved", false, true), outcome(false, "unchanged", true, true)],
      verdict: "fixed",
      tolerance: 0.1,
      usage: usage(2100),
      skill_revision_id: null,
      saved_version_id: null,
      needs_recheck: false,
      created_at: NOW,
    },
  ],
};

const versions = [
  { id: "c2", agent_id: AGENT_ID, number: 4, parent_id: "v1", kind: "candidate", origin: "fix", fix_attempt_id: "att-2", finding_id: "f-open", created_by: "fix_loop", content_hash: "h4", created_at: NOW },
  { id: "v2", agent_id: AGENT_ID, number: 2, parent_id: "v1", kind: "saved", origin: "fix", fix_attempt_id: "att-0", finding_id: "f-open", created_by: "ui", content_hash: "h2", created_at: NOW },
  { id: "v1", agent_id: AGENT_ID, number: 1, parent_id: null, kind: "saved", origin: "import", fix_attempt_id: null, finding_id: null, created_by: "ui", content_hash: "h1", created_at: "2026-11-19T10:00:00Z" },
];

const diff = [
  { kind: "node_prompt", node_id: "greet", edge_id: null, go_back_id: null, snippet_name: null, before: "Greet the caller.", after: "Greet the caller and offer refunds." },
];

const estimate = {
  dry_run: true,
  evaluation_set: loop.evaluation_set,
  calls: 2,
  estimated_llm_calls: 17,
  cache_enabled: true,
};

interface Calls {
  [key: string]: unknown[];
}

async function mockApi(page: Page, overrides: { agent?: typeof agent; graph?: object } = {}): Promise<Calls> {
  const calls: Calls = {};
  const record = (key: string, body: unknown) => {
    (calls[key] ??= []).push(body);
  };
  const json = (route: Route, body: unknown, status = 200) =>
    route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.replace(/^\/api/, "");
    const method = request.method();
    const body = request.postDataJSON?.() ?? null;
    const a = `/agents/${AGENT_ID}`;

    if (method === "GET" && path === "/agents") return json(route, [overrides.agent ?? agent]);
    if (method === "GET" && path === a) return json(route, overrides.agent ?? agent);
    if (path === "/settings") {
      return json(route, {
        models: { agent: null, simulator: null, judge: "openai/gpt-4o" },
        run: { max_turns: 10, verbose: false, flow_judge: false, streaming: false, test_model_precedence: false, audio_eval: false },
        audio: { tts_url: "", stt_url: "" },
        diagnosis: { score_tolerance: 0.1, max_calls: 50, write_skill_to_disk: false },
        env: {},
      });
    }
    if (path === "/importers") return json(route, []);
    if (path === "/exporters") return json(route, [{ id: "retell-cf", name: "Retell CF", description: "", ext: "json" }]);
    if (path === `${a}/graph`) return json(route, overrides.graph ?? graph);
    if (path === `${a}/tests`) return json(route, []);
    if (path === `${a}/runs`) return json(route, []);
    if (path === `${a}/runs/count`) return json(route, { total: 0 });
    if (path === `${a}/findings`) return json(route, [openFinding, notReproduced]);
    if (path === "/findings/f-open") return json(route, openFinding);
    if (path === "/findings/f-nr" && method === "GET") return json(route, notReproduced);
    if (path === "/findings/f-nr" && method === "PATCH") {
      record("patchFinding", body);
      return json(route, { ...notReproduced, status: (body as { status: string }).status });
    }
    if (path === `${a}/fix-loops` && method === "GET") {
      const statuses = url.searchParams.getAll("status");
      const listed = [{ ...loop, attempts: [] }];
      return json(route, statuses.length ? listed.filter((l) => statuses.includes(l.status)) : listed);
    }
    if (path === `${a}/fix-loops` && method === "POST") {
      record("fixLoops", body);
      if ((body as { dry_run?: boolean }).dry_run) return json(route, estimate);
      return json(route, { ...loop, id: "loop-2", status: "queued", verdict: null, attempts: [] });
    }
    if (path === "/fix-loops/loop-1") return json(route, loop);
    if (path === "/fix-attempts/att-2/save") {
      record("save", body);
      return json(
        route,
        { detail: "The agent changed", skipped: [{ change, reason: "not_found", detail: "greet was edited" }] },
        409,
      );
    }
    if (path === `${a}/guidelines`) return json(route, []);
    if (path === `${a}/versions`) return json(route, versions);
    if (path === `${a}/versions/v1/diff/v2`) return json(route, diff);
    if (path === "/agent-versions/v1/revert") {
      record("revert", body);
      return json(route, { ...versions[2], id: "v5", number: 5, origin: "revert" });
    }
    return json(route, { detail: `Not mocked: ${method} ${path}` }, 404);
  });
  return calls;
}

test.describe("Findings, fix loops and history", () => {
  test("lists findings, filters them and opens one with its evidence", async ({ page }) => {
    await mockApi(page);
    await page.goto(`/#/agent/${AGENT_ID}/findings`);

    const rows = page.locator(".finding-row[data-finding-id]");
    await expect(rows).toHaveCount(2);
    await expect(page.locator(".tab-item", { hasText: "Findings" })).toContainText("2");
    await expect(page.locator(".chips")).toContainText("v2");
    await expect(page.locator(".chips")).toContainText("openai/gpt-4o");

    const open = page.locator('.finding-row[data-finding-id="f-open"]');
    await expect(open.locator(".evidence-chip")).toHaveText("Evidence: 1");
    await expect(open.locator(".anchor-chip.stale")).toHaveText("greet → billing");
    await expect(page.locator('.finding-row[data-finding-id="f-nr"] .evidence-chip')).toHaveClass(/muted-chip/);

    await page.locator('.summary-card[data-status="not_reproduced"]').click();
    await expect(rows).toHaveCount(1);
    await page.reload();
    await expect(page.locator(".finding-row[data-finding-id]")).toHaveCount(1);
    await page.getByRole("button", { name: "Clear filters" }).first().click();
    await expect(rows).toHaveCount(2);

    await open.getByRole("button", { name: /greeting node forbids/ }).click();
    await expect(page).toHaveURL(new RegExp(`#/agent/${AGENT_ID}/findings/f-open$`));
    await expect(page.locator(".evidence-list s")).toHaveText("Withdrawn quote");
    await expect(page.locator(".anchor-list .stale-note")).toBeVisible();
  });

  test("shows the attempts timeline and handles a save conflict", async ({ page }) => {
    const calls = await mockApi(page);
    await page.goto(`/#/agent/${AGENT_ID}/findings/f-open`);

    const attempts = page.locator(".attempt");
    await expect(attempts).toHaveCount(2);
    await expect(page.locator(".loop .warning").first()).toContainText("cache off");
    const first = page.locator('[data-attempt-id="att-1"]');
    await expect(first).toContainText("not found: text not in node greet");
    const second = page.locator('[data-attempt-id="att-2"]');
    await expect(second.locator(".status-pill").first()).toHaveText("Fixed");
    await expect(second.locator("table.calls tbody tr")).toHaveCount(2);
    await expect(second.locator("table.calls")).toContainText("Diverged: text from turn 1");
    await expect(second.locator('a[href$="/runs/run-base/b1"]')).toBeVisible();
    await expect(second.locator('a[href$="/runs/run-att-2/p1"]')).toBeVisible();
    await expect(second).toContainText("2.1k tokens");

    await second.getByRole("button", { name: "Save fix" }).click();
    const conflict = second.locator(".conflict");
    await expect(conflict).toContainText("greet was edited");
    expect(calls.save).toHaveLength(1);

    await conflict.getByRole("button", { name: "Retest on current version" }).click();
    await expect(page.getByTestId("estimated-llm-calls")).toHaveText("17");
    await page.getByRole("button", { name: "Start", exact: true }).click();
    await expect.poll(() => calls.fixLoops?.length).toBe(2);
    expect(calls.fixLoops).toEqual([
      { finding_id: "f-open", dry_run: true },
      { finding_id: "f-open", dry_run: false },
    ]);
    await expect(page.getByTestId("fix-loop-chip")).toContainText("Fix queued");
  });

  test("explains a not-reproduced finding and marks it a false positive", async ({ page }) => {
    const calls = await mockApi(page);
    await page.goto(`/#/agent/${AGENT_ID}/findings/f-nr`);

    const callout = page.getByTestId("not-reproduced");
    await expect(callout).toContainText("Not reproduced");
    await callout.getByRole("button", { name: "Mark false positive" }).click();
    await expect.poll(() => calls.patchFinding).toEqual([{ status: "false_positive" }]);
  });

  test("diffs two versions in History and reverts with confirmation", async ({ page }) => {
    const calls = await mockApi(page);
    await page.goto(`/#/agent/${AGENT_ID}/config/history`);

    const list = page.getByRole("list", { name: "Agent versions" });
    await expect(list.locator("li")).toHaveCount(2);
    await expect(list.locator('[data-version-id="v2"]')).toContainText("Current");
    await expect(list.locator('[data-version-id="v2"] a')).toHaveAttribute("href", `#/agent/${AGENT_ID}/findings/f-open`);

    await page.getByRole("checkbox", { name: "Compare v1" }).check();
    await page.getByRole("checkbox", { name: "Compare v2" }).check();
    await expect(page).toHaveURL(new RegExp(`#/agent/${AGENT_ID}/config/history/v1\\.\\.v2$`));
    await expect(page.locator(".diff")).toContainText("Greet the caller and offer refunds.");

    await list.locator('[data-version-id="v1"]').getByRole("button", { name: "Revert" }).click();
    const dialog = page.locator("dialog[open]");
    await expect(dialog).toContainText("Make v1's content the agent's current version?");
    await dialog.getByRole("button", { name: "Revert" }).click();
    await expect.poll(() => calls.revert?.length).toBe(1);
  });

  test("disables Revert for a read-only linked agent", async ({ page }) => {
    await mockApi(page, {
      agent: { ...agent, source_path: "/agents/flow.py" },
      graph: { ...graph, source_type: "livekit" },
    });
    await page.goto(`/#/agent/${AGENT_ID}/config/history`);

    await expect(page.locator(".read-only-note")).toContainText("no JSON exporter");
    const revert = page.locator('[data-version-id="v1"]').getByRole("button", { name: "Revert" });
    await expect(revert).toBeDisabled();
  });
});
