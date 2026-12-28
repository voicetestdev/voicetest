<script lang="ts">
  import type { MetricStability, StabilityVerdict, TestStability } from "../lib/types";

  interface Props {
    stability: TestStability[];
    selectedKey: string | null;
    onSelect: (key: string | null) => void;
  }

  let { stability, selectedKey, onSelect }: Props = $props();

  const VERDICT_LABELS: Record<StabilityVerdict, string> = {
    stable_pass: "Stable pass",
    stable_fail: "Stable fail",
    flaky: "Flaky",
    pending: "Running",
    error: "Errored",
  };

  function spread(metric: MetricStability): string {
    if (metric.mean === null || metric.min === null || metric.max === null) return "";
    const range = metric.min === metric.max ? "" : ` (${metric.min.toFixed(2)}–${metric.max.toFixed(2)})`;
    return `${metric.mean.toFixed(2)}${range}`;
  }

  function percent(rate: number | null): number {
    return rate === null ? 0 : Math.round(rate * 100);
  }
</script>

<section class="stability">
  <table aria-label="Stability">
    <thead>
      <tr>
        <th>Test</th>
        <th>Passed</th>
        <th>Verdict</th>
        <th>Metrics</th>
      </tr>
    </thead>
    <tbody>
      {#each stability as test (test.key)}
        <tr class:selected={selectedKey === test.key}>
          <td>
            <button
              type="button"
              class="test-btn"
              aria-pressed={selectedKey === test.key}
              onclick={() => onSelect(selectedKey === test.key ? null : test.key)}
            >{test.name}</button>
          </td>
          <td class="passed">
            <span class="bar" aria-hidden="true">
              <span class="fill" style="width: {percent(test.pass_rate)}%"></span>
            </span>
            {test.passed}/{test.passed + test.failed}
            {#if test.errored > 0}
              <span class="muted">· {test.errored} errored</span>
            {/if}
            {#if test.pending > 0}
              <span class="muted">· {test.pending} running</span>
            {/if}
          </td>
          <td><span class="verdict {test.verdict}">{VERDICT_LABELS[test.verdict]}</span></td>
          <td class="metrics">
            {#each test.metrics as metric (metric.key)}
              <div class="metric" title="{metric.passed}/{metric.runs} passed">
                <span class="metric-name">{metric.metric}</span>
                <span class="metric-spread">{metric.passed}/{metric.runs}{spread(metric) ? ` · ${spread(metric)}` : ""}</span>
              </div>
            {/each}
          </td>
        </tr>
      {/each}
    </tbody>
  </table>
</section>

<style>
  .stability {
    background: var(--bg-secondary);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    padding: var(--space-3) var(--space-4);
    margin-bottom: var(--space-4);
    max-height: 16rem;
    overflow-y: auto;
  }

  table {
    width: 100%;
    border-collapse: collapse;
    font-size: var(--text-sm);
  }

  th {
    text-align: left;
    font-weight: 600;
    color: var(--text-secondary);
    font-size: var(--text-xs);
    padding: var(--space-1) var(--space-2);
  }

  td {
    padding: var(--space-1) var(--space-2);
    border-top: 1px solid var(--border-color);
    vertical-align: top;
  }

  tr.selected td {
    background: var(--bg-tertiary);
  }

  .test-btn {
    background: none;
    border: none;
    padding: 0;
    color: var(--text-primary);
    font: inherit;
    cursor: pointer;
    text-align: left;
  }

  .test-btn:hover {
    text-decoration: underline;
  }

  .passed {
    white-space: nowrap;
  }

  .bar {
    display: inline-block;
    width: 3rem;
    height: 0.4rem;
    border-radius: 9999px;
    background: var(--status-fail-bg);
    vertical-align: middle;
    margin-right: var(--space-1);
    overflow: hidden;
  }

  .fill {
    display: block;
    height: 100%;
    background: var(--color-pass);
  }

  .muted {
    color: var(--text-secondary);
  }

  .verdict {
    font-size: var(--text-xs);
    font-weight: 600;
    padding: 0.1rem 0.45rem;
    border-radius: 9999px;
    background: var(--bg-tertiary);
    border: 1px solid var(--border-color);
    white-space: nowrap;
  }

  .verdict.stable_pass {
    background: var(--status-pass-bg);
    color: var(--color-pass);
  }

  .verdict.stable_fail {
    background: var(--status-fail-bg);
    color: var(--color-fail);
  }

  .verdict.flaky,
  .verdict.error {
    background: var(--status-error-bg);
    color: var(--color-error);
  }

  .metric {
    display: flex;
    gap: var(--space-2);
    justify-content: space-between;
  }

  .metric-name {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .metric-spread {
    color: var(--text-secondary);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
</style>
