<script lang="ts">
  import { api } from "../lib/api";
  import { errorMessage } from "../lib/errors";
  import { pushToast } from "../lib/toast";
  import {
    agentGraph,
    closeHistory,
    currentAgent,
    currentAgentId,
    historySelection,
    loadAgents,
    openHistory,
    plotDiffSelection,
    refreshAgent,
    versionRevision,
  } from "../lib/stores";
  import type { AgentVersion, ExporterInfo, GraphChange } from "../lib/types";
  import { formatDate } from "../lib/findings";
  import {
    CREATOR_LABELS,
    ORIGIN_LABELS,
    changeKindLabel,
    changeLocation,
    orderedPair,
    readOnlyReason,
  } from "../lib/versions";
  import ArrowLeft from "@lucide/svelte/icons/arrow-left";
  import History from "@lucide/svelte/icons/rotate-ccw-clock";
  import Undo2 from "@lucide/svelte/icons/undo-2";
  import Workflow from "@lucide/svelte/icons/workflow";
  import Icon from "./Icon.svelte";
  import Modal from "./Modal.svelte";

  let versions = $state<AgentVersion[]>([]);
  let exporters = $state<ExporterInfo[] | null>(null);
  let loading = $state(true);
  let loadError = $state<string | null>(null);
  let showCandidates = $state(false);
  let picked = $state<string[]>([]);
  let changes = $state<GraphChange[] | null>(null);
  let diffError = $state<string | null>(null);
  let diffLoading = $state(false);
  let revertTarget = $state<AgentVersion | null>(null);
  let revertOpen = $state(false);
  let reverting = $state(false);

  let agentId = $derived($currentAgentId);
  let currentVersionId = $derived($currentAgent?.current_version_id ?? versions.find((v) => v.kind === "saved")?.id ?? null);
  let shown = $derived(versions.filter((v) => showCandidates || v.kind === "saved" || picked.includes(v.id)));
  let byId = $derived(new Map(versions.map((v) => [v.id, v])));
  let selection = $derived($historySelection);
  let pair = $derived(selection?.from && selection?.to ? { from: selection.from, to: selection.to } : null);
  let readOnly = $derived(readOnlyReason($currentAgent, $agentGraph, exporters));

  async function load(id: string) {
    loadError = null;
    try {
      versions = await api.listAgentVersions(id);
    } catch (e) {
      loadError = errorMessage(e, "Versions could not be loaded");
    } finally {
      loading = false;
    }
  }

  $effect(() => {
    const id = agentId;
    void $versionRevision;
    if (id) void load(id);
  });

  $effect(() => {
    api
      .listExporters()
      .then((list) => (exporters = list))
      .catch(() => (exporters = null));
  });

  $effect(() => {
    const current = selection;
    picked = [current?.from, current?.to].filter((v): v is string => !!v);
  });

  $effect(() => {
    const id = agentId;
    const current = pair;
    changes = null;
    diffError = null;
    if (!id || !current) return;
    let cancelled = false;
    diffLoading = true;
    api
      .diffAgentVersions(id, current.from, current.to)
      .then((result) => {
        if (cancelled) return;
        changes = result;
        plotDiffSelection.set(current);
      })
      .catch((e) => {
        if (!cancelled) diffError = errorMessage(e, "The diff could not be loaded");
      })
      .finally(() => {
        if (!cancelled) diffLoading = false;
      });
    return () => {
      cancelled = true;
    };
  });

  function label(id: string | null | undefined): string {
    if (!id) return "?";
    const v = byId.get(id);
    return v ? `v${v.number}` : id.slice(0, 8);
  }

  function togglePick(id: string) {
    let next = picked.includes(id) ? picked.filter((p) => p !== id) : [...picked, id];
    if (next.length > 2) next = next.slice(-2);
    if (next.length === 2) openHistory(orderedPair(versions, next[0], next[1]));
    else openHistory({ from: next[0] ?? null, to: null });
  }

  function compareWithCurrent(version: AgentVersion) {
    if (!currentVersionId || version.id === currentVersionId) return;
    openHistory(orderedPair(versions, version.id, currentVersionId));
  }

  function showOnPlot() {
    if (!pair) return;
    plotDiffSelection.set(pair);
    closeHistory();
  }

  function askRevert(version: AgentVersion) {
    revertTarget = version;
    revertOpen = true;
  }

  async function revert() {
    if (!revertTarget || !agentId) return;
    reverting = true;
    try {
      const created = await api.revertAgentVersion(revertTarget.id);
      pushToast(`Reverted to v${revertTarget.number} as v${created.number}`);
      revertOpen = false;
      revertTarget = null;
      await Promise.all([refreshAgent(agentId).catch(() => undefined), loadAgents()]);
      versionRevision.update((n) => n + 1);
    } catch (e) {
      pushToast(errorMessage(e, "The version could not be reverted"));
    } finally {
      reverting = false;
    }
  }
