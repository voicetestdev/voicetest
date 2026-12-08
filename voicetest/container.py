"""Dependency injection container using Punq."""

import os
from typing import cast

import punq
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from sqlalchemy.orm import sessionmaker

from voicetest.exporters.bland import BlandExporter
from voicetest.exporters.graph_viz import MermaidExporter
from voicetest.exporters.livekit_codegen import LiveKitExporter
from voicetest.exporters.registry import ExporterRegistry
from voicetest.exporters.retell_cf import RetellCFExporter
from voicetest.exporters.retell_llm import RetellLLMExporter
from voicetest.exporters.telnyx import TelnyxExporter
from voicetest.exporters.vapi import VAPIAssistantExporter
from voicetest.exporters.vapi import VAPISquadExporter
from voicetest.exporters.voicetest_ir import VoicetestIRExporter
from voicetest.importers.agentgraph import AgentGraphImporter
from voicetest.importers.bland import BlandImporter
from voicetest.importers.custom import CustomImporter
from voicetest.importers.livekit import LiveKitImporter
from voicetest.importers.registry import ImporterRegistry
from voicetest.importers.retell import RetellImporter
from voicetest.importers.retell_llm import RetellLLMImporter
from voicetest.importers.telnyx import TelnyxImporter
from voicetest.importers.vapi import VapiImporter
from voicetest.importers.xlsform import XLSFormImporter
from voicetest.platforms.bland import BlandPlatformClient
from voicetest.platforms.livekit import LiveKitPlatformClient
from voicetest.platforms.registry import PlatformRegistry
from voicetest.platforms.retell import RetellPlatformClient
from voicetest.platforms.telnyx import TelnyxPlatformClient
from voicetest.platforms.vapi import VapiPlatformClient
from voicetest.services.settings import SettingsService
from voicetest.storage.engine import create_db_engine
from voicetest.storage.engine import get_session_factory
from voicetest.storage.engine import is_duckdb_url
from voicetest.storage.repositories import AgentRepository
from voicetest.storage.repositories import AgentVersionRepository
from voicetest.storage.repositories import CallRepository
from voicetest.storage.repositories import FindingRepository
from voicetest.storage.repositories import FixAttemptRepository
from voicetest.storage.repositories import FixLoopRepository
from voicetest.storage.repositories import GuidelineRepository
from voicetest.storage.repositories import RunRepository
from voicetest.storage.repositories import SkillRevisionRepository
from voicetest.storage.repositories import TestCaseRepository


def _create_importer_registry() -> ImporterRegistry:
    """Create and configure the importer registry."""
    registry = ImporterRegistry()
    registry.register(RetellImporter())
    registry.register(RetellLLMImporter())
    registry.register(VapiImporter())
    registry.register(LiveKitImporter())
    registry.register(BlandImporter())
    registry.register(TelnyxImporter())
    registry.register(XLSFormImporter())
    registry.register(CustomImporter())
    registry.register(AgentGraphImporter())
    return registry


def _create_exporter_registry(settings_service: SettingsService) -> ExporterRegistry:
    """Create and configure the exporter registry."""
    registry = ExporterRegistry()
    registry.register(MermaidExporter())
    registry.register(LiveKitExporter())
    registry.register(RetellLLMExporter())
    registry.register(RetellCFExporter(settings_service))
    registry.register(VAPIAssistantExporter())
    registry.register(VAPISquadExporter())
    registry.register(BlandExporter())
    registry.register(TelnyxExporter())
    registry.register(VoicetestIRExporter())
    return registry


def _create_platform_registry() -> PlatformRegistry:
    """Create and configure the platform registry."""
    registry = PlatformRegistry()
    registry.register(RetellPlatformClient())
    registry.register(VapiPlatformClient())
    registry.register(LiveKitPlatformClient())
    registry.register(BlandPlatformClient())
    registry.register(TelnyxPlatformClient())
    return registry


