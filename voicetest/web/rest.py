"""REST API for voicetest."""

import asyncio
from collections.abc import AsyncGenerator
from collections.abc import Mapping
import contextlib
from datetime import UTC
from datetime import datetime
from importlib.metadata import version as pkg_version
import json
import logging
import os
from pathlib import Path
from pathlib import PurePosixPath
import tempfile
from typing import Annotated
from typing import Any
from typing import cast

from fastapi import APIRouter
from fastapi import BackgroundTasks
from fastapi import Depends
from fastapi import FastAPI
from fastapi import File
from fastapi import Header
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi import Response
from fastapi import UploadFile
from fastapi import WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
import punq
from pydantic import BaseModel
from pydantic import Field
from pydantic import ValidationError
from pydantic import model_validator
from sqlalchemy import bindparam
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.websockets import WebSocketDisconnect
from starlette.websockets import WebSocketState

from voicetest.container import create_container
from voicetest.demo import get_demo_agent
from voicetest.demo import get_demo_tests
from voicetest.exceptions import InvalidAnchorError
from voicetest.exceptions import InvalidTransitionError
from voicetest.exceptions import NotFoundError
from voicetest.exceptions import NotRejudgeableError
from voicetest.exceptions import PromoteRefusedError
from voicetest.exceptions import ReadOnlyAgentError
from voicetest.exceptions import RoundTripError
from voicetest.exceptions import StaleGraphSchemaError
from voicetest.exceptions import VersionConflictError
from voicetest.importers.transcripts.retell import parse_retell_file
from voicetest.judges.metric import Conversation
from voicetest.llm.usage import UsageReport
from voicetest.models.agent import AgentGraph
from voicetest.models.agent import GlobalMetric
from voicetest.models.agent import MetricsConfig
from voicetest.models.anchor import Anchor
from voicetest.models.anchor import AnchorKind
from voicetest.models.diagnosis import Diagnosis as DiagnosisModel
from voicetest.models.diagnosis import FixAttemptResult
from voicetest.models.diagnosis import FixSuggestion
from voicetest.models.diagnosis import PromptChange as PromptChangeModel
from voicetest.models.events import JUDGE_INPUT_TRANSCRIPT
from voicetest.models.events import JudgeEvent
from voicetest.models.events import JudgeInput
from voicetest.models.finding import FindingRecord
from voicetest.models.finding import FindingSplit
from voicetest.models.finding import FindingStatus
from voicetest.models.finding import RunDiagnosis
from voicetest.models.fix_loop import FixLoopEstimate
from voicetest.models.fix_loop import FixLoopRecord
from voicetest.models.fix_loop import FixLoopStatus
from voicetest.models.fix_loop import SavedAttempt
from voicetest.models.guideline import GuidelineDecision
from voicetest.models.guideline import GuidelineRecord
from voicetest.models.guideline import GuidelineStatus
from voicetest.models.guideline import SkillRecord
from voicetest.models.plot import AgentCoverage
from voicetest.models.plot import AgentPlot
from voicetest.models.results import Message
from voicetest.models.results import MetricResult
from voicetest.models.results import ModelRole
from voicetest.models.results import ModelSource
from voicetest.models.results import TestResult
from voicetest.models.results import TestRun
from voicetest.models.test_case import RunOptions
from voicetest.models.test_case import StartSpeaker
from voicetest.models.test_case import TestCase
from voicetest.rsi.anchors import complete_anchor
from voicetest.rsi.formatting import DynamicVariableContext
from voicetest.rsi.formatting import variable_values
from voicetest.rsi.metrics import external_metric
from voicetest.rsi.metrics import external_metrics_by_call
from voicetest.services.agents import AgentService
from voicetest.services.decompose import DecomposeService
from voicetest.services.diagnosis import DiagnosisService
from voicetest.services.discovery import DiscoveryService
from voicetest.services.evaluation import EvaluationService
from voicetest.services.findings import FindingService
from voicetest.services.fix_loop_runner import FixLoopRunner
from voicetest.services.fix_loops import FixLoopService
from voicetest.services.fix_loops import loop_params
from voicetest.services.guidelines import GuidelineService
from voicetest.services.platforms import PlatformService
from voicetest.services.run_runner import RunJob
from voicetest.services.run_runner import RunRunner
from voicetest.services.runs import PURPOSE_TEST
from voicetest.services.runs import RunService
from voicetest.services.settings import SettingsService
from voicetest.services.snippets import SnippetService
from voicetest.services.testing.cases import TestCaseService
from voicetest.services.testing.execution import TestExecutionService
from voicetest.services.testing.execution import resolve_run_options
from voicetest.services.testing.stability import stability_from_rows
from voicetest.services.versions import ACTOR
from voicetest.services.versions import CREATED_BY_API
from voicetest.services.versions import CREATED_BY_UI
from voicetest.services.versions import AgentVersionService
from voicetest.settings import Settings
from voicetest.settings import choose_model
from voicetest.storage.models import Result as ResultModel
from voicetest.storage.models import Run as RunModel
from voicetest.storage.records import AgentRow
from voicetest.storage.records import CallRow
from voicetest.storage.records import FindingRow
from voicetest.storage.records import ResultRow
from voicetest.storage.repositories import AgentRepository
from voicetest.storage.repositories import CallRepository
from voicetest.storage.repositories import FindingRepository
from voicetest.storage.repositories import RunRepository
from voicetest.storage.repositories import TestCaseRepository
from voicetest.util.cache import setup_cache_from_settings
from voicetest.util.pathutil import resolve_within
from voicetest.web.calls import CallManager
from voicetest.web.chat import ChatManager
from voicetest.web.coordinator import RunCoordinator
from voicetest.web.feeds import AgentFeed
from voicetest.web.feeds import PushFeed
from voicetest.web.feeds import RunFeed
from voicetest.web.linked_watch import LinkedAgentWatcher


# Configure logging from env var set by CLI (carries across uvicorn --reload workers).
# Can't use basicConfig here — uvicorn already configured the root logger, making it a no-op.
_log_level = os.environ.get("VOICETEST_LOG_LEVEL", "WARNING").upper()
_vt_logger = logging.getLogger("voicetest")
_vt_logger.setLevel(getattr(logging, _log_level, logging.WARNING))
if not _vt_logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(levelname)s:%(name)s:%(message)s"))
    _vt_logger.addHandler(_handler)
_vt_logger.info("voicetest logging configured at %s", _log_level)


def _resolve[T](http_request: Request, cls: type[T]) -> T:
    """Resolve a service/repo/manager from the request-scoped container.

    `app.state.container` is set by the lifespan handler. Endpoints use this helper
    instead of holding services in module globals so per-request scoping (notably
    Postgres Session) works."""
    return http_request.app.state.container.resolve(cls)


def _db_session(http_request: Request) -> Session:
    """Resolve the DB session and recover from a failed-transaction state.

    DuckDB uses a singleton session; if its transaction failed, roll back so
    the next query starts clean."""
    session = _resolve(http_request, Session)
    if not session.is_active:
        session.rollback()
    return session


_logger = logging.getLogger("voicetest.web.rest")

_ORPHAN_ERROR_MESSAGE = "Run orphaned - backend stopped"
DEPRECATION_HEADER = "Deprecation"

# Pre-compiled SQL for orphan cleanup. Two bulk UPDATEs replace N+1
# round-trips and use guard clauses so a redundant cleanup (e.g. after a
# server restart where the in-memory guard was lost) is a no-op rather
# than overwriting an already-finalized run/result.
_UPDATE_RUN_COMPLETED = text(
    "UPDATE runs SET completed_at = :ts WHERE id = :rid AND completed_at IS NULL"
)
_UPDATE_RESULTS_ORPHANED = text(
    "UPDATE results "
    "SET status = 'error', error_message = :msg "
    "WHERE id IN :rids AND status = 'running'"
).bindparams(bindparam("rids", expanding=True))


def init_storage(container: punq.Container) -> None:
    """Initialize storage (touches Session to create engine) and register linked agents."""
    container.resolve(Session)

    linked_agents = os.environ.get("VOICETEST_LINKED_AGENTS", "")
    linked_tests_raw = os.environ.get("VOICETEST_LINKED_TESTS", "")

    # Parse linked tests: "agent_path=test1,test2;agent_path2=test3"
    tests_by_agent: dict[str, list[str]] = {}
    if linked_tests_raw:
        for pair in linked_tests_raw.split(";"):
            pair = pair.strip()
            if "=" not in pair:
                continue
            agent_path, test_paths_str = pair.split("=", 1)
            agent_path = agent_path.strip()
            test_paths = [p.strip() for p in test_paths_str.split(",") if p.strip()]
            if agent_path and test_paths:
                tests_by_agent[agent_path] = test_paths

    if linked_agents:
        agent_service = container.resolve(AgentService)
        for agent_path in linked_agents.split(","):
            agent_path = agent_path.strip()
            if agent_path:
                tests_paths = tests_by_agent.get(agent_path)
                try:
                    agent_service.register_linked_agent(Path(agent_path), tests_paths=tests_paths)
                except Exception:
                    _logger.exception("Could not register linked agent %s", agent_path)


def _find_web_dist() -> Path | None:
    """Find the web dist folder at <repo-root>/web/dist.

    This file lives at voicetest/web/rest.py, so the repo root is two parents up."""
    dist = Path(__file__).parent.parent.parent / "web" / "dist"
    return dist if dist.exists() else None


WEB_DIST = _find_web_dist()


@contextlib.asynccontextmanager
async def _lifespan(app: FastAPI):
    """Build the DI container and wire startup work on first request.

    Tests that need to override services pre-populate ``app.state.container``
    before the lifespan runs; in that case we respect their container and
    just run the dependent startup steps against it."""
    if not hasattr(app.state, "container"):
        app.state.container = create_container()
    init_storage(app.state.container)
    settings = app.state.container.resolve(SettingsService).get_settings()
    setup_cache_from_settings(settings.cache)
    watcher = LinkedAgentWatcher(
        app.state.container.resolve(AgentService), app.state.container.resolve(AgentFeed)
    )
    watch = asyncio.create_task(watcher.run())
    try:
        yield
    finally:
        watch.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watch


app = FastAPI(
    title="voicetest",
    description="Voice agent test harness API",
    version=pkg_version("voicetest"),
    lifespan=_lifespan,
)


@app.exception_handler(VersionConflictError)
async def _version_conflict(_request: Request, exc: VersionConflictError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(PromoteRefusedError)
async def _promote_refused(_request: Request, exc: PromoteRefusedError) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content={"detail": str(exc), "skipped": [s.model_dump() for s in exc.skipped]},
    )


