import { writable, derived, readable, get } from "svelte/store";
import type {
  AgentGraph,
  AgentRecord,
  AnchorKind,
  Finding,
  FindingAnchor,
  FindingStatus,
  FixLoop,
  FixLoopUpdatedEvent,
  RetryInfo,
  RunOptions,
  RunRecord,
  RunResultRecord,
  RunWithResults,
  TestCase,
  TestCaseRecord,
  TestRun,
  Settings,
} from "./types";
import { api } from "./api";
import { errorMessage } from "./errors";
import { etagCache } from "./etag-cache";
import { pushToast } from "./toast";

export const agents = writable<AgentRecord[]>([]);
export const currentAgentId = writable<string | null>(null);
export const agentGraph = writable<AgentGraph | null>(null);
// Set when an agent loads but its graph can't be fetched (e.g. a linked agent
// whose source file was moved/deleted). Drives the degraded agent view.
export const agentGraphError = writable<string | null>(null);
// True while an agent's graph is being fetched, so the view can show a loading
// state instead of momentarily flashing the "graph unavailable" degraded view.
export const agentGraphLoading = writable(false);
export const testCaseRecords = writable<TestCaseRecord[]>([]);
export const testCases = writable<TestCase[]>([]);
export const currentRun = writable<TestRun | null>(null);
export const settings = writable<Settings | null>(null);
export const importerTypes = writable<string[] | null>(null);

export const isRunning = writable(false);
export const selectedTestId = writable<string | null>(null);
export const selectedResultId = writable<string | null>(null);

export const runHistory = writable<RunRecord[]>([]);
export const runTotal = writable(0);
export const RUN_PAGE_SIZE = 50;
export const currentRunId = writable<string | null>(null);
export const currentRunWithResults = writable<RunWithResults | null>(null);
export const runWebSocket = writable<WebSocket | null>(null);

// Track retry status per result_id
export const retryStatus = writable<Record<string, RetryInfo>>({});

// Track cancel requests that have been issued but not yet finalized by the
// backend, so the UI can show a "Cancelling…" state. `run` covers a run-level
// cancel; `tests` holds the result_ids of individual tests being cancelled.
export interface CancelPending {
  run: boolean;
  tests: Set<string>;
}
export const cancelPending = writable<CancelPending>({ run: false, tests: new Set() });

function markTestCancelPending(resultId: string): void {
  cancelPending.update((p) => ({ ...p, tests: new Set(p.tests).add(resultId) }));
}

function markRunCancelPending(): void {
  cancelPending.update((p) => ({ ...p, run: true }));
}

export function clearTestCancelPending(resultId: string): void {
  cancelPending.update((p) => {
    if (!p.tests.has(resultId)) return p;
    const tests = new Set(p.tests);
    tests.delete(resultId);
    return { ...p, tests };
  });
}

export function resetCancelPending(): void {
  cancelPending.set({ run: false, tests: new Set() });
}

// Persist expandedRuns to localStorage
function loadExpandedRuns(): boolean {
  if (typeof window === "undefined") return false;
  return localStorage.getItem("expandedRuns") === "true";
}
export const expandedRuns = writable(loadExpandedRuns());
if (typeof window !== "undefined") {
  expandedRuns.subscribe((v) => localStorage.setItem("expandedRuns", String(v)));
}

export type TestSortColumn = "index" | "id" | "name" | "type" | "prompt";
export type TestSort = { column: TestSortColumn; direction: "asc" | "desc" };
const TEST_SORT_COLUMNS: TestSortColumn[] = ["index", "id", "name", "type", "prompt"];
const DEFAULT_TEST_SORT: TestSort = { column: "index", direction: "asc" };

function loadTestSort(): TestSort {
  if (typeof window === "undefined") return DEFAULT_TEST_SORT;
  try {
    const parsed = JSON.parse(localStorage.getItem("testSort") ?? "null");
    if (
      TEST_SORT_COLUMNS.includes(parsed?.column) &&
      (parsed.direction === "asc" || parsed.direction === "desc")
    ) {
      return { column: parsed.column, direction: parsed.direction };
    }
  } catch {
    return DEFAULT_TEST_SORT;
  }
  return DEFAULT_TEST_SORT;
}
export const testSort = writable<TestSort>(loadTestSort());
if (typeof window !== "undefined") {
  testSort.subscribe((v) => {
    try {
      localStorage.setItem("testSort", JSON.stringify(v));
    } catch {
      return;
    }
  });
}

export const CONCURRENCY_LEVELS = [1, 2, 4, 8, 16];

function loadRunConcurrency(): Record<string, number> {
  if (typeof window === "undefined") return {};
  try {
    const parsed = JSON.parse(localStorage.getItem("runConcurrency") ?? "{}");
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
    return Object.fromEntries(
      Object.entries(parsed).filter(([, v]) => CONCURRENCY_LEVELS.includes(v as number)),
    ) as Record<string, number>;
  } catch {
    return {};
  }
}
export const runConcurrency = writable<Record<string, number>>(loadRunConcurrency());
if (typeof window !== "undefined") {
  runConcurrency.subscribe((v) => {
    try {
      localStorage.setItem("runConcurrency", JSON.stringify(v));
    } catch {
      return;
    }
  });
}

export function concurrencyFor(agentId: string | null, prefs: Record<string, number>): number {
  return (agentId && prefs[agentId]) || 1;
}

export const concurrencyByRunId = writable<Record<string, number>>({});