</script>

<div class="history-view">
  <header class="history-head">
    <button class="btn-sm back" onclick={closeHistory}><Icon icon={ArrowLeft} /> Agent</button>
    <h2><Icon icon={History} /> History</h2>
    <label class="candidates">
      <input type="checkbox" bind:checked={showCandidates} /> Show fix candidates
    </label>
  </header>

  {#if readOnly}
    <p class="read-only-note" role="note">{readOnly}</p>
  {/if}

  {#if loading}
    <p class="state">Loading versions…</p>
  {:else if loadError}
    <div class="state error" role="alert">
      <p>{loadError}</p>
      <button class="btn-sm" onclick={() => agentId && load(agentId)}>Try again</button>
    </div>
  {:else if versions.length === 0}
    <p class="state">No versions recorded yet.</p>
  {:else}
    <p class="hint">Pick two versions to see what changed between them.</p>
    <ul class="version-list" aria-label="Agent versions">
      {#each shown as version (version.id)}
        {@const isCurrent = version.id === currentVersionId}
        <li class:picked={picked.includes(version.id)} class:candidate={version.kind === "candidate"} data-version-id={version.id}>
          <label class="pick">
            <input
              type="checkbox"
              aria-label={`Compare v${version.number}`}
              checked={picked.includes(version.id)}
              onchange={() => togglePick(version.id)}
            />
            <span class="number">v{version.number}</span>
          </label>
          <span class="origin">{ORIGIN_LABELS[version.origin] ?? version.origin}{version.kind === "candidate" ? " (candidate)" : ""}</span>
          <span class="creator">{CREATOR_LABELS[version.created_by] ?? version.created_by}</span>
          <span class="link-cell">
            {#if version.finding_id}
              <a href={`#/agent/${version.agent_id}/findings/${version.finding_id}`}>Finding</a>
            {:else if version.fix_attempt_id}
              <span class="muted mono" title="Fix attempt">{version.fix_attempt_id.slice(0, 8)}</span>
            {/if}
          </span>
          <span class="date">{formatDate(version.created_at)}</span>
          <span class="row-actions">
            {#if isCurrent}
              <span class="current-badge">Current</span>
            {:else if version.kind === "saved"}
              <button class="btn-sm" onclick={() => compareWithCurrent(version)}>Diff with current</button>
              <button
                class="btn-sm"
                disabled={readOnly !== null}
                title={readOnly ?? `Make v${version.number}'s content current again, as a new version`}
                onclick={() => askRevert(version)}
              >
                <Icon icon={Undo2} /> Revert
              </button>
            {/if}
          </span>
        </li>
      {/each}
    </ul>

    {#if pair}
      <section class="diff" aria-label="Diff">
        <div class="diff-head">
          <h3>{label(pair.from)} → {label(pair.to)}</h3>
          <button class="btn-sm" onclick={showOnPlot} disabled={!changes}><Icon icon={Workflow} /> Show on plot</button>
        </div>
        {#if diffLoading}
          <p class="state">Loading diff…</p>
        {:else if diffError}
          <p class="state error" role="alert">{diffError}</p>
        {:else if changes && changes.length === 0}
          <p class="state">No changes between these versions.</p>
        {:else if changes}
          <ul class="changes">
            {#each changes as change, i (i)}
              <li data-kind={change.kind}>
                <div class="change-head">
                  <strong>{changeKindLabel(change.kind)}</strong>
                  <span class="mono muted">{changeLocation(change)}</span>
                </div>
                {#if change.before !== null || change.after !== null}
                  <div class="change-body">
                    {#if change.before !== null}<pre class="before">{change.before}</pre>{/if}
                    {#if change.after !== null}<pre class="after">{change.after}</pre>{/if}
                  </div>
                {/if}
              </li>
            {/each}
          </ul>
        {/if}
      </section>
    {/if}
  {/if}

  <Modal bind:open={revertOpen} title="Revert version" onclose={() => (revertTarget = null)}>
    <div class="modal-body">
      {#if revertTarget}
        <p>
          Make v{revertTarget.number}'s content the agent's current version? This adds a new version; nothing in the
          history is deleted.
        </p>
        {#if $currentAgent?.source_path}
          <p class="muted">The linked file <span class="mono">{$currentAgent.source_path}</span> is rewritten with that version's content.</p>
        {/if}
      {/if}
    </div>
    <div class="modal-footer">
      <button onclick={() => (revertOpen = false)}>Cancel</button>
      <button class="btn-primary" disabled={reverting} onclick={revert}>{reverting ? "Reverting…" : "Revert"}</button>
    </div>
  </Modal>
</div>

<style>
  .history-view {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    overflow-y: auto;
    height: 100%;
    font-size: var(--text-sm);
  }

  .history-head {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-3);
  }

  .history-head h2 {
    display: inline-flex;
    align-items: center;
    gap: var(--space-2);
    margin: 0;
    font-size: 1rem;
  }

  .back {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
  }

  .candidates {
    margin-left: auto;
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
    color: var(--text-secondary);
  }

  .read-only-note {
    margin: 0;
    padding: var(--space-2) var(--space-3);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    background: var(--bg-secondary);
    color: var(--text-secondary);
  }

  .state,
  .hint,
  .muted {
    color: var(--text-secondary);
    margin: 0;
  }

  .error {
    color: var(--danger-text);
  }

  .mono {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }

  .version-list,
  .changes {
    list-style: none;
    margin: 0;
    padding: 0;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
  }

  .version-list li {
    display: grid;
    grid-template-columns: 90px 140px 80px 90px 1fr auto;
    gap: var(--space-2);
    align-items: center;
    padding: var(--space-2) var(--space-3);
    border-top: 1px solid var(--border-color);
  }

  .version-list li:first-child {
    border-top: none;
  }

  .version-list li.picked {
    background: var(--bg-tertiary);
  }

  .version-list li.candidate {
    color: var(--text-secondary);
  }

  .pick {
    display: inline-flex;
    align-items: center;
    gap: var(--space-2);
  }

  .number {
    font-weight: 600;
  }

  .date,
  .creator {
    color: var(--text-secondary);
    font-size: var(--text-xs);
  }

  .row-actions {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-1);
    justify-content: flex-end;
  }

  .row-actions .btn-sm {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
  }

  .current-badge {
    font-size: var(--text-xs);
    padding: 0.05rem 0.45rem;
    border-radius: 9999px;
    border: 1px solid var(--accent);
    color: var(--accent);
  }

  a {
    color: var(--accent-blue);
  }

  .diff-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-2);
    margin-bottom: var(--space-2);
  }

  .diff-head h3 {
    margin: 0;
    font-size: var(--text-sm);
  }

  .diff-head .btn-sm {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
  }

  .changes li {
    padding: var(--space-2) var(--space-3);
    border-top: 1px solid var(--border-color);
  }

  .changes li:first-child {
    border-top: none;
  }

  .change-head {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
    align-items: baseline;
  }

  .change-body {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: var(--space-2);
    margin-top: var(--space-1);
  }

  .change-body pre {
    margin: 0;
    padding: var(--space-2);
    border-radius: var(--radius-sm);
    white-space: pre-wrap;
    font-size: var(--text-xs);
    max-height: 240px;
    overflow-y: auto;
  }

  .before {
    background: color-mix(in srgb, var(--color-fail) 10%, transparent);
  }

  .after {
    background: color-mix(in srgb, var(--color-pass) 10%, transparent);
  }

  @media (max-width: 640px) {
    .version-list li {
      grid-template-columns: 1fr 1fr;
    }

    .row-actions {
      grid-column: 1 / -1;
      justify-content: flex-start;
    }

    .change-body {
      grid-template-columns: 1fr;
    }
  }
</style>