@app.exception_handler(ReadOnlyAgentError)
@app.exception_handler(RoundTripError)
async def _unwritable(_request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


# Add CORS middleware to allow cross-origin requests
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # nosemgrep: python.fastapi.security.wildcard-cors.wildcard-cors
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


async def _api_actor(
    x_voicetest_client: Annotated[str | None, Header()] = None,
) -> None:
    ACTOR.set(CREATED_BY_UI if x_voicetest_client == CREATED_BY_UI else CREATED_BY_API)


router = APIRouter(prefix="/api", dependencies=[Depends(_api_actor)])


# Request/Response models


class ImportRequest(BaseModel):
    """Request to import an agent config."""

    config: dict[str, Any]
    source: str | None = None


class RemoteAgentInfo(BaseModel):
    """Information about a remote agent on a platform."""

    id: str
    name: str


class PlatformStatusResponse(BaseModel):
    """Response from platform status check."""

    configured: bool
    platform: str


class PlatformInfo(BaseModel):
    """Information about a platform."""

    name: str
    configured: bool
    env_key: str
    required_env_keys: list[str]


class ConfigurePlatformRequest(BaseModel):
    """Request to configure platform credentials."""

    api_key: str
    api_secret: str | None = None


class ExportToPlatformRequest(BaseModel):
    """Request to export an agent to a platform."""

    graph: AgentGraph
    name: str | None = None


class ExportToPlatformResponse(BaseModel):
    """Response from exporting an agent to a platform."""

    id: str
    name: str
    platform: str


class SyncStatusResponse(BaseModel):
    """Response from sync status check."""

    can_sync: bool
    reason: str | None = None
    platform: str | None = None
    remote_id: str | None = None
    needs_configuration: bool = False


class SyncToPlatformRequest(BaseModel):
    """Request to sync an agent to its source platform."""

    graph: AgentGraph


class SyncToPlatformResponse(BaseModel):
    """Response from syncing an agent to a platform."""

    id: str
    name: str
    platform: str
    synced: bool


class ExportRequest(BaseModel):
    """Request to export an agent graph."""

    graph: AgentGraph
    format: str
    expanded: bool = False


class RunTestRequest(BaseModel):
    """Request to run a single test."""

    graph: AgentGraph
    test_case: TestCase
    options: RunOptions | None = None


class RunTestsRequest(BaseModel):
    """Request to run multiple tests."""

    graph: AgentGraph
    test_cases: list[TestCase]
    options: RunOptions | None = None


class EvaluateRequest(BaseModel):
    """Request to evaluate a transcript or a structured event timeline."""

    transcript: list[Message] | None = None
    events: list[JudgeEvent] | None = None
    metrics: list[str]

    @model_validator(mode="after")
    def _exactly_one_conversation(self) -> "EvaluateRequest":
        if (self.transcript is None) == (self.events is None):
            raise ValueError("Provide exactly one of transcript or events")
        return self


class CreateAgentRequest(BaseModel):
    """Request to create an agent from config or file path."""

    name: str
    config: dict[str, Any] | None = None
    path: str | None = None
    source: str | None = None


class UpdateAgentRequest(BaseModel):
    """Request to update an agent."""

    name: str | None = None
    default_model: str | None = None
    graph_json: str | None = None
    base_version_id: str | None = None


class UpdateSnippetRequest(BaseModel):
    """Request to create or update a single snippet."""

    text: str


class ApplySnippetsRequest(BaseModel):
    """Request to apply snippets: add them to graph and replace occurrences in prompts."""

    snippets: list[dict[str, str]]


class UpdatePromptRequest(BaseModel):
    """Request to replace the text an anchor points at.

    The flat node_id / transition_target_id / edge_id fields are the deprecated form:
    no node_id means the general prompt, an edge field means that edge's condition,
    otherwise the node's prompt."""

    prompt_text: str
    anchor: Anchor | None = None
    node_id: str | None = Field(default=None, description="Deprecated: use anchor.")
    transition_target_id: str | None = Field(default=None, description="Deprecated: use anchor.")
    edge_id: str | None = Field(default=None, description="Deprecated: use anchor.")

    def legacy_anchor(self) -> Anchor:
        if self.edge_id is not None or self.transition_target_id is not None:
            return Anchor(
                kind=AnchorKind.EDGE_CONDITION,
                node_id=self.node_id,
                edge_id=self.edge_id,
                target_node_id=self.transition_target_id,
            )
        if self.node_id is None:
            return Anchor(kind=AnchorKind.GENERAL_PROMPT)
        return Anchor(kind=AnchorKind.NODE_PROMPT, node_id=self.node_id)


class GoBackConditionRequest(BaseModel):
    """A go-back condition in a global node setting update."""

    id: str
    condition: str


class UpdateGlobalNodeSettingRequest(BaseModel):
    """Request to set a node's global_node_setting."""

    condition: str
    go_back_conditions: list[GoBackConditionRequest] = []


class UpdateMetadataRequest(BaseModel):
    """Request to merge updates into an agent's source_metadata."""

    updates: dict[str, Any]


class UpdateMetricsConfigRequest(BaseModel):
    """Request to update an agent's metrics configuration."""

    threshold: float = 0.7
    global_metrics: list[GlobalMetric] = []


class UpdateStartSpeakerRequest(BaseModel):
    """Request to set an agent's start speaker override; None defers to the template."""

    start_speaker: StartSpeaker | None = None


class CreateTestCaseRequest(BaseModel):
    """Request to create a test case."""

    name: str
    user_prompt: str
    metrics: list[str] = []
    dynamic_variables: dict[str, Any] = {}
    tool_mocks: list[Any] = []
    type: str = "simulation"
    llm_model: str | None = None
    includes: list[str] = []
    excludes: list[str] = []
    patterns: list[str] = []


class StartRunRequest(BaseModel):
    """Request to start a test run."""

    test_ids: list[str] | None = None
    options: RunOptions | None = None


class ReplayRunRequest(BaseModel):
    """Request to replay a run."""

    options: RunOptions | None = None


class LinkTestFileRequest(BaseModel):
    """Request to link a test file to an agent."""

    path: str


class ExportTestsRequest(BaseModel):
    """Request to export test cases."""

    format: str = "retell"
    test_ids: list[str] | None = None  # None means all tests


class StartCallResponse(BaseModel):
    """Response from starting a call."""

    call_id: str
    room_name: str
    livekit_url: str
    token: str | None = None


class CallStatusResponse(BaseModel):
    """Response with call status."""

    id: str
    agent_id: str
    room_name: str
    status: str
    transcript: list[dict[str, Any]]
    started_at: str
    ended_at: str | None = None


class StartChatResponse(BaseModel):
    """Response from starting a text chat."""

    chat_id: str


class StartChatRequest(BaseModel):
    """Request to start a text chat session."""

    dynamic_variables: dict[str, Any] = {}


class StartCallRequest(BaseModel):
    """Request to start a live voice call."""

    dynamic_variables: dict[str, Any] = {}
    test_id: str | None = None
    max_turns: int | None = None


class ImporterInfo(BaseModel):
    """Importer information for API response."""

    source_type: str
    description: str
    file_patterns: list[str]


# Endpoints


@router.get("/health")
async def health() -> dict[str, str]:
    """Health check endpoint."""
    return {"status": "ok"}


class ExportFormatInfo(BaseModel):
    """Export format information for API response."""

    id: str
    name: str
    description: str
    ext: str


@router.get("/importers", response_model=list[ImporterInfo])
async def list_importers(http_request: Request) -> list[ImporterInfo]:
    """List available importers."""
    importers = _resolve(http_request, DiscoveryService).list_importers()
    return [
        ImporterInfo(
            source_type=imp.source_type,
            description=imp.description,
            file_patterns=imp.file_patterns,
        )
        for imp in importers
    ]


@router.get("/exporters", response_model=list[ExportFormatInfo])
async def list_exporters(http_request: Request) -> list[ExportFormatInfo]:
    """List available export formats."""
    formats = _resolve(http_request, DiscoveryService).list_export_formats()
    return [ExportFormatInfo(**f) for f in formats]


@router.post("/agents/import", response_model=AgentGraph)
async def import_agent(request: ImportRequest, http_request: Request) -> AgentGraph:
    """Import an agent from config."""
    try:
        return await _resolve(http_request, AgentService).import_agent(
            request.config, source=request.source
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


@router.post("/agents/import-file", response_model=AgentGraph)
async def import_agent_file(
    file: UploadFile,
    http_request: Request,
    source: str | None = None,
) -> AgentGraph:
    """Import an agent from an uploaded file (XLSForm, JSON, etc.)."""
    try:
        async with _saved_upload(file) as tmp_path:
            return await _resolve(http_request, AgentService).import_agent(tmp_path, source=source)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


@router.post("/agents/export")
async def export_agent(request: ExportRequest, http_request: Request) -> dict[str, str]:
    """Export an agent graph to a format."""
    try:
        content = await _resolve(http_request, AgentService).export_agent(
            request.graph, format=request.format, expanded=request.expanded
        )
        return {"content": content, "format": request.format}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


@router.post("/runs/single", response_model=TestResult)
async def run_test(request: RunTestRequest, http_request: Request) -> TestResult:
    """Run a single test case."""
    return await _resolve(http_request, TestExecutionService).run_test(
        request.graph,
        request.test_case,
        options=request.options,
    )


@router.post("/runs", response_model=TestRun)
async def run_tests(request: RunTestsRequest, http_request: Request) -> TestRun:
    """Run multiple test cases."""
    return await _resolve(http_request, TestExecutionService).run_tests(
        request.graph,
        request.test_cases,
        options=request.options,
    )


@router.post("/evaluate", response_model=list[MetricResult])
async def evaluate_transcript(
    request: EvaluateRequest, http_request: Request
) -> list[MetricResult]:
    """Evaluate a transcript against metrics."""
    return await _resolve(http_request, EvaluationService).evaluate_transcript(
        cast(
            Conversation,
            request.events if request.events is not None else request.transcript,
        ),
        request.metrics,
    )


@router.get("/settings", response_model=Settings)
async def get_settings(http_request: Request) -> Settings:
    """Get current settings from .voicetest.toml."""
    return _resolve(http_request, SettingsService).get_settings()


@router.get("/settings/defaults", response_model=Settings)
async def get_default_settings(http_request: Request) -> Settings:
    """Get default settings (not from file)."""
    return _resolve(http_request, SettingsService).get_defaults()


@router.put("/settings", response_model=Settings)
async def update_settings(settings: Settings, http_request: Request) -> Settings:
    """Update settings in .voicetest.toml."""
    return _resolve(http_request, SettingsService).update_settings(settings)


@router.get("/agents")
async def list_agents(http_request: Request) -> list[dict[str, Any]]:
    """List all agents."""
    return cast(list[dict[str, Any]], _resolve(http_request, AgentService).list_agents())


@router.get("/agents/{agent_id}")
async def get_agent(agent_id: str, http_request: Request) -> dict[str, Any]:
    """Get agent by ID."""
    return cast(dict[str, Any], _require_agent(http_request, agent_id))


@router.get("/agents/{agent_id}/graph", response_model=None)
async def get_agent_graph(
    agent_id: str,
    response: Response,
    http_request: Request,
    if_none_match: str | None = Header(default=None),
) -> AgentGraph | Response:
    """Get the AgentGraph for an agent.

    For linked agents (source_path), uses file mtime for ETag-based caching.
    Returns 304 Not Modified if the file hasn't changed."""
    svc = _resolve(http_request, AgentService)
    try:
        graph, etag, not_modified = svc.get_graph_with_etag(agent_id, if_none_match)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except StaleGraphSchemaError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None

    if not_modified:
        return Response(status_code=304)

    if etag:
        response.headers["ETag"] = etag
        response.headers["Cache-Control"] = "private, must-revalidate"

    return cast(AgentGraph, graph)


@router.get("/agents/{agent_id}/variables")
async def get_agent_variables(agent_id: str, http_request: Request) -> dict[str, Any]:
    """Extract dynamic variable names from agent prompts.

    Scans general_prompt and all node state_prompt values for {{var}} placeholders.
    Returns unique variable names in first-appearance order."""
    svc = _resolve(http_request, AgentService)
    try:
        variables = svc.get_variables(agent_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    return {"variables": variables}


def _require_agent(http_request: Request, agent_id: str) -> AgentRow:
    """Get agent or raise 404."""
    agent = _resolve(http_request, AgentService).get_agent(agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")
    return agent


@contextlib.asynccontextmanager
async def _saved_upload(file: UploadFile) -> AsyncGenerator[Path, None]:
    """Save an UploadFile to a temp path; remove it on exit.

    Yields the Path. Raises HTTPException(400) if no filename was provided."""
    if not file.filename:
        raise HTTPException(status_code=400, detail="No filename provided")
    suffix = Path(file.filename).suffix
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        content = await file.read()
        tmp.write(content)
        tmp_path = Path(tmp.name)
    try:
        yield tmp_path
    finally:
        tmp_path.unlink(missing_ok=True)


def _load_agent_graph(http_request: Request, agent_id: str) -> tuple[AgentRow, AgentGraph]:
    """Load agent record and its graph. Raises HTTPException on failure."""
    try:
        return _resolve(http_request, AgentService).load_graph(agent_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


@router.get("/agents/{agent_id}/snippets")
async def get_snippets(agent_id: str, http_request: Request) -> dict[str, Any]:
    """Get all snippets defined for an agent."""
    svc = _resolve(http_request, SnippetService)
    try:
        return {"snippets": svc.get_snippets(agent_id)}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


@router.put("/agents/{agent_id}/snippets")
async def update_all_snippets(
    agent_id: str, body: dict[str, Any], http_request: Request
) -> dict[str, Any]:
    """Replace all snippets for an agent."""
    svc = _resolve(http_request, SnippetService)
    try:
        return {"snippets": svc.update_all_snippets(agent_id, body.get("snippets", {}))}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


@router.put("/agents/{agent_id}/snippets/{name}")
async def update_snippet(
    agent_id: str, name: str, request: UpdateSnippetRequest, http_request: Request
) -> dict[str, Any]:
    """Create or update a single snippet."""
    svc = _resolve(http_request, SnippetService)
    try:
        return {"snippets": svc.update_snippet(agent_id, name, request.text)}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


@router.delete("/agents/{agent_id}/snippets/{name}")
async def delete_snippet(agent_id: str, name: str, http_request: Request) -> dict[str, Any]:
    """Delete a single snippet."""
    svc = _resolve(http_request, SnippetService)
    try:
        return {"snippets": svc.delete_snippet(agent_id, name)}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


@router.post("/agents/{agent_id}/analyze-dry")
async def analyze_dry(agent_id: str, http_request: Request) -> dict[str, Any]:
    """Run auto-DRY analysis on an agent's prompts."""
    svc = _resolve(http_request, SnippetService)
    try:
        return svc.analyze_dry(agent_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


@router.post("/agents/{agent_id}/apply-snippets", response_model=AgentGraph)
async def apply_snippets(
    agent_id: str, request: ApplySnippetsRequest, http_request: Request
) -> AgentGraph:
    """Apply snippets: add them to graph and replace occurrences in prompts with {%name%} refs."""
    svc = _resolve(http_request, SnippetService)
    try:
        return svc.apply_snippets(agent_id, request.snippets)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


_SUPPORTED_TRANSCRIPT_FORMATS = {"retell"}


@router.post("/agents/{agent_id}/import-call")
async def import_call(
    agent_id: str,
    file: UploadFile,
    http_request: Request,
    format: str = "retell",
    metrics: UploadFile | None = None,
) -> dict[str, Any]:
    """Import call transcripts as a new Run with imported Results.

    The uploaded file's content is parsed by a platform-specific adapter
    (currently Retell only). Each conversation in the file becomes one Result
    inside the created Run, with no test_case_id linkage. An optional `metrics`
    file holds externally judged metric results keyed by call ID; calls with
    metrics are pass or fail, the rest stay imported."""
    _require_agent(http_request, agent_id)

    if format not in _SUPPORTED_TRANSCRIPT_FORMATS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Unsupported format: {format!r}. "
                f"Supported: {sorted(_SUPPORTED_TRANSCRIPT_FORMATS)}"
            ),
        )

    try:
        async with _saved_upload(file) as tmp_path:
            results = parse_retell_file(tmp_path)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None

    if not results:
        raise HTTPException(status_code=400, detail="No conversations found in file")

    try:
        metrics_by_call = (
            external_metrics_by_call(json.loads(await metrics.read())) if metrics else None
        )
        return cast(
            dict[str, Any],
            _resolve(http_request, RunService).import_calls(agent_id, results, metrics_by_call),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


class SetMetricsRequest(BaseModel):
    metrics: list[dict[str, Any]]


@router.post("/results/{result_id}/metrics")
async def set_result_metrics(
    result_id: str, request: SetMetricsRequest, http_request: Request
) -> dict[str, Any]:
    """Store externally judged metric results on a result, replacing its metrics.

    Each metric needs `metric` and `passed` (or `score` and `threshold`); `criterion`
    defaults to the metric text. The result becomes pass or fail."""
    try:
        metrics = [external_metric(m) for m in request.metrics]
    except (ValueError, ValidationError) as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    try:
        return cast(
            dict[str, Any],
            _resolve(http_request, RunService).set_result_metrics(result_id, metrics),
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


@router.post("/agents")
async def create_agent(request: CreateAgentRequest, http_request: Request) -> dict[str, Any]:
    """Create an agent from config dict or file path."""
    svc = _resolve(http_request, AgentService)
    try:
        return cast(
            dict[str, Any],
            svc.create_agent(
                name=request.name,
                config=request.config,
                path=request.path,
                source=request.source,
            ),
        )
    except json.JSONDecodeError as e:
        raise HTTPException(status_code=400, detail=f"Invalid JSON: {e}") from None
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    except FileNotFoundError:
        raise HTTPException(status_code=400, detail=f"File not found: {request.path}") from None
    except PermissionError:
        raise HTTPException(status_code=400, detail=f"Permission denied: {request.path}") from None


def _module_names(names: list[str]) -> tuple[list[str], str | None]:
    cleaned: list[str] = []
    for name in names:
        parts = PurePosixPath(name.replace("\\", "/")).parts
        parts = tuple(part for part in parts if part not in ("", "/", "."))
        if not parts or ".." in parts:
            raise HTTPException(status_code=400, detail=f"Invalid file name: {name}")
        cleaned.append("/".join(parts))
    folders = {name.split("/", 1)[0] for name in cleaned}
    if len(folders) == 1 and all("/" in name for name in cleaned):
        return [name.split("/", 1)[1] for name in cleaned], folders.pop()
    return cleaned, None


@router.post("/agents/upload")
async def create_agent_from_file(
    http_request: Request,
    file: UploadFile | None = None,
    files: Annotated[list[UploadFile] | None, File()] = None,
    name: str | None = None,
    source: str | None = None,
) -> dict[str, Any]:
    """Create an agent from an uploaded file (XLSForm, JSON, etc.) or several Python modules."""
    agent_svc = _resolve(http_request, AgentService)
    if files:
        raw_names = [upload.filename or "" for upload in files]
        if not all(raw_names):
            raise HTTPException(status_code=400, detail="No filename provided")
        names, folder = _module_names(raw_names)
        modules = {
            module: (await upload.read()).decode("utf-8", errors="replace")
            for module, upload in zip(names, files, strict=True)
        }
        agent_name = name or folder or PurePosixPath(names[0]).stem
        try:
            graph = await agent_svc.import_agent({"files": modules}, source=source or "livekit")
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from None
        return cast(dict[str, Any], agent_svc.create_agent_from_graph(agent_name, graph))

    if file is None or not file.filename:
        raise HTTPException(status_code=400, detail="No filename provided")

    agent_name = name or Path(file.filename).stem

    try:
        async with _saved_upload(file) as tmp_path:
            graph = await agent_svc.import_agent(tmp_path, source=source)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None

    return cast(dict[str, Any], agent_svc.create_agent_from_graph(agent_name, graph))


@router.put("/agents/{agent_id}")
async def update_agent(
    agent_id: str, request: UpdateAgentRequest, http_request: Request
) -> dict[str, Any]:
    """Update an agent. Graph and model changes become a new agent version."""
    _require_agent(http_request, agent_id)
    try:
        return cast(
            dict[str, Any],
            _resolve(http_request, AgentService).update_agent(
                agent_id,
                name=request.name,
                default_model=request.default_model,
                graph_json=request.graph_json,
                base_version_id=request.base_version_id,
            ),
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


@router.put("/agents/{agent_id}/prompts", response_model=AgentGraph)
async def update_prompt(
    agent_id: str, request: UpdatePromptRequest, http_request: Request, response: Response
) -> AgentGraph:
    """Replace the text an anchor points at: the general prompt, a node prompt, an edge
    condition, a global entry or go-back condition, or a snippet.

    Requests without an anchor use the deprecated flat fields and get a Deprecation
    header. For linked-file agents, writes back to the source file on disk."""
    anchor = request.anchor
    if anchor is None:
        response.headers[DEPRECATION_HEADER] = "true"
        anchor = request.legacy_anchor()
    try:
        return _resolve(http_request, AgentService).update_prompt(
            agent_id, prompt_text=request.prompt_text, anchor=anchor
        )
    except InvalidAnchorError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    except ValueError as e:
        detail = str(e)
        status = 400 if "Cannot write" in detail else 404
        raise HTTPException(status_code=status, detail=detail) from None


@router.put("/agents/{agent_id}/nodes/{node_id}/global-setting", response_model=AgentGraph)
async def update_global_node_setting(
    agent_id: str,
    node_id: str,
    request: UpdateGlobalNodeSettingRequest,
    http_request: Request,
) -> AgentGraph:
    """Set a node's global_node_setting (entry condition + go-back conditions)."""
    setting = {
        "condition": request.condition,
        "go_back_conditions": [
            {"id": gb.id, "condition": gb.condition} for gb in request.go_back_conditions
        ],
    }
    try:
        return _resolve(http_request, AgentService).update_global_node_setting(
            agent_id, node_id, setting
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


@router.delete("/agents/{agent_id}/nodes/{node_id}/global-setting", response_model=AgentGraph)
async def delete_global_node_setting(
    agent_id: str, node_id: str, http_request: Request
) -> AgentGraph:
    """Remove a node's global_node_setting."""
    try:
        return _resolve(http_request, AgentService).update_global_node_setting(
            agent_id, node_id, None
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


@router.put("/agents/{agent_id}/metadata", response_model=AgentGraph)
async def update_metadata(
    agent_id: str, request: UpdateMetadataRequest, http_request: Request
) -> AgentGraph:
    """Merge updates into an agent's source_metadata."""
    try:
        return _resolve(http_request, AgentService).update_metadata(agent_id, request.updates)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


@router.get("/agents/{agent_id}/versions")
async def list_agent_versions(agent_id: str, http_request: Request) -> list[dict[str, Any]]:
    """List an agent's versions, newest first, without their graphs."""
    _require_agent(http_request, agent_id)
    return cast(
        list[dict[str, Any]], _resolve(http_request, AgentVersionService).list_versions(agent_id)
    )


@router.get("/agent-versions/{version_id}")
async def get_agent_version(version_id: str, http_request: Request) -> dict[str, Any]:
    """Get one agent version with its graph."""
    try:
        return _resolve(http_request, AgentVersionService).get_version(version_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


@router.get("/agents/{agent_id}/plot", response_model=AgentPlot)
async def get_agent_plot(
    agent_id: str, http_request: Request, version: str | None = None
) -> AgentPlot:
    """Mermaid plot of an agent version (current by default), its drawn elements mapped to IDs."""
    _require_agent(http_request, agent_id)
    try:
        return _resolve(http_request, AgentVersionService).plot(agent_id, version)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except StaleGraphSchemaError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


@router.get("/agents/{agent_id}/coverage", response_model=AgentCoverage)
async def get_agent_coverage(
    agent_id: str, http_request: Request, version: str | None = None
) -> AgentCoverage:
    """Node and edge visits across an agent version's runs, with open-finding counts."""
    _require_agent(http_request, agent_id)
    try:
        return _resolve(http_request, FindingService).plot_coverage(agent_id, version)
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


@router.get("/agents/{agent_id}/versions/{from_version_id}/diff/{to_version_id}")
async def diff_agent_versions(
    agent_id: str, from_version_id: str, to_version_id: str, http_request: Request
) -> list[dict[str, Any]]:
    """List the prompt, condition, snippet, node and edge changes between two versions."""
    _require_agent(http_request, agent_id)
    try:
        return _resolve(http_request, AgentVersionService).diff(
            agent_id, from_version_id, to_version_id
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


@router.post("/agent-versions/{version_id}/revert")
async def revert_agent_version(version_id: str, http_request: Request) -> dict[str, Any]:
    """Make an earlier version's content current again, as a new version."""
    svc = _resolve(http_request, AgentVersionService)
    try:
        version = svc.get_version(version_id)
        _graph, current = svc.revert(version["agent_id"], version_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    return cast(dict[str, Any], current)


@router.delete("/agents/{agent_id}")
async def delete_agent(agent_id: str, http_request: Request) -> dict[str, Any]:
    """Delete an agent."""
    _resolve(http_request, AgentService).delete_agent(agent_id)
    return {"status": "deleted", "id": agent_id}


@router.get("/agents/{agent_id}/metrics-config")
async def get_metrics_config(agent_id: str, http_request: Request) -> dict[str, Any]:
    """Get an agent's metrics configuration."""
    _require_agent(http_request, agent_id)
    config = _resolve(http_request, AgentService).get_metrics_config(agent_id)
    return config.model_dump()


@router.put("/agents/{agent_id}/metrics-config")
async def update_metrics_config(
    agent_id: str, request: UpdateMetricsConfigRequest, http_request: Request
) -> dict[str, Any]:
    """Update an agent's metrics configuration."""
    _require_agent(http_request, agent_id)
    config = MetricsConfig(
        threshold=request.threshold,
        global_metrics=request.global_metrics,
    )
    _resolve(http_request, AgentService).update_metrics_config(agent_id, config)
    return config.model_dump()


@router.get("/agents/{agent_id}/model")
async def get_agent_model(agent_id: str, http_request: Request) -> dict[str, Any]:
    """Get the model an agent's responses will use, and where that choice comes from."""
    _require_agent(http_request, agent_id)
    try:
        _agent, graph = _resolve(http_request, AgentService).load_graph(agent_id)
        agent_model = graph.default_model
    except (FileNotFoundError, ValueError):
        agent_model = None
    settings = _resolve(http_request, SettingsService).get_settings()
    choice = choose_model(ModelRole.AGENT, settings, own=agent_model)
    return {
        "agent": agent_model,
        "global": settings.models.agent,
        "effective": choice.model,
        "source": "agent" if choice.source == ModelSource.OWN else choice.source,
    }


@router.put("/agents/{agent_id}/start-speaker")
async def update_start_speaker(
    agent_id: str, request: UpdateStartSpeakerRequest, http_request: Request
) -> dict[str, Any]:
    """Set or clear an agent's start speaker override."""
    _require_agent(http_request, agent_id)
    start_speaker = _resolve(http_request, AgentService).update_start_speaker(
        agent_id, request.start_speaker
    )
    return {"start_speaker": start_speaker}


@router.get("/agents/{agent_id}/tests")
async def list_tests_for_agent(agent_id: str, http_request: Request) -> list[dict[str, Any]]:
    """List all test cases for an agent, including file-based linked tests."""
    return cast(list[dict[str, Any]], _resolve(http_request, TestCaseService).list_tests(agent_id))


@router.post("/agents/{agent_id}/tests-paths")
async def link_test_file(
    agent_id: str, request: LinkTestFileRequest, http_request: Request
) -> dict[str, Any]:
    """Link a JSON test file to an agent.

    The file must exist, contain valid JSON, and be a JSON array.
    Tests from the file will appear alongside DB tests via list_for_agent_with_linked."""
    try:
        return _resolve(http_request, TestCaseService).link_test_file(agent_id, request.path)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except ValueError as e:
        detail = str(e)
        status = 409 if "already linked" in detail.lower() else 400
        raise HTTPException(status_code=status, detail=detail) from None


@router.delete("/agents/{agent_id}/tests-paths")
async def unlink_test_file(agent_id: str, path: str, http_request: Request) -> dict[str, Any]:
    """Unlink a test file from an agent.

    Removes the path from tests_paths. The file itself is not deleted."""
    try:
        return _resolve(http_request, TestCaseService).unlink_test_file(agent_id, path)
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


@router.post("/agents/{agent_id}/tests/export")
async def export_tests_for_agent(
    agent_id: str, request: ExportTestsRequest, http_request: Request
) -> list[dict[str, Any]]:
    """Export test cases for an agent to a specified format."""
    try:
        return _resolve(http_request, TestCaseService).export_tests(
            agent_id, request.test_ids, request.format
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


@router.post("/agents/{agent_id}/tests")
async def create_test_case(
    agent_id: str, request: CreateTestCaseRequest, http_request: Request
) -> dict[str, Any]:
    """Create a test case for an agent.

    If the agent has linked test files, the test is appended to the first file.
    Otherwise it is stored in the database."""
    test_case = TestCase(
        name=request.name,
        user_prompt=request.user_prompt,
        metrics=request.metrics,
        dynamic_variables=request.dynamic_variables,
        tool_mocks=request.tool_mocks,
        type=request.type,
        llm_model=request.llm_model,
        includes=request.includes,
        excludes=request.excludes,
        patterns=request.patterns,
    )

    return cast(
        dict[str, Any], _resolve(http_request, TestCaseService).create_test(agent_id, test_case)
    )


@router.put("/tests/{test_id}")
async def update_test_case(
    test_id: str, request: CreateTestCaseRequest, http_request: Request
) -> dict[str, Any]:
    """Update a test case (DB or linked file)."""
    test_case = TestCase(
        name=request.name,
        user_prompt=request.user_prompt,
        metrics=request.metrics,
        dynamic_variables=request.dynamic_variables,
        tool_mocks=request.tool_mocks,
        type=request.type,
        llm_model=request.llm_model,
        includes=request.includes,
        excludes=request.excludes,
        patterns=request.patterns,
    )

    try:
        return cast(
            dict[str, Any], _resolve(http_request, TestCaseService).update_test(test_id, test_case)
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


@router.delete("/tests/{test_id}")
async def delete_test_case(test_id: str, http_request: Request) -> dict[str, Any]:
    """Delete a test case (DB or linked file)."""
    try:
        _resolve(http_request, TestCaseService).delete_test(test_id)
        return {"status": "deleted", "id": test_id}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


class LoadDemoResponse(BaseModel):
    """Response from loading demo data."""

    agent_id: str
    agent_name: str
    test_count: int
    created: bool


@router.post("/demo", response_model=LoadDemoResponse)
async def load_demo(http_request: Request) -> LoadDemoResponse:
    """Load demo agent and tests into the database.

    If the demo agent already exists, returns its info without creating duplicates."""
    demo_agent_config = get_demo_agent()
    demo_tests = get_demo_tests()

    agent_svc = _resolve(http_request, AgentService)
    graph = await agent_svc.import_agent(demo_agent_config)

    agent_repo = _resolve(http_request, AgentRepository)
    test_repo = _resolve(http_request, TestCaseRepository)

    existing = agent_repo.list_all()
    demo_agent = next((a for a in existing if a.get("name") == "Demo Healthcare Agent"), None)

    if demo_agent:
        test_count = len(test_repo.list_for_agent(demo_agent["id"]))
        return LoadDemoResponse(
            agent_id=demo_agent["id"],
            agent_name=demo_agent["name"],
            test_count=test_count,
            created=False,
        )

    agent = agent_svc.create_agent_from_graph("Demo Healthcare Agent", graph)

    for test_data in demo_tests:
        test_case = TestCase(**test_data)
        test_repo.create(agent["id"], test_case)

    return LoadDemoResponse(
        agent_id=agent["id"],
        agent_name=agent["name"],
        test_count=len(demo_tests),
        created=True,
    )


@router.get("/gallery")
async def list_gallery() -> list[dict[str, Any]]:
    """List available test gallery fixtures."""
    gallery_dir = Path(__file__).parent / "fixtures" / "test_gallery"
    if not gallery_dir.exists():
        return []

    fixtures: list[dict[str, Any]] = []
    for file in gallery_dir.glob("*.json"):
        try:
            data = json.loads(file.read_text())
            fixtures.append(
                {
                    "id": file.stem,
                    "name": data.get("name", file.stem),
                    "description": data.get("description", ""),
                    "tests": data.get("tests", []),
                }
            )
        except (json.JSONDecodeError, KeyError):
            continue

    return fixtures


@router.get("/agents/{agent_id}/runs")
async def list_runs_for_agent(
    agent_id: str,
    http_request: Request,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    include_fix_runs: bool = False,
) -> list[dict[str, Any]]:
    """List an agent's runs, newest first, one page at a time; fix-loop runs only on request."""
    return cast(
        list[dict[str, Any]],
        _resolve(http_request, RunService).list_runs(
            agent_id, limit, offset, include_fix_runs=include_fix_runs
        ),
    )


@router.get("/agents/{agent_id}/runs/count")
async def count_runs_for_agent(
    agent_id: str, http_request: Request, include_fix_runs: bool = False
) -> dict[str, Any]:
    """Count an agent's runs; fix-loop runs only on request."""
    _require_agent(http_request, agent_id)
    return {
        "total": _resolve(http_request, RunService).count_runs(
            agent_id, include_fix_runs=include_fix_runs
        )
    }


@router.get("/runs/{run_id}")
async def get_run(run_id: str, http_request: Request) -> dict[str, Any]:
    """Get a run with all results."""
    run_svc = _resolve(http_request, RunService)
    run = run_svc.get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")

    # Detect orphaned run: not completed but not actively running.
    # Correct the response dict immediately so the client sees accurate state,
    # and persist the cleanup inline using 2 bulk UPDATEs on the singleton
    # session (already holds the pool's only connection — spawning a separate
    # session would deadlock waiting for that slot). The cleanup slot is
    # single-flighted per run_id; concurrent clicks see owns=False and skip
    # straight to the response while the writes happen exactly once.
    coordinator = _resolve(http_request, RunCoordinator)
    if run["completed_at"] is None and not coordinator.is_active(run_id):
        run["completed_at"] = datetime.now(UTC).isoformat()

        orphaned_result_ids: list[str] = []
        for result in run["results"]:
            if result["status"] == "running":
                orphaned_result_ids.append(result["id"])
                result["status"] = "error"
                result["error_message"] = _ORPHAN_ERROR_MESSAGE

        with coordinator.claim_orphan_cleanup(run_id) as owns:
            if owns:
                _cleanup_orphaned_run(http_request, run_id, orphaned_result_ids)

    response = cast(dict[str, Any], run)
    stability = stability_from_rows(run["results"])
    if stability:
        response["stability"] = [s.model_dump(mode="json") for s in stability]
    return response


def _cleanup_orphaned_run(http_request: Request, run_id: str, result_ids: list[str]) -> None:
    """Persist orphan-cleanup state to DB using the singleton session.

    Issues 2 bulk UPDATEs (run + results) with guard clauses so they're
    no-ops if the rows were already finalized by an earlier cleanup. DB
    errors are logged and swallowed: the in-memory response dict is
    already correctly patched, so the client gets the right view even if
    persistence fails — and the next GET will re-attempt the cleanup."""
    _logger.info("orphan-cleanup start run=%s n_results=%d", run_id, len(result_ids))
    try:
        session = _db_session(http_request)
        session.execute(
            _UPDATE_RUN_COMPLETED,
            {"ts": datetime.now(UTC).replace(tzinfo=None), "rid": run_id},
        )
        if result_ids:
            session.execute(
                _UPDATE_RESULTS_ORPHANED,
                {"rids": result_ids, "msg": _ORPHAN_ERROR_MESSAGE},
            )
        session.commit()
        _logger.info("orphan-cleanup committed run=%s", run_id)
    except Exception:
        _logger.exception("orphan-cleanup failed run=%s", run_id)


@router.delete("/runs/{run_id}")
async def delete_run(run_id: str, http_request: Request) -> dict[str, Any]:
    """Delete a run and all its results."""
    run_svc = _resolve(http_request, RunService)
    if not run_svc.get_run(run_id):
        raise HTTPException(status_code=404, detail="Run not found")

    if run_svc.run_in_use(run_id):
        raise HTTPException(
            status_code=400,
            detail="Cannot delete a run that is active or in use by a running fix loop",
        )

    run_svc.delete_run(run_id)
    return {"status": "deleted", "id": run_id}


@router.post("/runs/{source_run_id}/replay")
async def replay_run(
    source_run_id: str,
    background_tasks: BackgroundTasks,
    http_request: Request,
    request: ReplayRunRequest | None = None,
) -> dict[str, Any]:
    """Replay a source Run against the agent's current version, in the background.

    Each source Result's recorded user turns are sent to the agent with its dynamic
    variables (simulated test results are rerun from their test case), and each
    replay is judged with the source's re-judgeable metrics. Returns the new run's
    ID at once; progress arrives over the run WebSocket like a test run."""
    run_svc = _resolve(http_request, RunService)
    source = run_svc.get_run(source_run_id)
    if not source:
        raise HTTPException(status_code=404, detail="Source run not found")

    _load_agent_graph(http_request, source["agent_id"])

    options = request.options if request else None
    try:
        job = run_svc.start_replay(source_run_id, options)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None

    background_tasks.add_task(run_svc.execute_replay, job)
    return {
        "id": job.run_id,
        "agent_id": job.agent_id,
        "started_at": job.started_at,
        "test_count": len(job.sources),
        "concurrency": min(job.params.options.concurrency, len(job.sources)),
    }


@router.post("/results/{result_id}/audio-eval")
async def audio_eval_result(result_id: str, http_request: Request) -> dict[str, Any]:
    """Run audio evaluation on an existing test result.

    Performs TTS->STT round-trip on assistant messages and re-evaluates
    metrics using the "heard" text."""
    run_svc = _resolve(http_request, RunService)
    tc_svc = _resolve(http_request, TestCaseService)

    session = _db_session(http_request)
    db_result = session.get(ResultModel, result_id)
    if not db_result:
        raise HTTPException(status_code=404, detail="Result not found")

    result_dict = run_svc.result_to_dict(db_result)
    transcript_data = result_dict.get("transcript_json") or []
    if not transcript_data:
        raise HTTPException(status_code=400, detail="Result has no transcript")

    transcript = [Message(**m) for m in transcript_data]

    # Find the test case to get metrics/rules
    test_case_id = result_dict.get("test_case_id")
    test_record = tc_svc.get_test(test_case_id) if test_case_id else None
    if not test_record:
        test_record = tc_svc.find_linked_test(test_case_id) if test_case_id else None
    if not test_record:
        raise HTTPException(status_code=400, detail="Test case not found for result")

    test_case = tc_svc.to_model(test_record)

    # Load metrics config for global metrics
    run = session.get(RunModel, db_result.run_id)
    metrics_config = (
        _resolve(http_request, AgentService).get_metrics_config(run.agent_id) if run else None
    )

    transformed, audio_metrics = await _resolve(http_request, EvaluationService).audio_eval_result(
        transcript,
        test_case,
        metrics_config=metrics_config,
        judge_input=cast(JudgeInput, db_result.judge_input or JUDGE_INPUT_TRANSCRIPT),
    )

    # Update stored result with audio eval data
    run_svc.update_audio_eval(result_id, transformed, audio_metrics)

    # Return updated result
    session.refresh(db_result)
    return cast(dict[str, Any], run_svc.result_to_dict(db_result))


def _load_result_context(
    http_request: Request, result_id: str
) -> tuple[ResultRow, "TestCase", AgentGraph]:
    """Load result, test case, and agent graph for diagnosis endpoints."""
    run_svc = _resolve(http_request, RunService)
    tc_svc = _resolve(http_request, TestCaseService)

    session = _db_session(http_request)
    db_result = session.get(ResultModel, result_id)
    if not db_result:
        raise HTTPException(status_code=404, detail="Result not found")

    result_dict = run_svc.result_to_dict(db_result)

    # Find test case
    test_case_id = result_dict.get("test_case_id")
    test_record = tc_svc.get_test(test_case_id) if test_case_id else None
    if not test_record:
        test_record = tc_svc.find_linked_test(test_case_id) if test_case_id else None
    if not test_record:
        raise HTTPException(status_code=400, detail="Test case not found for result")

    test_case = tc_svc.to_model(test_record)

    # Load agent graph
    run = session.get(RunModel, db_result.run_id)
    if not run:
        raise HTTPException(status_code=400, detail="Run not found for result")

    _agent, graph = _load_agent_graph(http_request, run.agent_id)

    return result_dict, test_case, graph


def _parse_changes(raw: list[Any], graph: AgentGraph) -> list[PromptChangeModel]:
    try:
        changes = [PromptChangeModel.model_validate(c) for c in raw]
    except ValidationError as e:
        raise HTTPException(status_code=422, detail=e.errors(include_url=False)) from None
    return [
        change.model_copy(update={"anchor": complete_anchor(change.anchor, graph) or change.anchor})
        for change in changes
    ]


def _result_dynamic_variables(result_dict: ResultRow, test_case: "TestCase") -> dict[str, str]:
    return variable_values(result_dict.get("dynamic_variables") or test_case.dynamic_variables)


def _dynamic_variable_context(
    http_request: Request, result_dict: ResultRow, test_case: "TestCase"
) -> DynamicVariableContext | None:
    values = _result_dynamic_variables(result_dict, test_case)
    if not values:
        return None
    rows = (
        _db_session(http_request)
        .query(ResultModel.dynamic_variables)
        .filter(ResultModel.run_id == result_dict["run_id"])
        .all()
    )
    run_calls: list[Mapping[str, Any]] = [variable_values(row[0]) for row in rows if row[0]]
    return DynamicVariableContext.for_call(values, run_calls or [values])


class DiagnoseRequest(BaseModel):
    result_id: str | None = None
    transcript: list[Message] | None = None
    metric_results: list[MetricResult] | None = None
    nodes_visited: list[str] | None = None
    scenario: str | None = None
    dynamic_variables: dict[str, Any] | None = None
    model: str | None = None

    @model_validator(mode="after")
    def _one_source(self) -> "DiagnoseRequest":
        if (self.result_id is None) == (self.transcript is None):
            raise ValueError("Give either result_id or transcript, not both")
        if self.transcript is not None and not self.metric_results:
            raise ValueError("An inline transcript needs metric_results")
        return self


class DiagnoseResponse(BaseModel):
    finding_id: str
    finding: FindingRecord
    diagnosis: DiagnosisModel
    fix: FixSuggestion
    result_id: str
    run_id: str
    usage: UsageReport


class SetFindingStatusRequest(BaseModel):
    status: FindingStatus


class SetFindingsStatusRequest(SetFindingStatusRequest):
    finding_ids: list[str] = Field(min_length=1)


async def _diagnose(http_request: Request, agent_id: str, **kwargs: Any) -> DiagnoseResponse:
    try:
        outcome = await _resolve(http_request, FindingService).diagnose(agent_id, **kwargs)
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    return DiagnoseResponse(finding_id=outcome.finding["id"], **outcome.model_dump())


@router.post("/agents/{agent_id}/diagnose", response_model=DiagnoseResponse)
async def diagnose_agent_call(
    agent_id: str, request: DiagnoseRequest, http_request: Request
) -> DiagnoseResponse:
    """Diagnose a stored result, or an inline transcript with judged metrics, as a finding.

    An inline transcript is stored first as an imported result in a new import run.
    Only failed metrics are diagnosed; a request with none is rejected."""
    _require_agent(http_request, agent_id)
    return await _diagnose(
        http_request,
        agent_id,
        result_id=request.result_id,
        transcript=request.transcript,
        metric_results=request.metric_results,
        nodes_visited=request.nodes_visited,
        scenario=request.scenario,
        dynamic_variables=request.dynamic_variables,
        judge_model=request.model,
    )


@router.post("/results/{result_id}/diagnose", response_model=DiagnoseResponse)
async def diagnose_result(result_id: str, http_request: Request) -> DiagnoseResponse:
    """Diagnose why a result failed, store the finding and suggest a fix.

    Optional body: {"model": "provider/model-name"} to override the judge model."""
    runs = _resolve(http_request, RunRepository)
    result = runs.get_result(result_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Result not found")
    if result.get("status") != "fail":
        raise HTTPException(
            status_code=400,
            detail=f"Only failed results can be diagnosed (status: {result.get('status')})",
        )
    body: Any
    try:
        body = await http_request.json()
    except Exception:
        body = {}
    agent_id, _run_id = cast(tuple[str, str], runs.find_run_ref(result_id=result_id))
    return await _diagnose(
        http_request,
        agent_id,
        result_id=result_id,
        judge_model=cast(dict[str, Any], body).get("model") if isinstance(body, dict) else None,
    )


@router.get("/agents/{agent_id}/findings", response_model=list[FindingRecord])
async def list_findings(
    agent_id: str,
    http_request: Request,
    status: Annotated[list[FindingStatus] | None, Query()] = None,
    node_id: str | None = None,
    run_id: str | None = None,
    source_kind: str | None = None,
    anchor_kind: AnchorKind | None = None,
) -> list[dict[str, Any]]:
    """List an agent's findings, newest first, with anchors resolved against its current version."""
    _require_agent(http_request, agent_id)
    return _resolve(http_request, FindingService).list_for_agent(
        agent_id,
        statuses=[s.value for s in status] if status else None,
        node_id=node_id,
        run_id=run_id,
        source_kind=source_kind,
        anchor_kind=anchor_kind.value if anchor_kind else None,
    )


@router.patch("/agents/{agent_id}/findings", response_model=list[FindingRecord])
async def set_findings_status(
    agent_id: str,
    request: SetFindingsStatusRequest,
    background_tasks: BackgroundTasks,
    http_request: Request,
) -> list[FindingRow]:
    """Set the status of several of an agent's findings.

    Closing findings proposes guidelines in the background; reopening withdraws the
    evidence they gave guidelines."""
    _require_agent(http_request, agent_id)
    updated = _set_finding_status(http_request, request.finding_ids, request.status, agent_id)
    _propose_guidelines(http_request, background_tasks, request.finding_ids)
    return updated


@router.get("/findings/{finding_id}", response_model=FindingRecord)
async def get_finding(
    finding_id: str, http_request: Request, version_id: str | None = None
) -> dict[str, Any]:
    """Get a finding, its anchors resolved against version_id or the agent's current version."""
    try:
        return _resolve(http_request, FindingService).get(finding_id, version_id)
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


@router.patch("/findings/{finding_id}", response_model=FindingRecord)
async def set_finding_status(
    finding_id: str,
    request: SetFindingStatusRequest,
    background_tasks: BackgroundTasks,
    http_request: Request,
) -> FindingRow:
    """Set a finding's status: open (reopen), false_positive or wont_fix.

    Closing it proposes guidelines in the background."""
    (finding,) = _set_finding_status(http_request, [finding_id], request.status, None)
    _propose_guidelines(http_request, background_tasks, [finding_id])
    return finding


class SplitFindingRequest(BaseModel):
    evidence_ids: list[str] = Field(min_length=1)
    root_cause: str | None = None


@router.post("/findings/{finding_id}/split", response_model=FindingSplit)
async def split_finding(
    finding_id: str, request: SplitFindingRequest, http_request: Request
) -> FindingSplit:
    """Move some of a finding's evidence rows to a new open finding with the same anchors."""
    try:
        return _resolve(http_request, FindingService).split(
            finding_id, request.evidence_ids, request.root_cause
        )
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


class RunDiagnoseRequest(BaseModel):
    model: str | None = None
    max_calls: int | None = Field(default=None, ge=1)


@router.post("/runs/{run_id}/diagnose", response_model=RunDiagnosis)
async def diagnose_run(
    run_id: str, http_request: Request, request: RunDiagnoseRequest | None = None
) -> RunDiagnosis:
    """Diagnose every failing result of a run, up to max_calls, into findings.

    Failures at the same place with the same root cause are merged into one finding,
    including the agent's existing open findings there. No fix is suggested; one is
    suggested when a fix loop starts for a finding."""
    request = request or RunDiagnoseRequest()
    try:
        return await _resolve(http_request, FindingService).diagnose_run(
            run_id, judge_model=request.model, max_calls=request.max_calls
        )
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


def _propose_guidelines(
    http_request: Request, background_tasks: BackgroundTasks, finding_ids: list[str]
) -> None:
    background_tasks.add_task(
        _resolve(http_request, GuidelineService).propose_for_findings, finding_ids
    )


def _set_finding_status(
    http_request: Request, finding_ids: list[str], status: FindingStatus, agent_id: str | None
) -> list[FindingRow]:
    try:
        return _resolve(http_request, FindingService).set_status(
            finding_ids, status.value, agent_id
        )
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except InvalidTransitionError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


class FixLoopRequest(BaseModel):
    finding_id: str | None = None
    diagnose: DiagnoseRequest | None = None
    max_iterations: int = Field(default=3, ge=1, le=10)
    score_tolerance: float | None = Field(default=None, ge=0.0, le=1.0)
    max_calls: int | None = Field(default=None, ge=1)
    include_other_calls: bool = True
    result_ids: list[str] | None = None
    save_on_fixed: bool = False
    dry_run: bool = False
    options: RunOptions | None = None
    model: str | None = None

    @model_validator(mode="after")
    def _one_source(self) -> "FixLoopRequest":
        if (self.finding_id is None) == (self.diagnose is None):
            raise ValueError("Give either finding_id or diagnose, not both")
        return self


@router.post("/agents/{agent_id}/fix-loops")
async def start_fix_loop(
    agent_id: str,
    request: FixLoopRequest,
    background_tasks: BackgroundTasks,
    http_request: Request,
) -> FixLoopRecord | FixLoopEstimate:
    """Start a fix loop in the background and return it queued.

    With dry_run, nothing runs: returns the evaluation set's size and an estimate of
    LLM calls. Progress arrives as `fix_loop_updated` events on the agent runs feed."""
    _require_agent(http_request, agent_id)
    service = _resolve(http_request, FixLoopService)
    params = loop_params(
        _resolve(http_request, SettingsService),
        max_iterations=request.max_iterations,
        score_tolerance=request.score_tolerance,
        max_calls=request.max_calls,
        include_other_calls=request.include_other_calls,
        result_ids=request.result_ids,
        save_on_fixed=request.save_on_fixed,
    )
    diagnose = None
    judge_model = request.model
    if request.diagnose is not None:
        diagnose = {
            name: getattr(request.diagnose, name)
            for name in DiagnoseRequest.model_fields
            if name != "model"
        }
        judge_model = judge_model or request.diagnose.model
    try:
        started = await service.start(
            agent_id,
            finding_id=request.finding_id,
            diagnose=diagnose,
            params=params,
            options=request.options,
            judge_model=judge_model,
            dry_run=request.dry_run,
        )
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except (NotRejudgeableError, ValueError) as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    if isinstance(started, FixLoopEstimate):
        return started
    background_tasks.add_task(_resolve(http_request, FixLoopRunner).execute, started)
    return service.get(started.loop_id)


@router.get("/agents/{agent_id}/fix-loops", response_model=list[FixLoopRecord])
async def list_fix_loops(
    agent_id: str,
    http_request: Request,
    status: Annotated[list[FixLoopStatus] | None, Query()] = None,
) -> list[FixLoopRecord]:
    """List an agent's fix loops, newest first, without attempts; filter by status."""
    _require_agent(http_request, agent_id)
    return _resolve(http_request, FixLoopService).list_for_agent(
        agent_id, [s.value for s in status] if status else None
    )


@router.get("/fix-loops/{loop_id}", response_model=FixLoopRecord)
async def get_fix_loop(loop_id: str, http_request: Request) -> FixLoopRecord:
    """Get a fix loop with its finding, baseline run, evaluation set and attempts."""
    try:
        return _resolve(http_request, FixLoopService).get(loop_id)
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


@router.delete("/fix-loops/{loop_id}", response_model=FixLoopRecord)
async def cancel_fix_loop(loop_id: str, http_request: Request) -> FixLoopRecord:
    """Cancel a queued or running fix loop; it stops before its next replay."""
    try:
        return _resolve(http_request, FixLoopService).cancel(loop_id)
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


@router.post("/fix-attempts/{attempt_id}/save", response_model=SavedAttempt)
async def save_fix_attempt(
    attempt_id: str, background_tasks: BackgroundTasks, http_request: Request
) -> SavedAttempt:
    """Save an attempt's changes as the agent's new current version.

    If the agent changed since the attempt's base version, the changes are re-applied
    and the attempt is marked as needing a recheck; 409 lists the changes that no
    longer apply."""
    try:
        saved = _resolve(http_request, FixLoopService).save_attempt(attempt_id)
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    if saved.attempt.finding_id:
        _propose_guidelines(http_request, background_tasks, [saved.attempt.finding_id])
    return saved


class ProposeGuidelinesRequest(BaseModel):
    finding_id: str
    model: str | None = None


class GuidelineDecisionRequest(BaseModel):
    guideline_ids: list[str] = Field(min_length=1)
    decision: GuidelineDecision


class EditGuidelineRequest(BaseModel):
    cue: str | None = None
    action: str | None = None
    metric_wording: str | None = None


class SkillNotesRequest(BaseModel):
    notes: str


@router.get("/agents/{agent_id}/guidelines", response_model=list[GuidelineRecord])
async def list_guidelines(
    agent_id: str,
    http_request: Request,
    status: Annotated[list[GuidelineStatus] | None, Query()] = None,
) -> list[GuidelineRecord]:
    """List an agent's guidelines with their evidence and outcome stats; filter by status."""
    _require_agent(http_request, agent_id)
    return _resolve(http_request, GuidelineService).list_for_agent(
        agent_id, [s.value for s in status] if status else None
    )


@router.post("/agents/{agent_id}/guidelines", response_model=list[GuidelineRecord])
async def propose_guidelines(
    agent_id: str, request: ProposeGuidelinesRequest, http_request: Request
) -> list[GuidelineRecord]:
    """Propose guidelines from one of the agent's closed findings.

    Closing a finding already does this; open findings propose nothing. Proposals
    stay `proposed` until accepted."""
    _require_agent(http_request, agent_id)
    finding = _resolve(http_request, FindingRepository).get(request.finding_id)
    if finding is None or finding["agent_id"] != agent_id:
        raise HTTPException(status_code=404, detail=f"Finding not found: {request.finding_id}")
    return await _resolve(http_request, GuidelineService).propose_for_findings(
        [request.finding_id], request.model
    )


@router.patch("/agents/{agent_id}/guidelines", response_model=list[GuidelineRecord])
async def decide_guidelines(
    agent_id: str, request: GuidelineDecisionRequest, http_request: Request
) -> list[GuidelineRecord]:
    """Accept or reject proposed guidelines, or retire proposed or active ones."""
    _require_agent(http_request, agent_id)
    try:
        return _resolve(http_request, GuidelineService).decide(
            request.guideline_ids, request.decision.value, agent_id
        )
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except InvalidTransitionError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


@router.patch("/guidelines/{guideline_id}", response_model=GuidelineRecord)
async def edit_guideline(
    guideline_id: str, request: EditGuidelineRequest, http_request: Request
) -> GuidelineRecord:
    """Change a proposed or active guideline's cue, action or metric wording."""
    try:
        return _resolve(http_request, GuidelineService).edit(
            guideline_id,
            cue=request.cue,
            action=request.action,
            metric_wording=request.metric_wording,
        )
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


@router.get("/agents/{agent_id}/skill", response_model=SkillRecord)
async def get_skill(agent_id: str, http_request: Request) -> SkillRecord:
    """Get the agent's improvement skill: its current revision and rendered files."""
    _require_agent(http_request, agent_id)
    try:
        return _resolve(http_request, GuidelineService).get_skill(agent_id)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


@router.get("/agents/{agent_id}/skill/export")
async def export_skill(agent_id: str, http_request: Request) -> Response:
    """Download the agent's improvement skill as a zip in Agent Skills format."""
    _require_agent(http_request, agent_id)
    try:
        name, data = _resolve(http_request, GuidelineService).export_skill(agent_id)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{name}.zip"'},
    )


@router.put("/agents/{agent_id}/skill/notes", response_model=SkillRecord)
async def set_skill_notes(
    agent_id: str, request: SkillNotesRequest, http_request: Request
) -> SkillRecord:
    """Replace the improvement skill's notes; a change makes a new skill revision."""
    _require_agent(http_request, agent_id)
    try:
        return _resolve(http_request, GuidelineService).set_notes(agent_id, request.notes)
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None


@router.post("/results/{result_id}/apply-fix")
async def apply_fix(
    result_id: str, body: dict[str, Any], http_request: Request, response: Response
) -> dict[str, Any]:
    """Apply proposed changes to a copy of the graph and rerun the test.

    Non-destructive: does not persist changes. Deprecated, like the flat location
    fields it still accepts on changes."""
    response.headers[DEPRECATION_HEADER] = "true"
    result_dict, test_case, graph = _load_result_context(http_request, result_id)

    changes = _parse_changes(body.get("changes", []), graph)
    iteration = body.get("iteration", 1)

    metrics_data = result_dict.get("metrics_json") or []
    original_metrics = [MetricResult(**m) for m in metrics_data]

    # Load metrics config for global metrics
    session = _db_session(http_request)
    db_result = cast(ResultModel, session.get(ResultModel, result_id))
    run = session.get(RunModel, db_result.run_id)
    metrics_config = (
        _resolve(http_request, AgentService).get_metrics_config(run.agent_id) if run else None
    )

    attempt_result = await _resolve(http_request, DiagnosisService).apply_and_rerun(
        graph=graph,
        test_case=test_case,
        changes=changes,
        original_metrics=original_metrics,
        iteration=iteration,
        metrics_config=metrics_config,
    )

    return attempt_result.model_dump()


@router.post("/results/{result_id}/revise-fix")
async def revise_fix_endpoint(
    result_id: str, body: dict[str, Any], http_request: Request, response: Response
) -> dict[str, Any]:
    """Revise a fix given the previous attempts, each applied to the agent's current graph.

    Body: "diagnosis", and either "attempts" (apply-fix responses, in order) or the
    last attempt's "previous_changes" and "new_metric_results".
    Optional body field: "model" to override the judge model. Deprecated."""
    response.headers[DEPRECATION_HEADER] = "true"
    result_dict, test_case, graph = _load_result_context(http_request, result_id)

    try:
        diagnosis = DiagnosisModel.model_validate(body["diagnosis"])
        attempts = (
            [FixAttemptResult.model_validate(a) for a in body["attempts"]]
            if body.get("attempts")
            else None
        )
    except ValidationError as e:
        raise HTTPException(status_code=422, detail=e.errors(include_url=False)) from None
    if attempts is None:
        new_metrics = [MetricResult.model_validate(m) for m in body["new_metric_results"]]
        attempts = [
            FixAttemptResult(
                iteration=1,
                changes_applied=_parse_changes(body["previous_changes"], graph),
                test_passed=all(m.passed for m in new_metrics),
                metric_results=[m.model_dump() for m in new_metrics],
                improved=False,
                original_scores={},
            )
        ]

    fix = await _resolve(http_request, DiagnosisService).revise_fix(
        graph=graph,
        diagnosis=diagnosis,
        attempts=attempts,
        judge_model=body.get("model"),
        dynamic_variables=_dynamic_variable_context(http_request, result_dict, test_case),
    )

    return fix.model_dump()


@router.post("/agents/{agent_id}/save-fix")
async def save_fix(
    agent_id: str, body: dict[str, Any], http_request: Request, response: Response
) -> dict[str, Any]:
    """Persist proposed changes to the agent graph.

    Applies changes and saves the modified graph. Deprecated."""
    response.headers[DEPRECATION_HEADER] = "true"
    _agent, current = _load_agent_graph(http_request, agent_id)
    changes = _parse_changes(body.get("changes", []), current)

    diagnosis = _resolve(http_request, DiagnosisService)
    try:
        graph, _version = _resolve(http_request, AgentVersionService).commit(
            agent_id,
            body.get("base_version_id"),
            lambda graph: diagnosis.apply_fix_to_graph(graph, changes),
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None

    return graph.model_dump()


@router.post("/agents/{agent_id}/decompose")
async def decompose_agent(agent_id: str, http_request: Request) -> dict[str, Any]:
    """Decompose an agent into sub-agents with orchestrator manifest.

    Optional body: {"model": "provider/model-name", "num_agents": 0}
    """
    _agent, graph = _load_agent_graph(http_request, agent_id)

    body: Any
    try:
        body = await http_request.json()
    except Exception:
        body = {}

    result = await _resolve(http_request, DecomposeService).decompose(
        graph=graph,
        model=body.get("model"),
        num_agents=body.get("num_agents", 0),
    )

    return result.model_dump()


@router.websocket("/runs/{run_id}/ws")
async def run_websocket(websocket: WebSocket, run_id: str):
    """WebSocket for streaming run updates and receiving cancel commands."""
    container = websocket.app.state.container
    coordinator = container.resolve(RunCoordinator)

    try:
        await websocket.accept()
    except Exception as e:
        print(f"[WS] Failed to accept connection for run {run_id}: {e}")
        return

    # Send current state BEFORE registering for broadcasts to avoid race condition
    # where test_started arrives before state and then state overwrites it
    try:
        run = container.resolve(RunService).get_run(run_id)
        if not run:
            # Run not found - send error and close
            await websocket.send_json({"type": "error", "message": "Run not found"})
            await websocket.close(code=1008)  # Policy violation
            return
        msg = json.dumps({"type": "state", "run": run})
        await websocket.send_text(msg)

        # If run is already complete, send run_completed and close
        if run.get("completed_at") and not coordinator.is_active(run_id):
            await websocket.send_json({"type": "run_completed"})
            await websocket.close(code=1000)  # Normal closure
            return

    except WebSocketDisconnect:
        print(f"[WS] Client disconnected during state send for run {run_id}")
        return
    except Exception as e:
        print(f"[WS] Error sending state for run {run_id}: {type(e).__name__}: {e}")
        try:
            if websocket.client_state == WebSocketState.CONNECTED:
                await websocket.close(code=1011)  # Unexpected condition
        except Exception:
            pass
        return

    # attach() replays any queued messages before subscribing to broadcasts,
    # under a per-run lock that blocks new broadcasts from interleaving.
    await coordinator.attach(run_id, websocket)

    try:
        while True:
            data = await websocket.receive_json()
            if data.get("type") == "cancel_test":
                result_id = data.get("result_id")
                if result_id:
                    coordinator.cancel_test(run_id, result_id)
                    if coordinator.is_active(run_id):
                        await coordinator.broadcast(
                            run_id,
                            {"type": "cancel_requested", "result_id": result_id},
                        )
            elif data.get("type") == "cancel_run":
                coordinator.cancel_run(run_id)
                if coordinator.is_active(run_id):
                    await coordinator.broadcast(run_id, {"type": "cancel_requested"})
    except WebSocketDisconnect:
        # Normal disconnect - client closed connection
        pass
    except Exception as e:
        print(f"[WS] Exception in websocket handler for run {run_id}: {type(e).__name__}: {e}")
    finally:
        coordinator.detach(run_id, websocket)


async def _serve_feed(websocket: WebSocket, feed: PushFeed, channel: str) -> None:
    await websocket.accept()
    await feed.attach(channel, websocket)
    try:
        await websocket.send_json({"type": "subscribed"})
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        feed.detach(channel, websocket)


@router.websocket("/agents/ws")
async def agents_websocket(websocket: WebSocket):
    """WebSocket pushing `agents_changed` when an agent is created, renamed or deleted.

    Sends `subscribed` once attached; clients refetch then to cover any gap."""
    feed = websocket.app.state.container.resolve(AgentFeed)
    await _serve_feed(websocket, feed, AgentFeed.CHANNEL)


@router.websocket("/agents/{agent_id}/runs/ws")
async def agent_runs_websocket(websocket: WebSocket, agent_id: str):
    """WebSocket pushing `run_updated` / `run_deleted` events for an agent's runs.

    Sends `subscribed` once attached; clients refetch then to cover any gap."""
    feed = websocket.app.state.container.resolve(RunFeed)
    await _serve_feed(websocket, feed, agent_id)


@router.post("/agents/{agent_id}/runs")
async def start_run(
    agent_id: str,
    request: StartRunRequest,
    background_tasks: BackgroundTasks,
    http_request: Request,
) -> dict[str, Any]:
    """Start a new test run. Tests execute in background, poll GET /runs/{id} for results."""
    _require_agent(http_request, agent_id)

    tc_svc = _resolve(http_request, TestCaseService)
    all_tests = tc_svc.list_tests(agent_id)

    if request.test_ids:
        tests_by_id = {t["id"]: t for t in all_tests}
        test_records = [
            tests_by_id[tid] for tid in dict.fromkeys(request.test_ids) if tid in tests_by_id
        ]
    else:
        test_records = all_tests

    if not test_records:
        raise HTTPException(status_code=400, detail="No test cases to run")

    run_svc = _resolve(http_request, RunService)
    run = run_svc.create_run(agent_id, purpose=PURPOSE_TEST)
    options = resolve_run_options(request.options, _resolve(http_request, SettingsService))
    job = RunJob.create(run_svc, run["id"], agent_id, test_records, options)

    # Register the run with the coordinator BEFORE the background task starts
    # so WebSocket connections can register immediately.
    _resolve(http_request, RunCoordinator).start(run["id"])

    background_tasks.add_task(_resolve(http_request, RunRunner).execute, job)

    return {
        "id": run["id"],
        "agent_id": agent_id,
        "started_at": run["started_at"],
        "test_count": len(job.items),
        "repeat": options.repeat,
        "concurrency": min(options.concurrency, len(job.items)),
    }


# Live call endpoints


class LiveKitStatusResponse(BaseModel):
    """Response from LiveKit health check."""

    available: bool
    error: str | None = None


@router.get("/livekit/status", response_model=LiveKitStatusResponse)
async def get_livekit_status(http_request: Request) -> LiveKitStatusResponse:
    """Check if LiveKit server is reachable."""
    call_manager = _resolve(http_request, CallManager)

    try:
        # Try to create and immediately delete a test room
        test_room = f"health-check-{int(datetime.now(UTC).timestamp())}"
        await call_manager.create_room(test_room)
        return LiveKitStatusResponse(available=True)
    except Exception as e:
        error_msg = str(e)
        # Clean up the error message for display
        if "Connect call failed" in error_msg or "Cannot connect to host" in error_msg:
            error_msg = "LiveKit server not reachable"
        return LiveKitStatusResponse(available=False, error=error_msg)


def _load_test_case(http_request: Request, test_id: str | None) -> TestCase | None:
    """Resolve a persisted test case by id for judging a saved call, or None."""
    if not test_id:
        return None
    test_service = _resolve(http_request, TestCaseService)
    record = test_service.get_test(test_id)
    return test_service.to_model(record) if record else None


@router.post("/agents/{agent_id}/calls/start", response_model=StartCallResponse)
async def start_call(
    agent_id: str,
    http_request: Request,
    request: StartCallRequest | None = None,
) -> StartCallResponse:
    """Start a live voice call with an agent.

    Creates a LiveKit room and spawns an agent worker subprocess.
    Returns connection info including a token for the browser to join."""
    try:
        _agent, graph, version = _resolve(http_request, AgentVersionService).load(agent_id)
    except (FileNotFoundError, ValueError) as e:
        raise HTTPException(status_code=400, detail=f"Cannot load agent graph: {e}") from None

    call_repo = _resolve(http_request, CallRepository)
    call_manager = _resolve(http_request, CallManager)

    dynamic_variables = request.dynamic_variables if request else {}

    # A test_id makes this a fully-simulated audio call: the test's persona drives
    # a caller worker so no human joins. Without it, the call awaits a human. The
    # caller's simulator model defaults from settings (start_call resolves None).
    persona = None
    test_case = None
    if request and request.test_id:
        test_case = _load_test_case(http_request, request.test_id)
        if test_case is None:
            raise HTTPException(status_code=404, detail=f"Test not found: {request.test_id}")
        persona = test_case.user_prompt

    # A simulated call has no human to hang up, so the backend saves it as a run
    # when the caller worker exits (rather than relying on an attached browser).
    # The test case is captured now and judged at save time, so it holds even if
    # the test row is edited or deleted mid-call. The repo and run service are
    # resolved fresh when the save fires — the call ends long after this request,
    # and Postgres registers Session as transient so it is never reused across
    # requests. The container is process-lifetime, so capturing it is safe.
    container = http_request.app.state.container

    async def _save_run(cid: str) -> str | None:
        call = container.resolve(CallRepository).get(cid)
        if call is None:
            return None
        return await container.resolve(RunService).save_call_as_run(call, test_case=test_case)

    try:
        call_info = await call_manager.start_call(
            agent_id,
            graph,
            call_repo,
            dynamic_variables=dynamic_variables or None,
            persona=persona,
            test_model=test_case.llm_model if test_case else None,
            max_turns=request.max_turns if request else None,
            test_id=request.test_id if request else None,
            on_caller_done=_save_run if persona is not None else None,
            agent_version_id=version["id"],
        )
        return StartCallResponse(**call_info)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to start call: {e}") from None


@router.get("/calls/{call_id}", response_model=CallStatusResponse)
async def get_call(call_id: str, http_request: Request) -> CallStatusResponse:
    """Get call status and transcript."""
    call_repo = _resolve(http_request, CallRepository)
    call = call_repo.get(call_id)
    if not call:
        raise HTTPException(status_code=404, detail="Call not found")

    call_manager = _resolve(http_request, CallManager)
    active_call = call_manager.get_active_call(call_id)

    transcript = call["transcript_json"] or []
    if active_call:
        transcript = active_call.transcript

    return CallStatusResponse(
        id=call["id"],
        agent_id=call["agent_id"],
        room_name=call["room_name"],
        status=call["status"],
        transcript=transcript,
        started_at=call["started_at"],
        ended_at=call.get("ended_at"),
    )


@router.post("/calls/{call_id}/end")
async def end_call(call_id: str, http_request: Request) -> dict[str, Any]:
    """End a live call and save the transcript as a run."""
    call_repo = _resolve(http_request, CallRepository)
    call = call_repo.get(call_id)
    if not call:
        raise HTTPException(status_code=404, detail="Call not found")

    call_manager = _resolve(http_request, CallManager)

    try:
        await call_manager.end_call(call_id, call_repo)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to end call: {e}") from None

    # Re-fetch call to get final transcript and timestamps
    call = call_repo.get(call_id)
    test_case = _load_test_case(http_request, call.get("test_id") if call else None)
    run_id = await _resolve(http_request, RunService).save_call_as_run(
        cast(CallRow, call), test_case=test_case
    )

    return {"status": "ended", "call_id": call_id, "run_id": run_id}


@router.websocket("/calls/{call_id}/ws")
async def call_websocket(websocket: WebSocket, call_id: str):
    """WebSocket for streaming call updates (transcript, status)."""
    try:
        await websocket.accept()
    except Exception:
        return

    container = websocket.app.state.container
    call_repo = container.resolve(CallRepository)
    call = call_repo.get(call_id)
    if not call:
        await websocket.send_json({"type": "error", "message": "Call not found"})
        await websocket.close(code=1008)
        return

    call_manager = container.resolve(CallManager)

    try:
        state_msg = {
            "type": "state",
            "call": {
                "id": call["id"],
                "status": call["status"],
                "transcript": call.get("transcript_json", []),
            },
        }
        await websocket.send_json(state_msg)

        await call_manager.attach_websocket(call_id, websocket)

        while True:
            data = await websocket.receive_json()
            if data.get("type") == "end_call":
                await call_manager.end_call(call_id, call_repo)
                break
    except WebSocketDisconnect:
        pass
    except Exception:
        _vt_logger.exception("Error in call websocket for %s", call_id)
    finally:
        call_manager.detach_websocket(call_id, websocket)


# Text chat endpoints


@router.post("/agents/{agent_id}/chats/start", response_model=StartChatResponse)
async def start_chat(
    agent_id: str,
    http_request: Request,
    request: StartChatRequest | None = None,
) -> StartChatResponse:
    """Start a text chat session with an agent.

    Creates a ConversationEngine in-process (no LiveKit or subprocess needed).
    Returns a chat_id for WebSocket connection."""
    try:
        _agent, graph, version = _resolve(http_request, AgentVersionService).load(agent_id)
    except (FileNotFoundError, ValueError) as e:
        raise HTTPException(status_code=400, detail=f"Cannot load agent graph: {e}") from None

    call_repo = _resolve(http_request, CallRepository)
    chat_manager = _resolve(http_request, ChatManager)

    dynamic_variables = request.dynamic_variables if request else {}

    try:
        chat_info = await chat_manager.start_chat(
            agent_id,
            graph,
            call_repo,
            dynamic_variables=dynamic_variables or None,
            agent_version_id=version["id"],
        )
        return StartChatResponse(**chat_info)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to start chat: {e}") from None


@router.post("/chats/{chat_id}/end")
async def end_chat_session(chat_id: str, http_request: Request) -> dict[str, Any]:
    """End a text chat session and save the transcript as a run."""
    call_repo = _resolve(http_request, CallRepository)
    call = call_repo.get(chat_id)
    if not call:
        raise HTTPException(status_code=404, detail="Chat not found")

    chat_manager = _resolve(http_request, ChatManager)

    try:
        await chat_manager.end_chat(chat_id, call_repo)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to end chat: {e}") from None

    # Re-fetch call to get final transcript and timestamps
    call = call_repo.get(chat_id)
    run_id = await _resolve(http_request, RunService).save_call_as_run(cast(CallRow, call))

    return {"status": "ended", "chat_id": chat_id, "run_id": run_id}


@router.websocket("/chats/{chat_id}/ws")
async def chat_websocket(websocket: WebSocket, chat_id: str):
    """WebSocket for text chat: send messages, receive streaming responses."""
    try:
        await websocket.accept()
    except Exception:
        return

    container = websocket.app.state.container
    call_repo = container.resolve(CallRepository)
    call = call_repo.get(chat_id)
    if not call:
        await websocket.send_json({"type": "error", "message": "Chat not found"})
        await websocket.close(code=1008)
        return

    chat_manager = container.resolve(ChatManager)

    try:
        # Send initial state
        active_chat = chat_manager.get_active_chat(chat_id)
        transcript: list[dict[str, Any]] = (
            active_chat.transcript if active_chat else (call.get("transcript_json") or [])
        )
        state_msg = {
            "type": "state",
            "chat": {
                "id": call["id"],
                "status": call["status"],
                "transcript": transcript,
            },
        }
        await websocket.send_json(state_msg)

        # Subscribe to broadcasts (replays any queued backlog atomically)
        await chat_manager.attach_websocket(chat_id, websocket)

        # Listen for messages from client
        while True:
            data = await websocket.receive_json()
            if data.get("type") == "message":
                content = data.get("content", "").strip()
                if content:
                    await chat_manager.process_message(chat_id, content, call_repo)
            elif data.get("type") == "end_chat":
                await chat_manager.end_chat(chat_id, call_repo)
                break
    except WebSocketDisconnect:
        pass
    except Exception:
        _vt_logger.exception("Error in chat websocket for %s", chat_id)
    finally:
        chat_manager.detach_websocket(chat_id, websocket)


# Platform integration endpoints


@router.get("/platforms", response_model=list[PlatformInfo])
async def list_platforms(http_request: Request) -> list[PlatformInfo]:
    """List all available platforms and their configuration status."""
    platforms = _resolve(http_request, PlatformService).list_platforms()
    return [PlatformInfo(**p) for p in platforms]


@router.get("/platforms/{platform}/status", response_model=PlatformStatusResponse)
async def get_platform_status(platform: str, http_request: Request) -> PlatformStatusResponse:
    """Check if a platform API key is configured."""
    try:
        result = _resolve(http_request, PlatformService).get_status(platform)
        return PlatformStatusResponse(**result)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


@router.post("/platforms/{platform}/configure", response_model=PlatformStatusResponse)
async def configure_platform(
    platform: str, request: ConfigurePlatformRequest, http_request: Request
) -> PlatformStatusResponse:
    """Configure platform credentials. Returns 409 if already configured."""
    try:
        result = _resolve(http_request, PlatformService).configure(
            platform, request.api_key, request.api_secret
        )
        return PlatformStatusResponse(**result)
    except ValueError as e:
        detail = str(e)
        status = 409 if "already configured" in detail.lower() else 400
        raise HTTPException(status_code=status, detail=detail) from None


@router.get("/platforms/{platform}/agents", response_model=list[RemoteAgentInfo])
async def list_platform_agents(platform: str, http_request: Request) -> list[RemoteAgentInfo]:
    """List agents from any supported platform."""
    try:
        agents = _resolve(http_request, PlatformService).list_remote_agents(platform)
        return [RemoteAgentInfo(**a) for a in agents]
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to list {platform} agents: {e}"
        ) from None


@router.post("/platforms/{platform}/agents/{agent_id}/import", response_model=AgentGraph)
async def import_platform_agent(platform: str, agent_id: str, http_request: Request) -> AgentGraph:
    """Import an agent from any supported platform by ID."""
    try:
        return _resolve(http_request, PlatformService).import_from_platform(platform, agent_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to import {platform} agent: {e}"
        ) from None


@router.post("/platforms/{platform}/export", response_model=ExportToPlatformResponse)
async def export_to_platform(
    platform: str, request: ExportToPlatformRequest, http_request: Request
) -> ExportToPlatformResponse:
    """Export an agent graph to any supported platform."""
    try:
        result = _resolve(http_request, PlatformService).export_to_platform(
            platform, request.graph, request.name
        )
        return ExportToPlatformResponse(**result)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Failed to export to {platform}: {e}"
        ) from None


@router.get("/agents/{agent_id}/sync-status", response_model=SyncStatusResponse)
async def get_sync_status(agent_id: str, http_request: Request) -> SyncStatusResponse:
    """Check if an agent can be synced to its source platform."""
    _require_agent(http_request, agent_id)
    result = _resolve(http_request, PlatformService).get_sync_status(agent_id)
    return SyncStatusResponse(**result)


@router.post("/agents/{agent_id}/sync", response_model=SyncToPlatformResponse)
async def sync_to_platform(
    agent_id: str, request: SyncToPlatformRequest, http_request: Request
) -> SyncToPlatformResponse:
    """Sync an agent to its source platform."""
    _require_agent(http_request, agent_id)
    try:
        result = _resolve(http_request, PlatformService).sync_to_platform(agent_id, request.graph)
        return SyncToPlatformResponse(**result)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to sync: {e}") from None


# Include API router
app.include_router(router)

# SPA static file serving (must be after API routes)
if WEB_DIST is not None:
    app.mount("/assets", StaticFiles(directory=WEB_DIST / "assets"), name="static")

    @app.get("/{path:path}")
    async def serve_spa(path: str) -> FileResponse:
        """Serve the SPA for all non-API routes."""
        if WEB_DIST is None:
            raise HTTPException(status_code=404, detail="Web UI not found")
        if path:
            file_path = resolve_within(path, base=WEB_DIST)
            if file_path.is_file():
                return FileResponse(file_path)
        return FileResponse(WEB_DIST / "index.html")
