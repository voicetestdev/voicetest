import type { AgentCoverage, AgentPlot, FindingAnchor, GraphChange, PlotEdge, PlotNode } from "./types";

const SVG_NS = "http://www.w3.org/2000/svg";
const OVERLAY_CLASS_PREFIX = "ov-";
const BADGE_CLASS = "plot-badge";
const BADGE_HEIGHT = 16;
const BADGE_CHAR_WIDTH = 7;
const BADGE_PADDING = 5;
const BADGE_GAP = 3;
const NODE_ID_PATTERN = /flowchart-([A-Za-z0-9_]+)-\d+$/;
const PLOT_ELEMENT_SELECTOR = ".node, [data-id]";

export type OverlayLayer = "coverage" | "findings" | "diff";

export type OverlayTone = "covered" | "uncovered" | "finding" | "stale" | "added" | "changed";

export interface OverlayMark {
  tone: OverlayTone;
  count?: number;
  stale?: boolean;
  title?: string;
}

export interface Overlay {
  layer: OverlayLayer;
  nodes: Record<string, OverlayMark>;
  edges: Record<string, OverlayMark>;
}

export interface DiffOverlay extends Overlay {
  unplaced: GraphChange[];
}

export type PlotTarget = { kind: "node"; node: PlotNode } | { kind: "edge"; edge: PlotEdge };

export interface PlotIndex {
  nodesByMid: Map<string, PlotNode>;
  edgesByMid: Map<string, PlotEdge>;
  nodeMids: Map<string, string>;
  edgeMids: Map<string, string[]>;
}

export interface Box {
  x: number;
  y: number;
  width: number;
  height: number;
}

export function indexPlot(plot: Pick<AgentPlot, "nodes" | "edges">): PlotIndex {
  const nodeMids = new Map<string, string>();
  const edgeMids = new Map<string, string[]>();
  for (const node of plot.nodes) {
    if (node.id !== null) nodeMids.set(node.id, node.mid);
  }
  for (const edge of plot.edges) {
    if (edge.id === null) continue;
    edgeMids.set(edge.id, [...(edgeMids.get(edge.id) ?? []), edge.mid]);
  }
  return {
    nodesByMid: new Map(plot.nodes.map((n) => [n.mid, n])),
    edgesByMid: new Map(plot.edges.map((e) => [e.mid, e])),
    nodeMids,
    edgeMids,
  };
}

export function nodeMidOf(element: Element): string | null {
  return element.getAttribute("data-id") ?? element.id.match(NODE_ID_PATTERN)?.[1] ?? null;
}

export function plotTarget(element: Element, index: PlotIndex): PlotTarget | null {
  let current: Element | null = element.closest(PLOT_ELEMENT_SELECTOR);
  while (current) {
    if (current.classList.contains("node")) {
      const node = index.nodesByMid.get(nodeMidOf(current) ?? "");
      if (node) return { kind: "node", node };
    } else {
      const edge = index.edgesByMid.get(current.getAttribute("data-id") ?? "");
      if (edge) return { kind: "edge", edge };
    }
    current = current.parentElement?.closest(PLOT_ELEMENT_SELECTOR) ?? null;
  }
  return null;
}

function elementsFor(root: ParentNode, mid: string): Element[] {
  return Array.from(root.querySelectorAll(`[data-id="${mid.replace(/["\\]/g, "\\$&")}"]`));
}

export function nodeElementsByMid(root: ParentNode): Map<string, Element> {
  const elements = new Map<string, Element>();
  root.querySelectorAll(".node").forEach((el) => {
    const mid = nodeMidOf(el);
    if (mid !== null && !elements.has(mid)) elements.set(mid, el);
  });
  return elements;
}

export function edgeElements(root: ParentNode, mid: string): { path: Element | null; label: Element | null } {
  const elements = elementsFor(root, mid).filter((el) => !el.classList.contains("node"));
  return {
    path: elements.find((el) => el.tagName.toLowerCase() === "path") ?? null,
    label: elements.find((el) => el.tagName.toLowerCase() === "g") ?? null,
  };
}

export function decoratePlot(root: ParentNode, plot: Pick<AgentPlot, "nodes" | "edges">): void {
  const nodes = nodeElementsByMid(root);
  for (const node of plot.nodes) {
    nodes.get(node.mid)?.classList.add("plot-node", `pt-${node.type}`);
  }
  for (const edge of plot.edges) {
    const { path, label } = edgeElements(root, edge.mid);
    for (const el of [path, label]) el?.classList.add("plot-edge", `ek-${edge.kind}`);
  }
}

