<script lang="ts">
  import {
    runHistory,
    runTotal,
    loadRun,
    loadOlderRuns,
    currentAgentId,
    currentRunId,
    now,
    includeFixRuns,
    setIncludeFixRuns,
  } from "../lib/stores";
  import { errorMessage } from "../lib/errors";
  import { pushToast } from "../lib/toast";
  import type { RunRecord } from "../lib/types";
  import ListPanel from "./ListPanel.svelte";
  import Icon from "./Icon.svelte";
  import { statusToken } from "../lib/status";
  import Circle from "@lucide/svelte/icons/circle";
  import Clock from "@lucide/svelte/icons/clock";

  let loadingOlder = $state(false);

  const FIX_PURPOSES: Record<string, string> = { fix_baseline: "Fix baseline", fix_attempt: "Fix attempt" };

  async function toggleFixRuns(value: boolean) {
    if (!$currentAgentId) return;
    try {
      await setIncludeFixRuns($currentAgentId, value);
    } catch (e) {
      pushToast(errorMessage(e, "Failed to load runs"));
    }
  }

  async function showOlderRuns() {
    if (!$currentAgentId) return;
    loadingOlder = true;
    try {
      await loadOlderRuns($currentAgentId);
    } catch (e) {
      pushToast(errorMessage(e, "Failed to load older runs"));
    }
    loadingOlder = false;
  }

  function formatTimestamp(dateStr: string, nowMs: number): string {
    const date = new Date(dateStr);
    const now = new Date(nowMs);
    const diffMs = now.getTime() - date.getTime();
    const diffMins = Math.floor(diffMs / 60000);

    if (diffMins < 1) return "now";
    if (diffMins < 60) return `${diffMins}m ago`;
    const diffHours = Math.floor(diffMins / 60);

    const isToday = date.toDateString() === now.toDateString();
    if (isToday) return `${diffHours}h ago`;

    const yesterday = new Date(now);
    yesterday.setDate(yesterday.getDate() - 1);
    const isYesterday = date.toDateString() === yesterday.toDateString();
    if (isYesterday) return "yesterday";

    const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    const sameYear = date.getFullYear() === now.getFullYear();
    if (sameYear) {
      return `${months[date.getMonth()]} ${date.getDate()}`;
    }
    return `${months[date.getMonth()]} ${date.getDate()}, ${date.getFullYear()}`;
  }

  function formatDuration(run: RunRecord): string {
    if (!run.completed_at) return "";
    const start = new Date(run.started_at).getTime();
    const end = new Date(run.completed_at).getTime();
    const seconds = Math.floor((end - start) / 1000);
    if (seconds < 60) return `${seconds}s`;
    const minutes = Math.floor(seconds / 60);
    const remainingSeconds = seconds % 60;
    return remainingSeconds > 0 ? `${minutes}m ${remainingSeconds}s` : `${minutes}m`;
  }

  function getRunStatus(run: RunRecord): "pass" | "fail" | "running" | "empty" | "imported" {
    const s = run.summary;
    if (!s || s.total === 0) return "empty";
    if (s.running > 0) return "running";
    if ((s.imported ?? 0) > 0 && s.imported === s.total) return "imported";
    if (s.failed > 0 || s.errors > 0) return "fail";
    return "pass";
  }

  function getSummaryText(run: RunRecord): string {
    const s = run.summary;
    if (!s || s.total === 0) return "No results";
    if (s.running > 0) {
      const done = s.passed + s.failed + s.errors;
      return `Running (${done}/${s.total} complete)`;
    }
    if ((s.imported ?? 0) > 0 && s.imported === s.total) {
      return `${s.imported} imported call${s.imported === 1 ? "" : "s"}`;
    }
    const parts: string[] = [];
    parts.push(`${s.passed} passed`);
    if (s.failed > 0) parts.push(`${s.failed} failed`);
    if (s.errors > 0) parts.push(`${s.errors} errors`);
    return parts.join(", ");
  }

  const MAX_FAILED_NAMES = 3;

  function getFailedNamesText(run: RunRecord): string | null {
    const names = run.summary?.failed_names ?? [];
    if (names.length === 0) return null;
    const shown = names.slice(0, MAX_FAILED_NAMES).join(", ");
    const remaining = names.length - MAX_FAILED_NAMES;
    return remaining > 0 ? `${shown} + ${remaining} more` : shown;
  }

  async function selectRun(runId: string) {
    await loadRun(runId);
  }
</script>

