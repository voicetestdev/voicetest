import type { FindingsFilter } from "./stores";
import type { Anchor, AnchorKind, Finding, FindingStatus, PhaseUsage } from "./types";

export const ANCHOR_KIND_LABELS: Record<AnchorKind, string> = {
  general_prompt: "General prompt",
  node_prompt: "Node prompt",
  edge_condition: "Edge condition",
  global_entry: "Global entry",
  go_back: "Go-back",
  snippet: "Snippet",
  missing_edge: "Missing edge",
  dynamic_variable: "Dynamic variable",
};

export const SUMMARY_STATUSES: FindingStatus[] = ["open", "fix_proposed", "fixed", "not_reproduced"];

export const FINDING_STATUSES: FindingStatus[] = [
  "open",
  "fix_proposed",
  "fixed",
  "not_reproduced",
  "false_positive",
  "wont_fix",
];

export const NO_NODE = "";

export function anchorLabel(anchor: Anchor): string {
  switch (anchor.kind) {
    case "general_prompt":
      return "General prompt";
    case "edge_condition":
      return anchor.target_node_id
        ? `${anchor.node_id} → ${anchor.target_node_id}`
        : (anchor.edge_id ?? anchor.node_id ?? "edge");
    case "go_back":
      return `go-back ${anchor.go_back_id ?? anchor.node_id ?? ""}`.trim();
    case "global_entry":
      return `global entry ${anchor.node_id ?? ""}`.trim();
    case "snippet":
      return `snippet ${anchor.snippet_name ?? ""}`.trim();
    case "missing_edge":
      return anchor.target_node_id
        ? `missing ${anchor.node_id} → ${anchor.target_node_id}`
        : `missing edge from ${anchor.node_id ?? "?"}`;
    case "dynamic_variable":
      return `{{${anchor.variable_name ?? "?"}}}`;
    default:
      return anchor.node_id ?? anchor.kind;
  }
}

export function liveEvidence(finding: Finding) {
  return finding.evidence.filter((e) => e.withdrawn_at === null);
}

export function evidenceCount(finding: Finding): number {
  return new Set(liveEvidence(finding).flatMap((e) => (e.result_id ? [e.result_id] : []))).size;
}

export function findingSources(finding: Finding): string[] {
  return [...new Set(liveEvidence(finding).flatMap((e) => (e.source_kind ? [e.source_kind] : [])))].sort();
}

export function findingRuns(finding: Finding): string[] {
  return [...new Set(finding.evidence.flatMap((e) => (e.run_id ? [e.run_id] : [])))];
}

export function findingNodes(finding: Finding): string[] {
  return [...new Set(finding.anchors.flatMap((a) => (a.node_id ? [a.node_id] : [])))];
}

export function excerpt(text: string | null, max = 120): string {
  if (!text) return "";
  const line = text.split("\n").find((l) => l.trim()) ?? "";
  const trimmed = line.trim();
  return trimmed.length > max ? `${trimmed.slice(0, max - 1)}…` : trimmed;
}

function searchable(finding: Finding): string {
  return [
    finding.root_cause ?? "",
    ...finding.anchors.map(anchorLabel),
    ...finding.evidence.flatMap((e) => [e.test_name ?? "", e.metric_key ?? "", ...e.quotes.map((q) => q.quote)]),
  ]
    .join("\n")
    .toLowerCase();
}

export function filterFindings(findings: Finding[], filter: FindingsFilter): Finding[] {
  const text = filter.text.trim().toLowerCase();
  return findings.filter(
    (f) =>
      (!filter.status || f.status === filter.status) &&
      (!filter.anchorKind || f.anchors.some((a) => a.kind === filter.anchorKind)) &&
      (!filter.nodeId || findingNodes(f).includes(filter.nodeId)) &&
      (!filter.runId || findingRuns(f).includes(filter.runId)) &&
      (!filter.source || liveEvidence(f).some((e) => e.source_kind === filter.source)) &&
      (!text || searchable(f).includes(text)),
  );
}

export interface FindingGroup {
  key: string;
  findings: Finding[];
}

export function groupFindings(findings: Finding[], grouping: FindingsFilter["grouping"]): FindingGroup[] {
  if (grouping === "all") return [{ key: "", findings }];
  const groups = new Map<string, Finding[]>();
  for (const finding of findings) {
    const keys = grouping === "run" ? findingRuns(finding) : findingNodes(finding);
    for (const key of keys.length > 0 ? keys : [NO_NODE]) {
      groups.set(key, [...(groups.get(key) ?? []), finding]);
    }
  }
  return [...groups.entries()]
    .sort(([a], [b]) => (a === NO_NODE ? 1 : b === NO_NODE ? -1 : a.localeCompare(b)))
    .map(([key, list]) => ({ key, findings: list }));
}

export function statusCounts(findings: Finding[]): Record<string, number> {
  const counts: Record<string, number> = { total: findings.length };
  for (const f of findings) counts[f.status] = (counts[f.status] ?? 0) + 1;
  return counts;
}

export function formatDate(value: string | null | undefined): string {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export function formatTokens(total: number): string {
  return total >= 1000 ? `${(total / 1000).toFixed(1)}k` : String(total);
}

export function formatUsageTokens(usage: PhaseUsage): string {
  if (usage.unknown_calls === 0) return `${formatTokens(usage.total_tokens)} tokens`;
  if (usage.total_tokens === 0) return "tokens not reported";
  return `${formatTokens(usage.total_tokens)}+ tokens`;
}

export function formatTolerance(tolerance: number): string {
  return String(Number(tolerance.toPrecision(6)));
}
