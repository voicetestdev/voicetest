from datetime import datetime
from typing import Any
from typing import NotRequired
from typing import TypedDict


type JsonObject = dict[str, Any]


class AgentRow(TypedDict):
    id: str
    user_id: str | None
    name: str
    source_type: str
    source_path: str | None
    tests_paths: list[str] | None
    metrics_config: JsonObject | None
    start_speaker: str | None
    current_version_id: str | None
    created_at: str | None
    updated_at: str | None


class AgentVersionRow(TypedDict):
    id: str
    agent_id: str
    number: int
    parent_id: str | None
    content_hash: str
    source_hash: str | None
    kind: str
    origin: str
    fix_attempt_id: str | None
    created_by: str
    created_at: str | None
    finding_id: NotRequired[str | None]


class TestCaseRow(TypedDict):
    id: str
    agent_id: str
    name: str
    user_prompt: str
    metrics: list[str] | None
    dynamic_variables: JsonObject | None
    tool_mocks: list[Any] | None
    type: str
    llm_model: str | None
    includes: list[str] | None
    excludes: list[str] | None
    patterns: list[str] | None
    created_at: str | None
    updated_at: str | None
    source_path: str | None
    source_index: int | None


class RunRow(TypedDict):
    id: str
    user_id: str | None
    agent_id: str
    agent_version_id: str | None
    metrics_config_hash: str | None
    purpose: str | None
    started_at: str | None
    completed_at: str | None


class NewRunRow(TypedDict):
    id: str
    user_id: str | None
    agent_id: str
    agent_version_id: str | None
    metrics_config_hash: str | None
    purpose: str | None
    started_at: datetime
    completed_at: None


class RunSummary(TypedDict):
    total: int
    passed: int
    failed: int
    errors: int
    running: int
    imported: int
    failed_names: list[str]


class RunSummaryRow(RunRow):
    summary: RunSummary


class ResultRow(TypedDict):
    id: str
    run_id: str
    test_case_id: str | None
    call_id: str | None
    test_name: str | None
    status: str | None
    source_kind: str | None
    duration_ms: int | None
    turn_count: int | None
    end_reason: str | None
    error_message: str | None
    transcript_json: list[JsonObject] | None
    metrics_json: list[JsonObject] | None
    audio_metrics_json: list[JsonObject] | None
    nodes_visited: list[str] | None
    tools_called: list[JsonObject] | None
    models_used: JsonObject | None
    judge_input: str
    events_json: list[JsonObject] | None
    dynamic_variables: JsonObject | None
    dynamic_variables_hash: str | None
    source_result_id: str | None
    call_ref: str | None
    source_metadata: JsonObject | None
    voicetest_version: str | None
    created_at: str | None


class RunWithResultsRow(RunRow):
    results: list[ResultRow]


class NodeVisitRow(TypedDict):
    nodes_visited: list[str]
    test_case_id: str | None


class CallRow(TypedDict):
    id: str
    agent_id: str
    room_name: str
    status: str
    transcript_json: list[JsonObject] | None
    test_id: str | None
    agent_version_id: str | None
    started_at: str | None
    ended_at: str | None


class FindingAnchorRow(TypedDict):
    id: str
    agent_version_id: str | None
    kind: str
    node_id: str | None
    edge_id: str | None
    target_node_id: str | None
    go_back_id: str | None
    snippet_name: str | None
    variable_name: str | None
    variable_origin: str | None


class FindingEvidenceRow(TypedDict):
    id: str
    result_id: str | None
    run_id: str | None
    source_kind: str | None
    test_name: str | None
    metric_key: str | None
    quotes: list[JsonObject]
    withdrawn_at: str | None


class FindingRow(TypedDict):
    id: str
    agent_id: str
    agent_version_id: str | None
    status: str
    root_cause: str | None
    judge_model: str | None
    skill_revision_id: str | None
    fixed_by_version_id: str | None
    created_at: str | None
    updated_at: str | None
    anchors: list[FindingAnchorRow]
    evidence: list[FindingEvidenceRow]


class FixLoopRow(TypedDict):
    id: str
    agent_id: str
    finding_id: str
    status: str
    params: JsonObject | None
    base_version_id: str | None
    baseline_run_id: str | None
    metrics_snapshot: JsonObject | None
    cache_enabled: bool | None
    evaluation_set: JsonObject | None
    diagnosis: JsonObject | None
    usage: JsonObject | None
    verdict: str | None
    stop_reason: str | None
    error: str | None
    heartbeat_at: str | None
    completed_at: str | None
    created_at: str | None


class FixAttemptRow(TypedDict):
    id: str
    fix_loop_id: str
    finding_id: str | None
    iteration: int
    base_version_id: str | None
    candidate_version_id: str | None
    run_id: str | None
    changes_proposed: list[JsonObject] | None
    changes_applied: list[JsonObject] | None
    changes_skipped: list[JsonObject] | None
    summary: str | None
    outcomes: list[JsonObject] | None
    verdict: str | None
    tolerance: float | None
    usage: JsonObject | None
    skill_revision_id: str | None
    saved_version_id: str | None
    needs_recheck: bool | None
    created_at: str | None


class GuidelineEvidenceRow(TypedDict):
    id: str
    finding_id: str | None
    fix_attempt_id: str | None
    withdrawn_at: str | None


class GuidelineRow(TypedDict):
    id: str
    agent_id: str
    kind: str
    scope: JsonObject | None
    cue: str | None
    action: str | None
    metric_wording: str | None
    status: str
    created_at: str | None
    updated_at: str | None
    evidence: list[GuidelineEvidenceRow]


class GuidelineUseRow(TypedDict):
    guideline_id: str
    finding_id: str | None
    fix_attempt_id: str | None
    mode: str
    verdict: str | None
    iteration: int | None


class SkillRevisionRow(TypedDict):
    id: str
    agent_id: str
    number: int
    content_hash: str
    files: dict[str, str]
    notes: str
    created_at: str | None
