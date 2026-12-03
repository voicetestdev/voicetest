<script lang="ts">
  import { api } from "../lib/api";
  import { errorMessage } from "../lib/errors";
  import { pushToast, SUCCESS_DISMISS_MS } from "../lib/toast";
  import { formatDate } from "../lib/findings";
  import type { Guideline, GuidelineStatus, ImprovementSkill } from "../lib/types";
  import Download from "@lucide/svelte/icons/download";
  import Icon from "./Icon.svelte";
  import GuidelineItem from "./GuidelineItem.svelte";

  interface Props {
    agentId: string;
  }

  let { agentId }: Props = $props();

  const STATUS_ORDER: GuidelineStatus[] = ["proposed", "active", "retired"];

  let skill = $state<ImprovementSkill | null>(null);
  let guidelines = $state<Guideline[]>([]);
  let loading = $state(true);
  let loadError = $state<string | null>(null);
  let selectedFile = $state<string | null>(null);
  let notes = $state("");
  let savingNotes = $state(false);
  let statusFilter = $state<GuidelineStatus | "">("");

  let files = $derived(skill ? Object.keys(skill.files).sort((a, b) => (a === "SKILL.md" ? -1 : b === "SKILL.md" ? 1 : a.localeCompare(b))) : []);
  let shownFile = $derived(selectedFile && skill?.files[selectedFile] !== undefined ? selectedFile : files[0] ?? null);
  let notesChanged = $derived(skill !== null && notes !== skill.notes);
  let shownGuidelines = $derived(
    guidelines
      .filter((g) => !statusFilter || g.status === statusFilter)
      .sort((a, b) => STATUS_ORDER.indexOf(a.status) - STATUS_ORDER.indexOf(b.status)),
  );

  async function load() {
    loadError = null;
    try {
      const [loadedSkill, loadedGuidelines] = await Promise.all([
        api.getSkill(agentId),
        api.listGuidelines(agentId),
      ]);
      skill = loadedSkill;
      notes = loadedSkill.notes;
      guidelines = loadedGuidelines;
    } catch (e) {
      loadError = errorMessage(e, "The improvement skill could not be loaded");
    } finally {
      loading = false;
    }
  }

  $effect(() => {
    void agentId;
    void load();
  });

  async function saveNotes() {
    savingNotes = true;
    try {
      skill = await api.setSkillNotes(agentId, notes);
      notes = skill.notes;
      pushToast("Notes saved", SUCCESS_DISMISS_MS);
    } catch (e) {
      pushToast(errorMessage(e, "The notes could not be saved"));
    } finally {
      savingNotes = false;
    }
  }

  async function replaceGuidelines(updated: Guideline[]) {
    const byId = new Map(updated.map((g) => [g.id, g]));
    guidelines = guidelines.map((g) => byId.get(g.id) ?? g);
    try {
      skill = await api.getSkill(agentId);
    } catch {
      return;
    }
  }
</script>

<div class="skill-panel">
  {#if loading}
    <p class="state">Loading the improvement skill…</p>
  {:else if loadError || !skill}
    <div class="state error" role="alert">
      <p>{loadError ?? "No skill"}</p>
      <button class="btn-sm" onclick={load}>Try again</button>
    </div>
  {:else}
    <header class="skill-head">
      <div>
        <h3 class="mono">{skill.name}</h3>
        <p class="muted">
          Revision {skill.revision.number} · {formatDate(skill.revision.created_at)}. Guides voicetest's own diagnosis
          and fixes for this agent; never given to the agent itself.
        </p>
      </div>
      <a class="btn-sm export" href={api.skillExportUrl(agentId)} download>
        <Icon icon={Download} /> Export zip
      </a>
    </header>

    <section class="files">
      <div class="file-tabs" role="tablist" aria-label="Skill files">
        {#each files as file (file)}
          <button
            role="tab"
            aria-selected={shownFile === file}
            class:active={shownFile === file}
            onclick={() => (selectedFile = file)}
          >{file}</button>
        {/each}
      </div>
      {#if shownFile}
        <pre class="file-content" data-testid="skill-file">{skill.files[shownFile]}</pre>
      {/if}
    </section>

    <section>
      <h3>Notes</h3>
      <p class="muted">Written by people, kept verbatim in <span class="mono">references/notes.md</span>.</p>
      <textarea class="notes" rows="5" bind:value={notes} aria-label="Skill notes"></textarea>
      <div class="buttons">
        <button class="btn-sm btn-primary" disabled={!notesChanged || savingNotes} onclick={saveNotes}>
          {savingNotes ? "Saving…" : "Save notes"}
        </button>
        {#if notesChanged}
          <button class="btn-sm" onclick={() => skill && (notes = skill.notes)}>Discard</button>
        {/if}
      </div>
    </section>

    <section>
      <div class="guidelines-head">
        <h3>Guidelines</h3>
        <select aria-label="Guideline status" bind:value={statusFilter}>
          <option value="">All</option>
          {#each STATUS_ORDER as status (status)}
            <option value={status}>{status}</option>
          {/each}
        </select>
      </div>
      {#if shownGuidelines.length === 0}
        <p class="muted">
          No guidelines yet. They're proposed from findings once they're closed, and become part of the skill when
          accepted.
        </p>
      {:else}
        <ul class="guideline-list">
          {#each shownGuidelines as guideline (guideline.id)}
            <GuidelineItem {agentId} {guideline} onchange={replaceGuidelines} />
          {/each}
        </ul>
      {/if}
    </section>
  {/if}
</div>

<style>
  .skill-panel {
    display: flex;
    flex-direction: column;
    gap: var(--space-4);
    font-size: var(--text-sm);
  }

  .state {
    color: var(--text-secondary);
  }

  .state.error {
    color: var(--danger-text);
  }

  .skill-head,
  .guidelines-head,
  .buttons {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-2);
  }

  .buttons {
    justify-content: flex-start;
    margin-top: var(--space-2);
  }

  h3 {
    margin: 0 0 var(--space-1);
    font-size: var(--text-sm);
  }

  .muted {
    color: var(--text-secondary);
    margin: 0;
  }

  .mono {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }

  .export {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
    color: var(--text-primary);
    text-decoration: none;
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
  }

  .file-tabs {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-1);
    margin-bottom: var(--space-2);
  }

  .file-tabs button {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: var(--text-xs);
    padding: var(--space-1) var(--space-2);
  }

  .file-tabs button.active {
    border-color: var(--accent-blue);
    color: var(--text-primary);
  }

  .file-content {
    margin: 0;
    padding: var(--space-3);
    background: var(--bg-secondary);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    white-space: pre-wrap;
    font-size: var(--text-xs);
    max-height: 420px;
    overflow-y: auto;
  }

  .notes {
    width: 100%;
    box-sizing: border-box;
    margin-top: var(--space-2);
    font: inherit;
    background: var(--bg-input);
    color: var(--text-primary);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-sm);
    padding: var(--space-2);
  }

  .guideline-list {
    list-style: none;
    margin: 0;
    padding: 0;
  }
</style>