export type NavView =
  | "config"
  | "tests"
  | "runs"
  | "findings"
  | "metrics"
  | "optimize"
  | "settings"
  | "import";
export const currentView = writable<NavView>("import");

export interface HistorySelection {
  from: string | null;
  to: string | null;
}

export const selectedFindingId = writable<string | null>(null);
export const historySelection = writable<HistorySelection | null>(null);
export const plotDiffSelection = writable<{ from: string; to: string } | null>(null);

export interface PlotFocus {
  findingId: string;
  label: string;
  anchors: FindingAnchor[];
}

export const plotFocus = writable<PlotFocus | null>(null);

export type FindingsGrouping = "all" | "run" | "node";
export type FindingSource = "simulated" | "imported" | "live" | "replay";

export interface FindingsFilter {
  grouping: FindingsGrouping;
  text: string;
  status: FindingStatus | "";
  anchorKind: AnchorKind | "";
  nodeId: string;
  runId: string;
  source: FindingSource | "";
}

export const DEFAULT_FINDINGS_FILTER: FindingsFilter = {
  grouping: "all",
  text: "",
  status: "",
  anchorKind: "",
  nodeId: "",
  runId: "",
  source: "",
};

const FINDINGS_FILTER_KEY = "findingsFilter";

function loadFindingsFilter(): FindingsFilter {
  if (typeof window === "undefined") return { ...DEFAULT_FINDINGS_FILTER };
  try {
    const parsed = JSON.parse(localStorage.getItem(FINDINGS_FILTER_KEY) ?? "null");
    if (!parsed || typeof parsed !== "object") return { ...DEFAULT_FINDINGS_FILTER };
    const filter = { ...DEFAULT_FINDINGS_FILTER };
    for (const key of Object.keys(filter) as (keyof FindingsFilter)[]) {
      if (typeof parsed[key] === "string") (filter as Record<string, string>)[key] = parsed[key];
    }
    if (!["all", "run", "node"].includes(filter.grouping)) filter.grouping = "all";
    return filter;
  } catch {
    return { ...DEFAULT_FINDINGS_FILTER };
  }
}

export const findingsFilter = writable<FindingsFilter>(loadFindingsFilter());
if (typeof window !== "undefined") {
  findingsFilter.subscribe((v) => {
    try {
      localStorage.setItem(FINDINGS_FILTER_KEY, JSON.stringify(v));
    } catch {
      return;
    }
  });
}

function loadIncludeFixRuns(): boolean {
  if (typeof window === "undefined") return false;
  try {
    return localStorage.getItem("includeFixRuns") === "true";
  } catch {
    return false;
  }
}

export const includeFixRuns = writable(loadIncludeFixRuns());
let includeFixRunsValue = false;
includeFixRuns.subscribe((v) => {
  includeFixRunsValue = v;
  if (typeof window === "undefined") return;
  try {
    localStorage.setItem("includeFixRuns", String(v));
  } catch {
    return;
  }
});

export interface FindingCounts {
  total: number;
  open: number;
}

export const findingCounts = writable<FindingCounts>({ total: 0, open: 0 });
export const versionRevision = writable(0);

// Persist expandedAgents to localStorage
function loadExpandedAgents(): string[] {
  if (typeof window === "undefined") return [];
  const stored = localStorage.getItem("expandedAgents");
  if (!stored) return [];
  try {
    return JSON.parse(stored);
  } catch {
    return [];
  }
}
export const expandedAgents = writable<string[]>(loadExpandedAgents());
if (typeof window !== "undefined") {
  expandedAgents.subscribe((v) => localStorage.setItem("expandedAgents", JSON.stringify(v)));
}

interface ParsedHash {
  agentId: string | null;
  view: NavView;
  runId: string | null;
  resultId: string | null;
  findingId: string | null;
  history: HistorySelection | null;
}

const EMPTY_ROUTE = { runId: null, resultId: null, findingId: null, history: null };

function parseHistory(segment: string | undefined): HistorySelection {
  if (!segment) return { from: null, to: null };
  const [from, to] = segment.split("..");
  return { from: from || null, to: to || null };
}

function parseHash(): ParsedHash {
  if (typeof window === "undefined") return { agentId: null, view: "import", ...EMPTY_ROUTE };
  const hash = window.location.hash.slice(1);
  if (!hash) return { agentId: null, view: "import", ...EMPTY_ROUTE };

  const parts = hash.split("/").filter(Boolean);
  if (parts[0] === "settings") {
    return { agentId: null, view: "settings", ...EMPTY_ROUTE };
  }
  if (parts[0] === "import") {
    return { agentId: null, view: "import", ...EMPTY_ROUTE };
  }
  if (parts[0] === "agent" && parts[1]) {
    const view = (parts[2] as NavView) || "config";
    return {
      agentId: parts[1],
      view,
      runId: view === "runs" && parts[3] ? parts[3] : null,
      resultId: view === "runs" && parts[4] ? parts[4] : null,
      findingId: view === "findings" && parts[3] ? parts[3] : null,
      history: view === "config" && parts[3] === "history" ? parseHistory(parts[4]) : null,
    };
  }
  return { agentId: null, view: "import", ...EMPTY_ROUTE };
}

