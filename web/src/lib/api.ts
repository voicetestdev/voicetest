import type {
  AgentCoverage,
  AgentGraph,
  AgentPlot,
  AgentVersion,
  GraphChange,
  Anchor,
  AgentRecord,
  ApplyFixResponse,
  CallRecord,
  DecompositionResult,
  DiagnoseRequest,
  DiagnoseResponse,
  Diagnosis,
  DryAnalysis,
  ExporterInfo,
  ExportToPlatformResponse,
  Finding,
  FindingFilters,
  FindingSplit,
  FixLoop,
  FixLoopEstimate,
  FixLoopStatus,
  FixSuggestion,
  GalleryItem,
  Guideline,
  GuidelineDecision,
  GuidelineEdit,
  GuidelineStatus,
  ImporterInfo,
  ImprovementSkill,
  LoadDemoResponse,
  MetricResult,
  MetricsConfig,
  AgentModelInfo,
  StartSpeaker,
  Message,
  Platform,
  PlatformInfo,
  PlatformStatus,
  PersonFindingStatus,
  PromptChange,
  RemoteAgentInfo,
  RunDiagnoseRequest,
  RunDiagnosis,
  RunOptions,
  RunRecord,
  RunResultRecord,
  RunWithResults,
  SavedFixAttempt,
  Settings,
  StartCallResponse,
  StartChatResponse,
  StartFixLoopRequest,
  StartRunResponse,
  SyncStatus,
  SyncToPlatformResponse,
  TestCase,
  TestCaseRecord,
  TestResult,
  TestRun,
} from "./types";

export interface ApiClientConfig {
  baseUrl?: string;
  client?: string;
  getHeaders?: () => Record<string, string> | Promise<Record<string, string>>;
}

export const CLIENT_HEADER = "X-Voicetest-Client";

let globalConfig: ApiClientConfig = {
  baseUrl: "/api",
};

export function configureApi(config: ApiClientConfig): void {
  globalConfig = { ...globalConfig, ...config };
}

export function getApiConfig(): ApiClientConfig {
  return globalConfig;
}

async function getHeaders(): Promise<Record<string, string>> {
  const custom = globalConfig.getHeaders ? await globalConfig.getHeaders() : {};
  return globalConfig.client ? { [CLIENT_HEADER]: globalConfig.client, ...custom } : custom;
}

import { etagCache } from "./etag-cache";

function parseErrorMessage(text: string, fallback: string): string {
  try {
    const json = JSON.parse(text);
    return json.detail || json.message || json.error || text;
  } catch {
    return text || fallback;
  }
}

export class ApiError extends Error {
  status: number;
  body: unknown;

  constructor(message: string, status: number, body: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.body = body;
  }
}

function apiError(text: string, res: Response): ApiError {
  let body: unknown = null;
  try {
    body = JSON.parse(text);
  } catch {
    body = text;
  }
  return new ApiError(parseErrorMessage(text, res.statusText), res.status, body);
}

async function get<T>(path: string): Promise<T> {
  const baseHeaders = await getHeaders();
  const headers = etagCache.buildHeaders(path, baseHeaders);

  const res = await fetch(`${globalConfig.baseUrl}${path}`, { headers });

  // Check for cached response on 304
  const cached = etagCache.handleResponse<T>(path, res);
  if (cached !== null) {
    return cached;
  }

  if (!res.ok) {
    const text = await res.text();
    throw apiError(text, res);
  }

  const text = await res.text();
  let data: T;
  try {
    data = JSON.parse(text);
  } catch (e) {
    throw new Error(`Invalid JSON from ${path}: ${text.slice(0, 100)}`);
  }

  // Cache if response has ETag
  etagCache.cacheResponse(path, res, data);

  return data;
}

