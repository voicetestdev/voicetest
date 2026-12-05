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
  import MessageCircle from "@lucide/svelte/icons/message-circle";
  import MessageSquare from "@lucide/svelte/icons/message-square";
  import PhoneForwarded from "@lucide/svelte/icons/phone-forwarded";
  import Split from "@lucide/svelte/icons/split";
  import SquareFunction from "@lucide/svelte/icons/square-function";
  import Undo2 from "@lucide/svelte/icons/undo-2";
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

  function toggle(layer: OverlayLayer) {
    overlays = { ...overlays, [layer]: !overlays[layer] };
  }
</script>

<div class="plot-legend">
  <ul class="legend-group" aria-label="Node types">
    {#each NODE_TYPES as entry (entry.token)}
      <li style="--swatch: var(--plot-{entry.token})">
        <span class="swatch node-swatch" aria-hidden="true"></span>
        <Icon icon={entry.icon} />
        {entry.label}
      </li>
    {/each}
  </ul>
  <ul class="legend-group" aria-label="Edge kinds">
    {#each EDGE_KINDS as entry (entry.token)}
      <li style="--swatch: var(--plot-{entry.token})">
        <span class="swatch edge-swatch" class:dashed={entry.dashed} aria-hidden="true"></span>
        <Icon icon={entry.icon} />
        {entry.label}
      </li>
    {/each}
  </ul>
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
  {#each notes as note}
    <p class="legend-note">{note}</p>
  {/each}
</div>

<style>
  .plot-legend {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    margin-bottom: var(--space-3);
    font-size: var(--text-xs);
    color: var(--text-secondary);
  }

  .legend-group {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2) var(--space-3);
    list-style: none;
    margin: 0;
    padding: 0;
  }

  .legend-group li {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
  }

  .legend-group li :global(.icon) {
    color: var(--swatch);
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

  .legend-note {
    margin: 0;
    color: var(--text-muted);
  }
</style>