let currentAgentIdValue: string | null = null;
let currentViewValue: NavView = "import";
let currentRunIdValue: string | null = null;
let selectedResultIdValue: string | null = null;
let selectedFindingIdValue: string | null = null;
let historySelectionValue: HistorySelection | null = null;
// Disabled initially - subscriptions fire immediately with default values which would corrupt the hash
let hashUpdateEnabled = false;
let initializing = false;
let hashFlushScheduled = false;
let hashHolds = 0;
let pendingReplace = false;
let pendingPush = false;
let pendingRestoreTarget: string | null = null;
let restoreTarget: string | null = null;
let navSeq = 0;
let runLoadSeq = 0;

function buildHash(): string {
  if (currentViewValue === "settings") return "#/settings";
  if (currentViewValue === "import" || !currentAgentIdValue) return "#/import";
  let hash = `#/agent/${currentAgentIdValue}/${currentViewValue}`;
  // Deep-link into a specific run (and optionally a specific test result)
  // so reloads keep the user on the same screen.
  if (currentViewValue === "runs" && currentRunIdValue) {
    hash += `/${currentRunIdValue}`;
    if (selectedResultIdValue) {
      hash += `/${selectedResultIdValue}`;
    }
  }
  if (currentViewValue === "findings" && selectedFindingIdValue) {
    hash += `/${selectedFindingIdValue}`;
  }
  if (currentViewValue === "config" && historySelectionValue) {
    hash += "/history";
    const { from, to } = historySelectionValue;
    if (from || to) hash += `/${from ?? ""}${to ? `..${to}` : ""}`;
  }
  return hash;
}

function routeOf(hash: string): string {
  const parts = hash.split("/");
  const depth = parts[3] === "config" && parts[4] === "history" ? 6 : 5;
  return parts.slice(0, depth).join("/");
}

function leadsTo(target: string, hash: string): boolean {
  const t = routeOf(target);
  const h = routeOf(hash);
  return t === h || t.startsWith(`${h}/`);
}

function updateHash(): void {
  if (typeof window === "undefined") return;
  if (initializing) pendingReplace = true;
  if (restoreTarget !== null) pendingRestoreTarget = restoreTarget;
  if (hashFlushScheduled) return;
  hashFlushScheduled = true;
  queueMicrotask(flushHash);
}

function replaceHashNext(): void {
  pendingReplace = true;
  updateHash();
}

function flushHash(): void {
  hashFlushScheduled = false;
  if (hashHolds > 0) return;
  const push = pendingPush;
  const restoring = pendingRestoreTarget;
  const hash = buildHash();
  const replace = pendingReplace || (restoring !== null && !push && leadsTo(restoring, hash));
  pendingReplace = pendingPush = false;
  pendingRestoreTarget = null;
  const current = window.location.hash;
  if (hash === current) return;
  if (!replace && (push || routeOf(hash) !== routeOf(current))) {
    window.history.pushState(null, "", hash);
  } else {
    window.history.replaceState(null, "", hash);
  }
}

export function selectResult(resultId: string): void {
  if (resultId === selectedResultIdValue) return;
  pendingPush = true;
  selectedResultId.set(resultId);
}

currentAgentId.subscribe((v) => {
  currentAgentIdValue = v;
  if (hashUpdateEnabled) updateHash();
});

currentView.subscribe((v) => {
  currentViewValue = v;
  if (hashUpdateEnabled) updateHash();
});

currentRunId.subscribe((v) => {
  const changed = v !== currentRunIdValue;
  currentRunIdValue = v;
  if (changed && selectedResultIdValue !== null) selectedResultId.set(null);
  if (hashUpdateEnabled) updateHash();
});

selectedResultId.subscribe((v) => {
  selectedResultIdValue = v;
  if (hashUpdateEnabled) updateHash();
});

selectedFindingId.subscribe((v) => {
  selectedFindingIdValue = v;
  if (hashUpdateEnabled) updateHash();
});

historySelection.subscribe((v) => {
  historySelectionValue = v;
  if (hashUpdateEnabled) updateHash();
});

export function selectFinding(findingId: string | null): void {
  if (findingId === selectedFindingIdValue && currentViewValue === "findings") return;
  pendingPush = true;
  currentView.set("findings");
  selectedFindingId.set(findingId);
}

export function openHistory(selection: HistorySelection = { from: null, to: null }): void {
  const entering = historySelectionValue === null || currentViewValue !== "config";
  if (entering || (selection.from && selection.to)) pendingPush = true;
  else pendingReplace = true;
  currentView.set("config");
  historySelection.set(selection);
}

export function closeHistory(): void {
  historySelection.set(null);
}

export function openFindingOnPlot(finding: Finding): void {
  plotFocus.set({
    findingId: finding.id,
    label: finding.root_cause ?? finding.id,
    anchors: finding.anchors,
  });
  pendingPush = true;
  historySelection.set(null);
  currentView.set("config");
}

function applyAgentRoute(
  view: NavView,
  findingId: string | null,
  history: HistorySelection | null,
): void {
  if (view === "findings") selectedFindingId.set(findingId);
  if (view === "config") historySelection.set(history);
}

