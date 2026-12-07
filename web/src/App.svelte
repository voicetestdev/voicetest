<script lang="ts">
  import { onMount } from "svelte";
  import {
    currentView,
    initStores,
    agents,
    currentAgentId,
    selectAgent,
    testCaseRecords,
    runTotal,
    currentRunId,
    clearCurrentRun,
    historySelection,
    selectedFindingId,
    findingCounts,
    startAgentsFeed,
  } from "./lib/stores";
  import type { NavView } from "./lib/stores";
  import AgentView from "./components/AgentView.svelte";
  import TestsView from "./components/TestsView.svelte";
  import MetricsView from "./components/MetricsView.svelte";
  import RunsList from "./components/RunsList.svelte";
  import RunsView from "./components/RunsView.svelte";
  import SettingsView from "./components/SettingsView.svelte";
  import ImportView from "./components/ImportView.svelte";
  import OptimizeView from "./components/OptimizeView.svelte";
  import FindingsView from "./components/FindingsView.svelte";
  import HistoryView from "./components/HistoryView.svelte";
  import AgentChips from "./components/AgentChips.svelte";
  import Icon from "./components/Icon.svelte";
  import Bot from "@lucide/svelte/icons/bot";
  import Bug from "@lucide/svelte/icons/bug";
  import Download from "@lucide/svelte/icons/download";
  import FlaskConical from "@lucide/svelte/icons/flask-conical";
  import Gauge from "@lucide/svelte/icons/gauge";
  import Play from "@lucide/svelte/icons/play";
  import Settings from "@lucide/svelte/icons/settings";
  import Sparkles from "@lucide/svelte/icons/sparkles";
  import Workflow from "@lucide/svelte/icons/workflow";
  import Toasts from "./components/Toasts.svelte";
  import { pushToast } from "./lib/toast";
  import { errorMessage, rejectionMessage } from "./lib/errors";

  let initialized = $state(false);
  let error = $state<string | null>(null);
  let mobileNavOpen = $state(false);
  let theme = $state<"light" | "dark">("dark");

  // Use $derived to create reactive values from stores
  // This ensures Svelte 5 properly tracks store changes
  let view = $derived($currentView);
  let agentList = $derived($agents);
  let agentId = $derived($currentAgentId);
  let testRecords = $derived($testCaseRecords);

  function initTheme() {
    const stored = localStorage.getItem("theme");
    if (stored === "light" || stored === "dark") {
      theme = stored;
    } else if (window.matchMedia("(prefers-color-scheme: light)").matches) {
      theme = "light";
    }
  }

  function toggleTheme() {
    theme = theme === "dark" ? "light" : "dark";
    localStorage.setItem("theme", theme);
  }

  $effect(() => {
    document.documentElement.dataset.theme = theme;
  });

  onMount(() => startAgentsFeed());

  onMount(async () => {
    initTheme();

    // Surface otherwise-silent fire-and-forget rejections (e.g. an unawaited
    // agent selection) as a non-fatal toast instead of losing them.
    // rejectionMessage filters out value-less/aborted rejections that are noise.
    // Track the handler on window so an HMR remount replaces rather than stacks it.
    const w = window as unknown as {
      __voicetestRejectionHandler?: (event: PromiseRejectionEvent) => void;
    };
    if (w.__voicetestRejectionHandler) {
      window.removeEventListener("unhandledrejection", w.__voicetestRejectionHandler);
    }
    w.__voicetestRejectionHandler = (event) => {
      const message = rejectionMessage(event.reason);
      if (message) pushToast(message);
    };
    window.addEventListener("unhandledrejection", w.__voicetestRejectionHandler);

    try {
      await initStores();
      initialized = true;
    } catch (e) {
      error = errorMessage(e, "Failed to initialize");
    }
  });

  type AgentTab = Extract<NavView, "config" | "metrics" | "tests" | "runs" | "findings" | "optimize">;

  const AGENT_TABS: { view: AgentTab; label: string; icon: typeof Bot }[] = [
    { view: "config", label: "Agent", icon: Workflow },
    { view: "metrics", label: "Metrics", icon: Gauge },
    { view: "tests", label: "Tests", icon: FlaskConical },
    { view: "runs", label: "Runs", icon: Play },
    { view: "findings", label: "Findings", icon: Bug },
    { view: "optimize", label: "Optimize", icon: Sparkles },
  ];

  function tabCount(tab: AgentTab): number {
    if (tab === "tests") return testRecords.length;
    if (tab === "runs") return $runTotal;
    if (tab === "findings") return $findingCounts.total;
    return 0;
  }

  async function switchView(view: AgentTab) {
    currentView.set(view);
    if (view === "runs") {
      // Show the runs list — clear any selected run so Level 1 renders
      clearCurrentRun();
    }
    if (view === "findings") selectedFindingId.set(null);
    if (view === "config") historySelection.set(null);
  }