def create_container() -> punq.Container:
    """Create and configure the DI container."""
    container = punq.Container()

    db_url = os.environ.get("VOICETEST_DATABASE_URL")

    container.register(
        Engine,
        factory=lambda: create_db_engine(db_url),
        scope=punq.Scope.singleton,
    )

    container.register(
        sessionmaker,
        factory=lambda: get_session_factory(container.resolve(Engine)),
        scope=punq.Scope.singleton,
    )

    # Session scope depends on the database backend:
    # - PostgreSQL (Neon): transient — fresh session per resolve call.
    #   Neon drops idle SSL connections; with NullPool + transient sessions,
    #   a single failed request can't poison subsequent ones.
    # - DuckDB (CLI): singleton — DuckDB is in-process with pool_size=1, so
    #   multiple concurrent transient sessions deadlock waiting for the pool's
    #   single connection. Thread-safety of the singleton Session is enforced
    #   by the lock-wrapping in voicetest/storage/duckdb.py.
    session_scope = punq.Scope.singleton if is_duckdb_url(db_url) else punq.Scope.transient
    container.register(
        Session,
        factory=lambda: cast("sessionmaker[Session]", container.resolve(sessionmaker))(),
        scope=session_scope,
    )

    # SettingsService registered early — exporter registry factory depends on it.
    # Singleton scope: its cache (mtime-guarded) only helps if the instance survives.
    container.register(SettingsService, scope=punq.Scope.singleton)

    container.register(
        ImporterRegistry, factory=_create_importer_registry, scope=punq.Scope.singleton
    )
    container.register(
        ExporterRegistry,
        factory=lambda: _create_exporter_registry(container.resolve(SettingsService)),
        scope=punq.Scope.singleton,
    )
    container.register(
        PlatformRegistry, factory=_create_platform_registry, scope=punq.Scope.singleton
    )

    container.register(AgentRepository)
    container.register(AgentVersionRepository)
    container.register(TestCaseRepository)
    container.register(RunRepository)
    container.register(CallRepository)
    container.register(FindingRepository)
    container.register(FixLoopRepository)
    container.register(FixAttemptRepository)
    container.register(GuidelineRepository)
    container.register(SkillRevisionRepository)

    # Services — deferred imports to avoid circular dependency with services/__init__.py
    from voicetest.services.agents import AgentService  # noqa: PLC0415
    from voicetest.services.decompose import DecomposeService  # noqa: PLC0415
    from voicetest.services.diagnosis import DiagnosisService  # noqa: PLC0415
    from voicetest.services.discovery import DiscoveryService  # noqa: PLC0415
    from voicetest.services.evaluation import EvaluationService  # noqa: PLC0415
    from voicetest.services.findings import FindingService  # noqa: PLC0415
    from voicetest.services.fix_loop_runner import FixLoopRunner  # noqa: PLC0415
    from voicetest.services.fix_loops import FixLoopService  # noqa: PLC0415
    from voicetest.services.guidelines import GuidelineService  # noqa: PLC0415
    from voicetest.services.platforms import PlatformService  # noqa: PLC0415
    from voicetest.services.replay import Replayer  # noqa: PLC0415
    from voicetest.services.replay import test_case_finder  # noqa: PLC0415
    from voicetest.services.run_runner import RunRunner  # noqa: PLC0415
    from voicetest.services.runs import RunService  # noqa: PLC0415
    from voicetest.services.snippets import SnippetService  # noqa: PLC0415
    from voicetest.services.testing.cases import TestCaseService  # noqa: PLC0415
    from voicetest.services.testing.execution import TestExecutionService  # noqa: PLC0415
    from voicetest.services.versions import AgentVersionService  # noqa: PLC0415

    container.register(DiscoveryService)
    container.register(AgentVersionService)
    container.register(DecomposeService)
    container.register(AgentService)
    container.register(TestExecutionService)
    container.register(TestCaseService)
    container.register(EvaluationService)
    container.register(DiagnosisService)
    container.register(SnippetService)
    container.register(
        Replayer,
        factory=lambda: Replayer(
            container.resolve(TestExecutionService),
            test_case_finder(container.resolve(TestCaseService)),
        ),
    )
    container.register(RunService)
    container.register(RunRunner)
    container.register(GuidelineService)
    container.register(FindingService)
    container.register(FixLoopService)
    container.register(FixLoopRunner)
    container.register(PlatformService)

    # Live call / chat managers hold per-process session state, so they must be singletons.
    from voicetest.web.calls import CallManager  # noqa: PLC0415
    from voicetest.web.calls import LiveKitConfig  # noqa: PLC0415
    from voicetest.web.chat import ChatManager  # noqa: PLC0415
    from voicetest.web.coordinator import RunCoordinator  # noqa: PLC0415
    from voicetest.web.feeds import AgentFeed  # noqa: PLC0415
    from voicetest.web.feeds import RunFeed  # noqa: PLC0415

    container.register(LiveKitConfig, instance=LiveKitConfig.from_env())
    container.register(CallManager, scope=punq.Scope.singleton)
    container.register(ChatManager, scope=punq.Scope.singleton)
    container.register(RunCoordinator, scope=punq.Scope.singleton)
    container.register(RunFeed, scope=punq.Scope.singleton)
    container.register(AgentFeed, scope=punq.Scope.singleton)

    return container