export async function applyHash(): Promise<void> {
  const seq = ++navSeq;
  const { agentId, view, runId, resultId, findingId, history } = parseHash();
  restoreTarget = window.location.hash;
  try {
    if (view === "settings") {
      currentView.set("settings");
      currentAgentId.set(null);
      return;
    }
    if (!agentId) {
      currentView.set("import");
      return;
    }
    if (agentId !== currentAgentIdValue && !get(agents).some((a) => a.id === agentId)) {
      pushToast("That agent no longer exists");
      replaceHashNext();
      currentView.set("import");
      return;
    }
    try {
      if (agentId !== currentAgentIdValue) {
        await selectAgent(agentId, view, runId);
      } else {
        const changedRun = view === "runs" && runId && runId !== currentRunIdValue ? runId : null;
        currentView.set(view);
        if (changedRun) {
          currentRunId.set(changedRun);
          await loadRun(changedRun);
        }
      }
    } catch (e) {
      if (seq !== navSeq) return;
      pushToast(errorMessage(e, "That page is no longer available"));
      replaceHashNext();
      clearCurrentRun();
      return;
    }
    if (seq !== navSeq) return;
    if (view === "runs" && !runId) clearCurrentRun();
    else if (runId && resultId) selectedResultId.set(resultId);
    applyAgentRoute(view, findingId, history);
  } finally {
    if (seq === navSeq) restoreTarget = null;
  }
}

if (typeof window !== "undefined") {
  window.addEventListener("hashchange", () => {
    void applyHash();
  });
}

export const currentAgent = derived(
  [agents, currentAgentId],
  ([$agents, $id]) => $agents.find((a) => a.id === $id) ?? null
);

export const selectedResult = derived(
  [currentRun, selectedTestId],
  ([$run, $id]) => $run?.results.find((r) => r.test_id === $id) ?? null
);

export const runSummary = derived(currentRun, ($run) => {
  if (!$run) return null;
  return {
    total: $run.results.length,
    passed: $run.passed_count,
    failed: $run.failed_count,
  };
});

function safeJsonParse<T>(value: string | T | null | undefined, fallback: T): T {
  if (value === null || value === undefined) return fallback;
  if (typeof value !== "string") return value;
  try {
    return JSON.parse(value);
  } catch {
    console.warn(`Failed to parse JSON: ${value.slice(0, 50)}`);
    return fallback;
  }
}

function parseTestCaseRecord(record: TestCaseRecord): TestCase {
  return {
    name: record.name,
    user_prompt: record.user_prompt,
    metrics: safeJsonParse(record.metrics, []),
    dynamic_variables: safeJsonParse(record.dynamic_variables, {}),
    tool_mocks: safeJsonParse(record.tool_mocks, []),
    type: record.type || "llm",
    llm_model: record.llm_model ?? undefined,
    includes: safeJsonParse(record.includes, []),
    excludes: safeJsonParse(record.excludes, []),
    patterns: safeJsonParse(record.patterns, []),
  };
}

export async function loadAgents(): Promise<void> {
  const agentList = await api.listAgents();
  agents.set(agentList);
}

// Fetch an agent's graph independently of its tests/runs: a linked agent whose
// source file was moved/deleted fails only here, and the view must still load so
// it can be inspected and deleted. The failure degrades the view, not the app.
//
// On failure returns the error message (else null). `preserveOnError` keeps the
// last-good graph rather than clearing it — used by refresh, where a transient
// failure should not blank a working view.
function loadAgentGraph(
  agentId: string,
  { preserveOnError = false }: { preserveOnError?: boolean } = {},
): Promise<string | null> {
  agentGraphLoading.set(true);
  return api
    .getAgentGraph(agentId)
    .then(
      (graph) => {
        agentGraph.set(graph);
        agentGraphError.set(null);
        return null;
      },
      (e) => {
        const message = errorMessage(e);
        if (!preserveOnError) agentGraph.set(null);
        agentGraphError.set(message);
        return message;
      },
    )
    .finally(() => agentGraphLoading.set(false));
}

export async function selectAgent(agentId: string, view: NavView = "config", runId: string | null = null): Promise<void> {
  // If same agent is already selected, just switch view without refetching
  if (agentId === currentAgentIdValue) {
    hashUpdateEnabled = false;
    currentView.set(view);
    if (runId) {
      currentRunId.set(runId);
    }
    hashUpdateEnabled = true;
    updateHash();

    if (view === "runs" && runId) {
      await loadRun(runId);
    }
    return;
  }

  // Batch the state updates to prevent intermediate hash corruption
  hashUpdateEnabled = false;
  currentAgentId.set(agentId);
  currentView.set(view);
  selectedFindingId.set(null);
  historySelection.set(null);
  plotDiffSelection.set(null);
  plotFocus.set(null);
  findingCounts.set({ total: 0, open: 0 });
  if (runId) {
    currentRunId.set(runId);
  }
  hashUpdateEnabled = true;
  // Now update hash once with all correct values
  updateHash();

  expandedAgents.update((arr) => {
    if (arr.includes(agentId)) return arr;
    return [...arr, agentId];
  });

  // loadAgentGraph never rejects (it degrades the view on failure), so all
  // three run concurrently and a bad graph can't fail the whole selection.
  const [, records] = await Promise.all([
    loadAgentGraph(agentId),
    api.listTestsForAgent(agentId),
    loadRunHistory(agentId),
  ]);
  if (currentAgentIdValue !== agentId) return;

  testCaseRecords.set(records);
  testCases.set(records.map(parseTestCaseRecord));
  void refreshFindingCounts(agentId);

  // Load specific run if deep-linked, otherwise show the runs list
  if (view === "runs" && runId) {
    await loadRun(runId);
  }
}

export async function refreshAgent(agentId: string): Promise<void> {
  etagCache.delete(`/agents/${agentId}/graph`);
  etagCache.delete(`/agents/${agentId}/tests`);

  // Keep the last-good graph if the refresh fails (transient backend error);
  // surface the failure as a toast rather than blanking a working view.
  const [graphError, records] = await Promise.all([
    loadAgentGraph(agentId, { preserveOnError: true }),
    api.listTestsForAgent(agentId),
  ]);

  testCaseRecords.set(records);
  testCases.set(records.map(parseTestCaseRecord));

  if (graphError) pushToast(`Failed to refresh graph: ${graphError}`);
}

