<script lang="ts">
  import { api } from "../lib/api";
  import { errorMessage } from "../lib/errors";
  import { pushToast } from "../lib/toast";
  import {
    agentGraph,
    currentAgentId,
    findingCounts,
    findingsFilter,
    fixLoopRevision,
    openFindingOnPlot,
    runHistory,
    selectFinding,
    selectedFindingId,
    DEFAULT_FINDINGS_FILTER,
  } from "../lib/stores";
  import type { FindingsGrouping } from "../lib/stores";
  import type { AnchorKind, Finding, FindingStatus, PersonFindingStatus, StartFixLoopRequest } from "../lib/types";
  import {
    ANCHOR_KIND_LABELS,
    FINDING_STATUSES,
    NO_NODE,
    SUMMARY_STATUSES,
    anchorLabel,
    evidenceCount,
    excerpt,
    filterFindings,
    findingRuns,
    findingNodes,
    findingSources,
    formatDate,
    groupFindings,
    liveEvidence,
    statusCounts,
  } from "../lib/findings";
  import { statusColor, statusToken } from "../lib/status";
  import Crosshair from "@lucide/svelte/icons/crosshair";
  import RefreshCw from "@lucide/svelte/icons/refresh-cw";
  import Stethoscope from "@lucide/svelte/icons/stethoscope";
  import X from "@lucide/svelte/icons/x";
  import Icon from "./Icon.svelte";
  import ViewToolbar from "./ViewToolbar.svelte";
  import StatusPill from "./StatusPill.svelte";
  import FindingDetail from "./FindingDetail.svelte";
  import FixLoopConfirm from "./FixLoopConfirm.svelte";
  import SkillPanel from "./SkillPanel.svelte";

  const GROUPINGS: { value: FindingsGrouping; label: string }[] = [
    { value: "all", label: "No grouping" },
    { value: "run", label: "Group by run" },
    { value: "node", label: "Group by node" },
  ];

  const BULK_STATUSES: { value: PersonFindingStatus; label: string }[] = [
    { value: "open", label: "Reopen" },
    { value: "false_positive", label: "False positive" },
    { value: "wont_fix", label: "Won't fix" },
  ];

  let section = $state<"findings" | "skill">("findings");
  let findings = $state<Finding[]>([]);
  let loading = $state(true);
  let loadError = $state<string | null>(null);
  let selected = $state<Set<string>>(new Set());
  let selectMode = $state(false);
  let bulkBusy = $state(false);
  let confirmRequest = $state<StartFixLoopRequest | null>(null);
  let confirmTitle = $state("Retest");

  let agentId = $derived($currentAgentId);
  let filter = $derived($findingsFilter);
  let counts = $derived(statusCounts(findings));
  let visible = $derived(filterFindings(findings, filter));
  let groups = $derived(groupFindings(visible, filter.grouping));
  let filtersActive = $derived(
    (Object.keys(DEFAULT_FINDINGS_FILTER) as (keyof typeof DEFAULT_FINDINGS_FILTER)[]).some(
      (key) => key !== "grouping" && filter[key] !== DEFAULT_FINDINGS_FILTER[key],
    ),
  );
  let nodeOptions = $derived(
    [...new Set([...Object.keys($agentGraph?.nodes ?? {}), ...findings.flatMap(findingNodes)])].sort(),
  );
  let runOptions = $derived([...new Set(findings.flatMap(findingRuns))]);
  let runStarted = $derived(new Map($runHistory.map((r) => [r.id, r.started_at])));

  async function load(id: string) {
    loadError = null;
    try {
      const list = await api.listFindings(id);
      if (id !== $currentAgentId) return;
      findings = list;
      findingCounts.set({ total: list.length, open: list.filter((f) => f.status === "open").length });
      const known = new Set(list.map((f) => f.id));
      selected = new Set([...selected].filter((fid) => known.has(fid)));
    } catch (e) {
      loadError = errorMessage(e, "Findings could not be loaded");
    } finally {
      loading = false;
    }
  }

  $effect(() => {
    const id = agentId;
    void $fixLoopRevision;
    void $selectedFindingId;
    if (id) void load(id);
  });

  function setFilter(patch: Partial<typeof filter>) {
    findingsFilter.update((f) => ({ ...f, ...patch }));
  }

  function toggleStatusCard(status: FindingStatus | "") {
    setFilter({ status: filter.status === status ? "" : status });
  }

  function clearFilters() {
    findingsFilter.update((f) => ({ ...DEFAULT_FINDINGS_FILTER, grouping: f.grouping }));
  }

  function toggleSelected(id: string) {
    const next = new Set(selected);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    selected = next;
  }

  function toggleAllVisible() {
    const ids = visible.map((f) => f.id);
    const all = ids.every((id) => selected.has(id));
    selected = all ? new Set() : new Set(ids);
  }

  async function applyBulk(status: PersonFindingStatus) {
    if (!agentId || selected.size === 0) return;
    bulkBusy = true;
    try {
      const updated = await api.setFindingsStatus(agentId, [...selected], status);
      const byId = new Map(updated.map((f) => [f.id, f]));
      findings = findings.map((f) => byId.get(f.id) ?? f);
      pushToast(`${updated.length} finding${updated.length === 1 ? "" : "s"} marked ${statusToken("finding", status).label.toLowerCase()}`);
      selected = new Set();
      selectMode = false;
      await load(agentId);
    } catch (e) {
      pushToast(errorMessage(e, "The findings could not be updated"));
    } finally {
      bulkBusy = false;
    }
  }

  function retest(finding: Finding) {
    confirmTitle = "Retest";
    confirmRequest = { finding_id: finding.id };
  }

  function diagnoseAgain(finding: Finding) {
    const resultId = liveEvidence(finding).find((e) => e.result_id)?.result_id;
    if (!resultId) {
      pushToast("This finding has no evidence left to diagnose again");
      return;
    }
    confirmTitle = "Diagnose again";
    confirmRequest = { diagnose: { result_id: resultId } };
  }

  function groupLabel(key: string): string {
    if (filter.grouping === "node") return key === NO_NODE ? "Agent-wide" : key;
    if (key === NO_NODE) return "No run";
    const started = runStarted.get(key);
    return started ? `Run ${key.slice(0, 8)} · ${formatDate(started)}` : `Run ${key.slice(0, 8)}`;
  }

  function cardCount(status: FindingStatus | ""): number {
    return status ? (counts[status] ?? 0) : counts.total;
  }
