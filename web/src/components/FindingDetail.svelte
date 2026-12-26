<script lang="ts">
  import { api, ApiError } from "../lib/api";
  import { errorMessage } from "../lib/errors";
  import { pushToast } from "../lib/toast";
  import {
    fixLoopRevision,
    loadAgents,
    openFindingOnPlot,
    refreshAgent,
    refreshFindingCounts,
    selectFinding,
    versionRevision,
  } from "../lib/stores";
  import type {
    AgentVersion,
    CallOutcome,
    Divergence,
    Finding,
    FixAttempt,
    FixLoop,
    Guideline,
    MetricOutcome,
    PersonFindingStatus,
    SkippedChange,
    StartFixLoopRequest,
  } from "../lib/types";
  import {
    ANCHOR_KIND_LABELS,
    anchorLabel,
    evidenceCount,
    formatDate,
    formatTolerance,
    formatUsageTokens,
    liveEvidence,
  } from "../lib/findings";
  import Crosshair from "@lucide/svelte/icons/crosshair";
  import RefreshCw from "@lucide/svelte/icons/refresh-cw";
  import Save from "@lucide/svelte/icons/save";
  import Stethoscope from "@lucide/svelte/icons/stethoscope";
  import TriangleAlert from "@lucide/svelte/icons/triangle-exclamation-point";
  import Icon from "./Icon.svelte";
  import ViewToolbar from "./ViewToolbar.svelte";
  import StatusPill from "./StatusPill.svelte";
  import FixLoopConfirm from "./FixLoopConfirm.svelte";
  import GuidelineItem from "./GuidelineItem.svelte";

  interface Props {
    agentId: string;
    findingId: string;
  }

  let { agentId, findingId }: Props = $props();

  const ACTIVE = new Set(["queued", "running", "cancelling"]);

  let finding = $state<Finding | null>(null);
  let loops = $state<FixLoop[]>([]);
  let guidelines = $state<Guideline[]>([]);
  let versions = $state<AgentVersion[]>([]);
  let loading = $state(true);
  let loadError = $state<string | null>(null);
  let busy = $state(false);
  let splitting = $state(false);
  let splitSelection = $state<Set<string>>(new Set());
  let saving = $state<string | null>(null);
  let conflicts = $state<Record<string, SkippedChange[]>>({});
  let confirmRequest = $state<StartFixLoopRequest | null>(null);
  let confirmTitle = $state("Retest");

  let versionNumbers = $derived(new Map(versions.map((v) => [v.id, v.number])));
  let resultNames = $derived(
    new Map((finding?.evidence ?? []).flatMap((e) => (e.result_id ? [[e.result_id, e.test_name ?? e.result_id]] : []))),
  );
  let usedGuidelines = $derived(guidelines.filter((g) => g.used_in_findings?.includes(findingId)));
  let proposedGuidelines = $derived(
    guidelines.filter((g) => g.evidence.some((e) => e.finding_id === findingId)),
  );

  async function load() {
    loadError = null;
    try {
      const [loaded, loopList, guidelineList, versionList] = await Promise.all([
        api.getFinding(findingId),
        api.listFixLoops(agentId),
        api.listGuidelines(agentId).catch(() => [] as Guideline[]),
        api.listAgentVersions(agentId).catch(() => [] as AgentVersion[]),
      ]);
      const mine = loopList.filter((l) => l.finding_id === findingId);
      const detailed = await Promise.all(mine.map((l) => api.getFixLoop(l.id)));
      finding = loaded;
      loops = detailed;
      guidelines = guidelineList;
      versions = versionList;
    } catch (e) {
      loadError = errorMessage(e, "The finding could not be loaded");
    } finally {
      loading = false;
    }
  }

  $effect(() => {
    void findingId;
    void $fixLoopRevision;
    void load();
  });

  function versionLabel(id: string | null | undefined): string {
    if (!id) return "—";
    const number = versionNumbers.get(id);
    return number !== undefined ? `v${number}` : id.slice(0, 8);
  }

  function resultHref(runId: string | null | undefined, resultId: string | null | undefined): string | null {
    if (!runId || !resultId) return null;
    return `#/agent/${agentId}/runs/${runId}/${resultId}`;
  }

  async function setStatus(status: PersonFindingStatus) {
    if (!finding) return;
    busy = true;
    try {
      finding = await api.setFindingStatus(finding.id, status);
      void refreshFindingCounts(agentId);
    } catch (e) {
      pushToast(errorMessage(e, "The status could not be changed"));
    } finally {
      busy = false;
    }
  }

  function retest() {
    confirmTitle = "Retest";
    confirmRequest = { finding_id: findingId };
  }

  function diagnoseAgain() {
    const resultId = finding ? liveEvidence(finding).find((e) => e.result_id)?.result_id : null;
    if (!resultId) {
      pushToast("This finding has no evidence left to diagnose again");
      return;
    }
    confirmTitle = "Diagnose again";
    confirmRequest = { diagnose: { result_id: resultId } };
  }

  function toggleSplit(id: string) {
    const next = new Set(splitSelection);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    splitSelection = next;
  }

  async function split() {
    if (splitSelection.size === 0) return;
    busy = true;
    try {
      const result = await api.splitFinding(findingId, [...splitSelection]);
      splitting = false;
      splitSelection = new Set();
      pushToast("Split into a new finding");
      selectFinding(result.finding.id);
    } catch (e) {
      pushToast(errorMessage(e, "The finding could not be split"));
    } finally {
      busy = false;
    }
  }

  async function cancelLoop(loop: FixLoop) {
    try {
      await api.cancelFixLoop(loop.id);
      await load();
    } catch (e) {
      pushToast(errorMessage(e, "The fix loop could not be cancelled"));
    }
  }

  async function saveFix(attempt: FixAttempt) {
    saving = attempt.id;
    try {
      const saved = await api.saveFixAttempt(attempt.id);
      const rest = { ...conflicts };
      delete rest[attempt.id];
      conflicts = rest;
      pushToast(
        saved.rebased
          ? "Fix saved onto the current version; retest to confirm it still holds"
          : "Fix saved as the agent's current version",
      );
      await Promise.all([refreshAgent(agentId).catch(() => undefined), loadAgents().catch(() => undefined)]);
      versionRevision.update((n) => n + 1);
      await load();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        const body = e.body as { skipped?: SkippedChange[] } | null;
        conflicts = { ...conflicts, [attempt.id]: body?.skipped ?? [] };
      } else {
        pushToast(errorMessage(e, "The fix could not be saved"));
      }
    } finally {
      saving = null;
    }
  }

  function divergenceText(divergence: Divergence | null): string {
    if (!divergence) return "No divergence";
    const parts: string[] = [];
    if (divergence.node_path) parts.push(`path from turn ${divergence.node_path.turn}`);
    if (divergence.text) parts.push(`text from turn ${divergence.text.turn}`);
    if (divergence.tool_call) parts.push(`tool call at turn ${divergence.tool_call.turn}`);
    return parts.length > 0 ? `Diverged: ${parts.join(", ")}` : "No divergence";
  }

  function passStatus(passed: boolean | null | undefined): string {
    if (passed === true) return "pass";
    if (passed === false) return "fail";
    return "unknown";
  }

  function score(value: number | null | undefined): string {
    return value === null || value === undefined ? "" : ` ${(value * 100).toFixed(0)}%`;
  }

  function metricLabel(metric: MetricOutcome): string {
    return metric.metric || metric.key;
  }

  function callName(call: CallOutcome): string {
    return call.test_name ?? resultNames.get(call.source_result_id) ?? call.source_result_id.slice(0, 8);
  }

  function replaceGuideline(updated: Guideline[]) {
    const byId = new Map(updated.map((g) => [g.id, g]));
    guidelines = guidelines.map((g) => byId.get(g.id) ?? g);
  }