export function toggleAgentExpanded(agentId: string): void {
  expandedAgents.update((arr) => {
    if (arr.includes(agentId)) {
      return arr.filter((id) => id !== agentId);
    } else {
      return [...arr, agentId];
    }
  });
}

export async function loadSettings(): Promise<void> {
  const s = await api.getSettings();
  settings.set(s);
}

export async function loadImporterTypes(): Promise<void> {
  try {
    const importers = await api.listImporters();
    importerTypes.set(importers.map((i) => i.source_type));
  } catch {
    importerTypes.set(null);
  }
}

export async function initStores(): Promise<void> {
  initializing = true;
  try {
    await restoreInitialLocation();
  } finally {
    initializing = false;
  }
}

async function restoreInitialLocation(): Promise<void> {
  await Promise.all([loadAgents(), loadSettings(), loadImporterTypes()]);

  const agentList = get(agents);

  const { agentId, view, runId, resultId, findingId, history } = parseHash();

  if (view === "settings") {
    currentView.set("settings");
  } else if (view === "import") {
    currentView.set("import");
  } else if (agentId && agentList.some((a) => a.id === agentId)) {
    await selectAgent(agentId, view, runId);
    if (resultId) selectedResultId.set(resultId);
    applyAgentRoute(view, findingId, history);
  } else if (agentList.length > 0) {
    await selectAgent(agentList[0].id, "config");
  } else {
    currentView.set("import");
  }

  // Enable hash updates now that initialization is complete
  hashUpdateEnabled = true;
}

export async function loadRunHistory(agentId: string): Promise<void> {
  const fixRuns = includeFixRunsValue;
  const [runs, { total }] = await Promise.all([
    api.listRunsForAgent(agentId, RUN_PAGE_SIZE, 0, fixRuns),
    api.countRunsForAgent(agentId, fixRuns),
  ]);
  runHistory.set(runs);
  runTotal.set(total);
}

export async function setIncludeFixRuns(agentId: string, value: boolean): Promise<void> {
  includeFixRuns.set(value);
  await loadRunHistory(agentId);
}

export async function loadOlderRuns(agentId: string): Promise<void> {
  const loaded = get(runHistory);
  const older = await api.listRunsForAgent(agentId, RUN_PAGE_SIZE, loaded.length, includeFixRunsValue);
  const seen = new Set(loaded.map((r) => r.id));
  runHistory.update((runs) => [...runs, ...older.filter((r) => !seen.has(r.id))]);
}

export const now = readable(Date.now(), (set) => {
  set(Date.now());
  const id = setInterval(() => set(Date.now()), 30_000);
  return () => clearInterval(id);
});

export async function refreshRunHistory(agentId: string): Promise<void> {
  const fixRuns = includeFixRunsValue;
  const [head, { total }] = await Promise.all([
    api.listRunsForAgent(agentId, RUN_PAGE_SIZE, 0, fixRuns),
    api.countRunsForAgent(agentId, fixRuns),
  ]);
  if (agentId !== currentAgentIdValue || fixRuns !== includeFixRunsValue) return;
  const headIds = new Set(head.map((r) => r.id));
  const oldest = head.length === RUN_PAGE_SIZE ? Date.parse(head[head.length - 1].started_at) : null;
  runHistory.update((runs) => [
    ...head,
    ...(oldest === null
      ? []
      : runs.filter((r) => !headIds.has(r.id) && Date.parse(r.started_at) < oldest)),
  ]);
  runTotal.set(total);
}

interface FeedHandlers {
  onSubscribed?: (reconnect: boolean) => void;
  onMessage: (data: { type: string; [key: string]: unknown }) => void;
}

function openFeed(path: string, label: string, handlers: FeedHandlers): () => void {
  let ws: WebSocket | null = null;
  let retry: ReturnType<typeof setTimeout> | null = null;
  let attempts = 0;
  let closed = false;

  const connect = (reconnect: boolean) => {
    if (typeof WebSocket === "undefined") return;
    let socket: WebSocket;
    try {
      socket = new WebSocket(api.getWebSocketUrl(path));
    } catch (e) {
      console.error(`[${label}] connect failed:`, e);
      return;
    }
    ws = socket;
    socket.onmessage = (event) => {
      let data;
      try {
        data = JSON.parse(event.data);
      } catch {
        return;
      }
      if (data.type === "subscribed") {
        attempts = 0;
        handlers.onSubscribed?.(reconnect);
      } else handlers.onMessage(data);
    };
    socket.onclose = () => {
      if (closed || ws !== socket) return;
      ws = null;
      const delay = Math.min(30_000, 1000 * 2 ** attempts++);
      retry = setTimeout(() => connect(true), delay);
    };
  };

  connect(false);
  return () => {
    closed = true;
    if (retry) clearTimeout(retry);
    const socket = ws;
    ws = null;
    socket?.close();
  };
}

function debounced(fn: () => void, ms = 300): { run: () => void; cancel: () => void } {
  let timer: ReturnType<typeof setTimeout> | null = null;
  return {
    run: () => {
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => {
        timer = null;
        fn();
      }, ms);
    },
    cancel: () => {
      if (timer) clearTimeout(timer);
      timer = null;
    },
  };
}

