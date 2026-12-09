<script lang="ts">
  import { api } from "../lib/api";
  import { errorMessage } from "../lib/errors";
  import { pushToast } from "../lib/toast";
  import { activeFixLoops, selectFinding } from "../lib/stores";
  import type { FixLoopUpdatedEvent } from "../lib/types";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import Icon from "./Icon.svelte";

  let cancelling = $state<Set<string>>(new Set());

  let loops = $derived(Object.values($activeFixLoops).filter((loop) => loop.status));

  function loopLabel(loop: FixLoopUpdatedEvent): string {
    if (loop.status === "queued") return "Fix queued";
    if (loop.status === "cancelling" || cancelling.has(loop.fix_loop_id)) return "Cancelling…";
    const iteration = Math.max(1, loop.attempts);
    return loop.max_iterations ? `Fixing · iteration ${iteration}/${loop.max_iterations}` : `Fixing · iteration ${iteration}`;
  }

  async function cancel(loop: FixLoopUpdatedEvent) {
    cancelling = new Set([...cancelling, loop.fix_loop_id]);
    try {
      await api.cancelFixLoop(loop.fix_loop_id);
    } catch (e) {
      pushToast(errorMessage(e, "The fix loop could not be cancelled"));
      const next = new Set(cancelling);
      next.delete(loop.fix_loop_id);
      cancelling = next;
    }
  }
</script>

{#if loops.length > 0}
  <div class="chips" aria-label="Running fix loops">
    {#each loops as loop (loop.fix_loop_id)}
      <span class="chip live" data-status={loop.status} data-testid="fix-loop-chip">
        <button class="chip-link" onclick={() => selectFinding(loop.finding_id)} title="Open the finding">
          <Icon icon={LoaderCircle} /> {loopLabel(loop)}
        </button>
        {#if loop.status !== "cancelling" && !cancelling.has(loop.fix_loop_id)}
          <button class="chip-cancel" onclick={() => cancel(loop)}>Cancel</button>
        {/if}
      </span>
    {/each}
  </div>
{/if}

<style>
  .chips {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
    align-items: center;
    margin-left: auto;
  }

  .chip {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
    padding: 0.1rem 0.55rem;
    border-radius: 9999px;
    border: 1px solid var(--border-color);
    background: var(--bg-secondary);
    color: var(--text-secondary);
    font-size: var(--text-xs);
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    line-height: 1.6;
  }

  .live {
    border-color: var(--status-running);
    color: var(--text-primary);
    padding-right: 0.2rem;
  }

  .live :global(.icon) {
    color: var(--status-running);
    animation: chip-spin 1.2s linear infinite;
  }

  .chip-link,
  .chip-cancel {
    background: none;
    border: none;
    padding: 0 var(--space-1);
    font: inherit;
    color: inherit;
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
  }

  .chip-cancel {
    border-left: 1px solid var(--border-color);
    color: var(--text-secondary);
  }

  .chip-cancel:hover,
  .chip-link:hover {
    background: none;
    color: var(--text-primary);
  }

  @keyframes chip-spin {
    to {
      transform: rotate(360deg);
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .live :global(.icon) {
      animation: none;
    }
  }
</style>
