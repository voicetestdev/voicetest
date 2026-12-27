export interface TransitionCondition {
  type: "llm_prompt" | "equation" | "tool_call" | "always";
  value: string;
}

export interface Transition {
  target_node_id: string;
  condition: TransitionCondition;
  description?: string;
  id?: string | null;
}

export interface ToolDefinition {
  name: string;
  description: string;
  parameters: Record<string, unknown>;
  type?: string;
}

export interface GoBackCondition {
  id: string;
  condition: TransitionCondition;
}

export interface EquationClause {
  left: string;
  operator: string;
  right: string;
}

export interface GlobalNodeSetting {
  condition: string;
  equations?: EquationClause[];
  logical_operator?: "and" | "or";
  go_back_conditions: GoBackCondition[];
  cool_down?: number | null;
}

export interface AgentNode {
  id: string;
  state_prompt: string;
  tools?: ToolDefinition[];
  transitions: Transition[];
  metadata: Record<string, unknown>;
  global_node_setting?: GlobalNodeSetting | null;
}

export interface AgentGraph {
  nodes: Record<string, AgentNode>;
  entry_node_id: string;
  source_type: string;
  source_metadata: Record<string, unknown>;
  snippets?: Record<string, string>;
  default_model?: string | null;
}

/**
 * Produce a string fingerprint of a graph that changes whenever
 * any content visible in the rendered diagram changes (node prompts,
 * transition conditions, structure).  Used to decide when to
 * re-render the mermaid visualization.
 */
export function graphFingerprint(graph: AgentGraph): string {
  const parts = [graph.entry_node_id, String(graph.source_metadata?.general_prompt ?? "")];
  for (const [id, node] of Object.entries(graph.nodes)) {
    parts.push(id, node.state_prompt);
    for (const t of node.transitions) {
      parts.push(t.target_node_id, t.condition.value);
    }
  }
  return parts.join("\0");
}

export interface Message {
  role: "user" | "assistant" | "system" | "tool";
  content: string;
  timestamp?: string;
  metadata: Record<string, unknown>;
}

/**
 * UI label for a message role. We persist "assistant" on the wire (OpenAI
 * convention, what the LLM APIs return), but display "agent" — the better
 * word for the voice-agent-testing context.
 */
export function displayRole(role: Message["role"]): string {
  return role === "assistant" ? "agent" : role;
}

export interface AgentModelInfo {
  agent: string | null;
  global: string | null;
  effective: string;
  source: "agent" | "global" | "default";
}

function settingSourceName(source: string): string {
  return source === "global" ? "global setting" : source;
}

function describeInheritedFrom(source: string): string {
  return source === "default" ? "default" : `from ${settingSourceName(source)}`;
}

export interface AgentModelStatus {
  agentInUse: boolean;
  note: string;
  other: { model: string; inUse: boolean } | null;
  mentionsSettings: boolean;
}

export function agentModelStatus(info: AgentModelInfo): AgentModelStatus {
  const otherGlobal = info.global && info.global !== info.agent ? info.global : null;
  if (info.source === "agent") {
    return otherGlobal
      ? {
          agentInUse: true,
          note: "in use, takes precedence over global setting",
          other: { model: otherGlobal, inUse: false },
          mentionsSettings: true,
        }
      : { agentInUse: true, note: "in use", other: null, mentionsSettings: false };
  }
  if (info.source === "global") {
    return {
      agentInUse: false,
      note: info.agent ? "overridden because global models take precedence" : "using global setting",
      other: { model: info.effective, inUse: true },
      mentionsSettings: true,
    };
  }
  return {
    agentInUse: false,
    note: "using default",
    other: { model: info.effective, inUse: true },
    mentionsSettings: false,
  };
}

export const SOURCE_TYPE_NAMES: Record<string, string> = {
  retell: "Retell",
  "retell-llm": "Retell LLM",
  vapi: "VAPI",
  livekit: "LiveKit",
  bland: "Bland",
  telnyx: "Telnyx",
  xlsform: "XLSForm",
  custom: "Custom",
  agentgraph: "voicetest graph",
};