let closeRunsFeed: (() => void) | null = null;
let runsFeedRefresh: ReturnType<typeof debounced> | null = null;

export const activeFixLoops = writable<Record<string, FixLoopUpdatedEvent>>({});
export const fixLoopRevision = writable(0);

const ACTIVE_FIX_LOOP_STATUSES = new Set(["queued", "running", "cancelling"]);
const FIX_LOOP_TOAST_MS = 5000;

function fixLoopEndMessage(event: FixLoopUpdatedEvent): string {
  if (event.status === "cancelled") return "Fix loop cancelled";
  if (event.status === "error") return "Fix loop stopped with an error";
  const verdict = event.verdict ? event.verdict.replace(/_/g, " ") : "no verdict";
  return `Fix loop finished: ${verdict}`;
}

export function applyFixLoopUpdate(event: FixLoopUpdatedEvent): void {
  let ended = false;
  activeFixLoops.update((loops) => {
    const next = { ...loops };
    const previous = loops[event.fix_loop_id];
    if (ACTIVE_FIX_LOOP_STATUSES.has(event.status)) {
      next[event.fix_loop_id] = {
        ...event,
        max_iterations: event.max_iterations ?? previous?.max_iterations ?? null,
      };
    } else {
      ended = previous !== undefined;
      delete next[event.fix_loop_id];
    }
    return next;
  });
  fixLoopRevision.update((n) => n + 1);
  if (ended) pushToast(fixLoopEndMessage(event), FIX_LOOP_TOAST_MS);
  if (currentAgentIdValue) void refreshFindingCounts(currentAgentIdValue);
}

export function fixLoopEvent(loop: FixLoop): FixLoopUpdatedEvent {
  return {
    type: "fix_loop_updated",
    fix_loop_id: loop.id,
    finding_id: loop.finding_id,
    status: loop.status,
    verdict: loop.verdict,
    attempts: loop.attempts.length,
    max_iterations: loop.params.max_iterations,
  };
}

export async function recoverFixLoops(agentId: string): Promise<void> {
  try {
    const loops = await api.listFixLoops(agentId, ["queued", "running", "cancelling"]);
    if (agentId !== currentAgentIdValue) return;
    activeFixLoops.set(Object.fromEntries(loops.map((loop) => [loop.id, fixLoopEvent(loop)])));
  } catch (e) {
    console.error("[fix-loops] recover failed:", e);
  }
}

export function trackFixLoop(loop: FixLoop): void {
  if (!ACTIVE_FIX_LOOP_STATUSES.has(loop.status)) return;
  activeFixLoops.update((loops) => ({ ...loops, [loop.id]: fixLoopEvent(loop) }));
}

export async function refreshFindingCounts(agentId: string): Promise<void> {
  try {
    const findings = await api.listFindings(agentId);
    if (agentId !== currentAgentIdValue) return;
    findingCounts.set({
      total: findings.length,
      open: findings.filter((f) => f.status === "open").length,
    });
  } catch (e) {
    console.error("[findings] count failed:", e);
  }
}

export function forgetRun(runId: string): void {
  runHistory.update((runs) => runs.filter((r) => r.id !== runId));
  if (currentRunIdValue === runId) {
    replaceHashNext();
    clearCurrentRun();
  }
}

function disconnectRunsFeed(): void {
  runsFeedRefresh?.cancel();
  runsFeedRefresh = null;
  closeRunsFeed?.();
  closeRunsFeed = null;
}

function connectRunsFeed(agentId: string): void {
  disconnectRunsFeed();
  const refresh = debounced(() =>
    refreshRunHistory(agentId).catch((e) => console.error("[runs-feed] refresh failed:", e)),
  );
  runsFeedRefresh = refresh;
  closeRunsFeed = openFeed(`/agents/${agentId}/runs/ws`, "runs-feed", {
    onSubscribed: (reconnect) => {
      void recoverFixLoops(agentId);
      if (reconnect) refresh.run();
    },
    onMessage: (data) => {
      if (data.type === "run_deleted") {
        forgetRun(data.run_id as string);
        refresh.run();
      } else if (data.type === "run_updated") {
        refresh.run();
      } else if (data.type === "fix_loop_updated") {
        applyFixLoopUpdate(data as unknown as FixLoopUpdatedEvent);
      }
    },
  });
}

let closeAgentsFeed: (() => void) | null = null;

export function startAgentsFeed(): () => void {
  closeAgentsFeed?.();
  const refresh = debounced(() =>
    loadAgents().catch((e) => console.error("[agents-feed] refresh failed:", e)),
  );
  const close = openFeed("/agents/ws", "agents-feed", {
    onSubscribed: (reconnect) => {
      if (reconnect) refresh.run();
    },
    onMessage: (data) => {
      if (data.type === "agents_changed") refresh.run();
    },
  });
  closeAgentsFeed = () => {
    refresh.cancel();
    close();
  };
  return closeAgentsFeed;
}

currentAgentId.subscribe((agentId) => {
  activeFixLoops.set({});
  if (agentId) {
    connectRunsFeed(agentId);
    void recoverFixLoops(agentId);
  } else disconnectRunsFeed();
});

export async function selectRun(agentId: string, runId: string): Promise<void> {
  // If same agent, just load the run without refetching agent data
  if (currentAgentIdValue === agentId) {
    // Batch updates to prevent flash of old run
    hashUpdateEnabled = false;
    currentView.set("runs");
    currentRunId.set(runId);
    hashUpdateEnabled = true;
    updateHash();
    await loadRun(runId);
  } else {
    await selectAgent(agentId, "runs", runId);
  }
}

