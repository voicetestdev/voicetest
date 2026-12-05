<script lang="ts">
  import { api } from "../lib/api";
  import { errorMessage } from "../lib/errors";
  import { trackFixLoop } from "../lib/stores";
  import type { FixLoop, FixLoopEstimate, StartFixLoopRequest } from "../lib/types";
  import Modal from "./Modal.svelte";

  interface Props {
    agentId: string;
    request: StartFixLoopRequest | null;
    title?: string;
    onclose: () => void;
    onstarted?: (loop: FixLoop) => void;
  }

  let { agentId, request, title = "Start fix loop", onclose, onstarted }: Props = $props();

  let open = $state(false);
  let estimate = $state<FixLoopEstimate | null>(null);
  let loading = $state(false);
  let starting = $state(false);
  let error = $state<string | null>(null);

  $effect(() => {
    const current = request;
    open = current !== null;
    estimate = null;
    error = null;
    if (!current) return;
    let cancelled = false;
    loading = true;
    api
      .estimateFixLoop(agentId, current)
      .then((result) => {
        if (!cancelled) estimate = result;
      })
      .catch((e) => {
        if (!cancelled) error = errorMessage(e, "The fix loop could not be estimated");
      })
      .finally(() => {
        if (!cancelled) loading = false;
      });
    return () => {
      cancelled = true;
    };
  });

  async function start() {
    if (!request) return;
    starting = true;
    error = null;
    try {
      const loop = await api.startFixLoop(agentId, { ...request, dry_run: false });
      trackFixLoop(loop);
      onstarted?.(loop);
      onclose();
    } catch (e) {
      error = errorMessage(e, "The fix loop could not be started");
    } finally {
      starting = false;
    }
  }
</script>

<Modal bind:open {title} {onclose}>
  <div class="modal-body fix-loop-confirm">
    {#if loading}
      <p class="muted">Estimating the evaluation set…</p>
    {:else if estimate}
      {@const set = estimate.evaluation_set}
      <dl class="estimate">
        <dt>Evaluation set</dt>
        <dd data-testid="evaluation-set-size">
          {estimate.calls} call{estimate.calls === 1 ? "" : "s"}
          <span class="muted">({set.target_result_ids.length} failing, {Math.max(0, estimate.calls - set.target_result_ids.length)} others)</span>
        </dd>
        <dt>Estimated LLM calls</dt>
        <dd data-testid="estimated-llm-calls">{estimate.estimated_llm_calls}</dd>
        {#if set.sampled_out_result_ids.length > 0}
          <dt>Sampled out</dt>
          <dd>{set.sampled_out_result_ids.length} calls over the max_calls cap</dd>
        {/if}
        {#if set.unjudgeable_result_ids.length > 0}
          <dt>Left out</dt>
          <dd>{set.unjudgeable_result_ids.length} calls without re-judgeable metrics</dd>
        {/if}
      </dl>
      {#if !estimate.cache_enabled}
        <p class="warning" role="note">
          The LLM cache is off, so every call is sampled again and verdicts will be noisier.
        </p>
      {/if}
    {/if}
    {#if error}
      <p class="error" role="alert">{error}</p>
    {/if}
  </div>
  <div class="modal-footer">
    <button type="button" onclick={onclose}>Cancel</button>
    <button
      type="button"
      class="btn-primary"
      onclick={start}
      disabled={!estimate || starting}
    >
      {starting ? "Starting…" : "Start"}
    </button>
  </div>
</Modal>

<style>
  .fix-loop-confirm {
    min-width: min(420px, 80vw);
    font-size: var(--text-sm);
  }

  .estimate {
    display: grid;
    grid-template-columns: max-content 1fr;
    gap: var(--space-2) var(--space-4);
    margin: 0;
  }

  .estimate dt {
    color: var(--text-secondary);
  }

  .estimate dd {
    margin: 0;
  }

  .muted {
    color: var(--text-secondary);
  }

  .warning {
    margin: var(--space-3) 0 0;
    color: var(--color-error);
  }

  .error {
    margin: var(--space-3) 0 0;
    color: var(--danger-text);
  }
</style>