export function sourceTypeName(sourceType: string): string {
  return SOURCE_TYPE_NAMES[sourceType] ?? sourceType.charAt(0).toUpperCase() + sourceType.slice(1);
}

export function describeSourceFormat(
  sourceType: string,
  importerTypes: string[] | null,
): { format: string; label: string | null } {
  if (importerTypes === null || importerTypes.includes(sourceType)) {
    return { format: sourceTypeName(sourceType), label: null };
  }
  return { format: SOURCE_TYPE_NAMES.agentgraph, label: sourceType };
}

export function shortPath(path: string, segments = 2): string {
  const parts = path.split("/").filter(Boolean);
  return parts.length > segments ? `…/${parts.slice(-segments).join("/")}` : path;
}

export type StartSpeaker = "agent" | "user";

export type StartSpeakerSource = "override" | "template" | "global" | "default";

export const DEFAULT_START_SPEAKER: StartSpeaker = "agent";

export const START_SPEAKER_LABELS: Record<StartSpeaker, string> = {
  agent: "Agent",
  user: "User",
};

export function isStartSpeaker(value: unknown): value is StartSpeaker {
  return value === "agent" || value === "user";
}

export function resolveStartSpeakerWithSource(
  override?: string | null,
  template?: string | null,
  globalDefault?: string | null,
): { speaker: StartSpeaker; source: StartSpeakerSource } {
  const layers: [unknown, StartSpeakerSource][] = [
    [override, "override"],
    [template, "template"],
    [globalDefault, "global"],
  ];
  for (const [candidate, source] of layers) {
    if (isStartSpeaker(candidate)) return { speaker: candidate, source };
  }
  return { speaker: DEFAULT_START_SPEAKER, source: "default" };
}

export function startSpeakerOverrideFor(
  selected: StartSpeaker,
  inherited: StartSpeaker,
): StartSpeaker | null {
  return selected === inherited ? null : selected;
}

export function describeStartSpeaker(
  override: StartSpeaker | null,
  inherited: { speaker: StartSpeaker; source: StartSpeakerSource },
): string {
  if (!override) return describeInheritedFrom(inherited.source);
  const speaker = START_SPEAKER_LABELS[inherited.speaker].toLowerCase();
  return inherited.source === "default"
    ? `overridden · default is ${speaker}`
    : `overridden · ${settingSourceName(inherited.source)} says ${speaker}`;
}

export function resolveStartSpeaker(
  override?: string | null,
  template?: string | null,
  globalDefault?: string | null,
): StartSpeaker {
  return resolveStartSpeakerWithSource(override, template, globalDefault).speaker;
}

/**
 * Determine which role should speak next based on the transcript.
 * Skips tool messages to find the last actual speaker. Before any
 * user/assistant turn exists, falls back to `startSpeaker` (the
 * graph's declared opener).
 */
export function nextExpectedRole(
  transcript: Message[],
  startSpeaker?: string | null,
): "user" | "assistant" {
  for (let i = transcript.length - 1; i >= 0; i--) {
    const role = transcript[i].role;
    if (role === "user") return "assistant";
    if (role === "assistant") return "user";
  }
  return startSpeaker === "agent" ? "assistant" : "user";
}

export interface MetricResult {
  metric: string;
  passed: boolean;
  reasoning: string;
  score?: number;
  threshold?: number;
  confidence?: number;
  kind?: "llm" | "global" | "rule" | "external" | null;
  key?: string | null;
  criterion?: string | null;
}

export interface ToolCall {
  name: string;
  arguments: Record<string, unknown>;
  result?: string;
}

export interface ModelsUsed {
  agent: string;
  simulator: string;
  judge: string;
}

export interface ModelOverride {
  role: string;
  requested: string;
  actual: string;
  reason: string;
}

export interface TestResult {
  test_id: string;
  test_name: string;
  status: "pass" | "fail" | "error" | "running" | "cancelled" | "imported";
  transcript: Message[];
  metric_results: MetricResult[];
  nodes_visited: string[];
  tools_called: ToolCall[];
  constraint_violations: string[];
  turn_count: number;
  duration_ms: number;
  end_reason: string;
  error_message?: string;
  models_used?: ModelsUsed;
  model_overrides?: ModelOverride[];
}

