<script lang="ts">
  import { api } from "../lib/api";
  import { errorMessage } from "../lib/errors";
  import { pushToast } from "../lib/toast";
  import { anchorLabel } from "../lib/findings";
  import type { Guideline, GuidelineDecision } from "../lib/types";

  interface Props {
    agentId: string;
    guideline: Guideline;
    onchange: (updated: Guideline[]) => void;
  }

  let { agentId, guideline, onchange }: Props = $props();

  const KIND_LABELS: Record<Guideline["kind"], string> = {
    judge_caution: "Judge caution",
    fix_pattern: "Fix pattern",
    replay_gap: "Replay gap",
    avoid: "Avoid",
  };

  let editing = $state(false);
  let busy = $state(false);
  let cue = $state("");
  let action = $state("");
  let metricWording = $state("");

  let liveEvidence = $derived(guideline.evidence.filter((e) => e.withdrawn_at === null).length);
  let used = $derived(guideline.stats.used);
  let scopeLabel = $derived.by(() => {
    const scope = guideline.scope;
    if (scope.type === "metric") return `metric: ${scope.metric ?? scope.metric_key ?? "?"}`;
    if (scope.type === "anchor" && scope.anchor) return anchorLabel(scope.anchor);
    return "whole agent";
  });

  function startEdit() {
    cue = guideline.cue;
    action = guideline.action;
    metricWording = guideline.metric_wording ?? "";
    editing = true;
  }

  async function decide(decision: GuidelineDecision) {
    busy = true;
    try {
      onchange(await api.decideGuidelines(agentId, [guideline.id], decision));
    } catch (e) {
      pushToast(errorMessage(e, "The guideline could not be updated"));
    } finally {
      busy = false;
    }
  }

  async function saveEdit() {
    busy = true;
    try {
      const updated = await api.editGuideline(guideline.id, {
        cue,
        action,
        ...(guideline.kind === "judge_caution" ? { metric_wording: metricWording } : {}),
      });
      onchange([updated]);
      editing = false;
    } catch (e) {
      pushToast(errorMessage(e, "The guideline could not be saved"));
    } finally {
      busy = false;
    }
  }
</script>

<li class="guideline" data-guideline-id={guideline.id} data-status={guideline.status}>
  <div class="guideline-head">
    <span class="chip">{KIND_LABELS[guideline.kind]}</span>
    <span class="chip scope">{scopeLabel}</span>
    <span class="status">{guideline.status}</span>
  </div>
  {#if editing}
    <label>
      When
      <textarea rows="2" bind:value={cue}></textarea>
    </label>
    <label>
      Then
      <textarea rows="2" bind:value={action}></textarea>
    </label>
    {#if guideline.kind === "judge_caution"}
      <label>
        Metric wording
        <textarea rows="2" bind:value={metricWording}></textarea>
      </label>
    {/if}
    <div class="buttons">
      <button class="btn-sm btn-primary" disabled={busy || !cue.trim() || !action.trim()} onclick={saveEdit}>Save</button>
      <button class="btn-sm" onclick={() => (editing = false)}>Cancel</button>
    </div>
  {:else}
    <p><span class="label">When</span> {guideline.cue}</p>
    <p><span class="label">Then</span> {guideline.action}</p>
    {#if guideline.metric_wording}
      <p><span class="label">Metric wording</span> {guideline.metric_wording}</p>
    {/if}
    <p class="stats">
      Evidence: {liveEvidence} finding{liveEvidence === 1 ? "" : "s"} ·
      used in {used.attempts} attempt{used.attempts === 1 ? "" : "s"}
      {#if used.attempts > 0}
        ({Object.entries(used.verdicts).map(([v, n]) => `${n} ${v.replace(/_/g, " ")}`).join(", ")}{used.regressions > 0 ? `, ${used.regressions} regressions` : ""})
      {/if}
      {#if guideline.stats.shadow.attempts > 0}
        · matched {guideline.stats.shadow.attempts} more while proposed
      {/if}
    </p>
    <div class="buttons">
      {#if guideline.status === "proposed"}
        <button class="btn-sm btn-primary" disabled={busy} onclick={() => decide("accept")}>Accept</button>
        <button class="btn-sm" disabled={busy} onclick={() => decide("reject")}>Reject</button>
      {:else if guideline.status === "active"}
        <button class="btn-sm" disabled={busy} onclick={() => decide("retire")}>Retire</button>
      {/if}
      {#if guideline.status !== "retired"}
        <button class="btn-sm" disabled={busy} onclick={startEdit}>Edit</button>
      {/if}
    </div>
  {/if}
</li>

<style>
  .guideline {
    padding: var(--space-2) 0;
    border-bottom: 1px solid var(--border-color);
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    font-size: var(--text-sm);
  }

  .guideline-head,
  .buttons {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
  }

  .chip {
    display: inline-block;
    padding: 0.05rem 0.45rem;
    border-radius: 9999px;
    border: 1px solid var(--border-color);
    background: var(--bg-tertiary);
    font-size: var(--text-xs);
  }

  .scope {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }

  .status {
    font-size: var(--text-xs);
    text-transform: uppercase;
    color: var(--text-secondary);
  }

  p {
    margin: 0;
  }

  .label {
    color: var(--text-secondary);
    font-size: var(--text-xs);
    margin-right: var(--space-1);
  }

  .stats {
    color: var(--text-secondary);
    font-size: var(--text-xs);
  }

  label {
    display: flex;
    flex-direction: column;
    gap: 2px;
    font-size: var(--text-xs);
    color: var(--text-secondary);
  }

  textarea {
    font: inherit;
    font-size: var(--text-sm);
    background: var(--bg-input);
    color: var(--text-primary);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    padding: var(--space-1) var(--space-2);
  }
</style>