</script>

<div class="app">
  <button class="mobile-menu-btn" onclick={() => mobileNavOpen = !mobileNavOpen}>
    {mobileNavOpen ? "✕" : "☰"}
  </button>

  <nav class:open={mobileNavOpen}>
    <a href="/" class="logo-link">
      <img src={theme === "dark" ? "/logo-dark.svg" : "/logo-light.svg"} alt="voicetest" class="logo" />
    </a>

    <div class="nav-section">
      <div class="nav-label">Agents</div>
      <ul class="agent-list">
        {#each agentList as agent}
          {@const isSelected = agentId === agent.id}
          <li>
            <button
              class="agent-btn"
              class:selected={isSelected}
              onclick={() => { selectAgent(agent.id, "config"); mobileNavOpen = false; }}
            >
              <Icon icon={Bot} />
              <span class="agent-name">{agent.name}</span>
            </button>
          </li>
        {/each}
      </ul>
    </div>

    <div class="nav-footer">
      <button
        class="import-btn"
        class:active={view === "import"}
        onclick={() => { currentView.set("import"); mobileNavOpen = false; }}
      >
        <Icon icon={Download} />
        Import Agent
      </button>
      <button
        class:active={view === "settings"}
        onclick={() => { currentView.set("settings"); mobileNavOpen = false; }}
      >
        <Icon icon={Settings} />
        Settings
      </button>
      <button class="theme-toggle" onclick={toggleTheme} title={theme === "dark" ? "Switch to light mode" : "Switch to dark mode"}>
        <span class="toggle-track">
          <span class="toggle-thumb"></span>
        </span>
      </button>
    </div>
  </nav>

  <main>
    {#if error}
      <div class="error-panel">
        <p>Error: {error}</p>
        <button onclick={() => window.location.reload()}>Retry</button>
      </div>
    {:else if !initialized}
      <div class="loading">Loading...</div>
    {:else}
      {#key `${view}-${agentId}`}
        {#if view === "import"}
          <ImportView />
        {:else if view === "settings"}
          <SettingsView />
        {:else if agentId}
          <AgentChips />
          <div class="view-tabs">
            {#each AGENT_TABS as tab (tab.view)}
              {@const count = tabCount(tab.view)}
              <button
                class="tab-item"
                class:active={view === tab.view}
                onclick={() => switchView(tab.view)}
              >
                <Icon icon={tab.icon} />
                {tab.label}
                {#if count > 0}
                  <span class="tab-count">{count}</span>
                {/if}
                {#if tab.view === "findings" && $findingCounts.open > 0}
                  <span class="tab-count open-count" title="Open findings">{$findingCounts.open} open</span>
                {/if}
              </button>
            {/each}
          </div>
          <div class="view-content">
            {#if view === "config" && $historySelection}
              <HistoryView />
            {:else if view === "config"}
              <AgentView {theme} />
            {:else if view === "tests"}
              <TestsView />
            {:else if view === "metrics"}
              <MetricsView />
            {:else if view === "runs"}
              {#if $currentRunId}
                <RunsView />
              {:else}
                <RunsList />
              {/if}
            {:else if view === "findings"}
              <FindingsView />
            {:else if view === "optimize"}
              <OptimizeView />
            {/if}
          </div>
        {:else}
          <div class="empty-state">
            <p>Select an agent from the sidebar or import a new one.</p>
          </div>
        {/if}
      {/key}
    {/if}
  </main>

  <Toasts />
</div>

<style>
  :global(:root) {
    /* GitHub Dark Theme */
    --bg-primary: #0d1117;
    --bg-secondary: #161b22;
    --bg-tertiary: #21262d;
    --bg-hover: #30363d;
    --bg-input: #0d1117;
    --text-primary: #e6edf3;
    --text-secondary: #8b949e;
    --text-muted: #6e7681;
    --border-color: #30363d;
    --accent: #238636;
    --accent-hover: #2ea043;
    --accent-blue: #1f6feb;
    --color-pass: #3fb950;
    --color-fail: #f85149;
    --color-error: #d29922;
    --status-pass-bg: rgba(63, 185, 80, 0.15);
    --status-fail-bg: rgba(248, 81, 73, 0.15);
    --status-error-bg: rgba(210, 153, 34, 0.15);
    --danger-bg: transparent;
    --danger-bg-hover: rgba(248, 81, 73, 0.15);
    --danger-text: #f85149;
    --danger-border: #f85149;
    /* Spacing */
    --space-1: 4px;
    --space-2: 8px;
    --space-3: 12px;
    --space-4: 16px;
    /* Typography */
    --text-xs: 12px;
    --text-sm: 14px;
    /* Border radius */
    --radius-sm: 3px;
    --radius-md: 6px;
    /* Tab highlight */
    --tab-highlight: #f78166;
    --status-pass: #3fb950;
    --status-fail: #f85149;
    --status-error: #d29922;
    --status-imported: #8b949e;
    --status-running: #58a6ff;
    --status-cancelled: #6e7681;
    --status-open: #f0883e;
    --status-fix-proposed: #a371f7;
    --status-fixed: #3fb950;
    --status-not-reproduced: #39c5cf;
    --status-false-positive: #8b949e;
    --status-wont-fix: #6e7681;
    --status-improved: #56d364;
    --status-no-change: #8b949e;
    --status-unchanged: #8b949e;
    --status-regressed: #f85149;
    --status-not-rejudgeable: #6e7681;
    --status-unknown: #6e7681;
    --plot-conversation: #58a6ff;
    --plot-logic: #d29922;
    --plot-extract: #39c5cf;
    --plot-function: #a371f7;
    --plot-end: #f85149;
    --plot-transfer: #db61a2;
    --plot-global: #bc8cff;
    --plot-entry: #3fb950;
    --plot-edge-prompt: #8b949e;
    --plot-edge-equation: #d29922;
    --plot-edge-always: #6e7681;
    --plot-edge-go-back: #bc8cff;
    --plot-covered: #3fb950;
    --plot-uncovered: #6e7681;
    --plot-finding: #f0883e;
    --plot-stale: #8b949e;
    --plot-diff-added: #3fb950;
    --plot-diff-changed: #d29922;
    --plot-badge-text: #0d1117;
  }

  :global([data-theme="light"]) {
    --bg-primary: #ffffff;
    --bg-secondary: #f6f8fa;
    --bg-tertiary: #f6f8fa;
    --bg-hover: #eaeef2;
    --bg-input: #ffffff;
    --text-primary: #1f2328;
    --text-secondary: #656d76;
    --text-muted: #8b949e;
    --border-color: #d0d7de;
    --accent: #1f883d;
    --accent-hover: #1a7f37;
    --accent-blue: #0969da;
    --color-pass: #1a7f37;
    --color-fail: #cf222e;
    --color-error: #bf8700;
    --status-pass-bg: rgba(26, 127, 55, 0.15);
    --status-fail-bg: rgba(207, 34, 46, 0.15);
    --status-error-bg: rgba(191, 135, 0, 0.15);
    --danger-bg: transparent;
    --danger-bg-hover: rgba(207, 34, 46, 0.15);
    --danger-text: #cf222e;
    --danger-border: #cf222e;
    --tab-highlight: #fd8c73;
    --status-pass: #1a7f37;
    --status-fail: #cf222e;
    --status-error: #bf8700;
    --status-imported: #656d76;
    --status-running: #0969da;
    --status-cancelled: #8c959f;
    --status-open: #bc4c00;
    --status-fix-proposed: #8250df;
    --status-fixed: #1a7f37;
    --status-not-reproduced: #1b7c83;
    --status-false-positive: #6e7781;
    --status-wont-fix: #8c959f;
    --status-improved: #2da44e;
    --status-no-change: #656d76;
    --status-unchanged: #656d76;
    --status-regressed: #cf222e;
    --status-not-rejudgeable: #8c959f;
    --status-unknown: #8c959f;
    --plot-conversation: #0969da;
    --plot-logic: #9a6700;
    --plot-extract: #1b7c83;
    --plot-function: #8250df;
    --plot-end: #cf222e;
    --plot-transfer: #bf3989;
    --plot-global: #8250df;
    --plot-entry: #1a7f37;
    --plot-edge-prompt: #656d76;
    --plot-edge-equation: #9a6700;
    --plot-edge-always: #8c959f;
    --plot-edge-go-back: #8250df;
    --plot-covered: #1a7f37;
    --plot-uncovered: #8c959f;
    --plot-finding: #bc4c00;
    --plot-stale: #8c959f;
    --plot-diff-added: #1a7f37;
    --plot-diff-changed: #9a6700;
    --plot-badge-text: #ffffff;
  }

  :global(body) {
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans", Helvetica, Arial, sans-serif, "Apple Color Emoji", "Segoe UI Emoji";
    font-size: var(--text-sm);
    line-height: 1.5;
    background: var(--bg-primary);
    color: var(--text-primary);
    transition: background 80ms ease-out, color 80ms ease-out;
  }

  :global(*) {
    box-sizing: border-box;
  }

  :global(::selection) {
    background: rgba(31, 111, 235, 0.3);
  }

  .app {
    display: flex;
    height: 100vh;
  }

  nav {
    width: 260px;
    background: var(--bg-secondary);
    border-right: 1px solid var(--border-color);
    padding: 1rem;
    display: flex;
    flex-direction: column;
    gap: 1rem;
    overflow-y: auto;
  }

  .logo-link {
    display: block;
    text-decoration: none;
  }

  .logo {
    height: 28px;
    width: auto;
  }

  .nav-section {
    flex: 1;
    overflow-y: auto;
  }

  .nav-label {
    font-size: var(--text-xs);
    font-weight: 600;
    color: var(--text-muted);
    text-transform: uppercase;
    letter-spacing: 0.05em;
    padding: var(--space-2) var(--space-2);
    margin-bottom: var(--space-1);
  }

  .agent-list {
    list-style: none;
    padding: 0;
    margin: 0;
    display: flex;
    flex-direction: column;
    gap: 2px;
  }

  .agent-btn {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    width: 100%;
    text-align: left;
    padding: var(--space-2) var(--space-3);
    background: transparent;
    border: none;
    color: var(--text-secondary);
    cursor: pointer;
    border-radius: var(--radius-md);
    font-size: var(--text-sm);
    transition: background 80ms ease-out, color 80ms ease-out;
  }

  .agent-btn:hover {
    background: var(--bg-hover);
    color: var(--text-primary);
  }

  .agent-btn.selected {
    background: var(--bg-tertiary);
    color: var(--text-primary);
    font-weight: 500;
  }

  .agent-name {
    flex: 1;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }


  .nav-footer {
    display: flex;
    flex-direction: column;
    gap: 2px;
    border-top: 1px solid var(--border-color);
    padding-top: var(--space-4);
  }

  .nav-footer button {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    width: 100%;
    text-align: left;
    padding: var(--space-2) var(--space-3);
    background: transparent;
    border: none;
    color: var(--text-secondary);
    cursor: pointer;
    border-radius: var(--radius-md);
    font-size: var(--text-sm);
    transition: background 80ms ease-out, color 80ms ease-out;
  }

  .nav-footer button:hover {
    background: var(--bg-hover);
    color: var(--text-primary);
  }

  .nav-footer button.active {
    background: var(--bg-tertiary);
    color: var(--text-primary);
    font-weight: 500;
  }

  .import-btn {
    color: var(--accent) !important;
  }

  .import-btn:hover {
    color: var(--accent-hover) !important;
  }

  .import-btn.active {
    background: var(--accent) !important;
    color: #ffffff !important;
  }

  .theme-toggle {
    display: flex !important;
    align-items: center;
    justify-content: center;
    padding: var(--space-2) var(--space-3) !important;
    background: transparent !important;
  }

  .theme-toggle:hover {
    background: var(--bg-hover) !important;
  }

  .toggle-track {
    width: 36px;
    height: 20px;
    background: var(--bg-tertiary);
    border: 1px solid var(--border-color);
    border-radius: 10px;
    position: relative;
    transition: background 80ms ease-out;
  }

  .toggle-thumb {
    position: absolute;
    top: 2px;
    left: 2px;
    width: 14px;
    height: 14px;
    background: var(--text-secondary);
    border-radius: 50%;
    transition: transform 80ms ease-out, background 80ms ease-out;
  }

  :global([data-theme="light"]) .toggle-thumb {
    transform: translateX(16px);
    background: var(--text-primary);
  }

  main {
    flex: 1;
    padding: var(--space-4);
    overflow: hidden;
    display: flex;
    flex-direction: column;
  }

  .view-tabs {
    display: flex;
    gap: 0;
    border-bottom: 1px solid var(--border-color);
    margin-bottom: var(--space-4);
    flex-shrink: 0;
  }

  .tab-item {
    background: transparent;
    border: none;
    border-bottom: 2px solid transparent;
    border-radius: 0;
    padding: var(--space-3) var(--space-4);
    margin-bottom: -1px;
    cursor: pointer;
    color: var(--text-secondary);
    font-size: var(--text-sm);
    display: flex;
    align-items: center;
    gap: var(--space-2);
    transition: color 80ms ease-out, border-color 80ms ease-out;
  }

  .tab-item:hover {
    color: var(--text-primary);
    background: transparent;
  }

  .tab-item.active {
    color: var(--text-primary);
    font-weight: 600;
    border-bottom-color: var(--tab-highlight);
    background: transparent;
  }

  .tab-count {
    font-size: var(--text-xs);
    background: var(--bg-tertiary);
    padding: 0.1rem 0.4rem;
    border-radius: 9999px;
    color: var(--text-muted);
  }

  .tab-count.open-count {
    color: var(--status-open);
    background: color-mix(in srgb, var(--status-open) 14%, transparent);
  }

  .tab-item.active .tab-count {
    background: var(--bg-hover);
    color: var(--text-secondary);
  }

  .view-content {
    flex: 1;
    overflow: hidden;
    display: flex;
    flex-direction: column;
  }

  .empty-state {
    display: flex;
    align-items: center;
    justify-content: center;
    height: 100%;
    color: var(--text-secondary);
  }

  .loading {
    display: flex;
    align-items: center;
    justify-content: center;
    height: 100%;
    color: var(--text-secondary);
  }

  .error-panel {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    height: 100%;
    gap: 1rem;
    color: var(--color-fail);
  }

  :global(.pass) {
    color: var(--color-pass);
  }
  :global(.fail) {
    color: var(--color-fail);
  }
  :global(.error) {
    color: var(--color-error);
  }

  :global(button) {
    background: var(--bg-tertiary);
    color: var(--text-secondary);
    border: 1px solid var(--border-color);
    padding: 0.5rem 1rem;
    cursor: pointer;
    border-radius: var(--radius-md);
    font-size: var(--text-sm);
    transition: background 80ms ease-out, border-color 80ms ease-out, color 80ms ease-out;
  }

  :global(button:hover) {
    background: var(--bg-hover);
    color: var(--text-primary);
  }

  :global(button:disabled) {
    background: var(--bg-tertiary);
    color: var(--text-muted);
    border-color: var(--border-color);
    cursor: not-allowed;
    opacity: 0.6;
  }

  :global(button.btn-primary),
  :global(.btn-primary) {
    background: var(--accent);
    color: #ffffff;
    border-color: var(--accent);
  }

  :global(button.btn-primary:hover),
  :global(.btn-primary:hover) {
    background: var(--accent-hover);
    border-color: var(--accent-hover);
  }

  :global(button.btn-danger),
  :global(.btn-danger) {
    background: transparent;
    color: var(--danger-text);
    border-color: var(--border-color);
  }

  :global(button.btn-danger:hover),
  :global(.btn-danger:hover) {
    background: var(--danger-bg-hover);
    border-color: var(--danger-border);
  }

  :global(textarea),
  :global(input[type="text"]),
  :global(input[type="number"]),
  :global(input[type="password"]),
  :global(select) {
    background: var(--bg-input);
    border: 1px solid var(--border-color);
    color: var(--text-primary);
    padding: var(--space-2);
    border-radius: var(--radius-md);
    font-family: inherit;
    font-size: var(--text-sm);
    transition: border-color 80ms ease-out, box-shadow 80ms ease-out;
  }

  :global(textarea:focus),
  :global(input:focus),
  :global(select:focus) {
    outline: none;
    border-color: var(--accent-blue);
    box-shadow: 0 0 0 3px rgba(31, 111, 235, 0.3);
  }

  /* Small button variant */
  :global(button.btn-sm),
  :global(.btn-sm) {
    padding: 0.25rem 0.5rem;
    font-size: var(--text-xs);
  }

  /* Icon button variant */
  :global(button.btn-icon),
  :global(.btn-icon) {
    padding: 0.25rem 0.5rem;
    font-size: 1rem;
    line-height: 1;
  }

  /* Error message */
  :global(.error-message) {
    color: #f87171;
    background: rgba(248, 113, 113, 0.1);
    border: 1px solid rgba(248, 113, 113, 0.4);
    border-radius: var(--radius-md);
    padding: 0.75rem 1rem;
    font-size: var(--text-sm);
  }

  /* Card/section box */
  :global(.card) {
    background: var(--bg-secondary);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    padding: var(--space-4);
  }

  /* Tag/badge */
  :global(.tag) {
    background: var(--bg-tertiary);
    padding: 0.15rem 0.5rem;
    border-radius: 9999px;
    font-size: var(--text-xs);
    border: 1px solid var(--border-color);
  }

  /* Empty state text */
  :global(.empty-state) {
    color: var(--text-secondary);
    font-style: italic;
  }

  /* Form utilities */
  :global(.form-group) {
    margin-bottom: 1rem;
  }

  :global(.form-label) {
    display: block;
    margin-bottom: 0.25rem;
    color: var(--text-secondary);
    font-size: 0.85rem;
  }

  :global(.hint) {
    font-size: 0.8rem;
    color: var(--text-muted);
    margin-top: 0.25rem;
  }

  /* Mobile menu button */
  .mobile-menu-btn {
    display: none;
    position: fixed;
    top: var(--space-4);
    left: var(--space-4);
    z-index: 1001;
    background: var(--bg-secondary);
    border: 1px solid var(--border-color);
    padding: var(--space-2) var(--space-3);
    font-size: 1.25rem;
    border-radius: var(--radius-md);
    color: var(--text-primary);
  }

  .mobile-menu-btn:hover {
    background: var(--bg-hover);
  }

  /* Responsive styles */
  @media (max-width: 768px) {
    .mobile-menu-btn {
      display: block;
    }

    nav {
      position: fixed;
      top: 0;
      left: 0;
      height: 100vh;
      width: 280px;
      transform: translateX(-100%);
      transition: transform 200ms ease;
      z-index: 1000;
      padding-top: 4rem;
    }

    nav.open {
      transform: translateX(0);
    }

    main {
      padding: var(--space-4);
      padding-top: 4rem;
    }

    .view-tabs {
      overflow-x: auto;
      -webkit-overflow-scrolling: touch;
    }

    .tab-item {
      padding: var(--space-2) var(--space-3);
      white-space: nowrap;
    }
  }

  @media (max-width: 480px) {
    nav {
      width: 100%;
    }

    main {
      padding: var(--space-3);
      padding-top: 4rem;
    }
  }
</style>