function leaveViewedRun(nextRunId: string | null): void {
  disconnectRunWebSocket();
  if (get(currentRunId) !== nextRunId) {
    resetCancelPending();
    retryStatus.set({});
  }
}

export async function loadRun(runId: string): Promise<void> {
  const seq = ++runLoadSeq;
  leaveViewedRun(runId);
  const run = await api.getRun(runId);
  if (seq !== runLoadSeq) return;
  currentRunWithResults.set(run);
  currentRunId.set(runId);
  // Connect WebSocket if run is still active
  if (!run.completed_at) {
    isRunning.set(true);
    connectRunWebSocket(runId);
  } else {
    isRunning.set(false);
  }
}

export async function startRun(agentId: string, testIds?: string[], options?: Partial<RunOptions>): Promise<string> {
  runLoadSeq++;
  leaveViewedRun(null);
  isRunning.set(true);
  currentRunWithResults.set(null);
  currentRunId.set(null);

  let response: Awaited<ReturnType<typeof api.startRun>>;
  hashHolds++;
  try {
    response = await api.startRun(agentId, testIds, options);
    currentRunId.set(response.id);
    const used = response.concurrency;
    if (used) {
      concurrencyByRunId.update((m) => ({ ...m, [response.id]: used }));
    }
  } finally {
    hashHolds--;
    updateHash();
  }

  // Add new run to history immediately so it appears in sidebar
  const newRun: RunRecord = {
    id: response.id,
    agent_id: response.agent_id,
    started_at: response.started_at,
    completed_at: null,
  };
  runHistory.update((runs) => [newRun, ...runs]);
  runTotal.update((n) => n + 1);

  // Set initial empty results so UI shows the run immediately
  currentRunWithResults.set({
    ...newRun,
    results: [],
  });

  // Expand runs in sidebar
  expandedRuns.set(true);

  connectRunWebSocket(response.id);

  return response.id;
}

let pollInterval: ReturnType<typeof setInterval> | null = null;

