<script lang="ts">
  import { untrack } from "svelte";
  import { api } from "../lib/api";
  import {
    agentGraph,
    agentGraphError,
    agentGraphLoading,
    currentAgentId,
    currentAgent,
    loadAgents,
    refreshAgent,
    currentView,
    importerTypes,
    plotDiffSelection,
    plotFocus,
    openHistory,
    settings,
    versionRevision,
    fixLoopRevision,
  } from "../lib/stores";
  import { errorMessage } from "../lib/errors";
  import { pushToast, SUCCESS_DISMISS_MS } from "../lib/toast";
  import {
    graphFingerprint,
    agentModelStatus,
    describeSourceFormat,
    sourceTypeName,
    describeStartSpeaker,
    globalConditionText,
    resolveStartSpeakerWithSource,
    shortPath,
    startSpeakerOverrideFor,
  } from "../lib/types";
  import type {
    AgentCoverage,
    AgentModelInfo,
    AgentPlot,
    AgentVersion,
    GraphChange,
    PlotEdge,
    StartSpeaker,
    SyncStatus,
  } from "../lib/types";
  import {
    anchorsOverlay,
    applyOverlays,
    clampPan,
    coverageOverlay,
    decoratePlot,
    diffOverlay,
    findingsOverlay,
    fitTransform,
    indexPlot,
    plotTarget,
  } from "../lib/plot-overlay";
  import type { Overlay, OverlayLayer } from "../lib/plot-overlay";
  import Maximize from "@lucide/svelte/icons/maximize";
  import RotateCcw from "@lucide/svelte/icons/rotate-ccw";
  import ZoomIn from "@lucide/svelte/icons/zoom-in";
  import ZoomOut from "@lucide/svelte/icons/zoom-out";
  import Icon from "./Icon.svelte";
  import PlotLegend from "./PlotLegend.svelte";
  import CallView from "./CallView.svelte";
  import ChatView from "./ChatView.svelte";
  import StartSpeakerToggle from "./StartSpeakerToggle.svelte";
  import ExportModal from "./ExportModal.svelte";
  import ImportCallsModal from "./ImportCallsModal.svelte";
  import MetadataEditor from "./MetadataEditor.svelte";
  import NodePromptModal from "./NodePromptModal.svelte";
  import TransitionModal from "./TransitionModal.svelte";
  import ViewToolbar from "./ViewToolbar.svelte";

  interface Props {
    theme?: "light" | "dark";
  }

  let { theme = "dark" }: Props = $props();

  const MERMAID_MAX_TEXT_SIZE = 2_000_000;
  const MERMAID_MAX_EDGES = 5_000;

  let error = $state("");
  let mermaidSvg = $state("");
  let showExportModal = $state(false);
  let showImportCallsModal = $state(false);
  let lastRenderKey: string | null = null;
  let renderCounter = 0;
  let plot = $state<AgentPlot | null>(null);
  let plotError = $state("");
  let currentVersionId = $state<string | null>(null);
  let overlayToggles = $state<Record<OverlayLayer, boolean>>({ coverage: false, findings: false, diff: false });
  let coverage = $state<AgentCoverage | null>(null);
  let versions = $state<AgentVersion[]>([]);
  let diffFrom = $state<string | null>(null);
  let diffTo = $state<string | null>(null);
  let diffChanges = $state<GraphChange[] | null>(null);
  let overlayError = $state("");
  let mermaidContainer = $state<HTMLDivElement>();
  let tooltip = $state({ show: false, x: 0, y: 0, text: "", title: "", nodeId: "", sourceNodeId: "", targetNodeId: "", edgeId: "" });
  let tooltipHideTimer: ReturnType<typeof setTimeout> | null = null;
  const TOOLTIP_HIDE_DELAY = 200;
  let zoomLevel = $state(1);
  let panX = $state(0);
  let panY = $state(0);
  let isPanning = $state(false);
  let panStart = { x: 0, y: 0, panX: 0, panY: 0 };
  let touchState = { distance: 0, centerX: 0, centerY: 0, initialZoom: 1, initialPanX: 0, initialPanY: 0 };

  let editingName = $state(false);
  let editedName = $state("");
  let savingName = $state(false);
  let nameInput = $state<HTMLInputElement>();

  let editingModel = $state(false);
  let editedModel = $state("");
  let savingModel = $state(false);
  let modelInput = $state<HTMLInputElement>();

  let editingGeneralPrompt = $state(false);
  let editedGeneralPrompt = $state("");
  let savingGeneralPrompt = $state(false);
  let generalPromptSaved = $state(false);
  let generalPromptTextarea = $state<HTMLTextAreaElement>();

  let refreshing = $state(false);

  let modelInfo = $state<AgentModelInfo | null>(null);
  let modelStatus = $derived(modelInfo ? agentModelStatus(modelInfo) : null);

  $effect(() => {
    const agentId = $currentAgentId;
    void $agentGraph?.default_model;
    void $settings?.models.agent;
    void $settings?.run.global_model_precedence;
    if (!agentId || !$agentGraph) {
      modelInfo = null;
      return;
    }
    api.getAgentModel(agentId).then((info) => {
      if (agentId === $currentAgentId) modelInfo = info;
    }).catch(() => {
      modelInfo = null;
    });
  });

  let savingStartSpeaker = $state(false);

  let inheritedStartSpeaker = $derived(
    resolveStartSpeakerWithSource(
      null,
      $agentGraph?.source_metadata?.start_speaker as string | undefined,
      $settings?.run.start_speaker,
    ),
  );
  let startSpeakerOverride = $derived($currentAgent?.start_speaker ?? null);
  let startSpeakerHint = $derived(describeStartSpeaker(startSpeakerOverride, inheritedStartSpeaker));

  let syncStatus = $state<SyncStatus | null>(null);
  let syncing = $state(false);
  let syncSuccess = $state(false);
  let syncError = $state("");

  // Child component refs
  let nodePromptModal = $state<NodePromptModal>();
  let transitionModal = $state<TransitionModal>();

  let sourceFormat = $derived(
    $currentAgent ? describeSourceFormat($currentAgent.source_type, $importerTypes) : null,
  );

  $effect(() => {
    const agentId = $currentAgentId;
    // Sync status is only shown in the full (graph-loaded) view, so skip the
    // fetch for a degraded agent whose graph could not be loaded.
    if (agentId && $agentGraph) {
      syncStatus = null;
      syncSuccess = false;
      syncError = "";
      api.getSyncStatus(agentId).then((status) => {
        syncStatus = status;
      }).catch(() => {
        syncStatus = null;
      });
    } else {
      syncStatus = null;
    }
  });

  let plotVersionId = $derived(
    overlayToggles.diff && diffTo && currentVersionId && diffTo !== currentVersionId ? diffTo : null,
  );
  let readOnlyPlot = $derived(plotVersionId !== null);
  let plotCoverage = $derived(
    coverage && plot && coverage.version_id === plot.version_id ? coverage : null,
  );
  let diff = $derived(diffChanges ? diffOverlay(diffChanges) : null);
  let activeOverlays = $derived.by(() => {
    const list: Overlay[] = [];
    if (!plot) return list;
    if (overlayToggles.coverage && plotCoverage) list.push(coverageOverlay(plot, plotCoverage));
    if (overlayToggles.findings && plotCoverage) list.push(findingsOverlay(plotCoverage));
    if (overlayToggles.diff && diff) list.push(diff);
    if ($plotFocus && !readOnlyPlot) list.push(anchorsOverlay($plotFocus.anchors));
    return list;
  });
  let legendNotes = $derived.by(() => {
    const notes: string[] = [];
    if (readOnlyPlot && plot) notes.push(`Showing v${plot.version_number}; edits apply to the current version.`);
    if ((overlayToggles.coverage || overlayToggles.findings) && plotCoverage) {
      notes.push(`${plotCoverage.results} results from ${plotCoverage.runs} runs of this version.`);
      if (overlayToggles.findings && plotCoverage.unplaced_findings > 0) {
        notes.push(`${plotCoverage.unplaced_findings} open findings are on the general prompt, snippets or variables.`);
      }
    }
    if (overlayToggles.diff && diff) {
      if (diffChanges?.length === 0) notes.push("No changes between these versions.");
      else if (diff.unplaced.length > 0) {
        const kinds = [...new Set(diff.unplaced.map((c) => c.kind.replace(/_/g, " ")))].join(", ");
        notes.push(`Also changed, not drawn: ${kinds}.`);
      }
    }
    if (overlayError) notes.push(overlayError);
    return notes;
  });

  $effect(() => {
    const graph = $agentGraph;
    const agentId = $currentAgentId;
    const versionId = plotVersionId;
    const currentTheme = theme;
    if (!graph || !agentId) {
      mermaidSvg = "";
      plot = null;
      lastRenderKey = null;
      return;
    }
    const key = `${agentId}|${graphFingerprint(graph)}|${versionId ?? ""}|${currentTheme}`;
    if (key === lastRenderKey) return;
    lastRenderKey = key;
    untrack(() => renderGraph(agentId, versionId, currentTheme));
  });

  $effect(() => {
    const svgMarkup = mermaidSvg;
    const currentPlot = plot;
    if (!svgMarkup || !currentPlot || !mermaidContainer) return;
    untrack(() => {
      decoratePlot(mermaidContainer!, currentPlot);
      setupTooltips();
    });
  });

  $effect(() => {
    const overlays = activeOverlays;
    if (!mermaidSvg || !plot || !mermaidContainer) return;
    applyOverlays(mermaidContainer, plot, overlays);
  });

  $effect(() => {
    const agentId = $currentAgentId;
    const versionId = plot?.version_id ?? null;
    void $agentGraph;
    if (!agentId || !(overlayToggles.coverage || overlayToggles.findings)) return;
    let cancelled = false;
    api.getAgentCoverage(agentId, versionId).then((result) => {
      if (cancelled) return;
      coverage = result;
      overlayError = "";
    }).catch((e) => {
      if (!cancelled) overlayError = errorMessage(e, "Coverage could not be loaded");
    });
    return () => {
      cancelled = true;
    };
  });

  $effect(() => {
    const selection = $plotDiffSelection;
    if (!selection) return;
    untrack(() => {
      overlayToggles = { ...overlayToggles, diff: true };
      diffFrom = selection.from;
      diffTo = selection.to;
      plotDiffSelection.set(null);
    });
  });

  let currentVersion = $derived.by(() => {
    const id = $currentAgent?.current_version_id;
    return (id ? versions.find((v) => v.id === id) : null) ?? versions.find((v) => v.kind === "saved") ?? null;
  });

  $effect(() => {
    if (!overlayToggles.diff || versions.length === 0) return;
    untrack(() => {
      if (!diffTo) diffTo = currentVersionId ?? versions[0]?.id ?? null;
      if (!diffFrom) diffFrom = versions.find((v) => v.id !== diffTo && v.kind === "saved")?.id ?? null;
    });
  });

  $effect(() => {
    const agentId = $currentAgentId;
    void $agentGraph;
    void $versionRevision;
    void $fixLoopRevision;
    if (!agentId) return;
    let cancelled = false;
    api.listAgentVersions(agentId).then((list) => {
      if (!cancelled) versions = list;
    }).catch((e) => {
      if (!cancelled) overlayError = errorMessage(e, "Versions could not be loaded");
    });
    return () => {
      cancelled = true;
    };
  });

  $effect(() => {
    const agentId = $currentAgentId;
    const from = diffFrom;
    const to = diffTo;
    if (!agentId || !overlayToggles.diff || !from || !to) {
      diffChanges = null;
      return;
    }
    let cancelled = false;
    api.diffAgentVersions(agentId, from, to).then((changes) => {
      if (!cancelled) diffChanges = changes;
    }).catch((e) => {
      if (!cancelled) overlayError = errorMessage(e, "The diff could not be loaded");
    });
    return () => {
      cancelled = true;
    };
  });

  async function renderGraph(agentId: string, versionId: string | null, currentTheme: "light" | "dark") {
    const currentRender = ++renderCounter;
    try {
      const fetched = await api.getAgentPlot(agentId, versionId);
      if (currentRender !== renderCounter) return;
      if (versionId === null) currentVersionId = fetched.version_id;
      const mermaid = await import("mermaid");
      const mermaidTheme = currentTheme === "light" ? "default" : "dark";
      mermaid.default.initialize({
        startOnLoad: false,
        theme: mermaidTheme,
        maxTextSize: MERMAID_MAX_TEXT_SIZE,
        maxEdges: MERMAID_MAX_EDGES,
        themeVariables: currentTheme === "light" ? {
          primaryColor: "#dbeafe",
          primaryTextColor: "#1e3a8a",
          primaryBorderColor: "#3b82f6",
          lineColor: "#6b7280",
          secondaryColor: "#f3f4f6",
          tertiaryColor: "#ecfdf5",
          tertiaryTextColor: "#065f46",
        } : {
          primaryColor: "#1e3a5f",
          primaryTextColor: "#e0f2fe",
          primaryBorderColor: "#3b82f6",
          lineColor: "#9ca3af",
          secondaryColor: "#374151",
          tertiaryColor: "#166534",
          tertiaryTextColor: "#ffffff",
        },
      });
      const renderId = `agent-graph-${currentRender}`;
      const { svg } = await mermaid.default.render(renderId, fetched.mermaid);
      if (currentRender !== renderCounter) return;
      plot = fetched;
      mermaidSvg = svg;
      plotError = "";
    } catch (e) {
      if (currentRender !== renderCounter) return;
      console.error("Failed to render graph:", e);
      plot = null;
      mermaidSvg = "";
      plotError = errorMessage(e, "The agent graph could not be drawn");
    }
  }

  function retryRender() {
    if (!$currentAgentId) return;
    renderGraph($currentAgentId, plotVersionId, theme);
  }

  function showTooltip(x: number, y: number, title: string, text: string, opts: { nodeId?: string; sourceNodeId?: string; targetNodeId?: string; edgeId?: string } = {}) {
    if (tooltipHideTimer) {
      clearTimeout(tooltipHideTimer);
      tooltipHideTimer = null;
    }
    tooltip = { show: true, x, y, title, text, nodeId: opts.nodeId || "", sourceNodeId: opts.sourceNodeId || "", targetNodeId: opts.targetNodeId || "", edgeId: opts.edgeId || "" };
  }

  function scheduleHideTooltip() {
    if (tooltipHideTimer) {
      clearTimeout(tooltipHideTimer);
    }
    tooltipHideTimer = setTimeout(() => {
      tooltip = { ...tooltip, show: false };
      tooltipHideTimer = null;
    }, TOOLTIP_HIDE_DELAY);
  }

  function cancelHideTooltip() {
    if (tooltipHideTimer) {
      clearTimeout(tooltipHideTimer);
      tooltipHideTimer = null;
    }
  }

  function bindTooltip(
    element: Element,
    content: () => { title: string; text: string; editable: boolean },
    opts: { nodeId?: string; sourceNodeId?: string; targetNodeId?: string; edgeId?: string },
    open: () => void,
  ) {
    element.addEventListener("mouseenter", (e) => {
      const info = content();
      const rect = (e.target as Element).getBoundingClientRect();
      showTooltip(rect.left + rect.width / 2, rect.top - 8, info.title, info.text, info.editable ? opts : {});
    });
    element.addEventListener("mouseleave", () => {
      scheduleHideTooltip();
    });
    element.addEventListener("mousedown", (e) => {
      e.stopPropagation();
    });
    element.addEventListener("click", () => {
      if (!content().editable) return;
      tooltip = { ...tooltip, show: false };
      open();
    });
  }

  function openNodeModal(nodeId: string) {
    const nodeData = $agentGraph?.nodes[nodeId];
    if (nodeData) nodePromptModal?.open(nodeId, nodeData.state_prompt);
  }

  function edgeInfo(edge: PlotEdge): { title: string; text: string; editable: boolean; open: () => void } {
    const graph = $agentGraph;
    const source = edge.source ? graph?.nodes[edge.source] : undefined;
    const target = edge.target ? graph?.nodes[edge.target] : undefined;
    const editable = !readOnlyPlot;
    switch (edge.kind) {
      case "global_entry":
        return {
          title: `Global entry: ${edge.target}`,
          text: target?.global_node_setting ? globalConditionText(target.global_node_setting) : "",
          editable: editable && !!target,
          open: () => edge.target && openNodeModal(edge.target),
        };
      case "go_back": {
        const goBack = source?.global_node_setting?.go_back_conditions.find((g) => g.id === edge.id);
        return {
          title: `Go back from ${edge.source}`,
          text: goBack?.condition.value ?? "",
          editable: editable && !!goBack,
          open: () => edge.source && openNodeModal(edge.source),
        };
      }
      case "end_call": {
        const tool = source?.tools?.find((t) => t.name === "end_call" || t.type === "end_call");
        return { title: `${edge.source} → End call`, text: tool?.description || "End call", editable: false, open: () => {} };
      }
      default: {
        const transition = source?.transitions.find((t) => t.id === edge.id);
        const fullCondition = transition?.condition.value ?? "";
        const info = edgeTooltipContent(transition?.condition.type ?? "", edge.source ?? "", edge.target ?? "", fullCondition);
        return {
          ...info,
          editable: editable && info.editable && !!transition,
          open: () => transitionModal?.open(edge.source ?? "", edge.target ?? "", fullCondition, edge.id ?? ""),
        };
      }
    }
  }

  function setupTooltips() {
    if (!mermaidContainer || !$agentGraph || !plot) return;
    const index = indexPlot(plot);

    mermaidContainer.querySelectorAll(".node").forEach((element) => {
      const target = plotTarget(element, index);
      if (target?.kind !== "node" || !target.node.id) return;
      const nodeId = target.node.id;
      const content = () => {
        const nodeData = $agentGraph?.nodes[nodeId];
        if (!nodeData) return { title: nodeId, text: "", editable: false };
        const info = nodeTooltipContent(nodeId, nodeData);
        return { ...info, editable: info.editable && !readOnlyPlot };
      };
      bindTooltip(element, content, { nodeId }, () => openNodeModal(nodeId));
    });

    mermaidContainer.querySelectorAll("g.edgeLabel").forEach((label) => {
      const inner = label.querySelector("[data-id]");
      const target = inner ? plotTarget(inner, index) : null;
      if (target?.kind !== "edge" || !label.textContent?.trim()) return;
      const edge = target.edge;
      const opts = edge.kind === "go_back"
        ? { nodeId: edge.source ?? "" }
        : edge.kind === "global_entry"
          ? { nodeId: edge.target ?? "" }
          : { sourceNodeId: edge.source ?? "", targetNodeId: edge.target ?? "", edgeId: edge.id ?? "" };
      bindTooltip(label, () => edgeInfo(edge), opts, () => edgeInfo(edge).open());
    });
  }

  const MAX_ZOOM = 3;

  function graphBounds() {
    const svg = mermaidContainer?.querySelector("svg");
    if (!svg || !mermaidContainer) return null;
    const viewport = mermaidContainer.getBoundingClientRect();
    const content = svg.getBoundingClientRect();
    return {
      viewport: { width: viewport.width, height: viewport.height },
      content: { width: content.width / zoomLevel, height: content.height / zoomLevel },
    };
  }

  function clampZoom(zoom: number): number {
    const bounds = graphBounds();
    const min = bounds ? fitTransform(bounds.viewport, bounds.content, { min: 0, max: 1, padding: 16 }).zoom : 0.25;
    return Math.min(MAX_ZOOM, Math.max(min, zoom));
  }

  function setView(zoom: number, x: number, y: number) {
    const bounds = graphBounds();
    const pan = bounds
      ? clampPan(
          bounds.viewport,
          { width: bounds.content.width * zoom, height: bounds.content.height * zoom },
          { panX: x, panY: y },
        )
      : { panX: x, panY: y };
    zoomLevel = zoom;
    panX = pan.panX;
    panY = pan.panY;
  }

  function zoomAt(zoom: number, x: number, y: number, from = { zoom: zoomLevel, panX, panY }) {
    const ratio = zoom / from.zoom;
    setView(zoom, x - (x - from.panX) * ratio, y - (y - from.panY) * ratio);
  }

  function zoomAtCenter(zoom: number) {
    const rect = mermaidContainer?.getBoundingClientRect();
    zoomAt(clampZoom(zoom), (rect?.width ?? 0) / 2, (rect?.height ?? 0) / 2);
  }

  function fitToView() {
    const bounds = graphBounds();
    if (!bounds) return;
    const fit = fitTransform(bounds.viewport, bounds.content, { min: 0, max: MAX_ZOOM, padding: 16 });
    setView(fit.zoom, fit.panX, fit.panY);
  }

  function zoomIn() {
    zoomAtCenter(zoomLevel + 0.25);
  }

  function zoomOut() {
    zoomAtCenter(zoomLevel - 0.25);
  }

  function resetZoom() {
    setView(clampZoom(1), 0, 0);
  }

  const ZOOM_KEY = /Mac|iPhone|iPad/.test(navigator.userAgent) ? "⌘" : "Ctrl";
  let showZoomHint = $state(false);
  let zoomHintTimer: ReturnType<typeof setTimeout> | undefined;

  function flashZoomHint() {
    showZoomHint = true;
    clearTimeout(zoomHintTimer);
    zoomHintTimer = setTimeout(() => (showZoomHint = false), 1200);
  }

  function handleWheel(e: WheelEvent) {
    if (!e.ctrlKey && !e.metaKey) {
      flashZoomHint();
      return;
    }
    e.preventDefault();
    showZoomHint = false;
    if (!mermaidContainer) return;
    const rect = mermaidContainer.getBoundingClientRect();
    const step = Math.max(-50, Math.min(50, e.deltaY));
    zoomAt(clampZoom(zoomLevel * Math.exp(-step * 0.0015)), e.clientX - rect.left, e.clientY - rect.top);
  }

  function handleMouseDown(e: MouseEvent) {
    if (e.button !== 0) return; // Only left click
    isPanning = true;
    panStart = { x: e.clientX, y: e.clientY, panX, panY };
    e.preventDefault();
  }

  function handleMouseMove(e: MouseEvent) {
    if (!isPanning) return;
    setView(zoomLevel, panStart.panX + (e.clientX - panStart.x), panStart.panY + (e.clientY - panStart.y));
  }

  function handleMouseUp() {
    isPanning = false;
  }

  function getTouchDistance(touches: TouchList): number {
    return Math.hypot(
      touches[1].clientX - touches[0].clientX,
      touches[1].clientY - touches[0].clientY
    );
  }

  function getTouchCenter(touches: TouchList): { x: number; y: number } {
    return {
      x: (touches[0].clientX + touches[1].clientX) / 2,
      y: (touches[0].clientY + touches[1].clientY) / 2,
    };
  }

  function handleTouchStart(e: TouchEvent) {
    if (e.touches.length === 2) {
      e.preventDefault();
      const distance = getTouchDistance(e.touches);
      const center = getTouchCenter(e.touches);
      touchState = {
        distance,
        centerX: center.x,
        centerY: center.y,
        initialZoom: zoomLevel,
        initialPanX: panX,
        initialPanY: panY,
      };
    } else if (e.touches.length === 1) {
      isPanning = true;
      panStart = { x: e.touches[0].clientX, y: e.touches[0].clientY, panX, panY };
    }
  }

  function handleTouchMove(e: TouchEvent) {
    if (e.touches.length === 2) {
      e.preventDefault();
      const distance = getTouchDistance(e.touches);
      const center = getTouchCenter(e.touches);

      const zoom = clampZoom(touchState.initialZoom * (distance / touchState.distance));
      const rect = mermaidContainer?.getBoundingClientRect();
      zoomAt(zoom, center.x - (rect?.left ?? 0), center.y - (rect?.top ?? 0), {
        zoom: touchState.initialZoom,
        panX: touchState.initialPanX,
        panY: touchState.initialPanY,
      });
    } else if (e.touches.length === 1 && isPanning) {
      setView(
        zoomLevel,
        panStart.panX + (e.touches[0].clientX - panStart.x),
        panStart.panY + (e.touches[0].clientY - panStart.y),
      );
    }
  }

  function handleTouchEnd() {
    isPanning = false;
  }

  async function deleteCurrentAgent() {
    if (!$currentAgentId) return;
    if (!confirm("Are you sure you want to delete this agent?")) return;
    try {
      await api.deleteAgent($currentAgentId);
      await loadAgents();
      agentGraph.set(null);
      agentGraphError.set(null);
      currentAgentId.set(null);
      currentView.set("import");
    } catch (e) {
      error = errorMessage(e);
    }
  }

  function handleKeydown(e: KeyboardEvent) {
    if (e.key === "Escape" && transitionModal?.isOpen()) {
      transitionModal?.close();
      return;
    }
    if (e.key === "Escape" && nodePromptModal?.isOpen()) {
      nodePromptModal?.close();
      return;
    }
    if (e.key === "Escape" && showExportModal) {
      showExportModal = false;
    }
    if (e.key === "Escape" && editingName) {
      editingName = false;
    }
    if (e.key === "Escape" && editingModel) {
      editingModel = false;
    }
    if (e.key === "Escape" && editingGeneralPrompt) {
      editingGeneralPrompt = false;
    }
  }

  function startEditingName() {
    editedName = $currentAgent?.name || "";
    editingName = true;
    requestAnimationFrame(() => {
      nameInput?.focus();
      nameInput?.select();
    });
  }

  async function saveName() {
    if (!$currentAgentId || !editedName.trim()) {
      editingName = false;
      return;
    }
    if (editedName.trim() === $currentAgent?.name) {
      editingName = false;
      return;
    }
    savingName = true;
    try {
      await api.updateAgent($currentAgentId, { name: editedName.trim() });
      await loadAgents();
      editingName = false;
      pushToast("Name saved", SUCCESS_DISMISS_MS);
    } catch (e) {
      error = errorMessage(e);
    }
    savingName = false;
  }

  function handleNameKeydown(e: KeyboardEvent) {
    if (e.key === "Enter") {
      saveName();
    }
  }

  function startEditingModel() {
    editedModel = $agentGraph?.default_model || "";
    editingModel = true;
    requestAnimationFrame(() => {
      modelInput?.focus();
      modelInput?.select();
    });
  }

  async function saveModel() {
    if (!$currentAgentId) {
      editingModel = false;
      return;
    }
    const newModel = editedModel.trim() || undefined;
    const currentModel = $agentGraph?.default_model || undefined;
    if (newModel === currentModel) {
      editingModel = false;
      return;
    }
    savingModel = true;
    try {
      // Send the updated graph to handle both file-based and stored agents
      const updatedGraph = $agentGraph ? { ...$agentGraph, default_model: newModel || null } : null;
      await api.updateAgent($currentAgentId, {
        default_model: newModel,
        graph_json: updatedGraph ? JSON.stringify(updatedGraph) : undefined,
      });
      await loadAgents();
      if (updatedGraph) {
        agentGraph.set(updatedGraph);
      }
      editingModel = false;
      pushToast("Model saved", SUCCESS_DISMISS_MS);
    } catch (e) {
      error = errorMessage(e);
    }
    savingModel = false;
  }

  async function selectStartSpeaker(speaker: StartSpeaker) {
    if (!$currentAgentId) return;
    const override = startSpeakerOverrideFor(speaker, inheritedStartSpeaker.speaker);
    if (override === startSpeakerOverride) return;
    savingStartSpeaker = true;
    try {
      await api.updateStartSpeaker($currentAgentId, override);
      await loadAgents();
      pushToast("Speaks first saved", SUCCESS_DISMISS_MS);
    } catch (e) {
      error = errorMessage(e);
    }
    savingStartSpeaker = false;
  }

  function handleModelKeydown(e: KeyboardEvent) {
    if (e.key === "Enter") {
      saveModel();
    }
  }

  async function refreshFromFile() {
    if (!$currentAgentId) return;
    refreshing = true;
    try {
      await refreshAgent($currentAgentId);
    } catch (e) {
      error = errorMessage(e);
    }
    refreshing = false;
  }

  async function syncToSource() {
    if (!$currentAgentId || !$agentGraph || !syncStatus?.can_sync) return;
    syncing = true;
    syncError = "";
    syncSuccess = false;
    try {
      await api.syncToPlatform($currentAgentId, $agentGraph);
      syncSuccess = true;
      setTimeout(() => { syncSuccess = false; }, 3000);
    } catch (e) {
      syncError = errorMessage(e);
    }
    syncing = false;
  }

  function startEditingGeneralPrompt() {
    editedGeneralPrompt = String($agentGraph?.source_metadata?.general_prompt ?? "");
    editingGeneralPrompt = true;
    requestAnimationFrame(() => {
      generalPromptTextarea?.focus();
    });
  }

  async function saveGeneralPrompt() {
    if (!$currentAgentId) {
      editingGeneralPrompt = false;
      return;
    }
    const current = String($agentGraph?.source_metadata?.general_prompt ?? "");
    if (editedGeneralPrompt === current) {
      editingGeneralPrompt = false;
      return;
    }
    savingGeneralPrompt = true;
    try {
      const result = await api.updatePrompt($currentAgentId, { kind: "general_prompt" }, editedGeneralPrompt);
      agentGraph.set(result);
      editingGeneralPrompt = false;
      generalPromptSaved = true;
      setTimeout(() => { generalPromptSaved = false; }, 2000);
    } catch (e) {
      error = errorMessage(e);
    }
    savingGeneralPrompt = false;
  }

  function isLogicNode(node: import("../lib/types").AgentNode): boolean {
    if (!node.transitions.length) return false;
    return node.transitions.every(t => t.condition.type === "equation" || t.condition.type === "always")
      && node.transitions.some(t => t.condition.type === "equation");
  }

  function nodeTooltipContent(nodeId: string, nodeData: import("../lib/types").AgentNode): { title: string; text: string; editable: boolean } {
    if (isLogicNode(nodeData)) {
      return {
        title: `Logic Split: ${nodeData.metadata?.name || nodeId}`,
        text: "This node routes deterministically based on variable conditions. It has no editable prompt.",
        editable: false,
      };
    }
    let text = nodeData.state_prompt;
    let title = nodeId;
    const gns = nodeData.global_node_setting;
    if (gns) {
      title = `Global: ${nodeData.metadata?.name || nodeId}`;
      text += `\n\n--- Entry condition ---\n${globalConditionText(gns)}`;
      if (gns.go_back_conditions.length > 0) {
        const goBackTexts = gns.go_back_conditions.map(gb => gb.condition.value).join("\n");
        text += `\n\n--- Go-back conditions ---\n${goBackTexts}`;
      }
    }
    return { title, text, editable: true };
  }

  function edgeTooltipContent(conditionType: string, sourceNodeId: string, targetNodeId: string, fullCondition: string): { title: string; text: string; editable: boolean } {
    const title = targetNodeId ? `${sourceNodeId} → ${targetNodeId}` : "Transition";
    if (conditionType === "always") {
      return {
        title,
        text: "This is a fallback (else) edge. It activates when no other conditions match. It has no editable prompt.",
        editable: false,
      };
    }
    return { title, text: fullCondition, editable: true };
  }

  function handleChildError(msg: string) {
    error = msg;
  }
