<script lang="ts">
  import { api } from "../lib/api";
  import { errorMessage } from "../lib/errors";
  import { pushToast } from "../lib/toast";
  import {
    currentRunWithResults,
    currentRunId,
    currentAgentId,
    currentAgent,
    agentGraph,
    settings,
    runHistory,
    runTotal,
    cancelTest,
    cancelRun,
    cancelPending,
    retryStatus,
    startRun,
    runConcurrency,
    concurrencyFor,
    concurrencyByRunId,
    currentView,
    selectedResultId,
    clearCurrentRun,
    loadRun,
    loadRunHistory,
    now,
    selectResult as navigateToResult,
    forgetRun,
    fixLoopRevision,
    findingsFilter,
    refreshFindingCounts,
    selectFinding,
    DEFAULT_FINDINGS_FILTER,
  } from "../lib/stores";
  import type {
    RunResultRecord,
    Message,
    MetricResult,
    ModelsUsed,
    DiagnoseResponse,
    Anchor,
    AnchorKind,
    FixLoopVerdict,
    RunDiagnosis,
    StartFixLoopRequest,
  } from "../lib/types";
  import { nextExpectedRole, displayRole, resolveStartSpeaker } from "../lib/types";
  import { setFaviconState, resetFavicon } from "../lib/favicon";
  import { followScroll } from "../lib/follow-scroll";
  import { onDestroy } from "svelte";
  import DropdownMenu from "./DropdownMenu.svelte";
  import FixLoopConfirm from "./FixLoopConfirm.svelte";
  import StatusPill from "./StatusPill.svelte";
  import StabilityTable from "./StabilityTable.svelte";

  let audioEvalLoading = $state<string | null>(null);

  let diagnosing = $state(false);
  let diagnosisResult = $state<DiagnoseResponse | null>(null);
  let diagnosisError = $state<string | null>(null);
  let diagnosisModel = $state("");
  let findingVerdict = $state<FixLoopVerdict | null>(null);
  let fixRequest = $state<StartFixLoopRequest | null>(null);
  let runDiagnosing = $state(false);
  let runDiagnosis = $state<RunDiagnosis | null>(null);
  let runDiagnosisError = $state<string | null>(null);
  let diagnosisToken = 0;

  $effect(() => {
    $selectedResultId;
    diagnosisToken++;
    diagnosing = false;
    diagnosisResult = null;
    diagnosisError = null;
    findingVerdict = null;
    fixRequest = null;
  });

  $effect(() => {
    $currentRunId;
    runDiagnosis = null;
    runDiagnosisError = null;
  });

  $effect(() => {
    const findingId = diagnosisResult?.finding_id;
    const agentId = $currentAgentId;
    void $fixLoopRevision;
    if (!findingId || !agentId) return;
    let cancelled = false;
    api
      .listFixLoops(agentId)
      .then((loops) => {
        if (cancelled) return;
        findingVerdict = loops.find((l) => l.finding_id === findingId)?.verdict ?? null;
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  });

  async function diagnose(resultId: string, thenFix: boolean) {
    const token = ++diagnosisToken;
    diagnosing = true;
    diagnosisError = null;
    try {
      const model = diagnosisModel.trim() || undefined;
      const result = await api.diagnoseResult(resultId, model);
      if (token !== diagnosisToken) return;
      diagnosisResult = result;
      void refreshFindingCounts(result.finding.agent_id);
      if (thenFix) fixRequest = { finding_id: result.finding_id, ...(model ? { model } : {}) };
    } catch (e) {
      if (token !== diagnosisToken) return;
      diagnosisError = errorMessage(e, "Diagnosis failed");
    } finally {
      if (token === diagnosisToken) diagnosing = false;
    }
  }

  function startFixLoop() {
    if (!diagnosisResult) return;
    const model = diagnosisModel.trim() || undefined;
    fixRequest = { finding_id: diagnosisResult.finding_id, ...(model ? { model } : {}) };
  }

  function dismissDiagnosis() {
    diagnosisToken++;
    diagnosisResult = null;
    diagnosisError = null;
    findingVerdict = null;
  }

  const diagnosableResults = $derived(
    ($currentRunWithResults?.results ?? []).filter((r) => r.status === "fail")
  );
  const diagnoseCap = $derived($settings?.diagnosis?.max_calls ?? null);

  async function diagnoseRunFailures() {
    const runId = $currentRunId;
    const agentId = $currentAgentId;
    if (!runId || !agentId || runDiagnosing) return;
    runDiagnosing = true;
    runDiagnosisError = null;
    try {
      const model = diagnosisModel.trim() || undefined;
      runDiagnosis = await api.diagnoseRun(runId, model ? { model } : {});
      void refreshFindingCounts(agentId);
    } catch (e) {
      runDiagnosisError = errorMessage(e, "The run could not be diagnosed");
    } finally {
      runDiagnosing = false;
    }
  }

  function viewRunFindings() {
    const runId = runDiagnosis?.run_id;
    if (!runId) return;
    findingsFilter.update((f) => ({ ...DEFAULT_FINDINGS_FILTER, grouping: f.grouping, runId }));
    selectFinding(null);
  }

  function getAnchorKindLabel(kind: AnchorKind): string {
    switch (kind) {
      case "general_prompt": return "General Prompt";
      case "node_prompt": return "Node Prompt";
      case "edge_condition": return "Edge Condition";
      case "global_entry": return "Global Entry";
      case "go_back": return "Go-Back";
      case "snippet": return "Snippet";
      case "missing_edge": return "Missing Edge";
      case "dynamic_variable": return "Dynamic Variable";
      default: return kind;
    }
  }

  function getAnchorRef(anchor: Anchor): string | null {
    switch (anchor.kind) {
      case "edge_condition": return anchor.edge_id ?? anchor.node_id ?? null;
      case "go_back": return anchor.go_back_id ?? null;
      case "snippet": return anchor.snippet_name ?? null;
      case "missing_edge":
        return anchor.target_node_id ? `${anchor.node_id} → ${anchor.target_node_id}` : anchor.node_id ?? null;
      case "dynamic_variable":
        return anchor.variable_origin ? `${anchor.variable_name} (${anchor.variable_origin})` : anchor.variable_name ?? null;
      default: return anchor.node_id ?? null;
    }
  }

  function heardText(msg: Message): string | undefined {
    const audio = msg.metadata?.audio as { heard?: string } | undefined;
    const heard = audio?.heard ?? (msg.metadata?.heard as string | undefined);
    return heard || undefined;
  }

  function hasAudioEval(result: RunResultRecord): boolean {
    const transcript = parseTranscript(result.transcript_json);
    return transcript.some((m) => m.role === "assistant" && heardText(m));
  }

  async function runAudioEval(resultId: string) {
    audioEvalLoading = resultId;
    try {
      const updated = await api.audioEvalResult(resultId);
      // Update the result in the store
      currentRunWithResults.update((run) => {
        if (!run) return run;
        return {
          ...run,
          results: run.results.map((r) =>
            r.id === resultId ? { ...r, ...updated } : r
          ),
        };
      });
    } catch (e) {
      pushToast(errorMessage(e, "Audio evaluation failed"));
    }
    audioEvalLoading = null;
  }

  function parseAudioMetrics(json: string | MetricResult[] | null): MetricResult[] {
    if (!json) return [];
    if (Array.isArray(json)) return json;
    try {
      return JSON.parse(json);
    } catch {
      return [];
    }
  }

  function diffWords(original: string, heard: string): string {
    const origWords = original.split(/\s+/);
    const heardWords = heard.split(/\s+/);
    const result: string[] = [];

    const m = origWords.length;
    const n = heardWords.length;

    // Build LCS table
    const dp: number[][] = Array.from({ length: m + 1 }, () => Array(n + 1).fill(0));
    for (let i = 1; i <= m; i++) {
      for (let j = 1; j <= n; j++) {
        if (origWords[i - 1].toLowerCase() === heardWords[j - 1].toLowerCase()) {
          dp[i][j] = dp[i - 1][j - 1] + 1;
        } else {
          dp[i][j] = Math.max(dp[i - 1][j], dp[i][j - 1]);
        }
      }
    }

    // Backtrack to produce diff
    let i = m, j = n;
    const parts: { type: "same" | "del" | "ins"; text: string }[] = [];
    while (i > 0 || j > 0) {
      if (i > 0 && j > 0 && origWords[i - 1].toLowerCase() === heardWords[j - 1].toLowerCase()) {
        parts.unshift({ type: "same", text: origWords[i - 1] });
        i--; j--;
      } else if (j > 0 && (i === 0 || dp[i][j - 1] >= dp[i - 1][j])) {
        parts.unshift({ type: "ins", text: heardWords[j - 1] });
        j--;
      } else {
        parts.unshift({ type: "del", text: origWords[i - 1] });
        i--;
      }
    }

    for (const part of parts) {
      const escaped = part.text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
      if (part.type === "del") {
        result.push(`<del>${escaped}</del>`);
      } else if (part.type === "ins") {
        result.push(`<ins>${escaped}</ins>`);
      } else {
        result.push(escaped);
      }
    }

    return result.join(" ");
  }

  function formatRelativeTime(dateStr: string, nowMs: number): string {
    const diff = nowMs - new Date(dateStr).getTime();
    const minutes = Math.floor(diff / 60000);
    if (minutes < 1) return "just now";
    if (minutes < 60) return `${minutes}m ago`;
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return `${hours}h ago`;
    const days = Math.floor(hours / 24);
    return `${days}d ago`;
  }

  let userPinned = $state(false);
  let statusFilter = $state<"pass" | "fail" | null>(null);
  let stabilityKey = $state<string | null>(null);
  let stabilityRunId: string | null = null;

  $effect(() => {
    const runId = $currentRunWithResults?.id ?? null;
    if (runId !== stabilityRunId) {
      stabilityRunId = runId;
      stabilityKey = null;
    }
  });
  let deleting = $state(false);
  let replaying = $state(false);

  function selectResult(id: string) {
    userPinned = true;
    navigateToResult(id);
  }

  // Auto-select: only when user hasn't pinned a result
  $effect(() => {
    const results = $currentRunWithResults?.results ?? [];
    if (results.length === 0) return;

    // If the current selection still exists, respect it
    if ($selectedResultId && results.find((r) => r.id === $selectedResultId)) {
      if (userPinned) return;
    }

    // Auto-follow running test when not pinned
    const runningResult = results.find((r) => r.status === "running");
    if (runningResult && !userPinned) {
      $selectedResultId = runningResult.id;
    } else if (!$selectedResultId || !results.find((r) => r.id === $selectedResultId)) {
      // Nothing selected or selection no longer exists — select first result
      $selectedResultId = results[0].id;
    }
  });

  // Reset pin when switching runs
  $effect(() => {
    $currentRunId;
    userPinned = false;
  });

  // Dynamic favicon: show pass/fail/running badge in browser tab
  $effect(() => {
    const run = $currentRunWithResults;
    if (!run) {
      resetFavicon();
      return;
    }
    const results = run.results ?? [];
    if (!run.completed_at && results.some((r) => r.status === "running")) {
      setFaviconState("running");
    } else if (run.completed_at) {
      const hasFailures = results.some(
        (r) => r.status === "fail" || r.status === "error",
      );
      setFaviconState(hasFailures ? "fail" : "pass");
    }
  });

  onDestroy(() => resetFavicon());

  function parseTranscript(json: string | Message[] | null): Message[] {
    if (!json) return [];
    if (Array.isArray(json)) return json;
    try {
      return JSON.parse(json);
    } catch {
      return [];
    }
  }

  function parseMetrics(json: string | MetricResult[] | null): MetricResult[] {
    if (!json) return [];
    if (Array.isArray(json)) return json;
    try {
      return JSON.parse(json);
    } catch {
      return [];
    }
  }

  function parseModelsUsed(json: string | ModelsUsed | null): ModelsUsed | null {
    if (!json) return null;
    if (typeof json === "object") return json;
    try {
      return JSON.parse(json);
    } catch {
      return null;
    }
  }

  function getStatusClass(status: string): string {
    if (status === "running") return "running";
    if (status === "error") return "error";
    if (status === "cancelled") return "cancelled";
    return status === "pass" ? "pass" : "fail";
  }

  function getRunSummary(results: RunResultRecord[]): { passed: number; failed: number; errors: number; total: number } {
    const passed = results.filter((r) => r.status === "pass").length;
    const failed = results.filter((r) => r.status === "fail").length;
    const errors = results.filter((r) => r.status === "error").length;
    return { passed, failed, errors, total: results.length };
  }

  async function deleteRun() {
    const runId = $currentRunId;
    if (!runId || deleting) return;

    if (!confirm("Delete this run and all its results?")) return;

    deleting = true;
    try {
      await api.deleteRun(runId);
      forgetRun(runId);
      runTotal.update((n) => Math.max(0, n - 1));
    } catch (e) {
      pushToast(errorMessage(e, "Failed to delete run"));
    }
    deleting = false;
  }

  async function replayRun() {
    const runId = $currentRunId;
    const agentId = $currentAgentId;
    if (!runId || !agentId || replaying) return;

    replaying = true;
    try {
      const newRun = await api.replayRun(runId);
      if (newRun.concurrency) {
        concurrencyByRunId.update((m) => ({ ...m, [newRun.id]: newRun.concurrency }));
      }
      await loadRunHistory(agentId);
      await loadRun(newRun.id);
    } catch (e) {
      pushToast(errorMessage(e, "Failed to replay run"));
    }
    replaying = false;
  }

  const rerunnableResults = $derived(
    ($currentRunWithResults?.results ?? []).filter((r) => r.test_case_id)
  );

  const failedResults = $derived(
    rerunnableResults.filter((r) => r.status === "fail" || r.status === "error")
  );

  const stability = $derived($currentRunWithResults?.stability ?? []);

  const repeatCount = $derived(
    Math.max(1, ...($currentRunWithResults?.results ?? []).map((r) => r.repeat_index ?? 1))
  );

  const filteredResults = $derived(() => {
    const all = $currentRunWithResults?.results ?? [];
    const results = stabilityKey
      ? all.filter((r) => (r.test_case_id ?? r.test_name) === stabilityKey)
      : all;
    if (!statusFilter) return results;
    if (statusFilter === "fail") return results.filter((r) => r.status === "fail" || r.status === "error");
    return results.filter((r) => r.status === statusFilter);
  });

  function toggleStatusFilter(filter: "pass" | "fail") {
    statusFilter = statusFilter === filter ? null : filter;
  }

  const selectedRerunResult = $derived(
    rerunnableResults.find((r) => r.id === $selectedResultId) ?? null
  );

  const STABILITY_REPEAT = 5;

  function testIdsOf(results: RunResultRecord[]): string[] {
    return [...new Set(results.map((r) => r.test_case_id!))];
  }

  const rerunTestIds = $derived(testIdsOf(rerunnableResults));
  const failedTestIds = $derived(testIdsOf(failedResults));

  async function rerunTests(testIds: string[], noCache = false, repeat = repeatCount) {
    const agentId = $currentAgentId;
    if (!agentId || testIds.length === 0) return;
    currentView.set("runs");
    const concurrency = concurrencyFor(agentId, $runConcurrency);
    await startRun(agentId, testIds, {
      ...(noCache ? { no_cache: true } : {}),
      concurrency,
      ...(repeat > 1 ? { repeat } : {}),
    });
  }

  function rerunAll() {
    rerunTests(rerunTestIds);
  }

  function rerunFailed() {
    rerunTests(failedTestIds);
  }

  function rerunSelected() {
    if (!selectedRerunResult?.test_case_id) return;
    rerunTests([selectedRerunResult.test_case_id]);
  }

  const selectedResult = $derived(
    $currentRunWithResults?.results.find((r) => r.id === $selectedResultId) ?? null
  );
</script>

<!-- svelte-ignore a11y_no_static_element_interactions -->

<div class="runs-view">
  {#if !$currentRunWithResults && $runHistory.length === 0}
    <div class="empty-state">
      <p>No runs yet</p>
      <p class="hint">Run tests from the Tests tab to see results here.</p>
    </div>
  {:else}
    <div class="run-header">
      <button class="back-btn" onclick={() => clearCurrentRun()}>
        &larr; Runs
      </button>
      {#if $currentRunWithResults}
        <span class="run-date">{formatRelativeTime($currentRunWithResults.started_at, $now)}</span>
      {/if}
      {#if $currentRunWithResults}
        {#if !$currentRunWithResults.completed_at}
          <span class="status-badge running">
            <span class="mini-spinner"></span>
            Running
            {#if ($concurrencyByRunId[$currentRunWithResults.id] ?? 1) > 1}
              · {$concurrencyByRunId[$currentRunWithResults.id]} at a time
            {/if}
          </span>
        {:else}
          {@const summary = getRunSummary($currentRunWithResults.results)}
          <span class="summary">
            <button
              type="button"
              class="filter-btn pass"
              class:active={statusFilter === "pass"}
              onclick={() => toggleStatusFilter("pass")}
            >{summary.passed} passed</button>
            {#if summary.failed > 0}
              <button
                type="button"
                class="filter-btn fail"
                class:active={statusFilter === "fail"}
                onclick={() => toggleStatusFilter("fail")}
              >{summary.failed} failed</button>
            {/if}
            {#if summary.errors > 0}
              <span class="error">{summary.errors} errors</span>
            {/if}
          </span>
        {/if}
        {#if $currentRunWithResults.completed_at && rerunnableResults.length > 0}
          <div class="rerun-dropdown">
            <DropdownMenu minWidth="220px">
              {#snippet trigger(toggle)}
                <button class="rerun-btn" onclick={toggle} title="Re-run tests">
                  Re-run
                  <span class="caret"></span>
                </button>
              {/snippet}
                <li>
                  <button onclick={rerunAll}>
                    Re-run all tests ({rerunTestIds.length})
                  </button>
                </li>
                {#if failedTestIds.length > 0}
                  <li>
                    <button onclick={rerunFailed}>
                      Re-run failed tests ({failedTestIds.length})
                    </button>
                  </li>
                {/if}
                {#if selectedRerunResult}
                  <li>
                    <button onclick={rerunSelected}>
                      Re-run {selectedRerunResult.test_name.length > 30
                        ? selectedRerunResult.test_name.slice(0, 30) + "..."
                        : selectedRerunResult.test_name}
                    </button>
                  </li>
                {/if}
                <li class="menu-separator"></li>
                <li>
                  <button onclick={() => rerunTests(rerunTestIds, true)}>
                    Re-run all without cache ({rerunTestIds.length})
                  </button>
                </li>
                {#if failedTestIds.length > 0}
                  <li>
                    <button onclick={() => rerunTests(failedTestIds, true)}>
                      Re-run failed without cache ({failedTestIds.length})
                    </button>
                  </li>
                {/if}
                {#if selectedRerunResult}
                  <li>
                    <button onclick={() => rerunTests([selectedRerunResult.test_case_id!], true)}>
                      Re-run without cache: {selectedRerunResult.test_name.length > 20
                        ? selectedRerunResult.test_name.slice(0, 20) + "..."
                        : selectedRerunResult.test_name}
                    </button>
                  </li>
                {/if}
                <li class="menu-separator"></li>
                <li>
                  <button onclick={() => rerunTests(rerunTestIds, false, STABILITY_REPEAT)}>
                    Check stability: run all {STABILITY_REPEAT} times ({rerunTestIds.length})
                  </button>
                </li>
                {#if failedTestIds.length > 0}
                  <li>
                    <button onclick={() => rerunTests(failedTestIds, false, STABILITY_REPEAT)}>
                      Check stability: run failed {STABILITY_REPEAT} times ({failedTestIds.length})
                    </button>
                  </li>
                {/if}
            </DropdownMenu>
          </div>
        {/if}
        {#if $currentRunWithResults.completed_at && diagnosableResults.length > 0}
          <button
            class="replay-btn"
            onclick={diagnoseRunFailures}
            disabled={runDiagnosing}
            title={diagnoseCap !== null && diagnosableResults.length > diagnoseCap
              ? `Diagnoses the first ${diagnoseCap} failing results ([diagnosis] max_calls)`
              : "Diagnose every failing result and merge them into findings"}
          >
            {runDiagnosing
              ? "Diagnosing…"
              : `Diagnose failures (${diagnoseCap !== null ? Math.min(diagnosableResults.length, diagnoseCap) : diagnosableResults.length}${diagnoseCap !== null && diagnosableResults.length > diagnoseCap ? ` of ${diagnosableResults.length}` : ""})`}
          </button>
        {/if}
        {#if $currentRunWithResults.completed_at}
          <button
            class="replay-btn"
            onclick={replayRun}
            disabled={replaying || $currentRunWithResults.results.length === 0}
            title="Replay this run's user turns against the agent's current version and judge them again"
          >
            {replaying ? "Replaying..." : "Replay"}
          </button>
          <button
            class="delete-run-btn"
            onclick={deleteRun}
            disabled={deleting}
            title="Delete run"
          >
            {deleting ? "Deleting..." : "Delete"}
          </button>
        {:else}
          <button
            class="cancel-run-btn"
            onclick={cancelRun}
            disabled={$cancelPending.run}
            title="Cancel run"
          >{$cancelPending.run ? "Cancelling…" : "Cancel"}</button>
        {/if}
      {/if}
    </div>

    {#if runDiagnosis}
      <div class="run-diagnosis" role="status" data-testid="run-diagnosis">
        <span>
          Diagnosed {runDiagnosis.diagnosed_result_ids.length} failing result{runDiagnosis.diagnosed_result_ids.length === 1 ? "" : "s"}
          into {runDiagnosis.findings.length} finding{runDiagnosis.findings.length === 1 ? "" : "s"}{runDiagnosis.merges.some((m) => !m.created) ? ", some merged into existing findings" : ""}.
          {#if runDiagnosis.skipped_result_ids.length > 0}
            {runDiagnosis.skipped_result_ids.length} skipped over the cap.
          {/if}
          {#if runDiagnosis.errors.length > 0}
            {runDiagnosis.errors.length} could not be diagnosed.
          {/if}
        </span>
        <button class="link-btn" onclick={viewRunFindings}>View findings</button>
        <button class="link-btn" onclick={() => (runDiagnosis = null)}>Dismiss</button>
      </div>
    {/if}
    {#if runDiagnosisError}
      <div class="error-box run-diagnosis-error" role="alert">
        <strong>Diagnosis Error:</strong>
        <pre>{runDiagnosisError}</pre>
      </div>
    {/if}
    {#if stability.length > 0}
      <StabilityTable {stability} selectedKey={stabilityKey} onSelect={(key) => (stabilityKey = key)} />
    {/if}
    {#if $currentRunWithResults}
    <div class="layout">
      <section class="results">
        <ul class="results-list">
          {#each filteredResults() as result}
            <li class:selected={$selectedResultId === result.id}>
              <div class="result-row">
                <button
                  type="button"
                  class="result-select-btn"
                  onclick={() => selectResult(result.id)}
                >
                  {#if result.status === "running"}
                    <span class="mini-spinner"></span>
                  {:else}
                    <span class="status {getStatusClass(result.status)}">
                      {result.status === "error" ? "ERR" : result.status === "cancelled" ? "SKIP" : result.status === "pass" ? "PASS" : "FAIL"}
                    </span>
                  {/if}
                  <span class="test-name">{result.test_name}</span>
                  {#if result.repeat_index}
                    <span class="repeat-index">#{result.repeat_index}/{repeatCount}</span>
                  {/if}
                  {#if result.duration_ms}
                    <span class="duration">{result.duration_ms}ms</span>
                  {/if}
                </button>
                {#if result.status === "running"}
                  {#if $cancelPending.tests.has(result.id)}
                    <span class="cancelling">
                      <span class="mini-spinner"></span>
                      Cancelling…
                    </span>
                  {:else}
                    <button
                      type="button"
                      class="cancel-btn"
                      onclick={() => cancelTest(result.id)}
                      title="Cancel test"
                    >×</button>
                  {/if}
                {/if}
              </div>
            </li>
          {/each}
        </ul>
      </section>

        <section class="detail" use:followScroll={$selectedResultId}>
          <h3>Detail View</h3>
          {#if !selectedResult}
            <p class="empty">Select a result to view details</p>
          {:else}
            {@const transcript = parseTranscript(selectedResult.transcript_json)}
            {@const metrics = parseMetrics(selectedResult.metrics_json)}
            {@const modelsUsed = parseModelsUsed(selectedResult.models_used)}

            <div class="result-detail">
              <div class="info-row">
                <span class="label">Test:</span>
                <span>{selectedResult.test_name}</span>
              </div>
              <div class="info-row">
                <span class="label">Status:</span>
                {#if selectedResult.status === "running"}
                  <span class="running">
                    <span class="mini-spinner"></span>
                    Running
                  </span>
                {:else}
                  <span class={getStatusClass(selectedResult.status)}>
                    {selectedResult.status === "error"
                      ? "Error"
                      : selectedResult.status === "cancelled"
                        ? "Cancelled"
                        : selectedResult.status === "pass"
                          ? "Passed"
                          : "Failed"}
                  </span>
                {/if}
              </div>
              {#if selectedResult.duration_ms}
                <div class="info-row">
                  <span class="label">Duration:</span>
                  <span>{selectedResult.duration_ms}ms</span>
                </div>
              {/if}
              <div class="info-row">
                <span class="label">End reason:</span>
                <span>{selectedResult.end_reason || "N/A"}</span>
              </div>

              {#if selectedResult.dynamic_variables && Object.keys(selectedResult.dynamic_variables).length > 0}
                <details class="collapsible-section">
                  <summary>Dynamic Variables</summary>
                  <div class="dynamic-vars">
                    {#each Object.entries(selectedResult.dynamic_variables) as [key, value]}
                      <div class="var-row">
                        <span class="var-key">{key}</span>
                        <span class="var-value">{String(value)}</span>
                      </div>
                    {/each}
                  </div>
                </details>
              {/if}

              {#if modelsUsed}
                <details class="collapsible-section">
                  <summary>Models Used</summary>
                  <div class="models-used">
                    <div class="model-row">
                      <span class="label">Agent:</span>
                      <code>{modelsUsed.agent}</code>
                    </div>
                    <div class="model-row">
                      <span class="label">Simulator:</span>
                      <code>{modelsUsed.simulator}</code>
                    </div>
                    <div class="model-row">
                      <span class="label">Judge:</span>
                      <code>{modelsUsed.judge}</code>
                    </div>
                  </div>
                </details>
              {/if}

              {#if selectedResult.status !== "running" && selectedResult.test_case_id && !hasAudioEval(selectedResult)}
                <button
                  class="audio-eval-btn"
                  onclick={() => runAudioEval(selectedResult.id)}
                  disabled={audioEvalLoading === selectedResult.id}
                >
                  {audioEvalLoading === selectedResult.id ? "Running audio eval..." : "Run audio eval"}
                </button>
              {/if}

              {#if selectedResult.error_message}
                <div class="error-box">
                  <strong>Error:</strong>
                  <pre>{selectedResult.error_message}</pre>
                </div>
              {/if}

              <h4>Transcript</h4>
              <div class="transcript">
                {#each transcript as msg}
                  {#if msg.role === "tool"}
                    <div class="state-transition">
                      <span class="transition-arrow">→</span>
                      <span class="state-name">{msg.content}</span>
                    </div>
                  {:else}
                    <div class="message" class:user={msg.role === "user"} class:agent={msg.role === "assistant"}>
                      <span class="role">{displayRole(msg.role)}</span>
                      {#if msg.role === "assistant" && heardText(msg)}
                        <div class="audio-diff">
                          {@html diffWords(msg.content, heardText(msg) as string)}
                        </div>
                      {:else}
                        <span class="content">{msg.content}</span>
                      {/if}
                    </div>
                  {/if}
                {:else}
                  {#if selectedResult.status !== "running"}
                    <p class="empty">No transcript</p>
                  {/if}
                {/each}
                {#if selectedResult.status === "running"}
                  {@const retry = $retryStatus[selectedResult.id]}
                  {#if retry}
                    <div class="retry-notice">
                      <span class="retry-icon">⏳</span>
                      <span class="retry-text">
                        Rate limited - retrying ({retry.attempt}/{retry.max_attempts})...
                        waiting {retry.retry_after.toFixed(1)}s
                      </span>
                    </div>
                  {:else}
                    {@const nextRole = nextExpectedRole(
                      transcript,
                      resolveStartSpeaker(
                        $currentAgent?.start_speaker,
                        $agentGraph?.source_metadata?.start_speaker as string | undefined,
                        $settings?.run.start_speaker,
                      ),
                    )}
                    <div class="message {displayRole(nextRole)} typing">
                      <span class="role">{displayRole(nextRole)}</span>
                      <span class="content typing-dots">
                        <span>.</span><span>.</span><span>.</span>
                      </span>
                    </div>
                  {/if}
                {:else if selectedResult.status === "error"}
                  {@const retry = $retryStatus[selectedResult.id]}
                  {#if retry}
                    <div class="retry-notice failed">
                      <span class="retry-icon">⚠️</span>
                      <span class="retry-text">
                        {#if retry.error_type === "QuotaExhaustedError"}
                          {retry.message}
                        {:else}
                          Failed after {retry.attempt} retry attempts ({retry.error_type})
                        {/if}
                      </span>
                    </div>
                  {/if}
                {/if}
              </div>

              {#if metrics.length > 0}
                <h4>Metrics</h4>
                <ul class="metrics">
                  {#each metrics as metric}
                    {@const clampedScore = metric.score !== undefined
                      ? Math.min(1, Math.max(0, metric.score))
                      : undefined}
                    {@const scoreColor = clampedScore !== undefined
                      ? clampedScore >= 0.7 ? "green"
                        : clampedScore >= 0.4 ? "yellow"
                        : "red"
                      : metric.passed ? "green" : "red"}
                    <li class={metric.passed ? "pass" : "fail"}>
                      <span class="metric-status">{metric.passed ? "PASS" : "FAIL"}</span>
                      {#if clampedScore !== undefined}
                        <span class="metric-score {scoreColor}">
                          {(clampedScore * 100).toFixed(0)}%
                        </span>
                      {/if}
                      <span class="metric-name">{metric.metric}</span>
                      {#if metric.threshold !== undefined}
                        {@const clampedThreshold = Math.min(1, Math.max(0, metric.threshold))}
                        <span class="metric-threshold">threshold: {(clampedThreshold * 100).toFixed(0)}%</span>
                      {/if}
                      {#if metric.reasoning}
                        <span class="metric-reason">{metric.reasoning}</span>
                      {/if}
                    </li>
                  {/each}
                </ul>
              {/if}

              {#if parseAudioMetrics(selectedResult.audio_metrics_json).length > 0}
                <h4>Audio Evaluation</h4>
                <ul class="metrics">
                  {#each parseAudioMetrics(selectedResult.audio_metrics_json) as metric}
                    {@const clampedScore = metric.score !== undefined
                      ? Math.min(1, Math.max(0, metric.score))
                      : undefined}
                    {@const scoreColor = clampedScore !== undefined
                      ? clampedScore >= 0.7 ? "green"
                        : clampedScore >= 0.4 ? "yellow"
                        : "red"
                      : metric.passed ? "green" : "red"}
                    <li class={metric.passed ? "pass" : "fail"}>
                      <span class="metric-status">{metric.passed ? "PASS" : "FAIL"}</span>
                      {#if clampedScore !== undefined}
                        <span class="metric-score {scoreColor}">
                          {(clampedScore * 100).toFixed(0)}%
                        </span>
                      {/if}
                      <span class="metric-name">{metric.metric}</span>
                      {#if metric.threshold !== undefined}
                        {@const clampedThreshold = Math.min(1, Math.max(0, metric.threshold))}
                        <span class="metric-threshold">threshold: {(clampedThreshold * 100).toFixed(0)}%</span>
                      {/if}
                      {#if metric.reasoning}
                        <span class="metric-reason">{metric.reasoning}</span>
                      {/if}
                    </li>
                  {/each}
                </ul>
              {/if}

              {#if selectedResult.status === "fail" && !diagnosisResult && !diagnosing}
                <div class="diagnosis-controls">
                  <input
                    type="text"
                    class="model-input"
                    placeholder="Judge model (default from settings)"
                    bind:value={diagnosisModel}
                  />
                  <div class="diagnosis-buttons">
                    <button
                      class="diagnose-btn"
                      onclick={() => diagnose(selectedResult.id, false)}
                      title="Find the root cause of this failure and record it as a finding"
                    >
                      Diagnose
                    </button>
                    <button
                      class="auto-fix-btn"
                      onclick={() => diagnose(selectedResult.id, true)}
                      title="Diagnose, then start a fix loop that replays and judges candidate fixes"
                    >
                      Diagnose &amp; fix
                    </button>
                  </div>
                </div>
              {/if}

              {#if diagnosing}
                <div class="diagnosis-loading">
                  <span class="mini-spinner"></span>
                  Analyzing failure...
                </div>
              {/if}

              {#if diagnosisError}
                <div class="error-box">
                  <strong>Diagnosis Error:</strong>
                  <pre>{diagnosisError}</pre>
                </div>
              {/if}

              {#if diagnosisResult}
                <div class="diagnosis-panel" data-testid="diagnosis-summary">
                  <h4>Diagnosis</h4>
                  <div class="diagnosis-section">
                    <span class="diagnosis-label">Root Cause</span>
                    <p class="diagnosis-text">{diagnosisResult.diagnosis.root_cause}</p>
                  </div>
                  {#if diagnosisResult.diagnosis.fault_locations.length > 0}
                    <div class="diagnosis-section">
                      <span class="diagnosis-label">Where</span>
                      <ul class="fault-locations compact">
                        {#each diagnosisResult.diagnosis.fault_locations as loc}
                          <li>
                            <span class="location-badge {loc.anchor.kind}">{getAnchorKindLabel(loc.anchor.kind)}</span>
                            {#if getAnchorRef(loc.anchor)}
                              <code class="node-ref">{getAnchorRef(loc.anchor)}</code>
                            {/if}
                          </li>
                        {/each}
                      </ul>
                    </div>
                  {/if}
                  <div class="diagnosis-section summary-status">
                    <StatusPill domain="finding" status={diagnosisResult.finding.status} />
                    {#if findingVerdict}
                      <StatusPill domain="verdict" status={findingVerdict} />
                    {/if}
                    <button class="link-btn" onclick={() => diagnosisResult && selectFinding(diagnosisResult.finding_id)}>
                      Open finding
                    </button>
                  </div>
                  <div class="diagnosis-actions">
                    <button class="apply-btn" onclick={startFixLoop}>Start fix loop</button>
                    <button class="dismiss-btn" onclick={dismissDiagnosis}>Dismiss</button>
                  </div>
                </div>
              {/if}
            </div>
          {/if}
        </section>
      </div>
    {/if}
  {/if}
</div>

{#if $currentAgentId}
  <FixLoopConfirm
    agentId={$currentAgentId}
    request={fixRequest}
    title="Start fix loop"
    onclose={() => (fixRequest = null)}
  />
{/if}

<style>
  .run-diagnosis {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
    padding: var(--space-2) var(--space-3);
    margin-bottom: var(--space-2);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    background: var(--bg-secondary);
    font-size: var(--text-sm);
  }

  .link-btn {
    background: none;
    border: none;
    padding: 0;
    color: var(--accent-blue);
    cursor: pointer;
    font-size: var(--text-sm);
  }

  .link-btn:hover {
    background: none;
    text-decoration: underline;
  }

  .summary-status {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
  }

  .runs-view {
    height: 100%;
    display: flex;
    flex-direction: column;
  }

  .back-btn {
    padding: var(--space-1) var(--space-2);
    background: none;
    border: none;
    color: var(--text-secondary);
    font-size: var(--text-sm);
    cursor: pointer;
    border-radius: var(--radius-sm);
  }

  .back-btn:hover {
    color: var(--text-primary);
    background: var(--bg-tertiary);
  }

  .run-header {
    display: flex;
    align-items: center;
    gap: 1rem;
    margin-bottom: 1rem;
  }

  .run-date {
    font-size: 0.9rem;
    color: var(--text-secondary);
  }

  .status-badge {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    padding: 0.25rem 0.5rem;
    border-radius: 4px;
    font-size: 0.8rem;
  }

  .status-badge.running {
    background: #1e3a5f;
    color: #60a5fa;
  }

  .mini-spinner {
    width: 12px;
    height: 12px;
    border: 2px solid var(--border-color);
    border-top-color: var(--accent);
    border-radius: 50%;
    animation: spin 1s linear infinite;
  }

  @keyframes spin {
    to {
      transform: rotate(360deg);
    }
  }

  h3 {
    margin-top: 0;
    font-size: 1rem;
    color: var(--text-secondary);
  }

  h4 {
    font-size: 0.9rem;
    color: var(--text-secondary);
    margin: 1rem 0 0.5rem 0;
  }

  .empty-state {
    background: var(--bg-secondary);
    padding: 2rem;
    border-radius: var(--radius-md);
    border: 1px solid var(--border-color);
    text-align: center;
  }

  .empty-state p {
    margin: 0;
    color: var(--text-secondary);
  }

  .empty-state .hint {
    margin-top: 0.5rem;
    font-size: var(--text-sm);
    color: var(--text-muted);
  }

  .layout {
    display: grid;
    grid-template-columns: 280px 1fr;
    gap: var(--space-4);
    flex: 1;
    min-height: 0;
  }

  .results {
    background: var(--bg-secondary);
    padding: var(--space-4);
    border-radius: var(--radius-md);
    border: 1px solid var(--border-color);
    overflow-y: auto;
  }

  .summary {
    display: flex;
    gap: 0.5rem;
    font-size: 0.9rem;
  }

  .filter-btn {
    background: none;
    border: 1px solid transparent;
    border-radius: var(--radius-sm, 4px);
    padding: 0.1rem 0.4rem;
    cursor: pointer;
    font-size: inherit;
    font-weight: inherit;
    font-family: inherit;
    transition: border-color 0.15s, opacity 0.15s;
  }

  .filter-btn:hover {
    border-color: currentColor;
    opacity: 0.85;
  }

  .filter-btn.active {
    border-color: currentColor;
  }

  .rerun-dropdown {
    position: relative;
    margin-left: auto;
  }

  .rerun-btn {
    display: flex;
    align-items: center;
    gap: 0.35rem;
    padding: 0.25rem 0.6rem !important;
    font-size: 0.75rem !important;
    background: var(--status-pass-bg) !important;
    color: var(--color-pass) !important;
    border: 1px solid rgba(63, 185, 80, 0.3) !important;
    border-radius: var(--radius-md);
    cursor: pointer;
    font-weight: 600;
  }

  .rerun-btn:hover {
    background: rgba(63, 185, 80, 0.25) !important;
  }

  .caret {
    display: inline-block;
    width: 0;
    height: 0;
    border-left: 4px solid transparent;
    border-right: 4px solid transparent;
    border-top: 4px solid currentColor;
  }

  .delete-run-btn {
    background: var(--danger-bg) !important;
    color: var(--danger-text) !important;
    padding: 0.25rem 0.5rem !important;
    font-size: 0.75rem !important;
  }

  .delete-run-btn:hover:not(:disabled) {
    background: var(--danger-bg-hover) !important;
  }

  .delete-run-btn:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }

  .cancel-run-btn {
    background: var(--danger-bg) !important;
    color: var(--danger-text) !important;
    padding: 0.25rem 0.5rem !important;
    font-size: 0.75rem !important;
  }

  .cancel-run-btn:hover:not(:disabled) {
    background: var(--danger-bg-hover) !important;
  }

  .cancel-run-btn:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }

  .replay-btn {
    background: var(--bg-tertiary);
    border: 1px solid var(--border-color);
    color: var(--text-secondary);
    padding: 0.25rem 0.5rem;
    font-size: 0.75rem;
  }

  .replay-btn:hover:not(:disabled) {
    background: var(--bg-hover);
    color: var(--text-primary);
  }

  .replay-btn:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }

  .results-list {
    list-style: none;
    padding: 0;
    margin: 0;
    display: flex;
    flex-direction: column;
    gap: 0.25rem;
  }

  .results-list li {
    background: var(--bg-tertiary);
    border-radius: var(--radius-md);
    border: 1px solid var(--border-color);
    transition: background 80ms ease-out;
  }

  .results-list li:hover {
    background: var(--bg-hover);
  }

  .results-list li.selected {
    border-color: var(--accent-blue);
    background: var(--bg-hover);
  }

  .result-select-btn {
    display: flex;
    align-items: center;
    gap: 0.75rem;
    width: 100%;
    padding: 0.5rem;
    background: transparent;
    border: none;
    cursor: pointer;
    color: inherit;
    text-align: left;
  }

  .result-select-btn:hover {
    background: transparent;
  }

  .result-row {
    display: flex;
    align-items: center;
    gap: 0.5rem;
  }

  .status {
    font-size: var(--text-xs);
    font-weight: 600;
    padding: 0.15rem 0.4rem;
    border-radius: 9999px;
    background: var(--bg-tertiary);
    border: 1px solid var(--border-color);
  }

  .status.pass {
    background: var(--status-pass-bg);
    color: var(--color-pass);
    border-color: rgba(63, 185, 80, 0.3);
  }

  .status.fail {
    background: var(--status-fail-bg);
    color: var(--color-fail);
    border-color: rgba(248, 81, 73, 0.3);
  }

  .status.error {
    background: var(--status-error-bg);
    color: var(--color-error);
    border-color: rgba(210, 153, 34, 0.3);
  }

  .status.cancelled {
    background: var(--bg-tertiary);
    color: var(--text-secondary);
    border-color: var(--border-color);
  }

  .repeat-index {
    font-size: var(--text-xs);
    color: var(--text-secondary);
    font-variant-numeric: tabular-nums;
  }

  .test-name {
    flex: 1;
  }

  .duration {
    color: var(--text-muted);
    font-size: 0.8rem;
  }

  .cancel-btn {
    background: var(--danger-bg) !important;
    color: var(--danger-text) !important;
    padding: 0.1rem 0.4rem !important;
    font-size: 0.9rem !important;
    line-height: 1;
    min-width: auto;
    border-radius: 3px;
  }

  .cancel-btn:hover {
    background: var(--danger-bg-hover) !important;
  }

  .cancelling {
    display: inline-flex;
    align-items: center;
    gap: 0.3rem;
    font-size: 0.75rem;
    color: var(--text-secondary);
    white-space: nowrap;
  }

  .empty {
    color: var(--text-muted);
    font-style: italic;
  }

  .detail {
    background: var(--bg-secondary);
    padding: var(--space-4);
    border-radius: var(--radius-md);
    border: 1px solid var(--border-color);
    overflow-y: auto;
    scroll-behavior: smooth;
  }

  .result-detail {
    font-size: 0.9rem;
  }

  .info-row {
    display: flex;
    gap: 0.5rem;
    margin-bottom: 0.25rem;
  }

  .label {
    color: var(--text-secondary);
    min-width: 80px;
  }

  .pass {
    color: #10b981;
  }

  .fail {
    color: #f87171;
  }

  .error {
    color: #fbbf24;
  }

  .cancelled {
    color: var(--text-secondary);
  }

  .running {
    color: #60a5fa;
    display: flex;
    align-items: center;
    gap: 0.5rem;
  }

  .error-box {
    background: #7f1d1d;
    padding: 0.75rem;
    border-radius: 4px;
    margin-top: 0.5rem;
  }

  .error-box pre {
    margin: 0.5rem 0 0 0;
    white-space: pre-wrap;
    font-size: 0.8rem;
  }

  .transcript {
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
  }

  .state-transition {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    padding: 0.25rem 0.5rem;
    font-size: 0.75rem;
    color: var(--text-muted);
    border-left: 2px solid #a855f7;
    background: rgba(168, 85, 247, 0.1);
    border-radius: 0 4px 4px 0;
  }

  .transition-arrow {
    color: #a855f7;
    font-weight: bold;
  }

  .state-name {
    font-family: monospace;
    color: #a855f7;
  }

  .message {
    padding: var(--space-3);
    border-radius: var(--radius-md);
    background: var(--bg-tertiary);
    border: 1px solid var(--border-color);
  }

  .message.user {
    border-left: 3px solid var(--accent-blue);
  }

  .message.agent {
    border-left: 3px solid var(--color-pass);
  }

  .role {
    font-size: 0.75rem;
    color: var(--text-secondary);
    text-transform: uppercase;
    display: block;
    margin-bottom: 0.25rem;
  }

  .content {
    white-space: pre-wrap;
  }

  .typing-dots span {
    animation: blink 1.4s infinite both;
    font-weight: bold;
  }

  .typing-dots span:nth-child(2) {
    animation-delay: 0.2s;
  }

  .typing-dots span:nth-child(3) {
    animation-delay: 0.4s;
  }

  .retry-notice {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    padding: 0.75rem;
    background: #78350f;
    border-radius: 4px;
    border-left: 3px solid #fbbf24;
    color: #fef3c7;
  }

  .retry-notice.failed {
    background: #7f1d1d;
    border-left-color: #f87171;
    color: #fecaca;
  }

  .retry-icon {
    font-size: 1.2rem;
  }

  .retry-text {
    font-size: 0.9rem;
  }

  @keyframes blink {
    0%, 80%, 100% { opacity: 0.2; }
    40% { opacity: 1; }
  }

  .metrics {
    list-style: none;
    padding: 0;
    margin: 0;
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
  }

  .metrics li {
    padding: 0.5rem;
    background: var(--bg-primary);
    border-radius: 4px;
    display: flex;
    flex-wrap: wrap;
    gap: 0.5rem;
    align-items: flex-start;
  }

  .metrics li.pass {
    border-left: 3px solid #10b981;
  }

  .metrics li.fail {
    border-left: 3px solid #f87171;
  }

  .metric-status {
    font-size: 0.7rem;
    font-weight: 600;
    padding: 0.15rem 0.3rem;
    border-radius: 3px;
    background: var(--bg-hover);
  }

  .metrics li.pass .metric-status {
    background: var(--status-pass-bg);
    color: var(--color-pass);
  }

  .metrics li.fail .metric-status {
    background: var(--status-fail-bg);
    color: var(--color-fail);
  }

  .metric-name {
    font-weight: 500;
    flex: 1;
  }

  .metric-score {
    font-size: 0.75rem;
    font-weight: 600;
    padding: 0.15rem 0.4rem;
    border-radius: 3px;
  }

  .metric-score.green {
    background: #065f46;
    color: #34d399;
  }

  .metric-score.yellow {
    background: #78350f;
    color: #fbbf24;
  }

  .metric-score.red {
    background: #7f1d1d;
    color: #f87171;
  }

  .metric-threshold {
    font-size: 0.7rem;
    color: var(--text-muted);
    font-style: italic;
  }

  .metric-reason {
    width: 100%;
    font-size: 0.85rem;
    color: var(--text-secondary);
  }

  .collapsible-section {
    margin-bottom: 0.5rem;
  }

  .collapsible-section summary {
    cursor: pointer;
    font-weight: 600;
    font-size: 0.9rem;
    color: var(--text-primary);
    padding: 0.25rem 0;
    user-select: none;
    list-style: none;
  }

  .collapsible-section summary::before {
    content: "\25B6";
    display: inline-block;
    margin-right: 0.4rem;
    font-size: 0.7rem;
    transition: transform 0.15s ease;
  }

  .collapsible-section[open] > summary::before {
    transform: rotate(90deg);
  }

  .collapsible-section summary::-webkit-details-marker {
    display: none;
  }

  .dynamic-vars {
    background: var(--bg-primary);
    padding: 0.5rem;
    border-radius: 4px;
    margin-bottom: 0.5rem;
  }

  .var-row {
    display: flex;
    gap: 0.5rem;
    align-items: center;
    margin-bottom: 0.25rem;
  }

  .var-row:last-child {
    margin-bottom: 0;
  }

  .var-key {
    color: var(--text-secondary);
    font-size: 0.85rem;
    min-width: 80px;
  }

  .var-key::after {
    content: ":";
  }

  .var-value {
    font-family: var(--font-mono, monospace);
    font-size: 0.85rem;
  }

  .models-used {
    background: var(--bg-primary);
    padding: 0.5rem;
    border-radius: 4px;
    margin-bottom: 0.5rem;
  }

  .model-row {
    display: flex;
    gap: 0.5rem;
    align-items: center;
    margin-bottom: 0.25rem;
  }

  .model-row:last-child {
    margin-bottom: 0;
  }

  .model-row code {
    background: var(--bg-hover);
    padding: 0.1rem 0.4rem;
    border-radius: 3px;
    font-size: 0.8rem;
  }

  @media (max-width: 900px) {
    .layout {
      grid-template-columns: 1fr;
      grid-template-rows: auto 1fr;
    }

    .results {
      max-height: 200px;
    }
  }

  .audio-eval-btn {
    margin-top: 0.5rem;
    padding: 0.35rem 0.75rem !important;
    font-size: 0.8rem !important;
    background: var(--bg-tertiary) !important;
    border: 1px solid var(--border-color) !important;
    color: var(--text-secondary) !important;
    cursor: pointer;
  }

  .audio-eval-btn:hover:not(:disabled) {
    background: var(--bg-hover) !important;
    color: var(--text-primary) !important;
  }

  .audio-eval-btn:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }

  .audio-diff {
    white-space: pre-wrap;
  }

  .audio-diff :global(del) {
    background: rgba(248, 113, 113, 0.2);
    color: var(--danger-text, #f87171);
    text-decoration: line-through;
  }

  .audio-diff :global(ins) {
    background: rgba(34, 197, 94, 0.2);
    color: #22c55e;
    text-decoration: none;
  }

  @media (max-width: 768px) {
    .run-header {
      flex-wrap: wrap;
      gap: var(--space-2);
    }
  }

  .diagnosis-controls {
    margin-top: 0.75rem;
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
  }

  .model-input {
    padding: 0.35rem 0.5rem;
    font-size: 0.8rem;
    background: var(--bg-tertiary);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    color: var(--text-primary);
    width: 100%;
  }

  .model-input::placeholder {
    color: var(--text-muted);
  }

  .model-input:focus {
    outline: none;
    border-color: var(--accent-blue);
  }

  .diagnosis-buttons {
    display: flex;
    gap: 0.5rem;
  }

  .diagnose-btn {
    padding: 0.4rem 0.85rem !important;
    font-size: 0.8rem !important;
    background: #1e3a5f !important;
    border: 1px solid rgba(96, 165, 250, 0.3) !important;
    color: #60a5fa !important;
    cursor: pointer;
    font-weight: 600;
  }

  .diagnose-btn:hover:not(:disabled) {
    background: rgba(96, 165, 250, 0.2) !important;
  }

  .auto-fix-btn {
    padding: 0.4rem 0.85rem !important;
    font-size: 0.8rem !important;
    background: #4c1d95 !important;
    border: 1px solid rgba(167, 139, 250, 0.3) !important;
    color: #a78bfa !important;
    cursor: pointer;
    font-weight: 600;
  }

  .auto-fix-btn:hover {
    background: rgba(167, 139, 250, 0.2) !important;
  }

  .diagnosis-loading {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    padding: 0.75rem;
    margin-top: 0.75rem;
    background: #1e3a5f;
    border-radius: 4px;
    color: #60a5fa;
    font-size: 0.85rem;
  }

  .diagnosis-panel {
    margin-top: 1rem;
    padding: 0.75rem;
    background: var(--bg-primary);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
  }

  .diagnosis-panel h4 {
    margin-top: 0.75rem;
  }

  .diagnosis-panel h4:first-child {
    margin-top: 0;
  }

  .diagnosis-section {
    margin-bottom: 0.75rem;
  }

  .diagnosis-label {
    font-size: 0.75rem;
    font-weight: 600;
    color: var(--text-secondary);
    text-transform: uppercase;
    display: block;
    margin-bottom: 0.25rem;
  }

  .diagnosis-text {
    margin: 0;
    font-size: 0.85rem;
  }

  .fault-locations {
    list-style: none;
    padding: 0;
    margin: 0;
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
  }

  .fault-locations li {
    padding: 0.5rem;
    background: var(--bg-tertiary);
    border-radius: 4px;
    border-left: 3px solid #a855f7;
  }

  .location-badge {
    font-size: 0.65rem;
    font-weight: 600;
    padding: 0.1rem 0.35rem;
    border-radius: 3px;
    text-transform: uppercase;
  }

  .location-badge.general_prompt {
    background: #1e3a5f;
    color: #60a5fa;
  }

  .location-badge.node_prompt {
    background: #065f46;
    color: #34d399;
  }

  .location-badge.edge_condition {
    background: #4c1d95;
    color: #a78bfa;
  }

  .location-badge.missing_edge {
    background: #78350f;
    color: #fbbf24;
  }

  .location-badge.dynamic_variable {
    background: var(--bg-hover);
    color: var(--text-secondary);
  }

  .node-ref {
    font-size: 0.75rem;
    background: var(--bg-hover);
    padding: 0.1rem 0.3rem;
    border-radius: 3px;
    margin-left: 0.25rem;
  }


  .diagnosis-actions {
    display: flex;
    gap: 0.5rem;
    margin-top: 0.75rem;
  }

  .apply-btn {
    padding: 0.35rem 0.75rem !important;
    font-size: 0.8rem !important;
    background: var(--status-pass-bg) !important;
    color: var(--color-pass) !important;
    border: 1px solid rgba(63, 185, 80, 0.3) !important;
    cursor: pointer;
    font-weight: 600;
  }

  .apply-btn:hover:not(:disabled) {
    background: rgba(63, 185, 80, 0.25) !important;
  }

  .dismiss-btn {
    padding: 0.35rem 0.75rem !important;
    font-size: 0.8rem !important;
    background: var(--bg-tertiary) !important;
    border: 1px solid var(--border-color) !important;
    color: var(--text-secondary) !important;
    cursor: pointer;
  }

  .dismiss-btn:hover {
    background: var(--bg-hover) !important;
  }
</style>