export function connectRunWebSocket(runId: string): void {
  disconnectRunWebSocket();

  const wsUrl = api.getWebSocketUrl(`/runs/${runId}/ws`);
  const ws = new WebSocket(wsUrl);

  // Poll API as fallback for missed WebSocket messages
  pollInterval = setInterval(async () => {
    try {
      const current = get(currentRunWithResults);
      if (current && current.id === runId && !current.completed_at) {
        const fresh = await api.getRun(runId);
        // Build map of local results for quick lookup
        const localResultsMap = new Map(current.results.map(r => [r.id, r]));

        // Merge server results with local running state (preserve transcript for running tests)
        const mergedResults = fresh.results.map((serverResult: RunWithResults["results"][0]) => {
          const localResult = localResultsMap.get(serverResult.id);
          // Preserve local transcript_json for running tests (local is more up-to-date)
          if (localResult?.status === "running" && localResult.transcript_json) {
            return { ...serverResult, transcript_json: localResult.transcript_json };
          }
          return serverResult;
        });

        // Keep running results that aren't in server state yet
        const serverResultIds = new Set(fresh.results.map((r: RunWithResults["results"][0]) => r.id));
        const runningResultsToKeep = current.results.filter(
          (r) => r.status === "running" && !serverResultIds.has(r.id)
        );

        currentRunWithResults.set({
          ...fresh,
          results: [...mergedResults, ...runningResultsToKeep],
        });
      }
    } catch (e) {
      console.error("[poll] Error fetching run:", e);
    }
  }, 3000);

  ws.onmessage = (event) => {
    let data;
    try {
      data = JSON.parse(event.data);
    } catch (e) {
      console.error("[ws] Invalid JSON:", e);
      return;
    }

    try {
    if (data.type === "state" && data.run) {
      // Merge results to avoid losing running tests that may not be in DB yet
      currentRunWithResults.update((current) => {
        if (!current || current.id !== data.run.id) {
          return data.run;
        }
        // Build map of local results for quick lookup
        const localResultsMap = new Map(current.results.map(r => [r.id, r]));

        // Merge server results with local running state (preserve transcript for running tests)
        const mergedResults = data.run.results.map((serverResult: RunResultRecord) => {
          const localResult = localResultsMap.get(serverResult.id);
          // Preserve local transcript_json for running tests (local is more up-to-date)
          if (localResult?.status === "running" && localResult.transcript_json) {
            return { ...serverResult, transcript_json: localResult.transcript_json };
          }
          return serverResult;
        });

        // Keep running results that aren't in server state yet
        const serverResultIds = new Set(data.run.results.map((r: RunResultRecord) => r.id));
        const runningResultsToKeep = current.results.filter(
          (r) => r.status === "running" && !serverResultIds.has(r.id)
        );

        return {
          ...data.run,
          results: [...mergedResults, ...runningResultsToKeep],
        };
      });
    } else if (data.type === "test_started") {
      // Add running result to the list
      currentRunWithResults.update((run) => {
        // Create run structure if not yet set (race condition fix)
        if (!run) {
          run = {
            id: runId,
            agent_id: "",
            started_at: new Date().toISOString(),
            completed_at: null,
            results: [],
          };
        }
        // Ensure we're updating the correct run
        if (run.id !== runId) return run;
        const exists = run.results.some((r) => r.id === data.result_id);
        if (exists) return run;
        const newResult: RunResultRecord = {
          id: data.result_id,
          run_id: runId,
          test_case_id: data.test_case_id || null,
          call_id: null,
          test_name: data.test_name,
          status: "running",
          duration_ms: null,
          turn_count: null,
          end_reason: null,
          error_message: null,
          transcript_json: "[]",
          metrics_json: null,
          audio_metrics_json: null,
          nodes_visited: null,
          tools_called: null,
          models_used: null,
          created_at: new Date().toISOString(),
        };
        return {
          ...run,
          results: [...run.results, newResult],
        };
      });
    } else if (data.type === "transcript_update") {
      currentRunWithResults.update((run) => {
        if (!run || run.id !== runId) return run;
        return {
          ...run,
          results: run.results.map((r) =>
            r.id === data.result_id
              ? { ...r, transcript_json: JSON.stringify(data.transcript) }
              : r
          ),
        };
      });
    } else if (data.type === "cancel_requested") {
      // Backend acked a cancel request — confirm the optimistic pending state
      // (also covers cancels issued from another client).
      if (data.result_id) {
        markTestCancelPending(data.result_id);
      } else {
        markRunCancelPending();
      }
    } else if (data.type === "test_completed" || data.type === "test_error" || data.type === "test_cancelled") {
      clearTestCancelPending(data.result_id);
      // Clear retry status only on success or cancel (keep on error for context)
      if (data.type !== "test_error") {
        retryStatus.update((obj) => {
          const { [data.result_id]: _, ...rest } = obj;
          return rest;
        });
      }
      // Refresh full state to get complete result data
      api.getRun(runId).then((fresh) => {
        currentRunWithResults.update((current) => {
          if (!current || current.id !== runId) return current;
          // Build map of local results for quick lookup
          const localResultsMap = new Map(current.results.map(r => [r.id, r]));

          // Merge server results with local running state (preserve transcript for running tests)
          const mergedResults = fresh.results.map((serverResult: RunWithResults["results"][0]) => {
            const localResult = localResultsMap.get(serverResult.id);
            // Preserve local transcript_json for running tests (local is more up-to-date)
            if (localResult?.status === "running" && localResult.transcript_json) {
              return { ...serverResult, transcript_json: localResult.transcript_json };
            }
            return serverResult;
          });

          // Keep running results that aren't in server state yet
          const serverResultIds = new Set(fresh.results.map((r: RunWithResults["results"][0]) => r.id));
          const runningResultsToKeep = current.results.filter(
            (r) => r.status === "running" && !serverResultIds.has(r.id)
          );

          return {
            ...fresh,
            results: [...mergedResults, ...runningResultsToKeep],
          };
        });
      }).catch((e) => console.error("[ws] Error refreshing run:", e));
    } else if (data.type === "quota_exhausted") {
      // Provider quota exhausted — update result and show reset info
      retryStatus.update((obj) => ({
        ...obj,
        [data.result_id]: {
          result_id: data.result_id,
          error_type: "QuotaExhaustedError",
          message: data.reset_message
            ? `Quota exhausted. Resets ${data.reset_message}.`
            : "Quota exhausted. Please try again later.",
          attempt: 0,
          max_attempts: 0,
          retry_after: 0,
        },
      }));
      // Refresh the run to pick up the error result and cancelled tests
      const runId = get(currentRunWithResults)?.id;
      if (runId) {
        api.getRun(runId).then((freshRun) => {
          currentRunWithResults.update((run) => {
            if (!run) return run;
            return {
              ...run,
              results: freshRun.results ?? run.results,
            };
          });
        }).catch((e) => console.error("[ws] Error refreshing run:", e));
      }
    } else if (data.type === "retry_error") {
      // Track retry status for display
      retryStatus.update((obj) => ({
        ...obj,
        [data.result_id]: {
          result_id: data.result_id,
          error_type: data.error_type,
          message: data.message,
          attempt: data.attempt,
          max_attempts: data.max_attempts,
          retry_after: data.retry_after,
        },
      }));
    } else if (data.type === "run_completed") {
      isRunning.set(false);
      // Clear retry status for this run
      retryStatus.set({});
      resetCancelPending();
      // Update the run to mark it as completed
      currentRunWithResults.update((run) => {
        if (!run) return run;
        return {
          ...run,
          completed_at: new Date().toISOString(),
        };
      });
      const agentId = get(currentAgentId);
      if (agentId) {
        loadRunHistory(agentId);
      }
      disconnectRunWebSocket();
    }
    } catch (e) {
      console.error("[ws] Error handling message:", e);
    }
  };

  ws.onerror = (e) => {
    console.error("[ws] WebSocket error:", e);
  };

  ws.onclose = () => {
    runWebSocket.set(null);
  };

  runWebSocket.set(ws);
}

export function disconnectRunWebSocket(): void {
  if (pollInterval) {
    clearInterval(pollInterval);
    pollInterval = null;
  }
  const ws = get(runWebSocket);
  if (ws) {
    ws.close();
    runWebSocket.set(null);
  }
}

export function clearCurrentRun(): void {
  disconnectRunWebSocket();
  currentRunId.set(null);
  currentRunWithResults.set(null);
  isRunning.set(false);
  resetCancelPending();
}

export function cancelTest(resultId: string): void {
  markTestCancelPending(resultId);
  const ws = get(runWebSocket);
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: "cancel_test", result_id: resultId }));
  }
}

export function cancelRun(): void {
  markRunCancelPending();
  const ws = get(runWebSocket);
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: "cancel_run" }));
  }
}