</script>

<div class="finding-detail">
  <ViewToolbar>
    {#snippet leading()}
      <button class="toolbar-back" onclick={() => selectFinding(null)}>&larr; Findings</button>
    {/snippet}
  </ViewToolbar>

  {#if loading}
    <p class="state">Loading finding…</p>
  {:else if loadError || !finding}
    <div class="state error" role="alert">
      <p>{loadError ?? "Finding not found"}</p>
      <button class="btn-sm" onclick={load}>Try again</button>
    </div>
  {:else}
    {@const count = evidenceCount(finding)}
    <header class="detail-header">
      <div class="title-row">
        <StatusPill domain="finding" status={finding.status} />
        <span class="chip evidence-chip" class:muted-chip={count === 0}>Evidence: {count}</span>
      </div>
      <h2 class="root-cause">{finding.root_cause ?? "No root cause recorded"}</h2>
      <dl class="meta">
        <dt>Found</dt><dd>{formatDate(finding.created_at)}</dd>
        <dt>Diagnosed on</dt><dd>{versionLabel(finding.agent_version_id)}</dd>
        {#if finding.judge_model}<dt>Judge</dt><dd class="mono">{finding.judge_model}</dd>{/if}
        {#if finding.fixed_by_version_id}<dt>Fixed by</dt><dd>{versionLabel(finding.fixed_by_version_id)}</dd>{/if}
      </dl>
      <div class="actions">
        <button class="btn-sm" onclick={retest}><Icon icon={RefreshCw} /> Retest</button>
        <button class="btn-sm" onclick={diagnoseAgain}><Icon icon={Stethoscope} /> Diagnose again</button>
        <button class="btn-sm" onclick={() => finding && openFindingOnPlot(finding)}><Icon icon={Crosshair} /> Open on plot</button>
        {#if finding.status === "false_positive" || finding.status === "wont_fix"}
          <button class="btn-sm" disabled={busy} onclick={() => setStatus("open")}>Reopen</button>
        {:else if finding.status !== "not_reproduced"}
          <button class="btn-sm" disabled={busy} onclick={() => setStatus("false_positive")}>Mark false positive</button>
          <button class="btn-sm" disabled={busy} onclick={() => setStatus("wont_fix")}>Won't fix</button>
        {/if}
      </div>
    </header>

    {#if finding.status === "not_reproduced"}
      <section class="callout" data-testid="not-reproduced">
        <p>
          <strong>Not reproduced.</strong> Replaying the recorded user turns against the version this finding
          was diagnosed on passed every target metric, so there was nothing to fix. The judge may have been wrong
          about the original call, or the failure depends on something a replay can't repeat.
        </p>
        <div class="actions">
          <button class="btn-sm" disabled={busy} onclick={() => setStatus("false_positive")}>Mark false positive</button>
          <button class="btn-sm" disabled={busy} onclick={() => setStatus("wont_fix")}>Won't fix</button>
          <button class="btn-sm" disabled={busy} onclick={() => setStatus("open")}>Reopen</button>
        </div>
      </section>
    {/if}

    <section>
      <h3>Anchors</h3>
      {#if finding.anchors.length === 0}
        <p class="muted">No anchors.</p>
      {:else}
        <ul class="anchor-list">
          {#each finding.anchors as anchor (anchor.id)}
            {@const stale = anchor.resolution?.status === "stale"}
            <li class:stale>
              <span class="chip anchor-chip" class:stale>{anchorLabel(anchor)}</span>
              <span class="muted">{ANCHOR_KIND_LABELS[anchor.kind]}</span>
              {#if stale}
                <span class="stale-note">Stale: no longer in the current version</span>
              {:else if anchor.resolution && !anchor.resolution.editable}
                <span class="muted">diagnose only</span>
              {/if}
              {#if anchor.resolution?.text}
                <pre class="anchor-text">{anchor.resolution.text}</pre>
              {/if}
            </li>
          {/each}
        </ul>
      {/if}
    </section>

    <section>
      <div class="section-head">
        <h3>Evidence</h3>
        {#if finding.evidence.length > 1}
          {#if splitting}
            <button class="btn-sm btn-primary" disabled={busy || splitSelection.size === 0} onclick={split}>
              Split {splitSelection.size} into a new finding
            </button>
            <button class="btn-sm" onclick={() => { splitting = false; splitSelection = new Set(); }}>Cancel</button>
          {:else}
            <button class="btn-sm" onclick={() => (splitting = true)}>Split…</button>
          {/if}
        {/if}
      </div>
      {#if finding.evidence.length === 0}
        <p class="muted">No verified evidence. The root cause and anchors are kept without quotes.</p>
      {:else}
        <ul class="evidence-list">
          {#each finding.evidence as row (row.id)}
            {@const withdrawn = row.withdrawn_at !== null}
            {@const href = resultHref(row.run_id, row.result_id)}
            <li class:withdrawn>
              <div class="evidence-head">
                {#if splitting && !withdrawn}
                  <input
                    type="checkbox"
                    aria-label="Move to new finding"
                    checked={splitSelection.has(row.id)}
                    onchange={() => toggleSplit(row.id)}
                  />
                {/if}
                {#if href}
                  <a {href}>{row.test_name ?? row.result_id}</a>
                {:else}
                  <span>{row.test_name ?? "Deleted result"}</span>
                {/if}
                {#if row.source_kind}<span class="chip">{row.source_kind}</span>{/if}
                {#if row.metric_key}<span class="muted metric-key" title={row.metric_key}>{row.metric_key}</span>{/if}
                {#if withdrawn}<span class="muted">withdrawn {formatDate(row.withdrawn_at)}</span>{/if}
              </div>
              {#each row.quotes as quote, i (i)}
                <blockquote>
                  {#if quote.turn_index !== null && quote.turn_index !== undefined}
                    <span class="turn">turn {quote.turn_index}</span>
                  {/if}
                  {#if withdrawn}<s>{quote.quote}</s>{:else}{quote.quote}{/if}
                </blockquote>
              {/each}
            </li>
          {/each}
        </ul>
      {/if}
    </section>

    <section>
      <h3>Attempts</h3>
      {#if loops.length === 0}
        <p class="muted">No fix attempts yet. Retest to replay the evaluation set and try fixes.</p>
      {/if}
      {#each loops as loop (loop.id)}
        <article class="loop" data-loop-id={loop.id}>
          <header class="loop-head">
            <span class="loop-status" data-status={loop.status}>{loop.status}</span>
            {#if loop.verdict}<StatusPill domain="verdict" status={loop.verdict} />{/if}
            <span class="muted">
              {loop.evaluation_set.included_result_ids.length} calls · started {formatDate(loop.created_at)}
              {#if loop.stop_reason} · stopped: {loop.stop_reason.replace(/_/g, " ")}{/if}
            </span>
            {#if loop.baseline_run_id}
              <a href={`#/agent/${agentId}/runs/${loop.baseline_run_id}`}>Baseline run</a>
            {/if}
            {#if ACTIVE.has(loop.status)}
              <button class="btn-sm" disabled={loop.status === "cancelling"} onclick={() => cancelLoop(loop)}>
                {loop.status === "cancelling" ? "Cancelling…" : "Cancel"}
              </button>
            {/if}
          </header>
          {#if loop.cache_enabled === false}
            <p class="warning" role="note">
              <Icon icon={TriangleAlert} /> This loop ran with the LLM cache off, so every call was sampled again and
              verdicts are noisier.
            </p>
          {/if}
          {#if loop.error}
            <p class="error" role="alert">{loop.error}</p>
          {/if}
          {#if loop.usage}
            <p class="muted usage">
              Loop usage: {formatUsageTokens(loop.usage.total)}, {loop.usage.total.calls} LLM calls
              ({loop.usage.total.cached_calls} cached)
            </p>
          {/if}

          <ol class="timeline">
            {#each loop.attempts as attempt (attempt.id)}
              <li class="attempt" data-attempt-id={attempt.id}>
                <div class="attempt-head">
                  <strong>Iteration {attempt.iteration}</strong>
                  {#if attempt.verdict}<StatusPill domain="verdict" status={attempt.verdict} />{/if}
                  <span class="muted">
                    {versionLabel(attempt.base_version_id)} → candidate {versionLabel(attempt.candidate_version_id)}
                    {#if attempt.tolerance !== null} · tolerance {formatTolerance(attempt.tolerance)}{/if}
                  </span>
                  {#if attempt.usage}
                    <span class="muted usage">
                      {formatUsageTokens(attempt.usage.total)} · {attempt.usage.total.calls} calls
                      {#if attempt.usage.total.cached_calls > 0}({attempt.usage.total.cached_calls} cached){/if}
                    </span>
                  {/if}
                  {#if attempt.run_id}
                    <a href={`#/agent/${agentId}/runs/${attempt.run_id}`}>Patched run</a>
                  {/if}
                </div>
                {#if attempt.summary}<p class="summary">{attempt.summary}</p>{/if}

                {#if attempt.changes_applied.length > 0}
                  <h4>Changes applied</h4>
                  <ul class="changes">
                    {#each attempt.changes_applied as applied, i (i)}
                      <li>
                        <span class="chip anchor-chip">{anchorLabel(applied.change.anchor)}</span>
                        {#if applied.normalised}<span class="muted">matched after normalising whitespace</span>{/if}
                        <div class="change-diff">
                          <del>{applied.change.original_text}</del>
                          <ins>{applied.change.proposed_text}</ins>
                        </div>
                      </li>
                    {/each}
                  </ul>
                {/if}
                {#if attempt.changes_skipped.length > 0}
                  <h4>Changes skipped</h4>
                  <ul class="changes skipped">
                    {#each attempt.changes_skipped as skipped, i (i)}
                      <li>
                        <span class="chip anchor-chip">{anchorLabel(skipped.change.anchor)}</span>
                        <span class="skip-reason">{skipped.reason.replace(/_/g, " ")}{skipped.detail ? `: ${skipped.detail}` : ""}</span>
                        <div class="change-diff"><del>{skipped.change.original_text}</del></div>
                      </li>
                    {/each}
                  </ul>
                {/if}

                {#if attempt.outcomes.length > 0}
                  <h4>Calls</h4>
                  <table class="calls">
                    <thead>
                      <tr><th>Call</th><th>Metric</th><th>Baseline</th><th>Patched</th><th>Outcome</th><th>Divergence</th></tr>
                    </thead>
                    <tbody>
                      {#each attempt.outcomes as call (call.source_result_id)}
                        {@const baselineHref = resultHref(loop.baseline_run_id, call.baseline_result_id)}
                        {@const patchedHref = resultHref(attempt.run_id, call.patched_result_id)}
                        {#each (call.metrics.length > 0 ? call.metrics : [null]) as metric, i (i)}
                          <tr class:target={call.target}>
                            {#if i === 0}
                              <td rowspan={Math.max(1, call.metrics.length)}>
                                <span class="call-name">{callName(call)}</span>
                                {#if call.target}<span class="chip">target</span>{/if}
                                <span class="call-links">
                                  {#if baselineHref}<a href={baselineHref}>baseline</a>{/if}
                                  {#if patchedHref}<a href={patchedHref}>patched</a>{/if}
                                </span>
                                {#if call.error}<span class="error">{call.error}{call.retried ? " (after a retry)" : ""}</span>{/if}
                              </td>
                            {/if}
                            {#if metric}
                              <td class="metric-name" title={metric.key}>{metricLabel(metric)}</td>
                              <td><StatusPill domain="result" status={passStatus(metric.baseline_passed)} label={`${passStatus(metric.baseline_passed)}${score(metric.baseline_score)}`} /></td>
                              <td><StatusPill domain="result" status={passStatus(metric.new_passed)} label={`${passStatus(metric.new_passed)}${score(metric.new_score)}`} /></td>
                              <td>
                                <StatusPill domain="outcome" status={metric.outcome} />
                                {#if metric.diverged && metric.outcome === "regressed"}
                                  <span class="muted" title="The call took a different path before the judged turn, so this regression doesn't decide the verdict">not decisive</span>
                                {/if}
                              </td>
                            {:else}
                              <td colspan="4" class="muted">{call.patched_status ?? "No re-judgeable metrics"}</td>
                            {/if}
                            {#if i === 0}
                              <td rowspan={Math.max(1, call.metrics.length)} class="divergence">{divergenceText(call.divergence)}</td>
                            {/if}
                          </tr>
                        {/each}
                      {/each}
                    </tbody>
                  </table>
                {/if}

                {#if attempt.saved_version_id}
                  <p class="saved">
                    Saved as {versionLabel(attempt.saved_version_id)}
                    {#if attempt.needs_recheck}<span class="warning"> · applied onto a newer version; retest to confirm</span>{/if}
                  </p>
                {:else if attempt.verdict === "fixed"}
                  <div class="save-row">
                    <button class="btn-primary btn-sm" disabled={saving !== null} onclick={() => saveFix(attempt)}>
                      <Icon icon={Save} /> {saving === attempt.id ? "Saving…" : "Save fix"}
                    </button>
                  </div>
                {/if}
                {#if conflicts[attempt.id]}
                  <div class="conflict" role="alert">
                    <p><strong>The agent changed since this attempt.</strong> These changes no longer apply:</p>
                    <ul>
                      {#each conflicts[attempt.id] as skipped, i (i)}
                        <li>
                          <span class="chip anchor-chip">{anchorLabel(skipped.change.anchor)}</span>
                          {skipped.reason.replace(/_/g, " ")}{skipped.detail ? `: ${skipped.detail}` : ""}
                          <div class="change-diff"><del>{skipped.change.original_text}</del></div>
                        </li>
                      {/each}
                    </ul>
                    <button class="btn-sm" onclick={retest}>Retest on current version</button>
                  </div>
                {/if}
              </li>
            {:else}
              <li class="muted">{ACTIVE.has(loop.status) ? "Replaying the baseline…" : "No attempts were made."}</li>
            {/each}
          </ol>
        </article>
      {/each}
    </section>

    <section>
      <h3>Guidelines</h3>
      {#if usedGuidelines.length === 0 && proposedGuidelines.length === 0}
        <p class="muted">No guidelines were used for or proposed from this finding.</p>
      {/if}
      {#if usedGuidelines.length > 0}
        <h4>Used</h4>
        <ul class="guidelines">
          {#each usedGuidelines as guideline (guideline.id)}
            <GuidelineItem {agentId} {guideline} onchange={replaceGuideline} />
          {/each}
        </ul>
      {/if}
      {#if proposedGuidelines.length > 0}
        <h4>Proposed from this finding</h4>
        <ul class="guidelines">
          {#each proposedGuidelines as guideline (guideline.id)}
            <GuidelineItem {agentId} {guideline} onchange={replaceGuideline} />
          {/each}
        </ul>
      {/if}
    </section>
  {/if}

  <FixLoopConfirm
    {agentId}
    request={confirmRequest}
    title={confirmTitle}
    onclose={() => (confirmRequest = null)}
    onstarted={(loop) => {
      if (loop.finding_id !== findingId) selectFinding(loop.finding_id);
      else void load();
    }}
  />
</div>

<style>
  .finding-detail {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
    font-size: var(--text-sm);
  }

  .finding-detail > :global(.view-toolbar) {
    margin-bottom: calc(var(--space-3) - var(--space-4));
  }


  .state {
    color: var(--text-secondary);
  }

  .state.error,
  .error {
    color: var(--danger-text);
  }

  .detail-header {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }

  .title-row,
  .actions,
  .section-head,
  .loop-head,
  .attempt-head,
  .evidence-head {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
  }

  .actions .btn-sm,
  .save-row .btn-sm {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
  }

  .root-cause {
    margin: 0;
    font-size: 1rem;
    font-weight: 600;
    white-space: pre-wrap;
  }

  .meta {
    display: grid;
    grid-template-columns: max-content 1fr;
    gap: var(--space-1) var(--space-3);
    margin: 0;
  }

  .meta dt {
    color: var(--text-secondary);
  }

  .meta dd {
    margin: 0;
  }

  h3 {
    margin: 0 0 var(--space-2);
    font-size: var(--text-sm);
  }

  h4 {
    margin: var(--space-2) 0 var(--space-1);
    font-size: var(--text-xs);
    color: var(--text-secondary);
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }

  .muted {
    color: var(--text-secondary);
  }

  .mono,
  .anchor-chip,
  .metric-key {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }

  .chip {
    display: inline-block;
    padding: 0.05rem 0.45rem;
    border-radius: 9999px;
    border: 1px solid var(--border-color);
    background: var(--bg-tertiary);
    font-size: var(--text-xs);
  }

  .chip.stale {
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

  .callout {
    padding: var(--space-3);
    border: 1px solid var(--status-not-reproduced);
    border-radius: var(--radius-md);
    background: color-mix(in srgb, var(--status-not-reproduced) 10%, transparent);
  }

  .callout p {
    margin: 0 0 var(--space-2);
  }

  ul {
    list-style: none;
    margin: 0;
    padding: 0;
  }

  .anchor-list li,
  .evidence-list li {
    padding: var(--space-2) 0;
    border-bottom: 1px solid var(--border-color);
  }

  .stale-note {
    color: var(--text-muted);
    font-style: italic;
  }

  .anchor-text {
    margin: var(--space-1) 0 0;
    padding: var(--space-2);
    background: var(--bg-secondary);
    border-radius: var(--radius-sm);
    white-space: pre-wrap;
    font-size: var(--text-xs);
    max-height: 160px;
    overflow-y: auto;
  }

  .metric-key {
    font-size: var(--text-xs);
    max-width: 280px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  blockquote {
    margin: var(--space-1) 0 0 var(--space-3);
    padding-left: var(--space-2);
    border-left: 3px solid var(--border-color);
    white-space: pre-wrap;
  }

  .withdrawn blockquote {
    color: var(--text-muted);
  }

  .turn {
    font-size: var(--text-xs);
    color: var(--text-secondary);
    margin-right: var(--space-1);
  }

  .loop {
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    padding: var(--space-3);
    margin-bottom: var(--space-3);
  }

  .loop-status {
    font-size: var(--text-xs);
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--text-secondary);
  }

  .warning {
    color: var(--color-error);
    display: flex;
    align-items: center;
    gap: var(--space-1);
  }

  .usage {
    font-size: var(--text-xs);
  }

  .timeline {
    list-style: none;
    margin: var(--space-2) 0 0;
    padding: 0 0 0 var(--space-3);
    border-left: 2px solid var(--border-color);
  }

  .attempt {
    padding: var(--space-2) 0 var(--space-3) var(--space-2);
  }

  .summary {
    margin: var(--space-1) 0;
  }

  .changes li {
    padding: var(--space-1) 0;
  }

  .change-diff {
    display: flex;
    flex-direction: column;
    gap: 2px;
    margin-top: var(--space-1);
    font-size: var(--text-xs);
    white-space: pre-wrap;
  }

  .change-diff del {
    color: var(--color-fail);
  }

  .change-diff ins {
    color: var(--color-pass);
    text-decoration: none;
  }

  .skip-reason {
    color: var(--color-error);
  }

  .calls {
    width: 100%;
    border-collapse: collapse;
    font-size: var(--text-xs);
  }

  .calls th,
  .calls td {
    text-align: left;
    padding: var(--space-1) var(--space-2);
    border-bottom: 1px solid var(--border-color);
    vertical-align: top;
  }

  .calls tr.target td:first-child {
    border-left: 2px solid var(--accent-blue);
  }

  .call-name {
    display: block;
    font-weight: 600;
  }

  .call-links {
    display: flex;
    gap: var(--space-2);
  }

  .metric-name {
    max-width: 260px;
  }

  .divergence {
    color: var(--text-secondary);
  }

  .saved {
    color: var(--color-pass);
  }

  .conflict {
    margin-top: var(--space-2);
    padding: var(--space-3);
    border: 1px solid var(--danger-border);
    border-radius: var(--radius-md);
  }

  .conflict p {
    margin: 0 0 var(--space-2);
  }

  a {
    color: var(--accent-blue);
  }

  @media (max-width: 640px) {
    .calls thead {
      display: none;
    }

    .calls,
    .calls tbody,
    .calls tr,
    .calls td {
      display: block;
      width: 100%;
    }
  }
</style>