export interface TestRun {
  run_id: string;
  started_at: string;
  completed_at?: string;
  results: TestResult[];
  passed_count: number;
  failed_count: number;
}

export type TestType = "llm" | "rule";

export interface TestCase {
  name: string;
  user_prompt: string;
  dynamic_variables: Record<string, unknown>;
  tool_mocks: unknown[];
  type: TestType | string;
  llm_model?: string;
  // LLM test fields
  metrics: string[];
  // Rule test fields
  includes: string[];
  excludes: string[];
  patterns: string[];
}

export interface RunOptions {
  max_turns: number;
  timeout_seconds: number;
  verbose: boolean;
  agent_model: string;
  simulator_model: string;
  judge_model: string;
  no_cache?: boolean;
  concurrency?: number;
  repeat?: number;
}

export interface Settings {
  models: {
    agent: string | null;
    simulator: string | null;
    judge: string | null;
  };
  run: {
    max_turns: number;
    verbose: boolean;
    flow_judge: boolean;
    streaming: boolean;
    global_model_precedence: boolean;
    audio_eval: boolean;
    start_speaker?: StartSpeaker | null;
  };
  audio: {
    tts_url: string;
    stt_url: string;
  };
  diagnosis: DiagnosisSettings;
  env: Record<string, string>;
}

export interface DiagnosisSettings {
  score_tolerance: number;
  max_calls: number;
  write_skill_to_disk: boolean;
}

export interface ImporterInfo {
  source_type: string;
  description: string;
  file_patterns: string[];
}

export interface ExporterInfo {
  id: string;
  name: string;
  description: string;
  ext: string;
}

export interface GlobalMetric {
  name: string;
  criteria: string;
  threshold?: number | null;
  enabled: boolean;
}

export interface MetricsConfig {
  threshold: number;
  global_metrics: GlobalMetric[];
}

export interface AgentRecord {
  id: string;
  name: string;
  source_type: string;
  source_path: string | null;
  tests_paths: string[] | null;
  metrics_config?: MetricsConfig | null;
  start_speaker?: StartSpeaker | null;
  current_version_id?: string | null;
  created_at: string;
  updated_at: string;
}

export interface TestCaseRecord {
  id: string;
  agent_id: string;
  name: string;
  user_prompt: string;
  metrics: string;
  dynamic_variables: string;
  tool_mocks: string;
  type: string;
  llm_model: string | null;
  includes: string | null;
  excludes: string | null;
  patterns: string | null;
  created_at: string;
  updated_at: string;
  source_path: string | null;
  source_index: number | null;
}

export interface GalleryItem {
  id: string;
  name: string;
  description: string;
  tests: TestCase[];
}

export interface RunSummary {
  total: number;
  passed: number;
  failed: number;
  errors: number;
  running: number;
  imported: number;
  failed_names: string[];
}

export interface RunRecord {
  id: string;
  agent_id: string;
  purpose?: string | null;
  started_at: string;
  completed_at: string | null;
  summary?: RunSummary;
}

export interface RunResultRecord {
  id: string;
  run_id: string;
  test_case_id: string | null;
  call_id?: string | null;
  test_name: string;
  status: "pass" | "fail" | "error" | "running" | "cancelled" | "imported";
  duration_ms: number | null;
  turn_count: number | null;
  end_reason: string | null;
  error_message: string | null;
  transcript_json: string | null;
  metrics_json: string | null;
  audio_metrics_json: string | null;
  nodes_visited: string | null;
  tools_called: string | null;
  models_used: string | null;
  dynamic_variables?: Record<string, unknown> | null;
  source_kind?: "simulated" | "live" | "imported" | "replay" | null;
  source_result_id?: string | null;
  call_ref?: string | null;
  source_metadata?: Record<string, unknown> | null;
  repeat_index?: number | null;
  created_at: string;
}

export type StabilityVerdict = "stable_pass" | "stable_fail" | "flaky" | "pending" | "error";