</script>

<svelte:window onkeydown={handleKeydown} />

{#snippet dangerZone()}
  <section class="danger-zone">
    <h3>Danger Zone</h3>
    <button class="danger" onclick={deleteCurrentAgent}>
      Delete Agent
    </button>
  </section>
{/snippet}

<div class="agent-view">
  {#if !$currentAgent}
    <p class="placeholder">No agent selected.</p>
  {:else if $agentGraph}
    <ViewToolbar>
      {#snippet leading()}
        {#if editingName}
          <input
            type="text"
            class="name-input"
            bind:value={editedName}
            bind:this={nameInput}
            onblur={saveName}
            onkeydown={handleNameKeydown}
            disabled={savingName}
          />
        {:else}
          <button class="editable editable-name" onclick={startEditingName} title={$currentAgent.name}>
            {$currentAgent.name}
          </button>
        {/if}
      {/snippet}
      {#snippet actions()}
        <div class="toolbar-group">
          <div class="session-item"><ChatView /></div>
          <div class="session-item"><CallView /></div>
        </div>
        <span class="toolbar-divider" aria-hidden="true"></span>
        <div class="toolbar-group">
          <button onclick={() => openHistory()} title="Open the version history">
            History{#if currentVersion}<span class="version-tag">v{currentVersion.number}</span>{/if}
          </button>
          <button onclick={() => (showImportCallsModal = true)}>Import calls…</button>
          <button onclick={() => (showExportModal = true)}>Export…</button>
          {#if syncStatus?.can_sync}
            <button onclick={syncToSource} disabled={syncing}>
              {#if syncing}
                Syncing…
              {:else if syncSuccess}
                Synced
              {:else}
                Sync to {sourceTypeName(syncStatus.platform || "")}
              {/if}
            </button>
          {/if}
        </div>
      {/snippet}
    </ViewToolbar>

    <dl class="agent-settings">
      <dt>Source</dt>
      <dd>{sourceFormat?.format}</dd>
      <dd class="detail">
        {#if sourceFormat?.label}
          <span>labelled “{sourceFormat.label}”</span>
          <span aria-hidden="true">·</span>
        {/if}
        {#if $currentAgent.source_path}
          <span>linked file</span>
          <span class="mono source-path" title={$currentAgent.source_path}>
            {shortPath($currentAgent.source_path)}
          </span>
          <button
            class="inline-btn"
            onclick={refreshFromFile}
            disabled={refreshing}
            title="Reload agent from {$currentAgent.source_path}"
          >
            {refreshing ? "Reloading…" : "Reload"}
          </button>
        {:else}
          <span>stored in voicetest</span>
        {/if}
      </dd>

      <dt>Model</dt>
      <dd>
        {#if editingModel}
          <input
            type="text"
            class="mono model-input"
            bind:value={editedModel}
            bind:this={modelInput}
            onblur={saveModel}
            onkeydown={handleModelKeydown}
            disabled={savingModel}
            placeholder={modelInfo?.effective ?? "e.g. openai/gpt-4o"}
          />
        {:else}
          <button
            class="editable mono model-value"
            class:unused={modelStatus && !modelStatus.agentInUse}
            class:unset={!$agentGraph.default_model}
            onclick={startEditingModel}
            title="Click to set this agent's model"
          >
            {$agentGraph.default_model || "not set"}
          </button>
        {/if}
      </dd>
      <dd class="detail">
        {#if modelStatus}
          <span>{modelStatus.note}</span>
          {#if modelStatus.other}
            <span class="mono other-model" class:unused={!modelStatus.other.inUse}>{modelStatus.other.model}</span>
          {/if}
          {#if modelStatus.mentionsSettings}
            <span aria-hidden="true">·</span>
            <button class="inline-btn" onclick={() => currentView.set("settings")}>Settings</button>
          {/if}
        {/if}
      </dd>

      <dt>Speaks first</dt>
      <dd>
        <StartSpeakerToggle
          value={startSpeakerOverride ?? inheritedStartSpeaker.speaker}
          onselect={selectStartSpeaker}
          disabled={savingStartSpeaker}
        />
      </dd>
      <dd class="detail">{startSpeakerHint}</dd>

      <dt>Nodes</dt>
      <dd>{Object.keys($agentGraph.nodes).length}</dd>
      <dd class="detail">starts at <span class="mono">{$agentGraph.entry_node_id}</span></dd>
    </dl>
    {#if error}
      <p class="error-message">{error}</p>
    {/if}
    {#if syncError}
      <p class="error-message">{syncError}</p>
    {/if}

    <section class="general-prompt">
      <div class="prompt-header">
        <h3>General Prompt</h3>
        {#if savingGeneralPrompt}
          <span class="save-indicator">Saving...</span>
        {:else if generalPromptSaved}
          <span class="save-indicator saved">Saved</span>
        {/if}
      </div>
      {#if editingGeneralPrompt}
        <textarea
          class="prompt-textarea"
          bind:value={editedGeneralPrompt}
          bind:this={generalPromptTextarea}
          onblur={saveGeneralPrompt}
          disabled={savingGeneralPrompt}
          rows="10"
        ></textarea>
      {:else}
        <button
          class="prompt-text clickable"
          onclick={startEditingGeneralPrompt}
          title="Click to edit"
        >{$agentGraph.source_metadata?.general_prompt || "(No general prompt — click to add)"}</button>
      {/if}
    </section>

    <ExportModal bind:show={showExportModal} onerror={handleChildError} />
    <ImportCallsModal bind:show={showImportCallsModal} onerror={handleChildError} />

    <section class="graph-section">
      <div class="graph-header">
        <h3>Agent Graph</h3>
        <div class="zoom-controls">
          <button onclick={zoomOut} title="Zoom out" aria-label="Zoom out"><Icon icon={ZoomOut} /></button>
          <span class="zoom-level">{Math.round(zoomLevel * 100)}%</span>
          <button onclick={zoomIn} title="Zoom in" aria-label="Zoom in"><Icon icon={ZoomIn} /></button>
          <button onclick={fitToView} title="Fit the graph in view"><Icon icon={Maximize} /> Fit</button>
          <button onclick={resetZoom} title="Reset zoom"><Icon icon={RotateCcw} /> Reset</button>
        </div>
      </div>
      {#if $plotFocus}
        <div class="plot-focus" role="status">
          <span>Highlighting the anchors of a finding: {$plotFocus.label.length > 90 ? `${$plotFocus.label.slice(0, 89)}…` : $plotFocus.label}</span>
          <a href={`#/agent/${$currentAgentId}/findings/${$plotFocus.findingId}`}>Open finding</a>
          <button class="btn-sm" onclick={() => plotFocus.set(null)}>Clear</button>
        </div>
      {/if}
      <PlotLegend
        bind:overlays={overlayToggles}
        bind:diffFrom
        bind:diffTo
        {versions}
        notes={legendNotes}
      />
      {#if plotError}
        <div class="plot-error" role="alert">
          <p>The agent graph could not be drawn.</p>
          <p class="error-detail">{plotError}</p>
          <button class="btn-sm" onclick={retryRender}>Try again</button>
        </div>
      {/if}
      <!-- svelte-ignore a11y_no_static_element_interactions -->
      <div
        class="mermaid-container"
        class:panning={isPanning}
        bind:this={mermaidContainer}
        onwheel={handleWheel}
        onmousedown={handleMouseDown}
        onmousemove={handleMouseMove}
        onmouseup={handleMouseUp}
        onmouseleave={handleMouseUp}
        ontouchstart={handleTouchStart}
        ontouchmove={handleTouchMove}
        ontouchend={handleTouchEnd}
      >
        <div id="agent-plot" class="mermaid-content" class:read-only={readOnlyPlot} style="transform: translate({panX}px, {panY}px) scale({zoomLevel}); transform-origin: 0 0;">
          {@html mermaidSvg}
        </div>
        {#if showZoomHint}
          <div class="zoom-hint" aria-hidden="true"><span>Hold {ZOOM_KEY} and scroll to zoom</span></div>
        {/if}
      </div>
    </section>

    {#if $currentAgentId}
      <MetadataEditor agentId={$currentAgentId} onerror={handleChildError} />
    {/if}

    {#if tooltip.show}
      <button
        type="button"
        class="node-tooltip"
        class:clickable={tooltip.nodeId !== "" || (tooltip.sourceNodeId !== "" && tooltip.targetNodeId !== "")}
        style="left: {tooltip.x}px; top: {tooltip.y}px;"
        onmouseenter={cancelHideTooltip}
        onmouseleave={scheduleHideTooltip}
        onclick={() => {
          const nid = tooltip.nodeId;
          const src = tooltip.sourceNodeId;
          const tgt = tooltip.targetNodeId;
          const edge = tooltip.edgeId;
          const text = tooltip.text;
          tooltip = { ...tooltip, show: false };
          if (nid) {
            const nodeData = $agentGraph?.nodes[nid];
            if (nodeData) {
              nodePromptModal?.open(nid, nodeData.state_prompt);
            }
          } else if (src && tgt) {
            transitionModal?.open(src, tgt, text, edge);
          }
        }}
      >
        {#if tooltip.title}
          <div class="tooltip-title">{tooltip.title}</div>
        {/if}
        <div class="tooltip-text">{tooltip.text}</div>
      </button>
    {/if}

    {#if $currentAgentId}
      <NodePromptModal
        bind:this={nodePromptModal}
        agentId={$currentAgentId}
        onerror={handleChildError}
      />
      <TransitionModal
        bind:this={transitionModal}
        agentId={$currentAgentId}
        onerror={handleChildError}
      />
    {/if}

    {@render dangerZone()}
  {:else if $agentGraphLoading}
    <p class="placeholder">Loading…</p>
  {:else}
    <ViewToolbar>
      {#snippet leading()}
        <span class="editable-name">{$currentAgent.name}</span>
      {/snippet}
    </ViewToolbar>

    <section class="graph-unavailable">
      <h3>Graph unavailable</h3>
      <p>This agent's flow could not be loaded.</p>
      {#if $currentAgent.source_path}
        <p class="source-path">Linked source file: <code>{$currentAgent.source_path}</code></p>
        <p>If the file was moved or deleted, restore it to view and edit the flow.</p>
      {/if}
      {#if $agentGraphError}
        <p class="error-detail">{$agentGraphError}</p>
      {/if}
    </section>

    {@render dangerZone()}
  {/if}
</div>

<style>
  .agent-view {
    width: 100%;
    overflow-y: auto;
    flex: 1;
  }

  .graph-unavailable {
    margin: 1rem 0;
    padding: 1rem;
    border: 1px solid var(--warning-border, #e0b000);
    border-radius: 6px;
    background: var(--warning-bg, rgba(224, 176, 0, 0.08));
  }

  .graph-unavailable .source-path code {
    word-break: break-all;
  }

  .graph-unavailable .error-detail {
    font-family: monospace;
    word-break: break-all;
  }



  .editable {
    background: none;
    border: none;
    border-radius: var(--radius-sm);
    padding: 0.1rem 0.35rem;
    margin: -0.1rem -0.35rem;
    font-size: var(--text-sm);
    color: var(--text-primary);
    text-align: left;
    cursor: pointer;
  }

  .editable:hover {
    background: var(--bg-hover);
    color: var(--text-primary);
  }

  .editable::after {
    content: " ✎";
    color: var(--text-muted);
    opacity: 0;
    transition: opacity 0.15s;
  }

  .editable:hover::after {
    opacity: 1;
  }

  .editable-name,
  .name-input {
    flex: 1 1 16rem;
    min-width: 0;
    font-size: 1rem;
    font-weight: 600;
    line-height: 1.25;
    color: var(--text-primary);
  }

  .editable-name {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .name-input {
    padding: 0.1rem 0.35rem;
    margin: -0.1rem -0.35rem;
    border: 1px solid var(--accent);
    border-radius: var(--radius-sm);
    background: var(--bg-secondary);
    outline: none;
    min-width: 200px;
  }




  .source-path {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    min-width: 0;
  }

  .inline-btn {
    padding: 0 var(--space-2);
    font-size: var(--text-xs);
    line-height: 1.6;
    border-radius: var(--radius-sm);
  }

  .inline-btn:disabled {
    opacity: 0.6;
    cursor: default;
  }

  .agent-settings {
    display: grid;
    grid-template-columns: max-content max-content 1fr;
    align-items: baseline;
    gap: var(--space-3) 1.5rem;
    margin: 0 0 1.5rem;
    padding: var(--space-4);
    background: var(--bg-secondary);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
    font-size: var(--text-sm);
  }

  .agent-settings dt {
    color: var(--text-secondary);
  }

  .agent-settings dd {
    margin: 0;
    min-width: 0;
  }

  .agent-settings .detail {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: var(--space-2);
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  @media (max-width: 640px) {

    .agent-settings {
      grid-template-columns: max-content 1fr;
      row-gap: var(--space-1);
    }

    .agent-settings dt:not(:first-child) {
      margin-top: var(--space-2);
    }

    .agent-settings .detail {
      grid-column: 2;
    }
  }

  .mono {
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 0.95em;
  }

  .model-value.unset {
    color: var(--text-muted);
    font-style: italic;
  }

  .model-value.unused:not(.unset),
  .other-model.unused {
    text-decoration: line-through;
    color: var(--text-muted);
  }

  .other-model:not(.unused) {
    color: var(--text-primary);
  }

  .model-input {
    padding: 0.1rem 0.35rem;
    margin: -0.1rem -0.35rem;
    border: 1px solid var(--accent);
    border-radius: var(--radius-sm);
    background: var(--bg-tertiary);
    color: var(--text-primary);
    outline: none;
    min-width: 180px;
  }

  h3 {
    margin-top: 0;
    font-size: 1rem;
    color: var(--text-secondary);
  }

  .placeholder {
    color: var(--text-secondary);
    font-style: italic;
  }

  .general-prompt {
    margin-bottom: 1.5rem;
    padding: var(--space-4);
    background: var(--bg-secondary);
    border: 1px solid var(--border-color);
    border-radius: var(--radius-md);
  }

  .prompt-header {
    display: flex;
    align-items: center;
    gap: 0.75rem;
  }

  .prompt-text {
    margin: 0;
    white-space: pre-wrap;
    word-wrap: break-word;
    font-size: var(--text-sm);
    color: var(--text-secondary);
    line-height: 1.5;
    max-height: 300px;
    overflow-y: auto;
  }

  .prompt-text.clickable {
    cursor: pointer;
    padding: 0.5rem;
    margin: -0.5rem;
    border-radius: var(--radius-sm);
    transition: background 0.15s;
    background: none;
    border: none;
    font-family: monospace;
    text-align: left;
    width: 100%;
    color: var(--text-secondary);
  }

  .prompt-text.clickable:hover {
    background: var(--bg-hover);
  }

  .prompt-textarea {
    width: 100%;
    min-height: 120px;
    padding: 0.5rem;
    font-family: monospace;
    font-size: var(--text-sm);
    line-height: 1.5;
    background: var(--bg-tertiary);
    color: var(--text-primary);
    border: 1px solid var(--accent-color, #6366f1);
    border-radius: var(--radius-sm);
    resize: vertical;
    outline: none;
  }

  .prompt-textarea:disabled {
    opacity: 0.6;
  }

  /* Each session widget renders its button + any error/status indicator
     stacked vertically inside its own column. The min/max-width caps prevent
     status changes (Connecting spinner, error-inline, quota-banner) from
     pushing the data cluster horizontally. */
  .session-item {
    display: flex;
    flex-direction: column;
    align-items: stretch;
    gap: 0.25rem;
    min-width: 9rem;
    max-width: 14rem;
  }

  .error-message {
    color: #f87171;
    background: rgba(248, 113, 113, 0.1);
    border: 1px solid rgba(248, 113, 113, 0.4);
    border-radius: var(--radius-md);
    padding: 0.75rem 1rem;
    margin: 0 0 1rem 0;
    font-size: var(--text-sm);
  }

  .graph-section {
    background: var(--bg-secondary);
    padding: 1rem;
    border-radius: var(--radius-md);
    border: 1px solid var(--border-color);
    margin-bottom: 1rem;
  }

  .graph-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 0.75rem;
  }

  .graph-header h3 {
    margin: 0;
  }

  .zoom-controls {
    display: flex;
    align-items: center;
    gap: 0.5rem;
  }

  .zoom-controls button {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: var(--space-1);
    padding: 0.25rem 0.5rem;
    font-size: 0.85rem;
    min-width: 2rem;
  }

  .plot-focus {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
    padding: var(--space-2) var(--space-3);
    margin-bottom: var(--space-2);
    border: 1px solid var(--plot-finding);
    border-radius: var(--radius-md);
    font-size: var(--text-sm);
  }

  .plot-focus a {
    color: var(--accent-blue);
  }

  .plot-error {
    margin-bottom: var(--space-3);
    padding: var(--space-3);
    border: 1px solid var(--danger-border);
    border-radius: var(--radius-md);
    background: var(--danger-bg-hover);
    color: var(--text-primary);
    font-size: var(--text-sm);
  }

  .plot-error p {
    margin: 0 0 var(--space-2);
  }

  .plot-error .error-detail {
    font-family: monospace;
    color: var(--text-secondary);
    word-break: break-word;
  }

  #agent-plot :global(.node.nt_conversation > .label-container),
  #agent-plot :global(.node.nt_conversation > .label-container > path) {
    stroke: var(--plot-conversation);
  }

  #agent-plot :global(.node.nt_logic > .label-container) {
    stroke: var(--plot-logic);
  }

  #agent-plot :global(.node.nt_extract > .label-container) {
    stroke: var(--plot-extract);
  }

  #agent-plot :global(.node.nt_function > .label-container) {
    stroke: var(--plot-function);
  }

  #agent-plot :global(.node.nt_end > .label-container),
  #agent-plot :global(.node.nt_end > .label-container > path) {
    stroke: var(--plot-end);
  }

  #agent-plot :global(.node.nt_transfer > .label-container) {
    stroke: var(--plot-transfer);
  }

  #agent-plot :global(.node.nt_global > .label-container) {
    stroke: var(--plot-global);
    stroke-width: 3px;
  }

  #agent-plot :global(.node.nt_entry > .label-container) {
    stroke: var(--plot-entry);
    stroke-width: 3px;
  }

  #agent-plot :global(.node.nt_global_entry > .label-container),
  #agent-plot :global(.node.nt_go_back > .label-container),
  #agent-plot :global(.node.nt_go_back > .label-container > path) {
    stroke: var(--plot-global);
    stroke-dasharray: 4 3;
    fill: transparent;
  }

  #agent-plot :global(.node.nt_end_call > .label-container) {
    stroke: var(--plot-end);
    fill: color-mix(in srgb, var(--plot-end) 25%, transparent);
  }

  #agent-plot :global(path.ek-prompt) {
    stroke: var(--plot-edge-prompt);
  }

  #agent-plot :global(path.ek-equation) {
    stroke: var(--plot-edge-equation);
  }

  #agent-plot :global(path.ek-always) {
    stroke: var(--plot-edge-always);
  }

  #agent-plot :global(path.ek-go_back),
  #agent-plot :global(path.ek-global_entry) {
    stroke: var(--plot-edge-go-back);
    stroke-dasharray: 5 4;
  }

  #agent-plot :global(.node.ov-covered > .label-container),
  #agent-plot :global(.node.ov-covered > .label-container > path) {
    fill: color-mix(in srgb, var(--plot-covered) 22%, transparent);
  }

  #agent-plot :global(.node.ov-uncovered) {
    opacity: 0.55;
  }

  #agent-plot :global(path.ov-uncovered) {
    opacity: 0.4;
  }

  #agent-plot :global(path.ov-covered) {
    stroke: var(--plot-covered);
    stroke-width: 2.5px;
  }

  #agent-plot :global(.node.ov-finding > .label-container),
  #agent-plot :global(.node.ov-finding > .label-container > path) {
    stroke: var(--plot-finding);
    stroke-width: 3px;
  }

  #agent-plot :global(path.ov-finding) {
    stroke: var(--plot-finding);
    stroke-width: 3px;
  }

  #agent-plot :global(.node.ov-stale > .label-container),
  #agent-plot :global(.node.ov-stale > .label-container > path),
  #agent-plot :global(path.ov-stale) {
    stroke-dasharray: 2 3;
  }

  #agent-plot :global(.node.ov-added > .label-container),
  #agent-plot :global(.node.ov-added > .label-container > path),
  #agent-plot :global(path.ov-added) {
    stroke: var(--plot-diff-added);
    stroke-width: 3px;
  }

  #agent-plot :global(.node.ov-changed > .label-container),
  #agent-plot :global(.node.ov-changed > .label-container > path),
  #agent-plot :global(path.ov-changed) {
    stroke: var(--plot-diff-changed);
    stroke-width: 3px;
  }

  #agent-plot :global(.plot-badge rect) {
    fill: var(--plot-covered);
  }

  #agent-plot :global(.plot-badge text) {
    fill: var(--plot-badge-text);
    font-size: 11px;
    font-weight: 600;
  }

  #agent-plot :global(.plot-badge.ov-badge-uncovered rect) {
    fill: var(--plot-uncovered);
  }

  #agent-plot :global(.plot-badge.ov-badge-finding rect) {
    fill: var(--plot-finding);
  }

  #agent-plot :global(.plot-badge.ov-badge-stale rect) {
    fill: var(--plot-stale);
  }

  .mermaid-content.read-only :global(.node),
  .mermaid-content.read-only :global(.edgeLabel) {
    cursor: default;
  }

  .zoom-level {
    font-size: 0.8rem;
    color: var(--text-secondary);
    min-width: 3rem;
    text-align: center;
  }

  .mermaid-container {
    position: relative;
    overflow: hidden;
    height: calc(100dvh - 11rem);
    min-height: 400px;
    cursor: grab;
    user-select: none;
    touch-action: none;
  }

  .zoom-hint {
    position: absolute;
    inset: 0;
    display: flex;
    align-items: center;
    justify-content: center;
    pointer-events: none;
    background: rgb(0 0 0 / 20%);
  }

  .zoom-hint span {
    padding: var(--space-2) var(--space-4);
    border-radius: var(--radius-md);
    font-size: var(--text-sm);
    font-weight: 600;
    color: #fff;
    background: rgb(0 0 0 / 70%);
  }

  .mermaid-container.panning {
    cursor: grabbing;
  }

  .mermaid-content {
    display: inline-block;
    min-width: 100%;
    height: 100%;
  }

  .mermaid-content :global(svg) {
    display: block;
    min-height: 100%;
    width: auto;
  }

  .mermaid-container :global(.node) {
    cursor: pointer;
  }

  .mermaid-container :global(.edgeLabel) {
    cursor: pointer;
  }

  .node-tooltip {
    position: fixed;
    transform: translate(-50%, -100%);
    background: var(--bg-tertiary);
    border: 1px solid var(--border-color);
    border-radius: 6px;
    padding: 0.75rem;
    max-width: 500px;
    max-height: 400px;
    overflow-y: auto;
    font-size: 0.85rem;
    line-height: 1.4;
    white-space: pre-wrap;
    box-shadow: 0 4px 12px rgba(0, 0, 0, 0.3);
    z-index: 100;
    text-align: left;
    font-family: inherit;
    color: inherit;
  }

  .tooltip-title {
    font-weight: 600;
    margin-bottom: 0.5rem;
    padding-bottom: 0.5rem;
    border-bottom: 1px solid var(--border-color);
    color: var(--text-primary);
  }

  .tooltip-text {
    color: var(--text-secondary);
  }

  .node-tooltip.clickable {
    cursor: pointer;
  }

  .node-tooltip.clickable:hover {
    border-color: var(--accent-color, #6366f1);
  }

  .danger-zone {
    background: var(--bg-secondary);
    padding: var(--space-4);
    border-radius: var(--radius-md);
    border: 1px solid var(--danger-border);
  }

  .danger-zone h3 {
    color: var(--danger-text);
  }

  .danger {
    background: transparent;
    color: var(--danger-text);
    border: 1px solid var(--border-color);
  }

  .danger:hover {
    background: var(--danger-bg-hover);
    border-color: var(--danger-border);
  }



  .version-tag {
    margin-left: var(--space-2);
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: var(--text-xs);
    color: var(--text-secondary);
  }
</style>