export function coverageOverlay(plot: Pick<AgentPlot, "nodes" | "edges">, coverage: AgentCoverage): Overlay {
  const overlay: Overlay = { layer: "coverage", nodes: {}, edges: {} };
  const mark = (results: number, tests: number, calls: number): OverlayMark => ({
    tone: results > 0 ? "covered" : "uncovered",
    count: results,
    title: `${tests} test${tests === 1 ? "" : "s"}, ${calls} call${calls === 1 ? "" : "s"}`,
  });
  for (const node of plot.nodes) {
    if (node.id === null) continue;
    const entry = coverage.nodes[node.id];
    overlay.nodes[node.id] = mark(entry?.results ?? 0, entry?.tests ?? 0, entry?.calls ?? 0);
  }
  for (const edge of plot.edges) {
    if (edge.id === null) continue;
    const entry = coverage.edges[edge.id];
    overlay.edges[edge.id] = mark(entry?.results ?? 0, entry?.tests ?? 0, entry?.calls ?? 0);
  }
  return overlay;
}

export function findingsOverlay(coverage: AgentCoverage): Overlay {
  const overlay: Overlay = { layer: "findings", nodes: {}, edges: {} };
  const fill = (source: AgentCoverage["nodes"], target: Record<string, OverlayMark>) => {
    for (const [id, entry] of Object.entries(source)) {
      const total = entry.open_findings + entry.stale_findings;
      if (total === 0) continue;
      target[id] = {
        tone: entry.open_findings > 0 ? "finding" : "stale",
        count: total,
        stale: entry.stale_findings > 0,
        title:
          entry.stale_findings > 0
            ? `${entry.open_findings} open, ${entry.stale_findings} with stale anchors`
            : `${entry.open_findings} open`,
      };
    }
  };
  fill(coverage.nodes, overlay.nodes);
  fill(coverage.edges, overlay.edges);
  return overlay;
}

export function anchorsOverlay(anchors: FindingAnchor[]): Overlay {
  const overlay: Overlay = { layer: "findings", nodes: {}, edges: {} };
  for (const anchor of anchors) {
    const stale = anchor.resolution?.status === "stale";
    const mark: OverlayMark = {
      tone: stale ? "stale" : "finding",
      stale,
      title: stale ? "This finding's anchor (stale)" : "This finding's anchor",
    };
    if (anchor.kind === "edge_condition" && anchor.edge_id) overlay.edges[anchor.edge_id] = mark;
    else if (anchor.kind === "go_back" && anchor.go_back_id) overlay.edges[anchor.go_back_id] = mark;
    else if (anchor.node_id) overlay.nodes[anchor.node_id] = mark;
  }
  return overlay;
}

export function diffOverlay(changes: GraphChange[]): DiffOverlay {
  const overlay: DiffOverlay = { layer: "diff", nodes: {}, edges: {}, unplaced: [] };
  for (const change of changes) {
    switch (change.kind) {
      case "node_added":
        if (change.node_id) overlay.nodes[change.node_id] = { tone: "added", title: "Added" };
        break;
      case "edge_added":
        if (change.edge_id) overlay.edges[change.edge_id] = { tone: "added", title: "Added" };
        break;
      case "node_prompt":
      case "global_entry":
        if (change.node_id && !overlay.nodes[change.node_id]) {
          overlay.nodes[change.node_id] = { tone: "changed", title: "Changed" };
        }
        break;
      case "edge_condition":
        if (change.edge_id && !overlay.edges[change.edge_id]) {
          overlay.edges[change.edge_id] = { tone: "changed", title: "Changed" };
        }
        break;
      case "go_back":
        if (change.go_back_id) overlay.edges[change.go_back_id] = { tone: "changed", title: "Changed" };
        break;
      default:
        overlay.unplaced.push(change);
    }
  }
  return overlay;
}

export function clearOverlays(root: ParentNode): void {
  root.querySelectorAll(`.${BADGE_CLASS}`).forEach((badge) => badge.remove());
  root.querySelectorAll(PLOT_ELEMENT_SELECTOR).forEach((el) => {
    const stale = Array.from(el.classList).filter((c) => c.startsWith(OVERLAY_CLASS_PREFIX));
    el.classList.remove(...stale);
  });
}

export function safeBBox(element: Element): Box {
  const graphics = element as Element & { getBBox?: () => Box };
  if (typeof graphics.getBBox !== "function") return { x: 0, y: 0, width: 0, height: 0 };
  try {
    const { x, y, width, height } = graphics.getBBox();
    return { x, y, width, height };
  } catch {
    return { x: 0, y: 0, width: 0, height: 0 };
  }
}