export interface MetricStability {
  key: string;
  metric: string;
  runs: number;
  passed: number;
  mean: number | null;
  min: number | null;
  max: number | null;
  stddev: number | null;
}

export interface TestStability {
  key: string;
  name: string;
  runs: number;
  passed: number;
  failed: number;
  errored: number;
  pending: number;
  pass_rate: number | null;
  verdict: StabilityVerdict;
  metrics: MetricStability[];
}

export interface RunWithResults extends RunRecord {
  results: RunResultRecord[];
  stability?: TestStability[];
}

export interface StartRunResponse {
  id: string;
  agent_id: string;
  started_at: string;
  test_count: number;
  concurrency: number;
  repeat?: number;
}

export interface LoadDemoResponse {
  agent_id: string;
  agent_name: string;
  test_count: number;
  created: boolean;
}

export interface PlatformInfo {
  name: string;
  configured: boolean;
  env_key: string;
  required_env_keys: string[];
}

export type Platform = string;

export interface RemoteAgentInfo {
  id: string;
  name: string;
}

export interface PlatformStatus {
  configured: boolean;
  platform: string;
}

export interface ExportToPlatformResponse {
  id: string;
  name: string;
  platform: string;
}

export interface RetryInfo {
  result_id: string;
  error_type: string;
  message: string;
  attempt: number;
  max_attempts: number;
  retry_after: number;
}

export interface SyncStatus {
  can_sync: boolean;
  reason: string | null;
  platform: string | null;
  remote_id: string | null;
  needs_configuration?: boolean;
}

export interface SyncToPlatformResponse {
  id: string;
  name: string;
  platform: string;
  synced: boolean;
}

export type CallStatus = "pending" | "connecting" | "active" | "ended" | "error";

export interface CallTranscriptMessage {
  role: "user" | "assistant";
  content: string;
}

export interface CallRecord {
  id: string;
  agent_id: string;
  room_name: string;
  status: CallStatus;
  transcript: CallTranscriptMessage[];
  started_at: string;
  ended_at: string | null;
}

export interface RunResult {
  run_id: string;
  message?: string;
  details?: Record<string, string>;
}

export interface StartCallResponse {
  call_id: string;
  room_name: string;
  livekit_url: string;
  token: string | null;
}

export interface StartChatResponse {
  chat_id: string;
}

export interface ExactMatch {
  text: string;
  locations: string[];
}

export interface FuzzyMatch {
  texts: string[];
  locations: string[];
  similarity: number;
}

export interface DryAnalysis {
  exact: ExactMatch[];
  fuzzy: FuzzyMatch[];
}

export type AnchorKind =
  | "general_prompt"
  | "node_prompt"
  | "edge_condition"
  | "global_entry"
  | "go_back"
  | "snippet"
  | "missing_edge"
  | "dynamic_variable";

export interface Anchor {
  kind: AnchorKind;
  node_id?: string | null;
  edge_id?: string | null;
  target_node_id?: string | null;
  go_back_id?: string | null;
  snippet_name?: string | null;
  variable_name?: string | null;
  variable_origin?: "static" | "generated" | null;
}

export interface FaultLocation {
  anchor: Anchor;
  relevant_text: string;
  explanation: string;
}

export interface Diagnosis {
  fault_locations: FaultLocation[];
  root_cause: string;
  transcript_evidence: EvidenceQuote[];
}

export interface EvidenceQuote {
  turn_index?: number | null;
  quote: string;
}

export interface PromptChange {
  anchor: Anchor;
  original_text: string;
  proposed_text: string;
  rationale: string;
}

export interface FixSuggestion {
  changes: PromptChange[];
  summary: string;
  confidence: number;
}

export type FindingStatus =
  | "open"
  | "fix_proposed"
  | "fixed"
  | "not_reproduced"
  | "false_positive"
  | "wont_fix";

export type PersonFindingStatus = "open" | "false_positive" | "wont_fix";

export interface AnchorResolution {
  version_id: string | null;
  status: "resolved" | "stale";
  text: string | null;
  editable: boolean;
}

