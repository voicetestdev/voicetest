<script lang="ts">
  import { api } from "../lib/api";
  import { errorMessage } from "../lib/errors";
  import { pushToast } from "../lib/toast";
  import {
    activeFixLoops,
    agentGraph,
    currentAgent,
    currentAgentId,
    fixLoopRevision,
    openHistory,
    selectFinding,
    settings,
    versionRevision,
  } from "../lib/stores";
  import type { AgentVersion, FixLoopUpdatedEvent } from "../lib/types";
  import GitCommitVertical from "@lucide/svelte/icons/git-commit-vertical";
  import LoaderCircle from "@lucide/svelte/icons/loader-circle";
  import Scale from "@lucide/svelte/icons/scale";
  import Icon from "./Icon.svelte";

  let versions = $state<AgentVersion[]>([]);
  let cancelling = $state<Set<string>>(new Set());

  let agentId = $derived($currentAgentId);
  let currentVersion = $derived.by(() => {
    const id = $currentAgent?.current_version_id;
    return (id ? versions.find((v) => v.id === id) : null) ?? versions.find((v) => v.kind === "saved") ?? null;
  });
  let judge = $derived($settings?.models.judge ?? null);
  let loops = $derived(Object.values($activeFixLoops).filter((loop) => loop.status));

  $effect(() => {
    const id = agentId;
    void $agentGraph;
    void $versionRevision;
    void $fixLoopRevision;
    if (!id) {
      versions = [];
      return;
    }
    let cancelled = false;
    api
      .listAgentVersions(id)
      .then((list) => {
        if (!cancelled) versions = list;
      })
      .catch(() => {
        if (!cancelled) versions = [];
      });
    return () => {
      cancelled = true;
    };
  });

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

{#if agentId}
  <div class="chips" aria-label="Agent status">
    {#if currentVersion}
      <button class="chip" title="Open the version history" onclick={() => openHistory()}>
        <Icon icon={GitCommitVertical} /> v{currentVersion.number}
      </button>
    {/if}
    <span class="chip" title="Judge model for diagnosis and metrics">
      <Icon icon={Scale} /> {judge ?? "default judge"}
    </span>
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
    margin-bottom: var(--space-2);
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

  button.chip:hover {
    color: var(--text-primary);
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
