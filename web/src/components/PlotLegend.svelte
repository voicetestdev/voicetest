<script lang="ts">
  import type { Component } from "svelte";
  import type { LucideProps } from "@lucide/svelte";
  import ArrowRight from "@lucide/svelte/icons/arrow-right";
  import Braces from "@lucide/svelte/icons/braces";
  import Bug from "@lucide/svelte/icons/bug";
  import CircleStop from "@lucide/svelte/icons/circle-stop";
  import Equal from "@lucide/svelte/icons/equal";
  import Footprints from "@lucide/svelte/icons/footprints";
  import GitCompare from "@lucide/svelte/icons/git-compare";
  import Globe from "@lucide/svelte/icons/globe";
  import Info from "@lucide/svelte/icons/info";
  import MessageCircle from "@lucide/svelte/icons/message-circle";
  import MessageSquare from "@lucide/svelte/icons/message-square";
  import PhoneForwarded from "@lucide/svelte/icons/phone-forwarded";
  import Split from "@lucide/svelte/icons/split";
  import SquareFunction from "@lucide/svelte/icons/square-function";
  import Undo2 from "@lucide/svelte/icons/undo-2";
  import X from "@lucide/svelte/icons/x";
  import type { AgentVersion } from "../lib/types";
  import type { OverlayLayer } from "../lib/plot-overlay";
  import Icon from "./Icon.svelte";

  interface LegendEntry {
    label: string;
    token: string;
    icon: Component<LucideProps>;
    dashed?: boolean;
  }

  interface Props {
    overlays: Record<OverlayLayer, boolean>;
    versions: AgentVersion[];
    diffFrom: string | null;
    diffTo: string | null;
    notes?: string[];
  }

  let {
    overlays = $bindable(),
    versions,
    diffFrom = $bindable(),
    diffTo = $bindable(),
    notes = [],
  }: Props = $props();

  const NODE_TYPES: LegendEntry[] = [
    { label: "Conversation", token: "conversation", icon: MessageSquare },
    { label: "Logic", token: "logic", icon: Split },
    { label: "Extract", token: "extract", icon: Braces },
    { label: "Function", token: "function", icon: SquareFunction },
    { label: "End", token: "end", icon: CircleStop },
    { label: "Transfer", token: "transfer", icon: PhoneForwarded },
    { label: "Global", token: "global", icon: Globe },
  ];

  const EDGE_KINDS: LegendEntry[] = [
    { label: "Prompt", token: "edge-prompt", icon: MessageCircle },
    { label: "Equation", token: "edge-equation", icon: Equal },
    { label: "Always", token: "edge-always", icon: ArrowRight },
    { label: "Go back", token: "edge-go-back", icon: Undo2, dashed: true },
  ];

  const TOGGLES: { layer: OverlayLayer; label: string; icon: Component<LucideProps> }[] = [
    { layer: "coverage", label: "Coverage", icon: Footprints },
    { layer: "findings", label: "Findings", icon: Bug },
    { layer: "diff", label: "Diff", icon: GitCompare },
  ];

  function versionLabel(version: AgentVersion): string {
    const candidate = version.kind === "candidate" ? " (candidate)" : "";
    return `v${version.number} · ${version.origin}${candidate}`;
  }

  let keyOpen = $state(false);
  let keyElement: HTMLDivElement | undefined = $state();
  let dismissedNotes = $state("");
  let notesKey = $derived(notes.join("\n"));

  function closeKeyOnOutside(e: PointerEvent) {
    if (keyOpen && keyElement && !keyElement.contains(e.target as Node)) keyOpen = false;
  }

  function toggle(layer: OverlayLayer) {
    overlays = { ...overlays, [layer]: !overlays[layer] };
  }
</script>

<svelte:window onpointerdown={closeKeyOnOutside} onkeydown={(e) => e.key === "Escape" && (keyOpen = false)} />