export interface FindingAnchor extends Anchor {
  id: string;
  agent_version_id: string | null;
  resolution?: AnchorResolution | null;
}

export interface FindingEvidence {
  id: string;
  result_id: string | null;
  run_id: string | null;
  source_kind: "simulated" | "live" | "imported" | "replay" | null;
  test_name: string | null;
  metric_key: string | null;
  quotes: EvidenceQuote[];
  withdrawn_at: string | null;
}

export interface Finding {
  id: string;
  agent_id: string;
  agent_version_id: string | null;
  status: FindingStatus;
  root_cause: string | null;
  judge_model: string | null;
  skill_revision_id: string | null;
  fixed_by_version_id: string | null;
  created_at: string | null;
  updated_at: string | null;
  anchors: FindingAnchor[];
  evidence: FindingEvidence[];
}

export interface FindingFilters {
  status?: FindingStatus[];
  node_id?: string;
  run_id?: string;
  source_kind?: "simulated" | "live" | "imported" | "replay";
  anchor_kind?: AnchorKind;
}

export interface PhaseUsage {
  calls: number;
  cached_calls: number;
  unknown_calls: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
}

export interface UsageReport {
  phases: Record<string, PhaseUsage>;
  total: PhaseUsage;
}

export interface DiagnoseResponse {
  diagnosis: Diagnosis;
  fix: FixSuggestion;
  finding_id: string;
  finding: Finding;
  result_id: string;
  run_id: string;
  usage: UsageReport;
}

export interface FindingMerge {
  finding_id: string;
  created: boolean;
  result_ids: string[];
  root_cause: string | null;
}

export interface RunDiagnosisError {
  result_id: string;
  error: string;
}

export interface RunDiagnosis {
  run_id: string;
  agent_id: string;
  diagnosed_result_ids: string[];
  skipped_result_ids: string[];
  errors: RunDiagnosisError[];
  merges: FindingMerge[];
  findings: Finding[];
  usage: UsageReport;
}

export interface RunDiagnoseRequest {
  model?: string;
  max_calls?: number;
}

export interface FindingSplit {
  source: Finding;
  finding: Finding;
}

export type GuidelineKind = "judge_caution" | "fix_pattern" | "replay_gap" | "avoid";

export type GuidelineStatus = "proposed" | "active" | "retired";

export type GuidelineDecision = "accept" | "reject" | "retire";

export interface GuidelineScope {
  type: "agent" | "metric" | "anchor";
  metric_key: string | null;
  metric: string | null;
  anchor: Anchor | null;
}

export interface GuidelineEvidence {
  id: string;
  finding_id: string | null;
  fix_attempt_id: string | null;
  withdrawn_at: string | null;
}

export interface GuidelineOutcomeStats {
  findings: number;
  attempts: number;
  verdicts: Partial<Record<AttemptVerdict, number>>;
  regressions: number;
  mean_iterations_to_fixed: number | null;
}

export interface GuidelineStats {
  used: GuidelineOutcomeStats;
  shadow: GuidelineOutcomeStats;
}

export interface Guideline {
  id: string;
  agent_id: string;
  kind: GuidelineKind;
  scope: GuidelineScope;
  cue: string;
  action: string;
  metric_wording: string | null;
  status: GuidelineStatus;
  created_at: string | null;
  updated_at: string | null;
  evidence: GuidelineEvidence[];
  stats: GuidelineStats;
  used_in_findings?: string[];
}

export interface GuidelineEdit {
  cue?: string;
  action?: string;
  metric_wording?: string;
}

export interface SkillRevision {
  id: string;
  agent_id: string;
  number: number;
  content_hash: string;
  created_at: string | null;
}

export interface ImprovementSkill {
  name: string;
  revision: SkillRevision;
  files: Record<string, string>;
  notes: string;
}

export interface DiagnoseRequest {
  result_id?: string;
  transcript?: Message[];
  metric_results?: MetricResult[];
  nodes_visited?: string[];
  scenario?: string;
  dynamic_variables?: Record<string, unknown>;
  model?: string;
}

