<script lang="ts">
  import { statusColor, statusToken } from "../lib/status";
  import type { StatusDomain } from "../lib/status";
  import Icon from "./Icon.svelte";

  interface Props {
    domain: StatusDomain;
    status: string;
    label?: string;
  }

  let { domain, status, label }: Props = $props();

  let token = $derived(statusToken(domain, status));
</script>

<span
  class="status-pill"
  data-status={status}
  data-token={token.token}
  style="--pill-color: {statusColor(token.token)}"
>
  <span class="dot" aria-hidden="true"></span>
  <Icon icon={token.icon} />
  <span class="label">{label ?? token.label}</span>
</span>

<style>
  .status-pill {
    display: inline-flex;
    align-items: center;
    gap: var(--space-1);
    padding: 0.1rem 0.5rem 0.1rem 0.4rem;
    border-radius: 9999px;
    border: 1px solid color-mix(in srgb, var(--pill-color) 45%, transparent);
    background: color-mix(in srgb, var(--pill-color) 14%, transparent);
    color: var(--text-primary);
    font-size: var(--text-xs);
    line-height: 1.4;
    white-space: nowrap;
  }

  .status-pill :global(.icon) {
    color: var(--pill-color);
  }

  .dot {
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: var(--pill-color);
    flex-shrink: 0;
  }

  .status-pill[data-status="running"] :global(.icon) {
    animation: pill-spin 1.2s linear infinite;
  }

  @keyframes pill-spin {
    to {
      transform: rotate(360deg);
    }
  }
</style>