</script>

<section class="findings-view">
  {#if $selectedFindingId && agentId}
    <FindingDetail findingId={$selectedFindingId} {agentId} />
  {:else}
    <ViewToolbar>
      {#snippet leading()}
        <div class="section-switch" role="tablist" aria-label="Findings sections">
          <button
            role="tab"
            aria-selected={section === "findings"}
            class:active={section === "findings"}
            onclick={() => (section = "findings")}
          >Findings</button>
          <button
            role="tab"
            aria-selected={section === "skill"}
            class:active={section === "skill"}
            onclick={() => (section = "skill")}
          >Improvement skill</button>
        </div>
      {/snippet}
    </ViewToolbar>

    {#if section === "skill" && agentId}
      <SkillPanel {agentId} />
    {:else}
      <div class="summary-cards">
        <button
          class="summary-card"
          class:active={filter.status === ""}
          onclick={() => toggleStatusCard("")}
        >
          <span class="card-label">Total</span>
          <span class="card-count">{cardCount("")}</span>
        </button>
        {#each SUMMARY_STATUSES as status (status)}
          {@const token = statusToken("finding", status)}
          <button
            class="summary-card"
            class:active={filter.status === status}
            data-status={status}
            style="--card-color: {statusColor(token.token)}"
            onclick={() => toggleStatusCard(status)}
          >
            <span class="card-label"><Icon icon={token.icon} />{token.label}</span>
            <span class="card-count">{cardCount(status)}</span>
          </button>
        {/each}
      </div>

      <div class="filters">
        <input
          type="text"
          placeholder="Search findings"
          aria-label="Search findings"
          value={filter.text}
          oninput={(e) => setFilter({ text: e.currentTarget.value })}
        />
        <select aria-label="Status" value={filter.status} onchange={(e) => setFilter({ status: e.currentTarget.value as FindingStatus | "" })}>
          <option value="">Any status</option>
          {#each FINDING_STATUSES as status (status)}
            <option value={status}>{statusToken("finding", status).label}</option>
          {/each}
        </select>
        <select aria-label="Anchor kind" value={filter.anchorKind} onchange={(e) => setFilter({ anchorKind: e.currentTarget.value as AnchorKind | "" })}>
          <option value="">Any anchor</option>
          {#each Object.entries(ANCHOR_KIND_LABELS) as [kind, label] (kind)}
            <option value={kind}>{label}</option>
          {/each}
        </select>
        <select aria-label="Node" value={filter.nodeId} onchange={(e) => setFilter({ nodeId: e.currentTarget.value })}>
          <option value="">Any node</option>
          {#each nodeOptions as node (node)}
            <option value={node}>{node}</option>
          {/each}
        </select>
        <select aria-label="Run" value={filter.runId} onchange={(e) => setFilter({ runId: e.currentTarget.value })}>
          <option value="">Any run</option>
          {#each runOptions as run (run)}
            <option value={run}>{groupLabel(run)}</option>
          {/each}
        </select>
        <select aria-label="Source" value={filter.source} onchange={(e) => setFilter({ source: e.currentTarget.value as typeof filter.source })}>
          <option value="">Any source</option>
          <option value="simulated">Simulated</option>
          <option value="imported">Imported</option>
          <option value="live">Live</option>
        </select>
        <select aria-label="Group by" value={filter.grouping} onchange={(e) => setFilter({ grouping: e.currentTarget.value as FindingsGrouping })}>
          {#each GROUPINGS as option (option.value)}
            <option value={option.value}>{option.label}</option>
          {/each}
        </select>
        <button class="btn-sm clear-filters" class:hidden={!filtersActive} disabled={!filtersActive} onclick={clearFilters} aria-label="Clear filters" title="Clear filters"><Icon icon={X} /></button>
        <button class="select-mode btn-sm" aria-pressed={selectMode} onclick={() => { selectMode = !selectMode; if (!selectMode) selected = new Set(); }}>
          {selectMode ? "Done" : "Select"}
        </button>
      </div>

      {#if loading}
        <p class="state">Loading findings…</p>
      {:else if loadError}
        <div class="state error" role="alert">
          <p>{loadError}</p>
          <button class="btn-sm" onclick={() => agentId && load(agentId)}>Try again</button>
        </div>
      {:else if findings.length === 0}
        <div class="state empty">
          <p>No findings yet.</p>
          <p class="hint">Diagnose failed results in the Runs tab to create findings.</p>
        </div>
      {:else if visible.length === 0}
        <div class="state empty">
          <p>No findings match these filters.</p>
          <button class="btn-sm" onclick={clearFilters}>Clear filters</button>
        </div>
      {:else}
        <div class="finding-table" class:selecting={selectMode} role="table" aria-label="Findings">
          <div class="finding-row header" role="row">
            <span class="cell select" role="columnheader">
              <input
                type="checkbox"
                aria-label="Select all"
                checked={visible.length > 0 && visible.every((f) => selected.has(f.id))}
                onchange={toggleAllVisible}
              />
            </span>
            <span class="cell" role="columnheader">Status</span>
            <span class="cell" role="columnheader">Root cause</span>
            <span class="cell" role="columnheader">Anchors</span>
            <span class="cell" role="columnheader">Evidence</span>
            <span class="cell" role="columnheader">Source</span>
            <span class="cell" role="columnheader">Found</span>
            <span class="cell" role="columnheader"><span class="sr-only">Actions</span></span>
          </div>
          {#each groups as group (group.key)}
            {#if filter.grouping !== "all"}
              <div class="group-header" role="row">
                <span role="cell">{groupLabel(group.key)} <span class="muted">({group.findings.length})</span></span>
              </div>
            {/if}
            {#each group.findings as finding (`${group.key}-${finding.id}`)}
              {@const count = evidenceCount(finding)}
              <div class="finding-row" class:checked={selected.has(finding.id)} role="row" data-finding-id={finding.id}>
                <span class="cell select" role="cell">
                  <input
                    type="checkbox"
                    aria-label="Select finding"
                    checked={selected.has(finding.id)}
                    onchange={() => toggleSelected(finding.id)}
                  />
                </span>
                <span class="cell status" role="cell"><StatusPill domain="finding" status={finding.status} /></span>
                <span class="cell cause" role="cell">
                  <button class="link cause-link" onclick={() => selectFinding(finding.id)}>
                    {excerpt(finding.root_cause) || "No root cause recorded"}
                  </button>
                </span>
                <span class="cell anchors" role="cell">
                  {#each finding.anchors as anchor (anchor.id)}
                    {@const stale = anchor.resolution?.status === "stale"}
                    <span class="chip anchor-chip" class:stale title={stale ? "Stale: this place no longer exists in the current version" : ANCHOR_KIND_LABELS[anchor.kind]}>
                      {anchorLabel(anchor)}
                    </span>
                  {/each}
                </span>
                <span class="cell" role="cell">
                  <span class="chip evidence-chip" class:muted-chip={count === 0}>Evidence: {count}</span>
                </span>
                <span class="cell source" role="cell">{findingSources(finding).join(", ") || "—"}</span>
                <span class="cell found" role="cell">{formatDate(finding.created_at)}</span>
                <span class="cell actions" role="cell">
                  <button class="btn-sm" onclick={() => retest(finding)} title="Replay the evaluation set and try fixes">
                    <Icon icon={RefreshCw} /> Retest
                  </button>
                  <button class="btn-sm" onclick={() => diagnoseAgain(finding)} title="Diagnose this failure again, then try fixes">
                    <Icon icon={Stethoscope} /> Diagnose again
                  </button>
                  <button class="btn-sm" onclick={() => openFindingOnPlot(finding)} title="Highlight this finding's anchors on the agent graph">
                    <Icon icon={Crosshair} /> Open on plot
                  </button>
                </span>
              </div>
            {/each}
          {/each}
        </div>
      {/if}

      {#if selected.size > 0}
        <div class="bulk-bar" role="toolbar" aria-label="Bulk actions">
          <span>{selected.size} selected</span>
          {#each BULK_STATUSES as option (option.value)}
            <button class="btn-sm" disabled={bulkBusy} onclick={() => applyBulk(option.value)}>{option.label}</button>
          {/each}
          <button class="btn-sm" onclick={() => (selected = new Set())}>Clear</button>
        </div>
      {/if}
    {/if}
  {/if}

  {#if agentId}
    <FixLoopConfirm
      {agentId}
      request={confirmRequest}
      title={confirmTitle}
      onclose={() => (confirmRequest = null)}
      onstarted={(loop) => selectFinding(loop.finding_id)}
    />
  {/if}
</section>

<style>
  .findings-view > :global(.view-toolbar) {
    margin-bottom: 0;
  }

  .findings-view {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    overflow-y: auto;
    height: 100%;
    padding-bottom: var(--space-4);
  }

  .findings-view > :global(*) {
    flex-shrink: 0;
  }

  .section-switch {
    display: inline-flex;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    overflow: hidden;
  }

  .section-switch button {
    border: none;
    border-radius: 0;
    background: transparent;
    padding: var(--space-1) var(--space-3);
    font-size: var(--text-sm);
    color: var(--text-secondary);
  }

  .section-switch button.active {
    background: var(--bg-tertiary);
    color: var(--text-primary);
    font-weight: 600;
  }

  .summary-cards {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(120px, 1fr));
    gap: var(--space-2);
  }

  .summary-card {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: var(--space-2);
    padding: var(--space-2) var(--space-3);
    background: var(--bg-secondary);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    text-align: left;
  }

  .summary-card.active {
    border-color: var(--accent-blue);
    box-shadow: inset 0 0 0 1px var(--accent-blue);
  }

  .card-count {
    font-size: 1.25rem;
    font-variant-numeric: tabular-nums;
    font-weight: 600;
    color: var(--text-primary);
  }

  .card-label {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
    font-size: var(--text-xs);
    color: var(--text-secondary);
  }

  .card-label :global(.icon) {
    color: var(--card-color);
  }

  .select-mode {
    display: none;
  }

  .filters {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
  }

  .filters input {
    flex: 1 1 220px;
    min-width: 8rem;
  }

  .filters select {
    flex: 0 0 auto;
    max-width: 9rem;
  }

  .clear-filters {
    display: inline-flex;
    align-items: center;
  }

  @media (min-width: 1260px) {
    .filters {
      flex-wrap: nowrap;
    }
  }

  .clear-filters.hidden {
    visibility: hidden;
  }

  .state {
    color: var(--text-secondary);
    padding: var(--space-4) 0;
  }

  .state.error {
    color: var(--danger-text);
  }

  .hint {
    font-size: var(--text-sm);
  }

  .finding-table {
    display: flex;
    flex-direction: column;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
  }

  .finding-row {
    display: grid;
    grid-template-columns: 28px 130px minmax(200px, 2fr) minmax(140px, 1.2fr) 100px 90px 120px auto;
    gap: var(--space-2);
    align-items: center;
    padding: var(--space-2) var(--space-3);
    border-top: 1px solid var(--border-color);
    font-size: var(--text-sm);
  }

  .finding-row.header {
    border-top: none;
    color: var(--text-secondary);
    font-size: var(--text-xs);
    font-weight: 600;
    background: var(--bg-secondary);
  }

  .finding-row.checked {
    background: var(--bg-tertiary);
  }

  .group-header {
    padding: var(--space-2) var(--space-3);
    border-top: 1px solid var(--border-color);
    background: var(--bg-secondary);
    font-size: var(--text-sm);
    font-weight: 600;
  }

  .muted {
    color: var(--text-secondary);
    font-weight: normal;
  }

  .cell {
    min-width: 0;
  }

  .anchors {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-1);
  }

  .chip {
    display: inline-block;
    padding: 0.05rem 0.45rem;
    border-radius: 9999px;
    border: 1px solid var(--border-color);
    background: var(--bg-tertiary);
    font-size: var(--text-xs);
    white-space: nowrap;
    max-width: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .anchor-chip {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }

  .anchor-chip.stale {
    border-style: dashed;
    color: var(--text-muted);
    text-decoration: line-through;
  }

  .evidence-chip {
    font-weight: 600;
  }

  .evidence-chip.muted-chip {
    font-weight: normal;
    color: var(--text-muted);
    border-style: dashed;
  }

  .link {
    background: none;
    border: none;
    padding: 0;
    text-align: left;
    color: var(--text-primary);
    cursor: pointer;
    font-size: inherit;
  }

  .link:hover {
    text-decoration: underline;
    background: none;
  }

  .source,
  .found {
    color: var(--text-secondary);
    font-size: var(--text-xs);
  }

  .actions {
    display: flex;
    gap: var(--space-1);
    flex-wrap: wrap;
    justify-content: flex-end;
  }

  .actions .btn-sm {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
    white-space: nowrap;
  }

  .bulk-bar {
    position: sticky;
    bottom: 0;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
    padding: var(--space-2) var(--space-3);
    background: var(--bg-secondary);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    box-shadow: 0 -4px 12px rgba(0, 0, 0, 0.2);
    font-size: var(--text-sm);
  }

  .sr-only {
    position: absolute;
    width: 1px;
    height: 1px;
    overflow: hidden;
    clip: rect(0 0 0 0);
  }

  @media (max-width: 640px) {
    .select-mode {
      display: inline-block;
    }

    .finding-row.header {
      display: none;
    }

    .finding-row {
      grid-template-columns: 1fr;
      gap: var(--space-1);
      padding: var(--space-3);
    }

    .finding-row .select {
      display: none;
    }

    .finding-table.selecting .finding-row .select {
      display: block;
    }

    .actions {
      justify-content: flex-start;
    }
  }
</style>