<div class="runs-list">
  <label class="fix-runs-toggle">
    <input
      type="checkbox"
      checked={$includeFixRuns}
      onchange={(e) => toggleFixRuns(e.currentTarget.checked)}
    />
    Show fix runs
  </label>
  {#if $runHistory.length === 0}
    <div class="empty-state">
      <p>No runs yet</p>
      <p class="hint">Run tests from the Tests tab to see results here.</p>
    </div>
  {:else}
    <ListPanel>
      <ul>
        {#each $runHistory as run}
          {@const status = getRunStatus(run)}
          {@const failedText = getFailedNamesText(run)}
          {@const duration = formatDuration(run)}
          <li>
            <button
              class="{status}"
              class:selected={$currentRunId === run.id}
              onclick={() => selectRun(run.id)}
            >
              <div class="run-card-left">
                <span class="status-icon {status}">
                  {#if status === "running"}
                    <span class="mini-spinner"></span>
                  {:else if status === "pass" || status === "fail" || status === "imported"}
                    <Icon icon={statusToken("result", status).icon} label={statusToken("result", status).label} />
                  {:else}
                    <Icon icon={Circle} />
                  {/if}
                </span>
              </div>
              <div class="run-card-body">
                <span class="summary-text">
                  {getSummaryText(run)}
                  {#if run.purpose && FIX_PURPOSES[run.purpose]}
                    <span class="purpose-badge">{FIX_PURPOSES[run.purpose]}</span>
                  {/if}
                </span>
                {#if run.summary && run.summary.total > 0}
                  <div class="run-card-detail">
                    <div class="progress-bar">
                      {#if run.summary.passed > 0}
                        <div class="progress-segment pass" style="width: {(run.summary.passed / run.summary.total) * 100}%"></div>
                      {/if}
                      {#if run.summary.failed > 0}
                        <div class="progress-segment fail" style="width: {(run.summary.failed / run.summary.total) * 100}%"></div>
                      {/if}
                      {#if run.summary.errors > 0}
                        <div class="progress-segment error" style="width: {(run.summary.errors / run.summary.total) * 100}%"></div>
                      {/if}
                      {#if run.summary.running > 0}
                        <div class="progress-segment running" style="width: {(run.summary.running / run.summary.total) * 100}%"></div>
                      {/if}
                    </div>
                    {#if failedText}
                      <span class="failed-names">{failedText}</span>
                    {/if}
                  </div>
                {/if}
              </div>
              <div class="run-card-right">
                <span class="run-time">{formatTimestamp(run.started_at, $now)}</span>
                {#if duration}
                  <span class="run-duration">
                    <Icon icon={Clock} />
                    {duration}
                  </span>
                {/if}
              </div>
            </button>
          </li>
        {/each}
      </ul>
      {#if $runHistory.length < $runTotal}
        <div class="older-runs">
          <button onclick={showOlderRuns} disabled={loadingOlder}>
            {loadingOlder ? "Loading…" : `Show older runs (${$runTotal - $runHistory.length} more)`}
          </button>
        </div>
      {/if}
    </ListPanel>
  {/if}
</div>

<style>
  .fix-runs-toggle {
    display: flex;
    justify-content: flex-end;
    align-items: center;
    gap: var(--space-1);
    margin-bottom: var(--space-2);
    font-size: var(--text-sm);
    color: var(--text-secondary);
  }

  .purpose-badge {
    margin-left: var(--space-2);
    padding: 0 0.4rem;
    border-radius: 9999px;
    border: 1px solid var(--border-color);
    font-size: var(--text-xs);
    color: var(--text-secondary);
  }

  .older-runs {
    display: flex;
    justify-content: center;
    padding: var(--space-3) 0;
  }

  .runs-list {
    height: 100%;
    overflow-y: auto;
    padding: var(--space-4);
  }

  .empty-state {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    height: 200px;
    color: var(--text-secondary);
    font-size: var(--text-sm);
  }

  .empty-state .hint {
    color: var(--text-tertiary);
    margin-top: var(--space-2);
  }

  .run-card-left {
    flex-shrink: 0;
    padding-top: 2px;
  }

  .status-icon {
    display: flex;
    align-items: center;
    justify-content: center;
    width: 18px;
    height: 18px;
  }

  .status-icon.pass {
    color: var(--status-pass);
  }

  .status-icon.fail {
    color: var(--status-fail);
  }

  .status-icon.running {
    color: var(--accent-blue, #60a5fa);
  }

  .status-icon.empty {
    color: var(--text-tertiary);
  }

  .status-icon.imported {
    color: var(--text-secondary);
  }

  .mini-spinner {
    width: 16px;
    height: 16px;
    border: 2px solid var(--border-color);
    border-top-color: currentColor;
    border-radius: 50%;
    animation: spin 1s linear infinite;
  }

  @keyframes spin {
    to {
      transform: rotate(360deg);
    }
  }

  .run-card-body {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 4px;
  }

  .summary-text {
    font-weight: 500;
    line-height: 1.4;
  }

  .run-card-detail {
    display: flex;
    align-items: center;
    gap: var(--space-3);
  }

  .progress-bar {
    display: flex;
    height: 6px;
    width: 120px;
    flex-shrink: 0;
    border-radius: 3px;
    overflow: hidden;
    background: var(--bg-primary, #0d1117);
  }

  .progress-segment.pass {
    background: var(--status-pass);
  }

  .progress-segment.fail {
    background: var(--status-fail);
  }

  .progress-segment.error {
    background: var(--status-error);
  }

  .progress-segment.running {
    background: var(--accent-blue, #60a5fa);
  }

  .failed-names {
    color: var(--text-tertiary);
    font-size: var(--text-xs);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    min-width: 0;
  }

  .run-card-right {
    flex-shrink: 0;
    display: flex;
    flex-direction: column;
    align-items: flex-end;
    gap: 2px;
    padding-top: 1px;
  }

  .run-time {
    color: var(--text-tertiary);
    font-size: var(--text-xs);
    white-space: nowrap;
  }

  .run-duration {
    display: flex;
    align-items: center;
    gap: 4px;
    color: var(--text-tertiary);
    font-size: var(--text-xs);
    white-space: nowrap;
  }

  .run-duration :global(.icon) {
    opacity: 0.6;
  }
</style>