<div class="plot-legend">
  <div class="legend-bar">
    <div class="legend-key" class:open={keyOpen} bind:this={keyElement}>
      <button
        class="btn-sm legend-trigger"
        aria-expanded={keyOpen}
        aria-controls="plot-legend-key"
        onclick={() => (keyOpen = !keyOpen)}
      >
        <Icon icon={Info} />
        Legend
      </button>
      <div id="plot-legend-key" class="legend-popover" role="dialog" aria-label="Legend">
        <section>
          <h4>Nodes</h4>
          <ul class="legend-grid" aria-label="Node types">
            {#each NODE_TYPES as entry (entry.token)}
              <li style="--swatch: var(--plot-{entry.token})">
                <span class="swatch node-swatch" aria-hidden="true"></span>
                <Icon icon={entry.icon} />
                <span>{entry.label}</span>
              </li>
            {/each}
          </ul>
        </section>
        <section>
          <h4>Edges</h4>
          <ul class="legend-grid" aria-label="Edge kinds">
            {#each EDGE_KINDS as entry (entry.token)}
              <li style="--swatch: var(--plot-{entry.token})">
                <span class="swatch edge-swatch" class:dashed={entry.dashed} aria-hidden="true"></span>
                <Icon icon={entry.icon} />
                <span>{entry.label}</span>
              </li>
            {/each}
          </ul>
        </section>
      </div>
    </div>
  <div class="legend-group overlay-toggles" role="group" aria-label="Overlays">
    {#each TOGGLES as item (item.layer)}
      <button
        class="btn-sm overlay-toggle"
        class:on={overlays[item.layer]}
        aria-pressed={overlays[item.layer]}
        onclick={() => toggle(item.layer)}
      >
        <Icon icon={item.icon} />
        {item.label}
      </button>
    {/each}
    {#if overlays.diff}
      <label class="diff-select">
        <span>From</span>
        <select bind:value={diffFrom} aria-label="Diff from version">
          {#each versions as version (version.id)}
            <option value={version.id}>{versionLabel(version)}</option>
          {/each}
        </select>
      </label>
      <label class="diff-select">
        <span>To</span>
        <select bind:value={diffTo} aria-label="Diff to version">
          {#each versions as version (version.id)}
            <option value={version.id}>{versionLabel(version)}</option>
          {/each}
        </select>
      </label>
    {/if}
  </div>
  </div>
  {#if notes.length > 0 && dismissedNotes !== notesKey}
    <div class="legend-notes" role="status">
      <div>
        {#each notes as note}
          <p class="legend-note">{note}</p>
        {/each}
      </div>
      <button class="notes-close" aria-label="Dismiss" onclick={() => (dismissedNotes = notesKey)}>
        <Icon icon={X} />
      </button>
    </div>
  {/if}
</div>

<style>
  .plot-legend {
    position: relative;
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    margin-bottom: var(--space-3);
    font-size: var(--text-xs);
    color: var(--text-secondary);
  }

  .legend-bar {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    flex-wrap: wrap;
  }

  .legend-group {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
  }

  .legend-key {
    position: relative;
  }

  .legend-trigger {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
  }

  .legend-popover {
    position: absolute;
    top: calc(100% + var(--space-1));
    left: 0;
    z-index: 20;
    display: grid;
    grid-template-columns: repeat(2, max-content);
    gap: var(--space-4);
    padding: var(--space-3);
    background: var(--bg-secondary);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    box-shadow: 0 6px 20px rgb(0 0 0 / 25%);
    visibility: hidden;
    opacity: 0;
    transition: opacity 0.1s ease;
  }

  .legend-key.open .legend-popover {
    visibility: visible;
    opacity: 1;
  }

  .legend-popover h4 {
    margin: 0 0 var(--space-2);
    font-size: var(--text-xs);
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--text-muted);
  }

  .legend-grid {
    display: grid;
    grid-template-columns: 16px 16px auto;
    align-items: center;
    gap: var(--space-2);
    list-style: none;
    margin: 0;
    padding: 0;
  }

  .legend-grid li {
    display: contents;
  }

  .legend-grid li :global(.icon) {
    color: var(--swatch);
  }

  .legend-grid li span:last-child {
    color: var(--text-primary);
  }

  .swatch {
    display: inline-block;
    flex-shrink: 0;
  }

  .node-swatch {
    width: 10px;
    height: 10px;
    border-radius: 2px;
    border: 2px solid var(--swatch);
  }

  .edge-swatch {
    width: 16px;
    border-top: 2px solid var(--swatch);
  }

  .edge-swatch.dashed {
    border-top-style: dashed;
  }

  .overlay-toggle {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
  }

  .overlay-toggle.on {
    border-color: var(--accent-blue);
    color: var(--text-primary);
    background: color-mix(in srgb, var(--accent-blue) 18%, transparent);
  }

  .diff-select {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
  }

  .diff-select select {
    padding: 0.1rem 0.35rem;
    font-size: var(--text-xs);
  }

  .legend-notes {
    position: absolute;
    top: calc(100% + var(--space-2));
    right: var(--space-2);
    z-index: 10;
    display: flex;
    align-items: flex-start;
    gap: var(--space-2);
    max-width: min(28rem, calc(100% - var(--space-4)));
    padding: var(--space-2) var(--space-2) var(--space-2) var(--space-3);
    background: var(--bg-secondary);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    box-shadow: 0 6px 20px rgb(0 0 0 / 20%);
  }

  .legend-notes > div {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
  }

  .notes-close {
    display: inline-flex;
    padding: 2px;
    border: none;
    background: transparent;
    color: var(--text-muted);
  }

  .legend-note {
    margin: 0;
    color: var(--text-muted);
  }
</style>