export interface ApplyFixResponse {
  iteration: number;
  changes_applied: PromptChange[];
  changes_skipped: SkippedChange[];
  test_passed: boolean;
  metric_results: MetricResult[];
  verdict: AttemptVerdict | null;
  outcomes: MetricOutcome[];
  improved: boolean;
  original_scores: Record<string, number>;
  new_scores: Record<string, number>;
}

export interface SkippedChange {
  change: PromptChange;
  reason: string;
  detail?: string | null;
}

export type AttemptVerdict = "regressed" | "fixed" | "improved" | "no_change";

export interface MetricOutcome {
  source_result_id?: string | null;
  key: string;
  metric: string;
  target: boolean;
  outcome: "regressed" | "improved" | "unchanged" | "error" | "not_rejudgeable";
  baseline_passed?: boolean | null;
  baseline_score?: number | null;
  new_passed?: boolean | null;
  new_score?: number | null;
  threshold?: number | null;
  diverged: boolean;
}

export type FixLoopStatus =
  | "queued"
  | "running"
  | "cancelling"
  | "completed"
  | "cancelled"
  | "error";

export type FixLoopVerdict = AttemptVerdict | "not_reproduced";

export type FixLoopStopReason =
  | "fixed"
  | "not_reproduced"
  | "max_iterations"
  | "duplicate_candidate"
  | "cancelled";

export interface FixLoopParams {
  max_iterations: number;
  score_tolerance: number;
  max_calls: number;
  include_other_calls: boolean;
  result_ids: string[] | null;
  save_on_fixed: boolean;
}

export interface EvaluationSet {
  target_result_ids: string[];
  included_result_ids: string[];
  sampled_out_result_ids: string[];
  unjudgeable_result_ids: string[];
  baseline_error_result_ids: string[];
}

export interface DivergencePoint {
  turn: number;
  message_index: number | null;
}

export interface Divergence {
  node_path: DivergencePoint | null;
  text: DivergencePoint | null;
  tool_call: DivergencePoint | null;
}

export interface AppliedChange {
  change: PromptChange;
  normalised: boolean;
}

export interface CallOutcome {
  source_result_id: string;
  test_name: string | null;
  target: boolean;
  baseline_result_id: string | null;
  patched_result_id: string | null;
  patched_status: string | null;
  error: string | null;
  retried: boolean;
  divergence: Divergence | null;
  metrics: MetricOutcome[];
}

export interface FixAttempt {
  id: string;
  fix_loop_id: string;
  finding_id: string | null;
  iteration: number;
  base_version_id: string | null;
  candidate_version_id: string | null;
  run_id: string | null;
  changes_proposed: PromptChange[];
  changes_applied: AppliedChange[];
  changes_skipped: SkippedChange[];
  summary: string | null;
  outcomes: CallOutcome[];
  verdict: AttemptVerdict | null;
  tolerance: number | null;
  usage: UsageReport | null;
  skill_revision_id: string | null;
  saved_version_id: string | null;
  needs_recheck: boolean;
  created_at: string | null;
}

export interface FixLoop {
  id: string;
  agent_id: string;
  finding_id: string;
  status: FixLoopStatus;
  params: FixLoopParams;
  base_version_id: string | null;
  baseline_run_id: string | null;
  metrics_snapshot: MetricsConfig | null;
  cache_enabled: boolean | null;
  evaluation_set: EvaluationSet;
  verdict: FixLoopVerdict | null;
  stop_reason: FixLoopStopReason | null;
  error: string | null;
  usage: UsageReport | null;
  heartbeat_at: string | null;
  created_at: string | null;
  completed_at: string | null;
  attempts: FixAttempt[];
  finding: Finding | null;
}

export interface StartFixLoopRequest {
  finding_id?: string;
  diagnose?: DiagnoseRequest;
  max_iterations?: number;
  score_tolerance?: number;
  max_calls?: number;
  include_other_calls?: boolean;
  result_ids?: string[];
  save_on_fixed?: boolean;
  dry_run?: boolean;
  options?: Partial<RunOptions>;
  model?: string;
}