async function post<T>(path: string, body: unknown): Promise<T> {
  const headers = await getHeaders();
  const res = await fetch(`${globalConfig.baseUrl}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...headers },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const text = await res.text();
    throw apiError(text, res);
  }
  const text = await res.text();
  try {
    return JSON.parse(text);
  } catch (e) {
    throw new Error(`Invalid JSON from POST ${path}: ${text.slice(0, 100)}`);
  }
}

async function patch<T>(path: string, body: unknown): Promise<T> {
  const headers = await getHeaders();
  const res = await fetch(`${globalConfig.baseUrl}${path}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json", ...headers },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const text = await res.text();
    throw apiError(text, res);
  }
  const text = await res.text();
  try {
    return JSON.parse(text);
  } catch (e) {
    throw new Error(`Invalid JSON from PATCH ${path}: ${text.slice(0, 100)}`);
  }
}

async function put<T>(path: string, body: unknown): Promise<T> {
  const headers = await getHeaders();
  const res = await fetch(`${globalConfig.baseUrl}${path}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json", ...headers },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const text = await res.text();
    throw apiError(text, res);
  }
  const text = await res.text();
  try {
    return JSON.parse(text);
  } catch (e) {
    throw new Error(`Invalid JSON from PUT ${path}: ${text.slice(0, 100)}`);
  }
}

async function del<T>(path: string): Promise<T> {
  const headers = await getHeaders();
  const res = await fetch(`${globalConfig.baseUrl}${path}`, {
    method: "DELETE",
    headers,
  });
  if (!res.ok) {
    const text = await res.text();
    throw apiError(text, res);
  }
  const text = await res.text();
  try {
    return JSON.parse(text);
  } catch (e) {
    throw new Error(`Invalid JSON from DELETE ${path}: ${text.slice(0, 100)}`);
  }
}

async function postFile<T>(path: string, file: File, source?: string): Promise<T> {
  const headers = await getHeaders();
  const formData = new FormData();
  formData.append("file", file);
  if (source) {
    formData.append("source", source);
  }
  const res = await fetch(`${globalConfig.baseUrl}${path}`, {
    method: "POST",
    headers,
    body: formData,
  });
  if (!res.ok) {
    const text = await res.text();
    throw apiError(text, res);
  }
  const text = await res.text();
  try {
    return JSON.parse(text);
  } catch (e) {
    throw new Error(`Invalid JSON from POST ${path}: ${text.slice(0, 100)}`);
  }
}

function versionQuery(versionId?: string | null): string {
  return versionId ? `?version=${encodeURIComponent(versionId)}` : "";
}

export const api = {
  health: () => get<{ status: string }>("/health"),

  listImporters: () => get<ImporterInfo[]>("/importers"),

  listExporters: () => get<ExporterInfo[]>("/exporters"),

  importAgent: (config: unknown, source?: string) =>
    post<AgentGraph>("/agents/import", { config, source }),

  importAgentFile: (file: File, source?: string) =>
    postFile<AgentGraph>("/agents/import-file", file, source),

  createAgentFromModules: async (files: File[], name?: string) => {
    const headers = await getHeaders();
    const formData = new FormData();
    for (const file of files) {
      formData.append("files", file, file.webkitRelativePath || file.name);
    }
    const query = name ? `?name=${encodeURIComponent(name)}` : "";
    const res = await fetch(`${globalConfig.baseUrl}/agents/upload${query}`, {
      method: "POST",
      headers,
      body: formData,
    });
    if (!res.ok) {
      const text = await res.text();
      throw new Error(text || res.statusText);
    }
    return res.json() as Promise<AgentRecord>;
  },

  createAgentFromFile: async (file: File, name?: string, source?: string) => {
    const headers = await getHeaders();
    const formData = new FormData();
    formData.append("file", file);
    if (name) formData.append("name", name);
    if (source) formData.append("source", source);
    const res = await fetch(`${globalConfig.baseUrl}/agents/upload`, {
      method: "POST",
      headers,
      body: formData,
    });
    if (!res.ok) {
      const text = await res.text();
      throw new Error(text || res.statusText);
    }
    return res.json() as Promise<AgentRecord>;
  },

  getAgentPlot: (agentId: string, versionId?: string | null) =>
    get<AgentPlot>(`/agents/${agentId}/plot${versionQuery(versionId)}`),

  getAgentCoverage: (agentId: string, versionId?: string | null) =>
    get<AgentCoverage>(`/agents/${agentId}/coverage${versionQuery(versionId)}`),

  listAgentVersions: (agentId: string) => get<AgentVersion[]>(`/agents/${agentId}/versions`),

  diffAgentVersions: (agentId: string, fromVersionId: string, toVersionId: string) =>
    get<GraphChange[]>(`/agents/${agentId}/versions/${fromVersionId}/diff/${toVersionId}`),

  revertAgentVersion: (versionId: string) =>
    post<AgentVersion>(`/agent-versions/${versionId}/revert`, {}),

  exportAgent: (graph: AgentGraph, format: string, expanded?: boolean) =>
    post<{ content: string; format: string }>("/agents/export", {
      graph,
      format,
      ...(expanded != null ? { expanded } : {}),
    }),

  runSingleTest: (
    graph: AgentGraph,
    testCase: TestCase,
    options?: Partial<RunOptions>
  ) => post<TestResult>("/runs/single", { graph, test_case: testCase, options }),

  runTests: (
    graph: AgentGraph,
    testCases: TestCase[],
    options?: Partial<RunOptions>
  ) => post<TestRun>("/runs", { graph, test_cases: testCases, options }),

  evaluate: (transcript: Message[], metrics: string[]) =>
    post<MetricResult[]>("/evaluate", { transcript, metrics }),

  getSettings: () => get<Settings>("/settings"),

  getDefaultSettings: () => get<Settings>("/settings/defaults"),

  updateSettings: (settings: Settings) => put<Settings>("/settings", settings),

  listAgents: () => get<AgentRecord[]>("/agents"),

  getAgent: (id: string) => get<AgentRecord>(`/agents/${id}`),

  getAgentGraph: (id: string) => get<AgentGraph>(`/agents/${id}/graph`),

  getAgentVariables: (id: string) =>
    get<{ variables: string[] }>(`/agents/${id}/variables`),

  getSnippets: (agentId: string) =>
    get<{ snippets: Record<string, string> }>(`/agents/${agentId}/snippets`),

  updateSnippets: (agentId: string, snippets: Record<string, string>) =>
    put<{ snippets: Record<string, string> }>(`/agents/${agentId}/snippets`, { snippets }),

  updateSnippet: (agentId: string, name: string, text: string) =>
    put<{ snippets: Record<string, string> }>(`/agents/${agentId}/snippets/${name}`, { text }),

  deleteSnippet: (agentId: string, name: string) =>
    del<{ snippets: Record<string, string> }>(`/agents/${agentId}/snippets/${name}`),

  analyzeDry: (agentId: string) =>
    post<DryAnalysis>(`/agents/${agentId}/analyze-dry`, {}),

  applySnippets: (agentId: string, snippets: { name: string; text: string }[]) =>
    post<AgentGraph>(`/agents/${agentId}/apply-snippets`, { snippets }),

  createAgent: (name: string, config: unknown, source?: string) =>
    post<AgentRecord>("/agents", { name, config, source }),

  createAgentFromPath: (name: string, path: string, source?: string) =>
    post<AgentRecord>("/agents", { name, path, source }),

  updateAgent: (id: string, updates: { name?: string; default_model?: string; graph_json?: string }) =>
    put<AgentRecord>(`/agents/${id}`, updates),

  updatePrompt: (agentId: string, anchor: Anchor, promptText: string) =>
    put<AgentGraph>(`/agents/${agentId}/prompts`, { anchor, prompt_text: promptText }),

  updateGlobalNodeSetting: (
    agentId: string,
    nodeId: string,
    setting: { condition: string; go_back_conditions: { id: string; condition: string }[] },
  ) => put<AgentGraph>(`/agents/${agentId}/nodes/${nodeId}/global-setting`, setting),

  deleteGlobalNodeSetting: (agentId: string, nodeId: string) =>
    del<AgentGraph>(`/agents/${agentId}/nodes/${nodeId}/global-setting`),

  updateMetadata: (agentId: string, updates: Record<string, unknown>) =>
    put<AgentGraph>(`/agents/${agentId}/metadata`, { updates }),

  deleteAgent: (id: string) => del<{ status: string; id: string }>(`/agents/${id}`),

  listTestsForAgent: (agentId: string) =>
    get<TestCaseRecord[]>(`/agents/${agentId}/tests`),

  createTestCase: (agentId: string, testCase: Partial<TestCase>) =>
    post<TestCaseRecord>(`/agents/${agentId}/tests`, testCase),

  updateTestCase: (testId: string, testCase: Partial<TestCase>) =>
    put<TestCaseRecord>(`/tests/${testId}`, testCase),

  deleteTestCase: (testId: string) =>
    del<{ status: string; id: string }>(`/tests/${testId}`),

  exportTests: (agentId: string, format: string, testIds?: string[]) =>
    post<unknown[]>(`/agents/${agentId}/tests/export`, { format, test_ids: testIds }),

  listGallery: () => get<GalleryItem[]>("/gallery"),

  listRunsForAgent: (agentId: string, limit = 50, offset = 0, includeFixRuns = false) =>
    get<RunRecord[]>(
      `/agents/${agentId}/runs?limit=${limit}&offset=${offset}${includeFixRuns ? "&include_fix_runs=true" : ""}`,
    ),

  countRunsForAgent: (agentId: string, includeFixRuns = false) =>
    get<{ total: number }>(
      `/agents/${agentId}/runs/count${includeFixRuns ? "?include_fix_runs=true" : ""}`,
    ),

  getRun: (runId: string) => get<RunWithResults>(`/runs/${runId}`),

  deleteRun: (runId: string) => del<{ status: string; id: string }>(`/runs/${runId}`),

  startRun: (agentId: string, testIds?: string[], options?: Partial<RunOptions>) =>
    post<StartRunResponse>(`/agents/${agentId}/runs`, { test_ids: testIds, options }),

  importCall: async (agentId: string, file: File, format = "retell"): Promise<RunWithResults> => {
    const headers = await getHeaders();
    const formData = new FormData();
    formData.append("file", file);
    const url = `${globalConfig.baseUrl}/agents/${agentId}/import-call?format=${encodeURIComponent(format)}`;
    const res = await fetch(url, {
      method: "POST",
      headers,
      body: formData,
    });
    if (!res.ok) {
      const text = await res.text();
      throw new Error(parseErrorMessage(text, res.statusText));
    }
    return res.json();
  },

  replayRun: (sourceRunId: string) =>
    post<StartRunResponse>(`/runs/${sourceRunId}/replay`, {}),

  getMetricsConfig: (agentId: string) =>
    get<MetricsConfig>(`/agents/${agentId}/metrics-config`),

  updateMetricsConfig: (agentId: string, config: MetricsConfig) =>
    put<MetricsConfig>(`/agents/${agentId}/metrics-config`, config),

  getAgentModel: (agentId: string) => get<AgentModelInfo>(`/agents/${agentId}/model`),

  updateStartSpeaker: (agentId: string, startSpeaker: StartSpeaker | null) =>
    put<{ start_speaker: StartSpeaker | null }>(`/agents/${agentId}/start-speaker`, {
      start_speaker: startSpeaker,
    }),

  loadDemo: () => post<LoadDemoResponse>("/demo", {}),

  listPlatforms: () => get<PlatformInfo[]>("/platforms"),

  getPlatformStatus: (platform: Platform) =>
    get<PlatformStatus>(`/platforms/${platform}/status`),

  configurePlatform: (platform: Platform, apiKey: string, apiSecret?: string) =>
    post<PlatformStatus>(`/platforms/${platform}/configure`, { api_key: apiKey, api_secret: apiSecret }),

  listRemoteAgents: (platform: Platform) =>
    get<RemoteAgentInfo[]>(`/platforms/${platform}/agents`),

  importRemoteAgent: (platform: Platform, agentId: string) =>
    post<AgentGraph>(`/platforms/${platform}/agents/${agentId}/import`, {}),

  exportToPlatform: (platform: Platform, graph: AgentGraph, name?: string) =>
    post<ExportToPlatformResponse>(`/platforms/${platform}/export`, { graph, name }),

  getSyncStatus: (agentId: string) =>
    get<SyncStatus>(`/agents/${agentId}/sync-status`),

  syncToPlatform: (agentId: string, graph: AgentGraph) =>
    post<SyncToPlatformResponse>(`/agents/${agentId}/sync`, { graph }),

  getLiveKitStatus: () => get<{ available: boolean; error: string | null }>("/livekit/status"),

  startCall: (agentId: string, dynamicVariables?: Record<string, unknown>, testId?: string) =>
    post<StartCallResponse>(`/agents/${agentId}/calls/start`, {
      dynamic_variables: dynamicVariables ?? {},
      ...(testId ? { test_id: testId } : {}),
    }),

  getCall: (callId: string) => get<CallRecord>(`/calls/${callId}`),

  endCall: (callId: string) => post<{ status: string; call_id: string; run_id: string | null }>(`/calls/${callId}/end`, {}),

  startChat: (agentId: string, dynamicVariables?: Record<string, unknown>) =>
    post<StartChatResponse>(`/agents/${agentId}/chats/start`, {
      dynamic_variables: dynamicVariables ?? {},
    }),

  endChat: (chatId: string) =>
    post<{ status: string; chat_id: string; run_id: string | null }>(`/chats/${chatId}/end`, {}),

  linkTestFile: (agentId: string, path: string) =>
    post<{ path: string; test_count: number; tests_paths: string[] }>(
      `/agents/${agentId}/tests-paths`,
      { path },
    ),

  unlinkTestFile: (agentId: string, path: string) =>
    del<{ path: string; tests_paths: string[] }>(
      `/agents/${agentId}/tests-paths?path=${encodeURIComponent(path)}`,
    ),

  audioEvalResult: (resultId: string) =>
    post<RunResultRecord>(`/results/${resultId}/audio-eval`, {}),

  diagnoseResult: (resultId: string, model?: string) =>
    post<DiagnoseResponse>(`/results/${resultId}/diagnose`, model ? { model } : {}),

  diagnoseAgentCall: (agentId: string, request: DiagnoseRequest) =>
    post<DiagnoseResponse>(`/agents/${agentId}/diagnose`, request),

  listFindings: (agentId: string, filters: FindingFilters = {}) => {
    const params = new URLSearchParams();
    for (const status of filters.status ?? []) params.append("status", status);
    for (const key of ["node_id", "run_id", "source_kind", "anchor_kind"] as const) {
      const value = filters[key];
      if (value) params.set(key, value);
    }
    const query = params.toString();
    return get<Finding[]>(`/agents/${agentId}/findings${query ? `?${query}` : ""}`);
  },

  getFinding: (findingId: string, versionId?: string) =>
    get<Finding>(
      `/findings/${findingId}${versionId ? `?version_id=${encodeURIComponent(versionId)}` : ""}`,
    ),

  setFindingStatus: (findingId: string, status: PersonFindingStatus) =>
    patch<Finding>(`/findings/${findingId}`, { status }),

  setFindingsStatus: (agentId: string, findingIds: string[], status: PersonFindingStatus) =>
    patch<Finding[]>(`/agents/${agentId}/findings`, { finding_ids: findingIds, status }),

  diagnoseRun: (runId: string, request: RunDiagnoseRequest = {}) =>
    post<RunDiagnosis>(`/runs/${runId}/diagnose`, request),

  splitFinding: (findingId: string, evidenceIds: string[], rootCause?: string) =>
    post<FindingSplit>(`/findings/${findingId}/split`, {
      evidence_ids: evidenceIds,
      ...(rootCause ? { root_cause: rootCause } : {}),
    }),

  listGuidelines: (agentId: string, statuses: GuidelineStatus[] = []) => {
    const params = new URLSearchParams();
    for (const status of statuses) params.append("status", status);
    const query = params.toString();
    return get<Guideline[]>(`/agents/${agentId}/guidelines${query ? `?${query}` : ""}`);
  },

  proposeGuidelines: (agentId: string, findingId: string, model?: string) =>
    post<Guideline[]>(`/agents/${agentId}/guidelines`, {
      finding_id: findingId,
      ...(model ? { model } : {}),
    }),

  decideGuidelines: (agentId: string, guidelineIds: string[], decision: GuidelineDecision) =>
    patch<Guideline[]>(`/agents/${agentId}/guidelines`, { guideline_ids: guidelineIds, decision }),

  editGuideline: (guidelineId: string, edit: GuidelineEdit) =>
    patch<Guideline>(`/guidelines/${guidelineId}`, edit),

  getSkill: (agentId: string) => get<ImprovementSkill>(`/agents/${agentId}/skill`),

  skillExportUrl: (agentId: string) => `${globalConfig.baseUrl}/agents/${agentId}/skill/export`,

  setSkillNotes: (agentId: string, notes: string) =>
    put<ImprovementSkill>(`/agents/${agentId}/skill/notes`, { notes }),

  startFixLoop: (agentId: string, request: StartFixLoopRequest & { dry_run?: false }) =>
    post<FixLoop>(`/agents/${agentId}/fix-loops`, request),

  estimateFixLoop: (agentId: string, request: Omit<StartFixLoopRequest, "dry_run">) =>
    post<FixLoopEstimate>(`/agents/${agentId}/fix-loops`, { ...request, dry_run: true }),

  listFixLoops: (agentId: string, statuses: FixLoopStatus[] = []) => {
    const params = new URLSearchParams();
    for (const status of statuses) params.append("status", status);
    const query = params.toString();
    return get<FixLoop[]>(`/agents/${agentId}/fix-loops${query ? `?${query}` : ""}`);
  },

  getFixLoop: (loopId: string) => get<FixLoop>(`/fix-loops/${loopId}`),

  cancelFixLoop: (loopId: string) => del<FixLoop>(`/fix-loops/${loopId}`),

  saveFixAttempt: (attemptId: string) =>
    post<SavedFixAttempt>(`/fix-attempts/${attemptId}/save`, {}),

  applyFix: (resultId: string, changes: PromptChange[], iteration: number) =>
    post<ApplyFixResponse>(`/results/${resultId}/apply-fix`, { changes, iteration }),

  reviseFix: (
    resultId: string,
    diagnosis: Diagnosis,
    previousChanges: PromptChange[],
    newMetricResults: MetricResult[],
    model?: string,
  ) =>
    post<FixSuggestion>(`/results/${resultId}/revise-fix`, {
      diagnosis,
      previous_changes: previousChanges,
      new_metric_results: newMetricResults,
      ...(model ? { model } : {}),
    }),

  saveFix: (agentId: string, changes: PromptChange[]) =>
    post<AgentGraph>(`/agents/${agentId}/save-fix`, { changes }),

  decomposeAgent: (agentId: string, model?: string, numAgents?: number) =>
    post<DecompositionResult>(`/agents/${agentId}/decompose`, {
      model: model || undefined,
      num_agents: numAgents ?? 0,
    }),

  getWebSocketUrl: (path: string): string => {
    const baseUrl = globalConfig.baseUrl || "/api";
    if (baseUrl.startsWith("http://") || baseUrl.startsWith("https://")) {
      const url = new URL(baseUrl);
      const protocol = url.protocol === "https:" ? "wss:" : "ws:";
      return `${protocol}//${url.host}${url.pathname}${path}`;
    }
    if (typeof window !== "undefined") {
      // In development, connect directly to backend on port 8000
      // Vite proxy doesn't handle WebSocket upgrade reliably
      const host = import.meta.env.DEV ? `${window.location.hostname}:8000` : window.location.host;
      const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
      return `${protocol}//${host}${baseUrl}${path}`;
    }
    return `ws://localhost:8000${baseUrl}${path}`;
  },
};
