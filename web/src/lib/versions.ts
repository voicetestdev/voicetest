import type { AgentGraph, AgentRecord, AgentVersion, ExporterInfo, GraphChange } from "./types";

const SOURCE_TYPE_TO_FORMAT: Record<string, string> = { retell: "retell-cf" };

export const ORIGIN_LABELS: Record<AgentVersion["origin"], string> = {
  import: "Imported",
  edit: "Edited",
  file: "File changed",
  fix: "Fix saved",
  revert: "Reverted",
  migration: "Migrated",
};

export const CREATOR_LABELS: Record<AgentVersion["created_by"], string> = {
  ui: "UI",
  cli: "CLI",
  api: "API",
  fix_loop: "Fix loop",
};

export function readOnlyReason(
  agent: Pick<AgentRecord, "source_path"> | null,
  graph: Pick<AgentGraph, "source_type"> | null,
  exporters: Pick<ExporterInfo, "id" | "ext">[] | null,
): string | null {
  if (!agent?.source_path || !graph || exporters === null) return null;
  const format = SOURCE_TYPE_TO_FORMAT[graph.source_type] ?? graph.source_type;
  const exporter = exporters.find((e) => e.id === format);
  if (exporter && exporter.ext.endsWith("json")) return null;
  return `This agent is linked to ${agent.source_path}, which voicetest can't write: there is no JSON exporter for its source type "${graph.source_type}". Edit the file directly.`;
}

export function orderedPair(
  versions: AgentVersion[],
  a: string,
  b: string,
): { from: string; to: string } {
  const number = (id: string) => versions.find((v) => v.id === id)?.number ?? 0;
  return number(a) <= number(b) ? { from: a, to: b } : { from: b, to: a };
}

export function changeLocation(change: GraphChange): string {
  if (change.snippet_name) return `snippet ${change.snippet_name}`;
  if (change.go_back_id) return `go-back ${change.go_back_id}`;
  if (change.edge_id) return change.node_id ? `${change.node_id} · edge ${change.edge_id}` : `edge ${change.edge_id}`;
  if (change.node_id) return `node ${change.node_id}`;
  return "agent";
}

export function changeKindLabel(kind: string): string {
  const label = kind.replace(/_/g, " ");
  return label.charAt(0).toUpperCase() + label.slice(1);
}