export interface FixLoopEstimate {
  dry_run: true;
  evaluation_set: EvaluationSet;
  calls: number;
  estimated_llm_calls: number;
  cache_enabled: boolean;
}

export interface SavedFixAttempt {
  attempt: FixAttempt;
  version: Record<string, unknown>;
  rebased: boolean;
}

export interface FixLoopUpdatedEvent {
  type: "fix_loop_updated";
  fix_loop_id: string;
  finding_id: string;
  status: FixLoopStatus;
  verdict: FixLoopVerdict | null;
  attempts: number;
  max_iterations?: number | null;
}

export interface NodeAssignment {
  node_id: string;
  sub_agent_id: string;
  rationale: string;
}

export interface PromptSegment {
  sub_agent_id: string;
  segment_text: string;
  purpose: string;
}

export interface SubAgentSpec {
  sub_agent_id: string;
  name: string;
  description: string;
  node_ids: string[];
  prompt_segments: PromptSegment[];
}

export interface HandoffRule {
  source_sub_agent_id: string;
  target_sub_agent_id: string;
  condition: string;
  description: string | null;
}

export interface DecompositionPlan {
  num_sub_agents: number;
  sub_agents: SubAgentSpec[];
  handoff_rules: HandoffRule[];
  rationale: string;
}

export interface SubAgentManifestEntry {
  sub_agent_id: string;
  name: string;
  description: string;
  filename: string;
}

export interface OrchestratorManifest {
  entry_sub_agent_id: string;
  sub_agents: SubAgentManifestEntry[];
  handoff_rules: HandoffRule[];
}

export interface DecompositionResult {
  plan: DecompositionPlan;
  sub_graphs: Record<string, AgentGraph>;
  manifest: OrchestratorManifest;
}

export type PlotNodeType =
  | "conversation"
  | "logic"
  | "extract"
  | "function"
  | "end"
  | "transfer"
  | "end_call"
  | "global_entry"
  | "go_back";

export type PlotEdgeKind = "prompt" | "equation" | "always" | "go_back" | "global_entry" | "end_call";

export interface PlotNode {
  mid: string;
  id: string | null;
  type: PlotNodeType;
  is_global: boolean;
  is_entry: boolean;
}

export interface PlotEdge {
  mid: string;
  id: string | null;
  source: string | null;
  target: string | null;
  kind: PlotEdgeKind;
}

export interface AgentPlot {
  agent_id: string;
  version_id: string | null;
  version_number: number | null;
  mermaid: string;
  nodes: PlotNode[];
  edges: PlotEdge[];
}

export interface ElementCoverage {
  results: number;
  tests: number;
  calls: number;
  open_findings: number;
  stale_findings: number;
}

export interface AgentCoverage {
  agent_id: string;
  version_id: string | null;
  runs: number;
  results: number;
  nodes: Record<string, ElementCoverage>;
  edges: Record<string, ElementCoverage>;
  unplaced_findings: number;
}

export interface AgentVersion {
  id: string;
  agent_id: string;
  number: number;
  parent_id: string | null;
  kind: "saved" | "candidate";
  origin: "import" | "edit" | "file" | "fix" | "revert" | "migration";
  fix_attempt_id: string | null;
  finding_id?: string | null;
  created_by: "ui" | "cli" | "api" | "fix_loop";
  content_hash: string;
  created_at: string;
}

export interface GraphChange {
  kind: string;
  node_id: string | null;
  edge_id: string | null;
  go_back_id: string | null;
  snippet_name: string | null;
  before: string | null;
  after: string | null;
}

export function globalConditionText(setting: GlobalNodeSetting): string {
  const joiner = setting.logical_operator === "or" ? " OR " : " AND ";
  const equations = (setting.equations ?? [])
    .map((eq) =>
      eq.operator === "exists" || eq.operator === "not_exist"
        ? `${eq.left} ${eq.operator}`
        : `${eq.left} ${eq.operator} ${eq.right}`,
    )
    .join(joiner);
  return [equations, setting.condition].filter(Boolean).join(" OR ");
}
