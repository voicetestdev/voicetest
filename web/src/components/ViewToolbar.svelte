<script lang="ts">
  import type { Snippet } from "svelte";

  interface Props {
    leading?: Snippet;
    actions?: Snippet;
    sticky?: boolean;
  }

  let { leading, actions, sticky = false }: Props = $props();
</script>

<div class="view-toolbar" class:sticky>
  <div class="leading">
    {#if leading}{@render leading()}{/if}
  </div>
  {#if actions}
    <div class="actions">{@render actions()}</div>
  {/if}
</div>

<style>
  .view-toolbar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-3) var(--space-4);
    min-height: var(--toolbar-height);
    margin-bottom: var(--space-3);
    flex-shrink: 0;
  }

  .view-toolbar.sticky {
    position: sticky;
    top: 0;
    z-index: 20;
    background: var(--bg-primary);
  }

  .leading,
  .actions {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    min-width: 0;
  }

  .leading {
    flex: 1 1 auto;
  }

  .actions {
    flex: 0 0 auto;
  }

  .view-toolbar :global(.toolbar-group) {
    display: flex;
    align-items: center;
    gap: var(--space-2);
  }

  .view-toolbar :global(.toolbar-divider) {
    align-self: stretch;
    flex-shrink: 0;
    width: 1px;
    margin: 0.35rem var(--space-2);
    background: var(--border-color);
  }

  .view-toolbar :global(.toolbar-text) {
    color: var(--text-secondary);
    font-size: var(--text-sm);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .view-toolbar :global(.toolbar-title) {
    color: var(--text-primary);
    font-size: var(--text-sm);
    font-weight: 600;
  }

  .view-toolbar :global(.toolbar-back) {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
    padding: var(--space-1) var(--space-2);
    background: none;
    border: none;
    color: var(--text-secondary);
    font-size: var(--text-sm);
    border-radius: var(--radius-sm);
  }

  .view-toolbar :global(.toolbar-back:hover) {
    color: var(--text-primary);
    background: var(--bg-tertiary);
  }

  .view-toolbar :global(.toolbar-toggle) {
    display: inline-flex;
    align-items: center;
    gap: var(--space-2);
    color: var(--text-secondary);
    font-size: var(--text-sm);
    cursor: pointer;
    white-space: nowrap;
  }

  @media (max-width: 768px) {
    .view-toolbar,
    .actions {
      flex-wrap: wrap;
    }

    .actions {
      flex: 1 1 auto;
    }

    .view-toolbar :global(.toolbar-divider) {
      display: none;
    }

    .view-toolbar :global(.toolbar-group) {
      flex-wrap: wrap;
    }
  }
</style>