export function drawBadge(host: Element, text: string, tone: OverlayTone, slot: number, title?: string): Element {
  const doc = host.ownerDocument;
  const box = safeBBox(host);
  const width = text.length * BADGE_CHAR_WIDTH + BADGE_PADDING * 2;
  const x = box.x + box.width - width / 2 - slot * (width + BADGE_GAP);
  const y = box.y - BADGE_HEIGHT / 2;

  const badge = doc.createElementNS(SVG_NS, "g");
  badge.setAttribute("class", `${BADGE_CLASS} ${OVERLAY_CLASS_PREFIX}badge-${tone}`);
  badge.setAttribute("transform", `translate(${x}, ${y})`);
  if (title) {
    const tooltip = doc.createElementNS(SVG_NS, "title");
    tooltip.textContent = title;
    badge.appendChild(tooltip);
  }
  const rect = doc.createElementNS(SVG_NS, "rect");
  rect.setAttribute("width", String(width));
  rect.setAttribute("height", String(BADGE_HEIGHT));
  rect.setAttribute("rx", String(BADGE_HEIGHT / 2));
  const label = doc.createElementNS(SVG_NS, "text");
  label.setAttribute("x", String(width / 2));
  label.setAttribute("y", String(BADGE_HEIGHT / 2));
  label.setAttribute("text-anchor", "middle");
  label.setAttribute("dominant-baseline", "central");
  label.textContent = text;
  badge.append(rect, label);
  host.appendChild(badge);
  return badge;
}

function markElements(elements: (Element | null)[], mark: OverlayMark, layer: OverlayLayer): void {
  for (const el of elements) {
    if (!el) continue;
    el.classList.add(`${OVERLAY_CLASS_PREFIX}${layer}`, `${OVERLAY_CLASS_PREFIX}${mark.tone}`);
    if (mark.stale) el.classList.add(`${OVERLAY_CLASS_PREFIX}stale`);
  }
}

export function applyOverlays(root: ParentNode, plot: Pick<AgentPlot, "nodes" | "edges">, overlays: Overlay[]): void {
  clearOverlays(root);
  const index = indexPlot(plot);
  const nodes = nodeElementsByMid(root);
  overlays.forEach((overlay, slot) => {
    for (const [nodeId, mark] of Object.entries(overlay.nodes)) {
      const mid = index.nodeMids.get(nodeId);
      const el = mid ? nodes.get(mid) : null;
      if (!el) continue;
      markElements([el], mark, overlay.layer);
      if (mark.count !== undefined) drawBadge(el, String(mark.count), mark.tone, slot, mark.title);
    }
    for (const [edgeId, mark] of Object.entries(overlay.edges)) {
      for (const mid of index.edgeMids.get(edgeId) ?? []) {
        const { path, label } = edgeElements(root, mid);
        markElements([path, label], mark, overlay.layer);
        if (label && mark.count !== undefined) {
          drawBadge(label, String(mark.count), mark.tone, slot, mark.title);
        }
      }
    }
  });
}

export function fitTransform(
  viewport: { width: number; height: number },
  content: { width: number; height: number },
  limits: { min: number; max: number; padding: number } = { min: 0.25, max: 3, padding: 16 },
): { zoom: number; panX: number; panY: number } {
  if (content.width <= 0 || content.height <= 0 || viewport.width <= 0 || viewport.height <= 0) {
    return { zoom: 1, panX: 0, panY: 0 };
  }
  const available = {
    width: Math.max(viewport.width - limits.padding * 2, 1),
    height: Math.max(viewport.height - limits.padding * 2, 1),
  };
  const raw = Math.min(available.width / content.width, available.height / content.height);
  const zoom = Math.min(limits.max, Math.max(limits.min, raw));
  return {
    zoom,
    panX: (viewport.width - content.width * zoom) / 2,
    panY: (viewport.height - content.height * zoom) / 2,
  };
}

export function clampPan(
  viewport: { width: number; height: number },
  content: { width: number; height: number },
  pan: { panX: number; panY: number },
): { panX: number; panY: number } {
  const clamp = (value: number, room: number) => Math.min(Math.max(value, Math.min(0, room)), Math.max(0, room));
  return {
    panX: clamp(pan.panX, viewport.width - content.width),
    panY: clamp(pan.panY, viewport.height - content.height),
  };
}
