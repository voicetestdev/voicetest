"""Command-line interface for voicetest."""

import asyncio
from collections.abc import Mapping
import contextlib
import dataclasses
import difflib
import faulthandler
import importlib.resources
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Any
from typing import cast
from uuid import uuid4

import click
from rich.console import Console
from rich.markup import escape
from rich.table import Table
from rich.text import Text
from rich.tree import Tree
import uvicorn

from voicetest.compose import get_compose_path
from voicetest.container import create_container
from voicetest.demo import get_demo_agent
from voicetest.demo import get_demo_tests
from voicetest.engine.conversation import ConversationEngine
from voicetest.exceptions import InvalidTransitionError
from voicetest.exceptions import NotFoundError
from voicetest.exceptions import NotRejudgeableError
from voicetest.exceptions import ReadOnlyAgentError
from voicetest.exceptions import RoundTripError
from voicetest.exceptions import VersionConflictError
from voicetest.importers.transcripts.retell import parse_retell_file
from voicetest.models.agent import AgentGraph
from voicetest.models.anchor import Anchor
from voicetest.models.anchor import AnchorKind
from voicetest.models.diagnosis import AttemptVerdict
from voicetest.models.diagnosis import DiagnosisResult
from voicetest.models.diagnosis import FaultLocation
from voicetest.models.diagnosis import PromptChange
from voicetest.models.events import JudgeEvent
from voicetest.models.finding import PERSON_STATUSES
from voicetest.models.finding import FindingStatus
from voicetest.models.fix_loop import FixLoopParams
from voicetest.models.fix_loop import FixLoopRecord
from voicetest.models.fix_loop import LoopVerdict
from voicetest.models.guideline import GuidelineDecision
from voicetest.models.guideline import GuidelineStatus
from voicetest.models.results import Message
from voicetest.models.results import ModelRole
from voicetest.models.results import TestResult
from voicetest.models.results import TestRun
from voicetest.models.test_case import MAX_REPEAT
from voicetest.models.test_case import RunOptions
from voicetest.models.test_case import TestCase
from voicetest.rsi.anchors import complete_anchor
from voicetest.rsi.compare import failed_keys
from voicetest.rsi.formatting import DynamicVariableContext
from voicetest.rsi.formatting import variable_values
from voicetest.rsi.loop import EvaluationCall
from voicetest.rsi.loop import FixLoop
from voicetest.rsi.loop import LoopInput
from voicetest.rsi.loop import MemoryFixStore
from voicetest.rsi.loop import build_evaluation_set
from voicetest.rsi.loop import check_targets_rejudgeable
from voicetest.rsi.metrics import external_metric
from voicetest.rsi.metrics import external_metrics_by_call
from voicetest.runner import TestRunContext
from voicetest.services import AppServices
from voicetest.services import build_app_services
from voicetest.services.fix_loops import FixLoopJob
from voicetest.services.fix_loops import loop_params
from voicetest.services.replay import Replayer
from voicetest.services.replay import ReplayParams
from voicetest.services.runs import PURPOSE_TEST
from voicetest.services.testing.execution import resolve_run_options
from voicetest.services.testing.stability import stability_from_results
from voicetest.services.versions import ACTOR
from voicetest.services.versions import CREATED_BY_CLI
from voicetest.services.versions import AgentVersionService
from voicetest.settings import Settings
from voicetest.settings import choose_model
from voicetest.storage.records import AgentRow
from voicetest.tui import VoicetestApp
from voicetest.tui import VoicetestShell
from voicetest.util.cache import setup_cache_from_settings
from voicetest.util.formatting import format_run
from voicetest.util.formatting import format_stability
from voicetest.util.retry import RetryError
from voicetest.util.snippets import suggest_snippets


_VERSION_ERRORS = (ValueError, ReadOnlyAgentError, RoundTripError, VersionConflictError)


def _services() -> AppServices:
    """Lazily build (and cache) the AppServices bag on the current Click context.

    Lazy so that subcommands like `serve` — which delegate DB work to a uvicorn
    worker process — don't open the DuckDB file in the CLI process. Otherwise
    the CLI and the uvicorn worker both grab a write lock and the worker fails
    its lifespan with `Conflicting lock is held in ... (PID N)`."""
    ctx = click.get_current_context()
    if "services" not in ctx.obj:
        ctx.obj["services"] = build_app_services(create_container())
    return ctx.obj["services"]


console = Console()
err_console = Console(stderr=True)


def _echo(msg: str) -> None:
    """Print a progress message to the appropriate console.

    When --json is active, writes to stderr so stdout stays parseable.
    Otherwise writes to the normal stdout console."""
    ctx = click.get_current_context(silent=True)
    json_mode = ctx and ctx.find_root().obj and ctx.find_root().obj.get("json")
    if json_mode:
        err_console.print(msg)
    else:
        console.print(msg)


def _start_server(host: str, port: int, reload: bool = False) -> None:
    """Start the uvicorn web server."""
    # Print a C-level stack trace to stderr if a native extension (DuckDB,
    # anyio's threadpool, etc.) crashes the interpreter. Without this a
    # segfault produces a silent kill that is very hard to diagnose.
    faulthandler.enable()

    console.print("[bold]Starting voicetest API server...[/bold]")
    console.print(f"  URL: http://{host}:{port}")
    console.print(f"  Docs: http://{host}:{port}/docs")
    console.print()

    uvicorn.run(
        "voicetest.web.rest:app",
        host=host,
        port=port,
        reload=reload,
    )


@click.group(invoke_without_command=True)
@click.version_option(version="0.1.0", prog_name="voicetest")
@click.option("--json", "json_mode", is_flag=True, help="Output as JSON (for programmatic use)")
@click.pass_context
def main(ctx: click.Context, json_mode: bool):
    """voicetest - Voice agent test harness.

    Test voice agents from multiple platforms using a unified
    execution and evaluation model.

    Run without arguments to launch interactive shell."""
    ctx.ensure_object(dict)
    ctx.obj["json"] = json_mode
    actor_token = ACTOR.set(CREATED_BY_CLI)
    ctx.call_on_close(lambda: ACTOR.reset(actor_token))
    if ctx.invoked_subcommand is None:
        # No subcommand - launch interactive shell
        app = VoicetestShell(_services())
        app.run()


@main.command()
@click.option(
    "--agent",
    "-a",
    required=True,
    type=click.Path(exists=True, path_type=Path),
    help="Agent definition file",
)
@click.option(
    "--tests",
    "-t",
    required=True,
    type=click.Path(exists=True, path_type=Path),
    help="Test cases JSON file",
)
@click.option("--source", "-s", default=None, help="Source type (auto-detect if not specified)")
@click.option(
    "--output", "-o", default=None, type=click.Path(path_type=Path), help="Output file (JSON)"
)
@click.option("--verbose", "-v", is_flag=True, help="Verbose output")
@click.option("--interactive", "-i", is_flag=True, help="Launch interactive TUI")
@click.option("--all", "run_all", is_flag=True, help="Run all tests")
@click.option("--test", "test_names", multiple=True, help="Run specific test(s) by name")
@click.option("--max-turns", type=int, default=None, help="Maximum conversation turns")
@click.option("--no-cache", is_flag=True, help="Bypass the LLM response cache")
@click.option("--model", default=None, help="Override the agent, simulator, and judge model")
@click.option(
    "--repeat",
    type=click.IntRange(1, MAX_REPEAT),
    default=1,
    help="Run each test this many times and report how stable the results are",
)
@click.option("--save-run", is_flag=True, help="Save run to database (requires --agent-id)")
@click.option(
    "--agent-id",
    default=None,
    help="Agent ID in database: applies its global metrics, and is required by --save-run",
)
@click.pass_context
def run(
    ctx: click.Context,
    agent: Path,
    tests: Path,
    source: str | None,
    output: Path | None,
    verbose: bool,
    interactive: bool,
    run_all: bool,
    test_names: tuple[str, ...],
    max_turns: int | None,
    no_cache: bool,
    model: str | None,
    repeat: int,
    save_run: bool,
    agent_id: str | None,
):
    """Run tests against an agent definition."""
    if save_run and not agent_id:
        raise click.UsageError("--save-run requires --agent-id")
    json_mode = ctx.obj.get("json", False)
    if interactive:
        _run_tui(agent, tests, source, verbose, model)
    else:
        asyncio.run(
            _run_cli(
                agent,
                tests,
                source,
                output,
                verbose,
                run_all,
                test_names,
                max_turns,
                no_cache=no_cache,
                model=model,
                repeat=repeat,
                json_mode=json_mode,
                save_run=save_run,
                agent_id=agent_id,
            )
        )


def _run_tui(
    agent: Path,
    tests: Path,
    source: str | None,
    verbose: bool,
    model: str | None = None,
) -> None:
    """Launch interactive TUI."""
    svc = _services()
    settings = svc.settings.get_settings()
    setup_cache_from_settings(settings.cache)
    options = RunOptions(
        agent_model=model,
        simulator_model=model,
        judge_model=model,
        max_turns=settings.run.max_turns,
        verbose=verbose or settings.run.verbose,
    )
    app = VoicetestApp(
        services=svc,
        agent_path=agent,
        tests_path=tests,
        source=source,
        options=options,
        mock_mode=True,  # For now, use mock mode
    )
    app.run()


async def _run_cli(
    agent: Path,
    tests: Path,
    source: str | None,
    output: Path | None,
    verbose: bool,
    run_all: bool,
    test_names: tuple[str, ...],
    max_turns: int | None,
    *,
    no_cache: bool = False,
    model: str | None = None,
    repeat: int = 1,
    json_mode: bool = False,
    save_run: bool = False,
    agent_id: str | None = None,
) -> None:
    """Run tests in CLI mode."""
    svc = _services()
    settings = svc.settings.get_settings()
    setup_cache_from_settings(settings.cache)
    options = resolve_run_options(RunOptions(repeat=repeat), svc.settings)
    updates: dict[str, Any] = {
        "verbose": verbose or options.verbose,
        "no_cache": no_cache or options.no_cache,
    }
    if max_turns is not None:
        updates["max_turns"] = max_turns
    if model:
        updates.update(agent_model=model, simulator_model=model, judge_model=model)
    metrics_config = None
    if agent_id:
        metrics_config = svc.agents.get_metrics_config(agent_id)
        updates["start_speaker"] = svc.agents.get_start_speaker(agent_id)
    options = options.model_copy(update=updates)
    run_ctx = TestRunContext(
        services=svc,
        agent_path=agent,
        tests_path=tests,
        source=source,
        options=options,
        metrics_config=metrics_config,
    )

    # Load
    _echo("[bold]Importing agent definition...[/bold]")
    await run_ctx.load()
    _echo(f"  Source: {cast(AgentGraph, run_ctx.graph).source_type}")
    _echo(f"  Nodes: {len(cast(AgentGraph, run_ctx.graph).nodes)}")
    _echo(f"  Entry: {cast(AgentGraph, run_ctx.graph).entry_node_id}")
    _, choices = svc.test_execution.choose_models(cast(AgentGraph, run_ctx.graph), options)
    for choice in choices:
        _echo(f"  {choice.role.capitalize()} model: {choice.model} ({choice.source})")
    _echo("")

    # Filter tests if specific ones requested
    if test_names:
        run_ctx.filter_tests(list(test_names))
    elif not run_all:
        _echo("[yellow]Warning: No tests selected. Use --all or --test NAME[/yellow]")
        return

    # Run
    times = f" {repeat} times each" if repeat > 1 else ""
    _echo(f"[bold]Running {run_ctx.total_tests} tests{times}...[/bold]")
    _echo("")

    def on_error(error: RetryError) -> None:
        _echo(
            f"[yellow]{error.error_type} - retrying ({error.attempt}/{error.max_attempts})... "
            f"waiting {error.retry_after:.1f}s[/yellow]"
        )

    run_result = await run_ctx.run_all(on_error=on_error)

    # Save to database if requested
    if save_run and agent_id:
        run_svc = svc.runs
        test_ids = {t["name"]: t["id"] for t in svc.test_cases.list_tests(agent_id)}
        version = svc.versions.find_version(agent_id, cast(AgentGraph, run_ctx.graph))
        db_run = run_svc.create_run(
            agent_id, purpose=PURPOSE_TEST, agent_version_id=version["id"] if version else None
        )
        for result in run_result.results:
            run_svc.add_result(db_run["id"], result, test_case_id=test_ids.get(result.test_name))
        run_svc.complete(db_run["id"])
        _echo(f"[dim]Run saved to database: {db_run['id']}[/dim]")

    stability = stability_from_results(run_result.results) if repeat > 1 else []
    payload = run_result.model_dump(mode="json")
    if stability:
        payload["stability"] = [s.model_dump(mode="json") for s in stability]
    report = json.dumps(payload, indent=2)

    if json_mode:
        click.echo(report)
    else:
        _display_results(run_result)
        if stability:
            console.print("")
            for line in format_stability(stability):
                console.print(line)

    if output:
        output.write_text(report)
        _echo(f"\n[dim]Results written to {output}[/dim]")

    # Exit non-zero when tests fail
    if run_result.failed_count > 0:
        raise SystemExit(1)


def _display_results(run_result: TestRun) -> None:
    """Display test results using rich."""
    for line in format_run(run_result):
        console.print(line)


@main.command()
@click.option(
    "--agent",
    "-a",
    required=True,
    type=click.Path(exists=True, path_type=Path),
    help="Agent definition file",
)
@click.option(
    "--tests",
    "-t",
    required=True,
    type=click.Path(exists=True, path_type=Path),
    help="Test cases JSON file",
)
@click.option("--source", "-s", default=None, help="Source type (auto-detect if not specified)")
def tui(agent: Path, tests: Path, source: str | None):
    """Launch interactive TUI for test execution."""
    _run_tui(agent, tests, source, verbose=False)


def _get_export_format_ids() -> list[str]:
    """Get export format IDs from the registry (single source of truth)."""
    return [f["id"] for f in _services().discovery.list_export_formats()]


class LazyExportChoice(click.Choice[str]):
    """Choice type that reads export formats from registry at validation time."""

    def __init__(self) -> None:
        super().__init__([])

    @property
    def choices(self) -> list[str]:
        return _get_export_format_ids()

    @choices.setter
    def choices(self, value: object) -> None:  # pyright: ignore[reportIncompatibleVariableOverride]
        pass


@main.command()
@click.option(
    "--agent",
    "-a",
    required=True,
    type=click.Path(exists=True, path_type=Path),
    help="Agent definition file",
)
@click.option(
    "--format",
    "-f",
    required=True,
    type=LazyExportChoice(),
    help="Export format (see 'voicetest exporters' for list)",
)
@click.option("--output", "-o", default=None, type=click.Path(path_type=Path), help="Output file")
@click.pass_context
def export(ctx: click.Context, agent: Path, format: str, output: Path | None):
    """Export agent to different formats."""
    json_mode = ctx.obj.get("json", False)
    asyncio.run(_export(agent, format, output, json_mode=json_mode))


def _get_export_info(format: str) -> tuple[str, str]:
    """Get file extension and suffix for export format.

    Uses the DiscoveryService as the single source of truth."""
    formats = _services().discovery.list_export_formats()
    for fmt in formats:
        if fmt["id"] == format:
            ext = f".{fmt['ext']}"
            suffix = f"_{format.replace('-', '_')}"
            return ext, suffix
    # Fallback for unknown formats
    return ".json", f"_{format.replace('-', '_')}"


async def _export(
    agent: Path, format: str, output: Path | None, *, json_mode: bool = False
) -> None:
    """Async implementation of export command."""
    svc = _services().agents
    graph = await svc.import_agent(agent)

    if json_mode and output is None:
        # Write export content directly to stdout, no file created
        content = await svc.export_agent(graph, format=format)
        click.echo(content)
        return

    # Generate default output filename if not provided
    if output is None:
        agent_name = agent.stem
        ext, suffix = _get_export_info(format)
        output = Path(f"{agent_name}{suffix}{ext}")

    await svc.export_agent(graph, format=format, output=output)

    if json_mode:
        click.echo(json.dumps({"file": str(output)}))
    else:
        console.print(f"[dim]Exported to {output}[/dim]")


@main.command()
@click.pass_context
def importers(ctx: click.Context):
    """List available importers."""
    svc = _services().discovery
    importer_list = svc.list_importers()

    if ctx.obj.get("json"):
        click.echo(json.dumps([dataclasses.asdict(imp) for imp in importer_list], indent=2))
        return

    table = Table(title="Available Importers")
    table.add_column("Source Type", style="cyan")
    table.add_column("Description")
    table.add_column("File Patterns")

    for imp in importer_list:
        table.add_row(
            imp.source_type,
            imp.description,
            ", ".join(imp.file_patterns) if imp.file_patterns else "-",
        )

    console.print(table)


@main.command()
@click.pass_context
def exporters(ctx: click.Context):
    """List available export formats."""
    svc = _services().discovery
    format_list = svc.list_export_formats()

    if ctx.obj.get("json"):
        click.echo(json.dumps(format_list, indent=2))
        return

    table = Table(title="Available Export Formats")
    table.add_column("Format ID", style="cyan")
    table.add_column("Name")
    table.add_column("Description")
    table.add_column("Extension")

    for fmt in format_list:
        table.add_row(fmt["id"], fmt["name"], fmt["description"], fmt["ext"])

    console.print(table)


@main.command()
@click.option("--serve", "-s", is_flag=True, help="Start web server instead of shell")
@click.option("--host", "-h", default="127.0.0.1", help="Host to bind to (with --serve)")
@click.option("--port", "-p", default=8000, type=int, help="Port to bind to (with --serve)")
def demo(serve: bool, host: str, port: int):
    """Load demo agent and tests for trying voicetest.

    Loads a sample healthcare receptionist agent with test cases."""
    console.print("[bold]Loading demo agent and tests...[/bold]")

    demo_agent_config = get_demo_agent()
    demo_tests = get_demo_tests()
    svc = _services()

    if serve:
        agent_svc = svc.agents
        test_svc = svc.test_cases

        asyncio.run(agent_svc.import_agent(demo_agent_config))

        existing = agent_svc.list_agents()
        demo_exists = any(a.get("name") == "Demo Healthcare Agent" for a in existing)

        if demo_exists:
            agent = next(a for a in existing if a.get("name") == "Demo Healthcare Agent")
            console.print(f"  Using existing demo agent: {agent['id']}")
        else:
            agent = agent_svc.create_agent(
                name="Demo Healthcare Agent",
                config=demo_agent_config,
            )
            console.print(f"  Created demo agent: {agent['id']}")

            for test_data in demo_tests:
                test_case = TestCase(**test_data)
                test_svc.create_test(agent["id"], test_case)

            console.print(f"  Created {len(demo_tests)} test cases")

        console.print()
        _start_server(host, port)
    else:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix="_agent.json", delete=False
        ) as agent_file:
            json.dump(demo_agent_config, agent_file, indent=2)
            agent_path = Path(agent_file.name)

        with tempfile.NamedTemporaryFile(
            mode="w", suffix="_tests.json", delete=False
        ) as tests_file:
            json.dump(demo_tests, tests_file, indent=2)
            tests_path = Path(tests_file.name)

        console.print(f"  Agent: {agent_path}")
        console.print(f"  Tests: {tests_path}")
        console.print()

        app = VoicetestShell(svc, agent_path=agent_path, tests_path=tests_path)
        app.run()


@main.command("smoke-test")
@click.option("--max-turns", type=int, default=2, help="Maximum conversation turns")
@click.option(
    "--model",
    default=None,
    help="Override the agent, simulator, and judge model (e.g. a local model)",
)
@click.pass_context
def smoke_test(ctx: click.Context, max_turns: int, model: str | None):
    """Run a quick smoke test using bundled demo data.

    Runs 1 test with limited turns to verify voicetest works.
    Useful for CI pipelines."""
    json_mode = ctx.obj.get("json", False)
    asyncio.run(_smoke_test(max_turns, model=model, json_mode=json_mode))


async def _smoke_test(max_turns: int, *, model: str | None = None, json_mode: bool = False) -> None:
    """Run smoke test with bundled demo data."""
    svc = _services()
    settings = svc.settings.get_settings()
    setup_cache_from_settings(settings.cache)

    _echo("[bold]Running smoke test...[/bold]")

    demo_agent = get_demo_agent()
    demo_tests = get_demo_tests()

    # Use first test only
    first_test = demo_tests[0]
    _echo(f"  Test: {first_test['name']}")
    _echo(f"  Max turns: {max_turns}")
    _echo("")

    agent_svc = svc.agents
    exec_svc = svc.test_execution

    graph = await agent_svc.import_agent(demo_agent)
    test_case = TestCase.model_validate(first_test)
    options = RunOptions(
        agent_model=model,
        simulator_model=model,
        judge_model=model,
        max_turns=max_turns,
    )

    def on_error(error: RetryError) -> None:
        _echo(
            f"[yellow]{error.error_type} - retrying ({error.attempt}/{error.max_attempts})... "
            f"waiting {error.retry_after:.1f}s[/yellow]"
        )

    result = await exec_svc.run_test(graph, test_case, options, on_error=on_error)

    if json_mode:
        click.echo(result.model_dump_json(indent=2))
    else:
        status_color = "green" if result.status == "pass" else "red"
        console.print(f"[{status_color}]Status: {result.status.upper()}[/{status_color}]")
        console.print(f"Turns: {len(result.transcript)}")
        if result.error_message:
            console.print(f"Error: {escape(result.error_message)}")

    if result.status == "error":
        raise SystemExit(1)


@main.command()
@click.option("--agent-id", required=True, help="Agent ID in the database")
@click.option(
    "--tests",
    "-t",
    required=True,
    type=click.Path(exists=True, path_type=Path),
    help="Test cases JSON file",
)
@click.option("--test", "test_name", required=True, help="Name of the test case to run")
@click.option("--max-turns", type=int, default=None, help="Maximum caller turns before ending")
@click.option("--timeout", type=int, default=300, help="Max seconds to wait for the call to finish")
@click.pass_context
def call(
    ctx: click.Context,
    agent_id: str,
    tests: Path,
    test_name: str,
    max_turns: int | None,
    timeout: int,
):
    """Run a test case as a live audio call (requires `voicetest up`).

    Launches the agent and a simulated caller over real audio with no human,
    then saves the result as a source_kind=live run judged against the test's
    metrics."""
    json_mode = ctx.obj.get("json", False)
    asyncio.run(_call_cli(agent_id, tests, test_name, max_turns, timeout, json_mode=json_mode))


async def _call_cli(
    agent_id: str,
    tests_path: Path,
    test_name: str,
    max_turns: int | None,
    timeout: int,
    *,
    json_mode: bool = False,
) -> None:
    """Run a single test case as a live audio call and save it as a run."""
    from voicetest.services.runs import RunService  # noqa: PLC0415
    from voicetest.services.testing import TestCaseService  # noqa: PLC0415
    from voicetest.storage.repositories import CallRepository  # noqa: PLC0415
    from voicetest.web.calls import CallManager  # noqa: PLC0415

    container = create_container()
    versions = container.resolve(AgentVersionService)
    test_svc = container.resolve(TestCaseService)
    call_repo = container.resolve(CallRepository)
    call_mgr = container.resolve(CallManager)
    runs = container.resolve(RunService)

    try:
        _agent, graph, version = versions.load(agent_id)
    except (FileNotFoundError, ValueError) as e:
        raise click.UsageError(f"Cannot load agent {agent_id}: {e}") from None

    test_case = next((t for t in test_svc.load_test_cases(tests_path) if t.name == test_name), None)
    if test_case is None:
        raise click.UsageError(f"Test '{test_name}' not found in {tests_path}")

    call_info = await call_mgr.start_call(
        agent_id,
        graph,
        call_repo,
        persona=test_case.user_prompt,
        max_turns=max_turns,
        agent_version_id=version["id"],
    )
    call_id = call_info["call_id"]
    active_call = call_mgr.get_active_call(call_id)

    # The simulated caller ends the conversation at its max-turns cap; wait for
    # its worker to exit, then end the call to stop the agent worker.
    waited = 0.0
    while active_call is not None and waited < timeout:
        caller = active_call.caller_process
        if caller is not None and caller.poll() is not None:
            break
        await asyncio.sleep(0.5)
        waited += 0.5

    await call_mgr.end_call(call_id, call_repo)

    call = call_repo.get(call_id)
    run_id = await runs.save_call_as_run(call, test_case=test_case) if call else None

    if json_mode:
        console.print_json(data={"call_id": call_id, "run_id": run_id})
    else:
        console.print(f"[green]Call complete.[/green] Saved run: {run_id}")


@main.command()
@click.option("--host", "-h", default="127.0.0.1", help="Host to bind to")
@click.option("--port", "-p", default=8000, type=int, help="Port to bind to")
@click.option("--reload", is_flag=True, help="Enable auto-reload for development")
@click.option(
    "--agent",
    "-a",
    multiple=True,
    type=click.Path(exists=True, path_type=Path),
    help="Agent definition file(s) to link",
)
@click.option(
    "--tests",
    "-t",
    multiple=True,
    type=click.Path(exists=True, path_type=Path),
    help="Test file(s) to link (paired with preceding --agent)",
)
@click.option("--verbose", "-v", is_flag=True, help="Enable debug logging")
def serve(
    host: str,
    port: int,
    reload: bool,
    agent: tuple[Path, ...],
    tests: tuple[Path, ...],
    verbose: bool,
):
    """Start the REST API server.

    Use --agent to link agent files, and --tests to link test files.
    Test files are associated with the last specified --agent.
    If multiple agents need different tests, specify them in order:
      --agent a1.json --tests t1.json --agent a2.json --tests t2.json"""
    os.environ["VOICETEST_LOG_LEVEL"] = "DEBUG" if verbose else "INFO"

    os.environ["VOICETEST_LINKED_AGENTS"] = ",".join(str(p) for p in agent)

    # Build VOICETEST_LINKED_TESTS mapping: "agent_path=test1,test2;..."
    if tests and agent:
        # Associate all test files with the last agent
        last_agent = str(agent[-1])
        tests_str = ",".join(str(t) for t in tests)
        os.environ["VOICETEST_LINKED_TESTS"] = f"{last_agent}={tests_str}"

    if agent:
        console.print(f"  Linked agents: {len(agent)}")
        for a in agent:
            console.print(f"    - {a}")
    if tests:
        console.print(f"  Linked tests: {len(tests)}")
        for t in tests:
            console.print(f"    - {t}")

    _start_server(host, port, reload)


def _check_docker_compose() -> None:
    """Verify that docker compose is available, or exit with a helpful message."""
    try:
        result = subprocess.run(
            ["docker", "compose", "version"],
            capture_output=True,
        )
        if result.returncode != 0:
            raise FileNotFoundError
    except FileNotFoundError:
        console.print(
            "[red]Error: 'docker compose' is not available.[/red]\n"
            "Install Docker Desktop (https://docs.docker.com/get-docker/) "
            "or the compose plugin (https://docs.docker.com/compose/install/)."
        )
        raise SystemExit(1) from None


@main.command()
@click.option("--host", "-h", default="127.0.0.1", help="Host to bind to")
@click.option("--port", "-p", default=8000, type=int, help="Port to bind to")
@click.option("--verbose", "-v", is_flag=True, help="Enable debug logging")
@click.option("--detach", "-d", is_flag=True, help="Start infra and exit (no backend server)")
def up(host: str, port: int, verbose: bool, detach: bool):
    """Start infrastructure services and the backend server.

    Launches LiveKit, Whisper, and Kokoro via Docker Compose,
    then starts the voicetest backend server.

    Use --detach to start only the Docker infrastructure without
    the backend server."""
    _check_docker_compose()

    os.environ["VOICETEST_LOG_LEVEL"] = "DEBUG" if verbose else "INFO"

    with get_compose_path() as compose_path:
        console.print("[bold]Starting infrastructure services...[/bold]")
        result = subprocess.run(
            ["docker", "compose", "-f", str(compose_path), "up", "-d"],
            capture_output=not verbose,
        )
        if result.returncode != 0:
            console.print("[red]Failed to start infrastructure services.[/red]")
            if not verbose and result.stderr:
                console.print(result.stderr.decode())
            raise SystemExit(1)

        console.print("  LiveKit:  localhost:7880")
        console.print("  Whisper:  localhost:8001")
        console.print("  Kokoro:   localhost:8002")
        console.print()

        if detach:
            console.print("[dim]Infrastructure started. Run 'voicetest down' to stop.[/dim]")
            return

        _start_server(host, port)


@main.command()
def down():
    """Stop infrastructure services.

    Stops the LiveKit, Whisper, and Kokoro containers started
    by 'voicetest up'."""
    _check_docker_compose()

    with get_compose_path() as compose_path:
        console.print("[bold]Stopping infrastructure services...[/bold]")
        result = subprocess.run(
            ["docker", "compose", "-f", str(compose_path), "down"],
            capture_output=True,
        )
        if result.returncode != 0:
            console.print("[red]Failed to stop infrastructure services.[/red]")
            if result.stderr:
                console.print(result.stderr.decode())
            raise SystemExit(1)

        console.print("[dim]Infrastructure stopped.[/dim]")


# ---------------------------------------------------------------------------
# import-call (top-level)
# ---------------------------------------------------------------------------


_TRANSCRIPT_FORMATS = {"retell"}


@main.command("import-call")
@click.option("--agent", "agent_id", required=True, help="Target agent ID in the database")
@click.option(
    "--transcript",
    required=True,
    type=click.Path(exists=True, path_type=Path),
    help="Path to a transcript file (JSON)",
)
@click.option(
    "--format",
    "format_",
    default="retell",
    type=click.Choice(sorted(_TRANSCRIPT_FORMATS)),
    help="Source platform format",
)
@click.option(
    "--metrics",
    "metrics_path",
    default=None,
    type=click.Path(exists=True, path_type=Path),
    help="JSON file of externally judged metric results keyed by call ID",
)
@click.pass_context
def import_call(
    ctx: click.Context, agent_id: str, transcript: Path, format_: str, metrics_path: Path | None
):
    """Import call transcripts from a platform export and persist as a Run.

    Each conversation in the transcript file becomes a Result inside the
    created Run, with no test_case_id linkage. Calls given metrics in
    --metrics are pass or fail; the rest stay imported."""
    json_mode = ctx.obj.get("json", False)

    if format_ != "retell":
        _echo(f"[red]Unsupported format: {format_}[/red]")
        raise SystemExit(1)

    try:
        results = parse_retell_file(transcript)
    except ValueError as e:
        _echo(f"[red]Failed to parse transcript: {e}[/red]")
        raise SystemExit(1) from None

    if not results:
        _echo("[red]No conversations found in transcript file.[/red]")
        raise SystemExit(1)

    svc = _services()
    if not svc.agents.get_agent(agent_id):
        _echo(f"[red]Agent not found: {agent_id}[/red]")
        raise SystemExit(1)

    try:
        metrics = (
            external_metrics_by_call(json.loads(metrics_path.read_text())) if metrics_path else None
        )
        run = svc.runs.import_calls(agent_id, results, metrics)
    except ValueError as e:
        _echo(f"[red]Invalid metrics: {e}[/red]")
        raise SystemExit(1) from None

    if json_mode:
        click.echo(json.dumps(run, default=str))
    else:
        _echo(
            f"[green]Imported {len(results)} conversation(s) into run "
            f"[bold]{run['id']}[/bold][/green]"
        )


# ---------------------------------------------------------------------------
# migrate-node-types (one-shot schema migration)
# ---------------------------------------------------------------------------


@main.command("migrate-node-types")
@click.pass_context
def migrate_node_types(ctx: click.Context):
    """Backfill `node_type` on stored graphs that predate the required field.

    Walks every agent with a stored `graph_json`, applies structural inference
    to any node missing `node_type`, and re-saves. Idempotent — safe to run
    repeatedly. Linked-file agents are untouched."""
    json_mode = ctx.obj.get("json", False)
    result = _services().agents.migrate_node_types()
    if json_mode:
        _echo(json.dumps(result))
        return
    _echo(
        f"Scanned {result['agents_scanned']} agents, "
        f"updated {result['agents_updated']} (touched {result['nodes_updated']} nodes)."
    )


# ---------------------------------------------------------------------------
# replay (top-level)
# ---------------------------------------------------------------------------


@main.command("replay")
@click.argument("source_run_id")
@click.pass_context
def replay(ctx: click.Context, source_run_id: str):
    """Replay a source Run against the agent's current graph.

    Drives a fresh conversation per source Result using the source's recorded
    user turns as a script. Persists the live conversations as a new Run."""
    json_mode = ctx.obj.get("json", False)

    svc = _services()
    settings = svc.settings.get_settings()
    setup_cache_from_settings(settings.cache)

    run_svc = svc.runs
    source = run_svc.get_run(source_run_id)
    if not source:
        _echo(f"[red]Source run not found: {source_run_id}[/red]")
        raise SystemExit(1)

    try:
        new_run = asyncio.run(run_svc.replay_run(source_run_id, RunOptions()))
    except FileNotFoundError as e:
        _echo(f"[red]Failed to load agent graph: {e}[/red]")
        raise SystemExit(1) from None
    except ValueError as e:
        _echo(f"[red]Replay failed: {e}[/red]")
        raise SystemExit(1) from None

    if json_mode:
        click.echo(json.dumps(new_run, default=str))
    else:
        _echo(
            f"[green]Replayed {len(new_run['results'])} conversation(s) into run "
            f"[bold]{new_run['id']}[/bold][/green]"
        )


# ---------------------------------------------------------------------------
# Agent subgroup
# ---------------------------------------------------------------------------


@main.group()
def agent():
    """Manage agents in the voicetest database."""


@agent.command("list")
@click.pass_context
def agent_list(ctx: click.Context):
    """List all agents."""
    svc = _services().agents
    agents = svc.list_agents()

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(agents, indent=2))
        return

    table = Table(title="Agents")
    table.add_column("ID", style="cyan")
    table.add_column("Name")
    table.add_column("Source")
    table.add_column("Updated")

    for a in agents:
        table.add_row(
            a.get("id", ""),
            a.get("name", ""),
            a.get("source", ""),
            a.get("updated_at", ""),
        )

    console.print(table)


@agent.command("get")
@click.argument("agent_id")
@click.pass_context
def agent_get(ctx: click.Context, agent_id: str):
    """Get agent details by ID."""
    svc = _services().agents
    result = svc.get_agent(agent_id)

    if result is None:
        _echo(f"[red]Agent not found: {agent_id}[/red]")
        raise SystemExit(1)

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(result, indent=2))
        return

    for key, value in result.items():
        console.print(f"[bold]{key}:[/bold] {value}")


@agent.command("create")
@click.option(
    "--agent",
    "-a",
    "agent_path",
    required=True,
    type=click.Path(exists=True, path_type=Path),
    help="Agent definition file",
)
@click.option("--name", default=None, help="Agent name")
@click.pass_context
def agent_create(ctx: click.Context, agent_path: Path, name: str | None):
    """Create an agent from a definition file."""
    svc = _services().agents

    config: dict[str, Any] | None = None
    if agent_path.is_file() and agent_path.suffix == ".json":
        config = json.loads(agent_path.read_text())
    agent_name = name or agent_path.stem
    source = None

    try:
        graph = asyncio.run(svc.import_agent(config if config is not None else agent_path))
        source = graph.source_type
    except Exception:
        pass

    result = svc.create_agent(agent_name, config=config, path=str(agent_path), source=source)

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(result, indent=2))
        return

    console.print(f"[green]Created agent:[/green] {result.get('id', '')}")
    console.print(f"  Name: {result.get('name', '')}")


@agent.command("update")
@click.argument("agent_id")
@click.option("--name", default=None, help="Agent name")
@click.option("--model", default=None, help="Default model")
@click.pass_context
def agent_update(ctx: click.Context, agent_id: str, name: str | None, model: str | None):
    """Update an agent's properties."""
    svc = _services().agents
    try:
        result = svc.update_agent(agent_id, name=name, default_model=model)
    except _VERSION_ERRORS as e:
        _echo(f"[red]{e}[/red]")
        raise SystemExit(1) from None

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(result, indent=2))
        return

    console.print(f"[green]Updated agent:[/green] {agent_id}")


@agent.command("delete")
@click.argument("agent_id")
@click.option("--yes", is_flag=True, help="Skip confirmation")
@click.pass_context
def agent_delete(ctx: click.Context, agent_id: str, yes: bool):
    """Delete an agent."""
    if not yes:
        click.confirm(f"Delete agent {agent_id}?", abort=True)

    svc = _services().agents
    svc.delete_agent(agent_id)

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps({"deleted": True}))
        return

    console.print(f"[dim]Deleted agent {agent_id}[/dim]")


@agent.command("graph")
@click.argument("agent_id")
@click.pass_context
def agent_graph(ctx: click.Context, agent_id: str):
    """Display agent graph structure."""
    svc = _services().agents
    _agent_dict, graph = svc.load_graph(agent_id)

    if ctx.find_root().obj.get("json"):
        click.echo(graph.model_dump_json(indent=2))
        return

    tree = Tree(f"[bold]Agent Graph[/bold] (entry: {graph.entry_node_id})")
    for node_id, node in graph.nodes.items():
        node_branch = tree.add(f"[cyan]{node_id}[/cyan]")
        if node.transitions:
            for t in node.transitions:
                node_branch.add(f"→ {t.target_node_id}")
    if graph.snippets:
        snippets_branch = tree.add("[bold]Snippets[/bold]")
        for name in graph.snippets:
            snippets_branch.add(name)

    console.print(tree)


@agent.command("versions")
@click.argument("agent_id")
@click.pass_context
def agent_versions(ctx: click.Context, agent_id: str):
    """List an agent's versions, newest first."""
    try:
        versions = _services().versions.list_versions(agent_id)
    except ValueError as e:
        _echo(f"[red]{e}[/red]")
        raise SystemExit(1) from None

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(versions, indent=2))
        return

    current_id = cast(AgentRow, _services().agents.get_agent(agent_id)).get("current_version_id")
    table = Table(title="Versions")
    table.add_column("#", justify="right")
    table.add_column("ID", style="cyan")
    table.add_column("Kind")
    table.add_column("Origin")
    table.add_column("By")
    table.add_column("Created")
    for v in versions:
        marker = " (current)" if v["id"] == current_id else ""
        table.add_row(
            f"{v['number']}{marker}",
            v["id"],
            v["kind"],
            v["origin"],
            v["created_by"],
            v["created_at"] or "",
        )
    console.print(table)


@agent.command("version")
@click.argument("version_id")
@click.pass_context
def agent_version(ctx: click.Context, version_id: str):
    """Show one agent version, including its graph."""
    try:
        version = _services().versions.get_version(version_id)
    except ValueError as e:
        _echo(f"[red]{e}[/red]")
        raise SystemExit(1) from None

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(version, indent=2))
        return

    for key, value in version.items():
        if key != "graph":
            console.print(f"[bold]{key}:[/bold] {value}")
    console.print(f"[bold]nodes:[/bold] {', '.join(version['graph']['nodes'])}")


@agent.command("diff")
@click.argument("agent_id")
@click.argument("from_version_id")
@click.argument("to_version_id")
@click.pass_context
def agent_diff(ctx: click.Context, agent_id: str, from_version_id: str, to_version_id: str):
    """Show what changed between two of an agent's versions."""
    try:
        changes = _services().versions.diff(agent_id, from_version_id, to_version_id)
    except ValueError as e:
        _echo(f"[red]{e}[/red]")
        raise SystemExit(1) from None

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(changes, indent=2))
        return

    if not changes:
        console.print("[dim]No differences[/dim]")
        return
    for change in changes:
        where = " ".join(
            part
            for part in (
                change["node_id"],
                change["edge_id"],
                change["go_back_id"],
                change["snippet_name"],
            )
            if part
        )
        console.print(f"[bold]{change['kind']}[/bold] {where}")
        if change["before"] is not None:
            console.print(Text(f"- {change['before']}", style="red"))
        if change["after"] is not None:
            console.print(Text(f"+ {change['after']}", style="green"))


@agent.command("revert")
@click.argument("version_id")
@click.pass_context
def agent_revert(ctx: click.Context, version_id: str):
    """Make an earlier version current again, as a new version."""
    versions = _services().versions
    try:
        target = versions.get_version(version_id)
        _graph, current = versions.revert(target["agent_id"], version_id)
    except (*_VERSION_ERRORS, FileNotFoundError) as e:
        _echo(f"[red]{e}[/red]")
        raise SystemExit(1) from None

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(current, indent=2))
        return

    console.print(
        f"[green]Reverted to version {target['number']}:[/green] "
        f"now at version {current['number']} ({current['id']})"
    )


@agent.group("skill")
def agent_skill():
    """The agent's improvement skill, for LLMs analysing and fixing the agent."""


@agent_skill.command("export")
@click.argument("agent_ref")
@click.option(
    "-o",
    "--output",
    type=click.Path(path_type=Path),
    help="Zip file to write (default: <skill name>.zip in the current directory)",
)
@click.pass_context
def agent_skill_export(ctx: click.Context, agent_ref: str, output: Path | None):
    """Export an agent's improvement skill as an Agent Skills zip. AGENT_REF is an ID or name."""
    agent_id = _resolve_agent_id(agent_ref)
    try:
        name, data = _services().guidelines.export_skill(agent_id)
    except (NotFoundError, FileNotFoundError, ValueError) as e:
        _echo(f"[red]{escape(str(e))}[/red]")
        raise SystemExit(1) from None
    path = output or Path(f"{name}.zip")
    path.write_bytes(data)

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps({"name": name, "path": str(path)}))
        return
    _echo(f"[green]Wrote skill {name} to {path}[/green]")


# ---------------------------------------------------------------------------
# Test subgroup
# ---------------------------------------------------------------------------


@main.group("test")
def test_group():
    """Manage test cases for agents."""


@test_group.command("list")
@click.argument("agent_id")
@click.pass_context
def test_list(ctx: click.Context, agent_id: str):
    """List test cases for an agent."""
    svc = _services().test_cases
    tests = svc.list_tests(agent_id)

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(tests, indent=2))
        return

    table = Table(title="Test Cases")
    table.add_column("ID", style="cyan")
    table.add_column("Name")
    table.add_column("Type")
    table.add_column("Metrics")

    for t in tests:
        table.add_row(
            t.get("id", ""),
            t.get("name", ""),
            t.get("type", ""),
            str(t.get("metrics_count", "")),
        )

    console.print(table)


@test_group.command("get")
@click.argument("test_id")
@click.pass_context
def test_get(ctx: click.Context, test_id: str):
    """Get test case details."""
    svc = _services().test_cases
    result = svc.get_test(test_id)

    if result is None:
        _echo(f"[red]Test not found: {test_id}[/red]")
        raise SystemExit(1)

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(result, indent=2))
        return

    for key, value in result.items():
        console.print(f"[bold]{key}:[/bold] {value}")


@test_group.command("create")
@click.argument("agent_id")
@click.option(
    "--file",
    "-f",
    required=True,
    type=click.Path(exists=True, path_type=Path),
    help="Test case JSON file",
)
@click.pass_context
def test_create(ctx: click.Context, agent_id: str, file: Path):
    """Create a test case from a JSON file."""
    svc = _services().test_cases
    test_data = json.loads(file.read_text())
    test_case = TestCase.model_validate(test_data)
    result = svc.create_test(agent_id, test_case)

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(result, indent=2))
        return

    console.print(f"[green]Created test:[/green] {result.get('id', '')}")


@test_group.command("update")
@click.argument("test_id")
@click.option(
    "--file",
    "-f",
    required=True,
    type=click.Path(exists=True, path_type=Path),
    help="Test case JSON file",
)
@click.pass_context
def test_update(ctx: click.Context, test_id: str, file: Path):
    """Update a test case from a JSON file."""
    svc = _services().test_cases
    test_data = json.loads(file.read_text())
    test_case = TestCase.model_validate(test_data)
    result = svc.update_test(test_id, test_case)

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(result, indent=2))
        return

    console.print(f"[green]Updated test:[/green] {test_id}")


@test_group.command("delete")
@click.argument("test_id")
@click.option("--yes", is_flag=True, help="Skip confirmation")
@click.pass_context
def test_delete(ctx: click.Context, test_id: str, yes: bool):
    """Delete a test case."""
    if not yes:
        click.confirm(f"Delete test {test_id}?", abort=True)

    svc = _services().test_cases
    svc.delete_test(test_id)

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps({"deleted": True}))
        return

    console.print(f"[dim]Deleted test {test_id}[/dim]")


@test_group.command("link")
@click.argument("agent_id")
@click.argument("path", type=click.Path(exists=True, path_type=Path))
@click.pass_context
def test_link(ctx: click.Context, agent_id: str, path: Path):
    """Link an external test file to an agent."""
    svc = _services().test_cases
    result = svc.link_test_file(agent_id, str(path))

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(result, indent=2))
        return

    console.print(f"[green]Linked {path} to agent {agent_id}[/green]")


@test_group.command("unlink")
@click.argument("agent_id")
@click.argument("path", type=click.Path(path_type=Path))
@click.pass_context
def test_unlink(ctx: click.Context, agent_id: str, path: Path):
    """Unlink an external test file from an agent."""
    svc = _services().test_cases
    result = svc.unlink_test_file(agent_id, str(path))

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(result, indent=2))
        return

    console.print(f"[dim]Unlinked {path} from agent {agent_id}[/dim]")


@test_group.command("export")
@click.argument("agent_id")
@click.option("--ids", default=None, help="Comma-separated test IDs to export")
@click.option("--format", "-f", "fmt", default="json", help="Export format")
@click.pass_context
def test_export(ctx: click.Context, agent_id: str, ids: str | None, fmt: str):
    """Export test cases for an agent."""
    svc = _services().test_cases
    test_ids = ids.split(",") if ids else None
    result = svc.export_tests(agent_id, test_ids, fmt)

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(result, indent=2))
        return

    click.echo(json.dumps(result, indent=2))


# ---------------------------------------------------------------------------
# Runs subgroup
# ---------------------------------------------------------------------------


@main.group()
def runs():
    """View and manage test run history."""


@runs.command("list")
@click.argument("agent_id")
@click.option("--limit", "-n", default=50, type=int, help="Maximum runs to show")
@click.option(
    "--include-fix-runs", is_flag=True, help="Also list fix-loop baseline and attempt runs"
)
@click.pass_context
def runs_list(ctx: click.Context, agent_id: str, limit: int, include_fix_runs: bool):
    """List test runs for an agent."""
    svc = _services().runs
    run_list = svc.list_runs(agent_id, limit, include_fix_runs=include_fix_runs)

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(run_list, indent=2))
        return

    table = Table(title="Test Runs")
    table.add_column("ID", style="cyan")
    table.add_column("Started")
    table.add_column("Completed")
    table.add_column("Results")

    for r in run_list:
        table.add_row(
            r.get("id", ""),
            r.get("started_at", ""),
            r.get("completed_at", ""),
            str(r.get("result_count", "")),
        )

    console.print(table)


@runs.command("get")
@click.argument("run_id")
@click.pass_context
def runs_get(ctx: click.Context, run_id: str):
    """Get run details with results."""
    svc = _services().runs
    result = svc.get_run(run_id)

    if result is None:
        _echo(f"[red]Run not found: {run_id}[/red]")
        raise SystemExit(1)

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(result, indent=2))
        return

    console.print(f"[bold]Run ID:[/bold] {result.get('id', '')}")
    console.print(f"[bold]Started:[/bold] {result.get('started_at', '')}")
    console.print(f"[bold]Completed:[/bold] {result.get('completed_at', '')}")

    results = result.get("results", [])
    if results:
        table = Table(title="Results")
        table.add_column("Test", style="cyan")
        table.add_column("Status")
        for r in results:
            status = r.get("status", "")
            color = "green" if status == "pass" else "red"
            table.add_row(r.get("test_name", ""), f"[{color}]{status}[/{color}]")
        console.print(table)


@runs.command("delete")
@click.argument("run_id")
@click.option("--yes", is_flag=True, help="Skip confirmation")
@click.pass_context
def runs_delete(ctx: click.Context, run_id: str, yes: bool):
    """Delete a test run."""
    if not yes:
        click.confirm(f"Delete run {run_id}?", abort=True)

    svc = _services().runs
    if svc.run_in_use(run_id):
        raise click.ClickException(
            f"Run {run_id} is active or in use by a running fix loop; try again when it finishes"
        )
    svc.delete_run(run_id)

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps({"deleted": True}))
        return

    console.print(f"[dim]Deleted run {run_id}[/dim]")


@runs.command("diagnose")
@click.argument("run_id")
@click.option("--model", help="Judge model for the diagnosis")
@click.option(
    "--max-calls",
    type=click.IntRange(min=1),
    help="Most failing results to diagnose (default: [diagnosis] max_calls)",
)
@click.pass_context
def runs_diagnose(ctx: click.Context, run_id: str, model: str | None, max_calls: int | None):
    """Diagnose a run's failing results into findings, merging shared root causes.

    No fixes are suggested; start a fix loop for a finding to get one."""
    svc = _services()
    setup_cache_from_settings(svc.settings.get_settings().cache)
    try:
        outcome = asyncio.run(
            svc.findings.diagnose_run(run_id, judge_model=model, max_calls=max_calls)
        )
    except (NotFoundError, ValueError, FileNotFoundError) as e:
        _echo(f"[red]{escape(str(e))}[/red]")
        raise SystemExit(1) from None

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(outcome.model_dump(mode="json"), indent=2))
        return
    _echo(f"Diagnosed {len(outcome.diagnosed_result_ids)} failing result(s)")
    if outcome.skipped_result_ids:
        _echo(f"[yellow]Skipped {len(outcome.skipped_result_ids)} over the cap[/yellow]")
    for error in outcome.errors:
        _echo(f"[red]{escape(error.result_id)}: {escape(error.error)}[/red]")
    for merge in outcome.merges:
        verb = "New finding" if merge.created else "Merged into"
        _echo(
            f"{verb} {merge.finding_id}: {len(merge.result_ids)} result(s) - "
            f"{escape(merge.root_cause or '')}"
        )


@main.group()
def results():
    """Manage individual run results."""


@results.command("set-metrics")
@click.argument("result_id")
@click.option(
    "--metrics",
    "metrics_path",
    required=True,
    type=click.Path(exists=True, path_type=Path),
    help="JSON list of externally judged metric results",
)
@click.pass_context
def results_set_metrics(ctx: click.Context, result_id: str, metrics_path: Path):
    """Store externally judged metric results on a result, replacing its metrics.

    Each metric needs `metric` and `passed` (or `score` and `threshold`). The
    result becomes pass or fail."""
    try:
        raw = json.loads(metrics_path.read_text())
        raw = cast(dict[str, Any], raw).get("metrics", []) if isinstance(raw, dict) else raw
        metrics = [external_metric(m) for m in raw]
        updated = _services().runs.set_result_metrics(result_id, metrics)
    except ValueError as e:
        _echo(f"[red]{e}[/red]")
        raise SystemExit(1) from None

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(updated, default=str))
        return
    _echo(f"[green]Stored {len(metrics)} metric(s); result is {updated['status']}[/green]")


def _resolve_agent_id(agent_ref: str) -> str:
    svc = _services().agents
    if svc.get_agent(agent_ref):
        return agent_ref
    matches = [a["id"] for a in svc.list_agents() if a.get("name") == agent_ref]
    if len(matches) != 1:
        reason = "several agents are" if matches else "no agent is"
        _echo(f"[red]Agent not found: {agent_ref} ({reason} named that)[/red]")
        raise SystemExit(1)
    return matches[0]


def _anchor_summary(anchor: Mapping[str, Any]) -> str:
    label = Anchor.model_validate(
        {k: anchor.get(k) for k in Anchor.model_fields if anchor.get(k) is not None}
    ).label
    resolution: Mapping[str, Any] = anchor.get("resolution") or {}
    return f"{label} (stale)" if resolution.get("status") == "stale" else label


@main.group()
def findings():
    """View and triage stored findings."""


@findings.command("list")
@click.argument("agent_ref")
@click.option(
    "--status",
    "statuses",
    multiple=True,
    type=click.Choice([s.value for s in FindingStatus]),
    help="Only findings with this status (repeatable)",
)
@click.option("--node", "node_id", help="Only findings anchored at this node")
@click.option("--run", "run_id", help="Only findings with evidence from this run")
@click.option(
    "--source",
    "source_kind",
    type=click.Choice(["simulated", "live", "imported", "replay"]),
    help="Only findings with evidence from results of this kind",
)
@click.option(
    "--anchor-kind",
    type=click.Choice([k.value for k in AnchorKind]),
    help="Only findings with an anchor of this kind",
)
@click.pass_context
def findings_list(
    ctx: click.Context,
    agent_ref: str,
    statuses: tuple[str, ...],
    node_id: str | None,
    run_id: str | None,
    source_kind: str | None,
    anchor_kind: str | None,
):
    """List an agent's findings, newest first. AGENT_REF is an agent ID or name."""
    agent_id = _resolve_agent_id(agent_ref)
    found = _services().findings.list_for_agent(
        agent_id,
        statuses=list(statuses) or None,
        node_id=node_id,
        run_id=run_id,
        source_kind=source_kind,
        anchor_kind=anchor_kind,
    )

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(found, indent=2))
        return

    table = Table(title="Findings")
    table.add_column("ID", style="cyan")
    table.add_column("Status")
    table.add_column("Anchors")
    table.add_column("Evidence", justify="right")
    table.add_column("Root cause")
    table.add_column("Created")
    for f in found:
        table.add_row(
            f["id"],
            f["status"],
            ", ".join(_anchor_summary(a) for a in f["anchors"]),
            str(len({e["result_id"] for e in f["evidence"]})),
            Text(f["root_cause"] or ""),
            f["created_at"] or "",
        )
    console.print(table)


@findings.command("show")
@click.argument("finding_id")
@click.option("--version", "version_id", help="Resolve anchors against this agent version")
@click.pass_context
def findings_show(ctx: click.Context, finding_id: str, version_id: str | None):
    """Show a finding with its anchors and evidence."""
    try:
        finding = _services().findings.get(finding_id, version_id)
    except NotFoundError as e:
        _echo(f"[red]{e}[/red]")
        raise SystemExit(1) from None

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(finding, indent=2))
        return

    console.print(f"[bold]Finding:[/bold] {finding['id']}")
    console.print(f"[bold]Status:[/bold] {finding['status']}")
    console.print(f"[bold]Agent version:[/bold] {finding['agent_version_id']}")
    console.print(f"[bold]Judge model:[/bold] {finding['judge_model']}")
    if finding["fixed_by_version_id"]:
        console.print(f"[bold]Fixed by version:[/bold] {finding['fixed_by_version_id']}")
    console.print(f"[bold]Created:[/bold] {finding['created_at']}")
    console.print(Text(f"Root cause: {finding['root_cause'] or ''}"))
    console.print("[bold]Anchors:[/bold]")
    for anchor in finding["anchors"]:
        console.print(Text(f"  - {_anchor_summary(anchor)}"))
    console.print("[bold]Evidence:[/bold]")
    for row in finding["evidence"]:
        console.print(
            Text(f"  - result {row['result_id']} (run {row['run_id']}), metric {row['metric_key']}")
        )
        for quote in row["quotes"]:
            console.print(Text(f"      turn {quote['turn_index']}: {quote['quote']}"))


@findings.command("set-status")
@click.argument("status", type=click.Choice(sorted(s.value for s in PERSON_STATUSES)))
@click.argument("finding_ids", nargs=-1, required=True)
@click.pass_context
def findings_set_status(ctx: click.Context, status: str, finding_ids: tuple[str, ...]):
    """Set the status of one or more findings: open (reopen), false_positive or wont_fix."""
    svc = _services()
    try:
        updated = svc.findings.set_status(list(finding_ids), status)
    except (NotFoundError, InvalidTransitionError) as e:
        _echo(f"[red]{e}[/red]")
        raise SystemExit(1) from None
    if status != FindingStatus.OPEN.value:
        setup_cache_from_settings(svc.settings.get_settings().cache)
        proposed = asyncio.run(svc.guidelines.propose_for_findings(list(finding_ids)))
        if proposed:
            _echo(f"Proposed {len(proposed)} guideline(s); review with `voicetest guidelines list`")

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(updated, indent=2))
        return
    _echo(f"[green]Set {len(updated)} finding(s) to {status}[/green]")


@main.group()
def guidelines():
    """Review the guidelines learned from an agent's closed findings."""


@guidelines.command("list")
@click.argument("agent_ref")
@click.option(
    "--status",
    "statuses",
    multiple=True,
    type=click.Choice([s.value for s in GuidelineStatus]),
    help="Only guidelines with this status (repeatable)",
)
@click.pass_context
def guidelines_list(ctx: click.Context, agent_ref: str, statuses: tuple[str, ...]):
    """List an agent's guidelines with their outcomes. AGENT_REF is an agent ID or name."""
    agent_id = _resolve_agent_id(agent_ref)
    found = _services().guidelines.list_for_agent(agent_id, list(statuses) or None)

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps([g.model_dump(mode="json") for g in found], indent=2))
        return

    table = Table(title="Guidelines")
    table.add_column("ID", style="cyan")
    table.add_column("Status")
    table.add_column("Kind")
    table.add_column("Scope")
    table.add_column("Cue / action")
    table.add_column("Evidence", justify="right")
    table.add_column("Used / fixed", justify="right")
    for g in found:
        used = g.stats.used
        table.add_row(
            g.id,
            g.status.value,
            g.kind.value,
            Text(g.scope.label),
            Text(f"When: {g.cue}\nDo: {g.action}"),
            str(len(g.live_evidence)),
            f"{used.attempts} / {used.verdicts.get('fixed', 0)}",
        )
    console.print(table)


def _decide_guidelines(
    ctx: click.Context, guideline_ids: tuple[str, ...], decision: GuidelineDecision
) -> None:
    try:
        updated = _services().guidelines.decide(list(guideline_ids), decision.value)
    except (NotFoundError, InvalidTransitionError) as e:
        _echo(f"[red]{escape(str(e))}[/red]")
        raise SystemExit(1) from None

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps([g.model_dump(mode="json") for g in updated], indent=2))
        return
    _echo(f"[green]{len(updated)} guideline(s) now {updated[0].status.value}[/green]")


@guidelines.command("accept")
@click.argument("guideline_ids", nargs=-1, required=True)
@click.pass_context
def guidelines_accept(ctx: click.Context, guideline_ids: tuple[str, ...]):
    """Accept proposed guidelines, adding them to the agent's improvement skill."""
    _decide_guidelines(ctx, guideline_ids, GuidelineDecision.ACCEPT)


@guidelines.command("retire")
@click.argument("guideline_ids", nargs=-1, required=True)
@click.pass_context
def guidelines_retire(ctx: click.Context, guideline_ids: tuple[str, ...]):
    """Retire guidelines, or reject proposed ones; retired guidelines leave the skill."""
    _decide_guidelines(ctx, guideline_ids, GuidelineDecision.RETIRE)


@main.command("fix-loop")
@click.argument("agent_ref")
@click.option("--finding", "finding_id", required=True, help="Finding to fix")
@click.option("--max-iterations", default=3, type=click.IntRange(1, 10), help="Most attempts")
@click.option("--save", is_flag=True, help="Make a fixed attempt the agent's current version")
@click.pass_context
def fix_loop(ctx: click.Context, agent_ref: str, finding_id: str, max_iterations: int, save: bool):
    """Run a fix loop for a stored finding in the foreground. AGENT_REF is an agent ID or name.

    Replays the finding's calls (and others from the same runs) against the agent's
    current version, then checks each proposed fix the same way. Ctrl-C cancels.

    Opens the voicetest database directly, so it can't run while `voicetest serve`
    holds the DuckDB file: stop the server, or start the loop from the web UI."""
    json_mode = ctx.find_root().obj.get("json", False)
    svc = _services()
    setup_cache_from_settings(svc.settings.get_settings().cache)
    agent_id = _resolve_agent_id(agent_ref)
    params = loop_params(svc.settings, max_iterations=max_iterations, save_on_fixed=save)

    async def run() -> str:
        job = cast(
            FixLoopJob, await svc.fix_loops.start(agent_id, finding_id=finding_id, params=params)
        )
        _echo(f"[bold]Fix loop {job.loop_id}: checking {len(job.input.calls)} call(s)...[/bold]")
        await svc.fix_loop_runner.execute(job)
        return job.loop_id

    try:
        loop_id = asyncio.run(run())
    except KeyboardInterrupt:
        _echo("[yellow]Fix loop cancelled[/yellow]")
        raise SystemExit(130) from None
    except (NotFoundError, ValueError, FileNotFoundError) as e:
        _echo(f"[red]{escape(str(e))}[/red]")
        raise SystemExit(1) from None

    loop = svc.fix_loops.get(loop_id)
    if json_mode:
        click.echo(json.dumps(loop.model_dump(mode="json"), indent=2))
    else:
        _print_fix_loop(loop)
    if loop.verdict != LoopVerdict.FIXED:
        raise SystemExit(1)


def _print_fix_loop(loop: FixLoopRecord) -> None:
    status = f"{loop.status.value}" + (f" ({loop.error})" if loop.error else "")
    _echo(f"Status: {escape(status)}")
    if not loop.cache_enabled:
        _echo(
            "[yellow]LLM cache was off: every call was re-sampled, so verdicts are noisier[/yellow]"
        )
    for attempt in loop.attempts:
        saved = f", saved as version {attempt.saved_version_id}" if attempt.saved_version_id else ""
        verdict = attempt.verdict.value if attempt.verdict else "-"
        _echo(f"Attempt {attempt.iteration}: {verdict}{saved}")
        for call in attempt.outcomes:
            for metric in call.metrics:
                flags = " (diverged)" if metric.diverged else ""
                _echo(
                    f"  {escape(call.source_result_id)} {escape(metric.metric)}: "
                    f"{metric.outcome.value}{flags}"
                )
    verdict = loop.verdict.value if loop.verdict else "none"
    _echo(f"[bold]Verdict: {verdict}[/bold]")


# ---------------------------------------------------------------------------
# Snippet subgroup
# ---------------------------------------------------------------------------


def _require_agent_source(agent_id: str | None, agent_path: Path | None) -> None:
    """Validate that exactly one of --agent-id or --agent is provided."""
    if agent_id and agent_path:
        raise click.UsageError("Provide either --agent-id or --agent, not both.")
    if not agent_id and not agent_path:
        raise click.UsageError("Provide --agent-id or --agent.")


@main.group()
def snippet():
    """Manage and analyze agent prompt snippets."""


@snippet.command("list")
@click.option("--agent-id", default=None, help="Agent ID in database")
@click.option(
    "--agent",
    "-a",
    "agent_path",
    default=None,
    type=click.Path(exists=True, path_type=Path),
    help="Agent file path",
)
@click.pass_context
def snippet_list(ctx: click.Context, agent_id: str | None, agent_path: Path | None):
    """List snippets for an agent."""
    _require_agent_source(agent_id, agent_path)

    if agent_id:
        svc = _services().snippets
        snippets = svc.get_snippets(agent_id)
    else:
        svc = _services().agents
        graph = asyncio.run(svc.import_agent(cast(Path, agent_path)))
        snippets = graph.snippets

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(snippets, indent=2))
        return

    table = Table(title="Snippets")
    table.add_column("Name", style="cyan")
    table.add_column("Text")

    for name, text in snippets.items():
        preview = text[:80] + "..." if len(text) > 80 else text
        table.add_row(name, preview)

    console.print(table)


@snippet.command("set")
@click.argument("name")
@click.argument("text")
@click.option("--agent-id", default=None, help="Agent ID in database")
@click.option(
    "--agent",
    "-a",
    "agent_path",
    default=None,
    type=click.Path(exists=True, path_type=Path),
    help="Agent file path",
)
@click.pass_context
def snippet_set(
    ctx: click.Context, name: str, text: str, agent_id: str | None, agent_path: Path | None
):
    """Create or update a snippet."""
    _require_agent_source(agent_id, agent_path)

    if agent_id:
        svc = _services().snippets
        snippets = svc.update_snippet(agent_id, name, text)
    else:
        agent_svc = _services().agents
        graph = asyncio.run(agent_svc.import_agent(cast(Path, agent_path)))
        graph.snippets[name] = text
        asyncio.run(agent_svc.export_agent(graph, format=graph.source_type, output=agent_path))
        snippets = graph.snippets

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(snippets, indent=2))
        return

    console.print(f"[green]Set snippet '{name}'[/green]")


@snippet.command("delete")
@click.argument("name")
@click.option("--agent-id", default=None, help="Agent ID in database")
@click.option(
    "--agent",
    "-a",
    "agent_path",
    default=None,
    type=click.Path(exists=True, path_type=Path),
    help="Agent file path",
)
@click.option("--yes", is_flag=True, help="Skip confirmation")
@click.pass_context
def snippet_delete(
    ctx: click.Context, name: str, agent_id: str | None, agent_path: Path | None, yes: bool
):
    """Delete a snippet."""
    _require_agent_source(agent_id, agent_path)

    if not yes:
        click.confirm(f"Delete snippet '{name}'?", abort=True)

    if agent_id:
        svc = _services().snippets
        snippets = svc.delete_snippet(agent_id, name)
    else:
        agent_svc = _services().agents
        graph = asyncio.run(agent_svc.import_agent(cast(Path, agent_path)))
        if name not in graph.snippets:
            raise click.ClickException(f"Snippet not found: {name}")
        del graph.snippets[name]
        asyncio.run(agent_svc.export_agent(graph, format=graph.source_type, output=agent_path))
        snippets = graph.snippets

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(snippets, indent=2))
        return

    console.print(f"[dim]Deleted snippet '{name}'[/dim]")


@snippet.command("analyze")
@click.option("--agent-id", default=None, help="Agent ID in database")
@click.option(
    "--agent",
    "-a",
    "agent_path",
    default=None,
    type=click.Path(exists=True, path_type=Path),
    help="Agent file path",
)
@click.option("--threshold", default=0.8, type=float, help="Similarity threshold")
@click.option("--min-length", default=50, type=int, help="Minimum text length")
@click.pass_context
def snippet_analyze(
    ctx: click.Context,
    agent_id: str | None,
    agent_path: Path | None,
    threshold: float,
    min_length: int,
):
    """Analyze agent prompts for repeated text (DRY analysis)."""
    _require_agent_source(agent_id, agent_path)

    result: dict[str, Any]
    if agent_id:
        svc = _services().snippets
        result = svc.analyze_dry(agent_id)
    else:
        agent_svc = _services().agents
        graph = asyncio.run(agent_svc.import_agent(cast(Path, agent_path)))
        analysis = suggest_snippets(graph, threshold=threshold, min_length=min_length)
        result = {
            "exact": [{"text": m.text, "locations": m.locations} for m in analysis.exact],
            "fuzzy": [
                {"texts": m.texts, "locations": m.locations, "similarity": m.similarity}
                for m in analysis.fuzzy
            ],
        }

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(result, indent=2))
        return

    exact = result.get("exact", [])
    fuzzy = result.get("fuzzy", [])

    if exact:
        table = Table(title="Exact Matches")
        table.add_column("Text")
        table.add_column("Locations")
        for m in exact:
            table.add_row(m["text"][:80], ", ".join(m["locations"]))
        console.print(table)

    if fuzzy:
        table = Table(title="Fuzzy Matches")
        table.add_column("Texts")
        table.add_column("Locations")
        table.add_column("Similarity")
        for m in fuzzy:
            table.add_row(
                " | ".join(t[:40] for t in m["texts"]),
                ", ".join(m["locations"]),
                f"{m['similarity']:.2f}",
            )
        console.print(table)

    if not exact and not fuzzy:
        console.print("[dim]No duplicate text found.[/dim]")


@snippet.command("apply")
@click.option("--agent-id", default=None, help="Agent ID in database")
@click.option(
    "--agent",
    "-a",
    "agent_path",
    default=None,
    type=click.Path(exists=True, path_type=Path),
    help="Agent file path",
)
@click.option("--snippets", required=True, help="JSON array of {name, text} objects")
@click.pass_context
def snippet_apply(ctx: click.Context, agent_id: str | None, agent_path: Path | None, snippets: str):
    """Apply snippets to agent prompts."""
    _require_agent_source(agent_id, agent_path)

    snippets_list = json.loads(snippets)

    if agent_id:
        svc = _services().snippets
        graph = svc.apply_snippets(agent_id, snippets_list)
    else:
        agent_svc = _services().agents
        graph = asyncio.run(agent_svc.import_agent(cast(Path, agent_path)))

        for s in snippets_list:
            name = s["name"]
            text = s["text"]
            graph.snippets[name] = text
            ref = "{%" + name + "%}"

            general_prompt = graph.source_metadata.get("general_prompt", "")
            if text in general_prompt:
                graph.source_metadata["general_prompt"] = general_prompt.replace(text, ref)

            for node in graph.nodes.values():
                if text in node.state_prompt:
                    node.state_prompt = node.state_prompt.replace(text, ref)

        asyncio.run(agent_svc.export_agent(graph, format=graph.source_type, output=agent_path))

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps({"nodes": len(graph.nodes), "snippets": len(graph.snippets)}))
        return

    console.print(f"[green]Applied {len(snippets_list)} snippet(s)[/green]")


# ---------------------------------------------------------------------------
# Settings command
# ---------------------------------------------------------------------------


@main.command()
@click.option("--set", "set_values", multiple=True, help="Set value: section.key=value")
@click.option("--defaults", is_flag=True, help="Show defaults")
@click.pass_context
def settings(ctx: click.Context, set_values: tuple[str, ...], defaults: bool):
    """Show or edit .voicetest.toml settings."""
    svc = _services().settings

    if defaults:
        s = svc.get_defaults()
        if ctx.obj.get("json"):
            click.echo(s.model_dump_json(indent=2))
            return
        _display_settings(s)
        return

    s = svc.get_settings()

    if set_values:
        data = s.model_dump()
        for pair in set_values:
            key, _, value = pair.partition("=")
            parts = key.split(".")
            target = data
            for part in parts[:-1]:
                target = target.setdefault(part, {})
            # Coerce booleans and ints
            if value.lower() in ("true", "false"):
                value = value.lower() == "true"
            else:
                with contextlib.suppress(ValueError):
                    value = int(value)
            target[parts[-1]] = value

        s = Settings.model_validate(data)
        svc.update_settings(s)

    if ctx.obj.get("json"):
        click.echo(s.model_dump_json(indent=2))
        return

    _display_settings(s)


def _display_settings(s: Settings) -> None:
    """Render settings as a Rich table."""
    table = Table(title="Settings")
    table.add_column("Section", style="cyan")
    table.add_column("Key")
    table.add_column("Value")

    for section_name, section in s.model_dump().items():
        if isinstance(section, dict):
            for key, value in cast(dict[str, Any], section).items():
                table.add_row(section_name, key, str(value))
        else:
            table.add_row("", section_name, str(section))

    console.print(table)


# ---------------------------------------------------------------------------
# Platforms command (read-only list)
# ---------------------------------------------------------------------------


@main.command()
@click.pass_context
def platforms(ctx: click.Context):
    """List available platforms with configuration status."""
    svc = _services().platforms
    platform_list = svc.list_platforms()

    if ctx.obj.get("json"):
        click.echo(json.dumps(platform_list, indent=2))
        return

    table = Table(title="Platforms")
    table.add_column("Platform", style="cyan")
    table.add_column("Configured")
    table.add_column("Env Key")

    for p in platform_list:
        configured = "[green]Yes[/green]" if p.get("configured") else "[dim]No[/dim]"
        table.add_row(p.get("name", ""), configured, p.get("env_key", ""))

    console.print(table)


# ---------------------------------------------------------------------------
# Platform subgroup
# ---------------------------------------------------------------------------


@main.group()
@click.pass_context
def platform(ctx: click.Context):
    """Platform integration operations."""


@platform.command("configure")
@click.argument("name")
@click.option("--api-key", required=True, help="Platform API key")
@click.option("--api-secret", default=None, help="Platform API secret (if required)")
@click.pass_context
def platform_configure(ctx: click.Context, name: str, api_key: str, api_secret: str | None):
    """Configure platform credentials."""
    svc = _services().platforms
    result = svc.configure(name, api_key, api_secret)

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(result, indent=2))
        return

    console.print(f"[green]Configured {name}[/green]")


@platform.command("list-agents")
@click.argument("name")
@click.pass_context
def platform_list_agents(ctx: click.Context, name: str):
    """List agents from a remote platform."""
    svc = _services().platforms
    agents = svc.list_remote_agents(name)

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(agents, indent=2))
        return

    table = Table(title=f"Remote Agents ({name})")
    table.add_column("ID", style="cyan")
    table.add_column("Name")

    for a in agents:
        table.add_row(a.get("id", ""), a.get("name", ""))

    console.print(table)


@platform.command("import")
@click.argument("name")
@click.argument("agent_id")
@click.option("--output", "-o", default=None, type=click.Path(path_type=Path), help="Output file")
@click.pass_context
def platform_import(ctx: click.Context, name: str, agent_id: str, output: Path | None):
    """Import an agent from a remote platform."""
    services = _services()
    graph = services.platforms.import_from_platform(name, agent_id)

    if output:
        asyncio.run(services.agents.export_agent(graph, format=graph.source_type, output=output))
        if ctx.find_root().obj.get("json"):
            click.echo(json.dumps({"file": str(output)}))
        else:
            console.print(f"[green]Imported to {output}[/green]")
    else:
        click.echo(graph.model_dump_json(indent=2))


@platform.command("push")
@click.argument("name")
@click.option(
    "--agent",
    "-a",
    "agent_path",
    required=True,
    type=click.Path(exists=True, path_type=Path),
    help="Agent definition file",
)
@click.option("--agent-name", default=None, help="Name for the remote agent")
@click.pass_context
def platform_push(ctx: click.Context, name: str, agent_path: Path, agent_name: str | None):
    """Push an agent to a remote platform."""
    services = _services()
    graph = asyncio.run(services.agents.import_agent(agent_path))
    result = services.platforms.export_to_platform(name, graph, agent_name)

    if ctx.find_root().obj.get("json"):
        click.echo(json.dumps(result, indent=2))
        return

    console.print(f"[green]Pushed to {name}:[/green] {result.get('id', '')}")


# ---------------------------------------------------------------------------
# Evaluate command
# ---------------------------------------------------------------------------


@main.command()
@click.option(
    "--transcript",
    "-t",
    default=None,
    type=click.Path(exists=True, path_type=Path),
    help="Transcript JSON file (list of messages)",
)
@click.option(
    "--events",
    "-e",
    default=None,
    type=click.Path(exists=True, path_type=Path),
    help="Structured events JSON file (list of judge events)",
)
@click.option("--metrics", "-m", multiple=True, required=True, help="Metric criteria")
@click.option("--judge-model", default=None, help="LLM model for evaluation")
@click.pass_context
def evaluate(
    ctx: click.Context,
    transcript: Path | None,
    events: Path | None,
    metrics: tuple[str, ...],
    judge_model: str | None,
):
    """Evaluate a transcript or event timeline against metrics (no simulation)."""
    if (transcript is None) == (events is None):
        raise click.UsageError("Provide exactly one of --transcript or --events")
    json_mode = ctx.obj.get("json", False)
    asyncio.run(_evaluate(transcript, events, list(metrics), judge_model, json_mode=json_mode))


async def _evaluate(
    transcript_path: Path | None,
    events_path: Path | None,
    metrics: list[str],
    judge_model: str | None,
    *,
    json_mode: bool = False,
) -> None:
    """Async implementation of evaluate command."""
    if events_path is not None:
        events_data = json.loads(events_path.read_text())
        conversation = [JudgeEvent.model_validate(e) for e in events_data]
    else:
        transcript_data = json.loads(cast(Path, transcript_path).read_text())
        conversation = [Message.model_validate(m) for m in transcript_data]

    svc = _services().eval
    results = await svc.evaluate_transcript(conversation, metrics, judge_model)

    if json_mode:
        click.echo(json.dumps([r.model_dump() for r in results], indent=2))
    else:
        table = Table(title="Evaluation Results")
        table.add_column("Metric")
        table.add_column("Pass/Fail")
        table.add_column("Score")
        table.add_column("Reasoning")

        for r in results:
            color = "green" if r.passed else "red"
            status = "PASS" if r.passed else "FAIL"
            score = f"{r.score:.2f}" if r.score is not None else "-"
            table.add_row(r.metric, f"[{color}]{status}[/{color}]", score, r.reasoning[:80])

        console.print(table)

    if any(not r.passed for r in results):
        raise SystemExit(1)


# ---------------------------------------------------------------------------
# Diagnose command
# ---------------------------------------------------------------------------


@main.command()
@click.option(
    "--agent",
    "-a",
    required=True,
    type=click.Path(exists=True, path_type=Path),
    help="Agent definition file",
)
@click.option(
    "--tests",
    "-t",
    required=True,
    type=click.Path(exists=True, path_type=Path),
    help="Test cases JSON file",
)
@click.option(
    "--results",
    "-r",
    default=None,
    type=click.Path(exists=True, path_type=Path),
    help="Previous results JSON (skip rerun)",
)
@click.option("--test", "test_name", default=None, help="Specific test to diagnose")
@click.option("--all", "run_all", is_flag=True, help="Run all tests first")
@click.option("--max-iterations", default=3, type=int, help="Max fix iterations")
@click.option("--auto-fix", is_flag=True, help="Iterate until fixed or max iterations")
@click.option(
    "--save",
    "-s",
    default=None,
    type=click.Path(path_type=Path),
    help="Save fixed agent to file",
)
@click.pass_context
def diagnose(
    ctx: click.Context,
    agent: Path,
    tests: Path,
    results: Path | None,
    test_name: str | None,
    run_all: bool,
    max_iterations: int,
    auto_fix: bool,
    save: Path | None,
):
    """Diagnose test failures and suggest prompt fixes."""
    json_mode = ctx.obj.get("json", False)
    asyncio.run(
        _diagnose(
            agent,
            tests,
            results,
            test_name,
            run_all,
            max_iterations,
            auto_fix,
            save,
            json_mode=json_mode,
        )
    )


async def _diagnose(
    agent_path: Path,
    tests_path: Path,
    results_path: Path | None,
    test_name: str | None,
    run_all: bool,
    max_iterations: int,
    auto_fix: bool,
    save_path: Path | None,
    *,
    json_mode: bool = False,
) -> None:
    """Async implementation of diagnose command."""
    svc = _services()
    settings = svc.settings.get_settings()

    agent_svc = svc.agents
    exec_svc = svc.test_execution
    diag_svc = svc.diagnosis

    graph = await agent_svc.import_agent(agent_path)
    test_cases = svc.test_cases.load_test_cases(tests_path)

    options = resolve_run_options(None, svc.settings)
    judge_model = choose_model(ModelRole.JUDGE, settings).model

    # Run tests or load previous results
    if results_path:
        results_data = json.loads(results_path.read_text())
        test_results = [TestResult.model_validate(r) for r in results_data]
    else:
        _echo("[bold]Running tests...[/bold]")
        run_result = await exec_svc.run_tests(graph, test_cases, options)
        test_results = run_result.results

    failing = [r for r in test_results if r.status == "fail"]
    if test_name:
        failing = [r for r in failing if r.test_name == test_name]
        if not failing:
            _echo(f"[red]Test '{escape(test_name)}' is not failing; nothing to diagnose.[/red]")
            if json_mode:
                click.echo(json.dumps({"status": "not_failing", "test": test_name}))
            raise SystemExit(1)
    if not failing:
        _echo("[green]All tests passed. Nothing to diagnose.[/green]")
        if json_mode:
            click.echo(json.dumps({"status": "all_passed"}))
        return

    target = failing[0]

    _echo(f"[bold]Diagnosing: {target.test_name}[/bold]")

    failed_metrics = [m for m in target.metric_results if not m.passed]
    test_scenario = ""
    for tc in test_cases:
        if tc.name == target.test_name:
            test_scenario = tc.user_prompt
            break

    target_variables = variable_values(target.dynamic_variables) or variable_values(
        next((tc.dynamic_variables for tc in test_cases if tc.name == target.test_name), None)
    )
    run_variables = [variable_values(r.dynamic_variables) for r in test_results]
    dynamic_variables = (
        DynamicVariableContext.for_call(
            target_variables, [v for v in run_variables if v] or [target_variables]
        )
        if target_variables
        else None
    )

    diagnosis_result = await diag_svc.diagnose_failure(
        graph,
        target.transcript,
        target.nodes_visited,
        failed_metrics,
        test_scenario,
        judge_model,
        dynamic_variables=dynamic_variables,
    )

    output: dict[str, Any] = {"diagnosis": diagnosis_result.model_dump()}

    fixed_graph = None
    if auto_fix:
        cases_by_name = {tc.name: tc for tc in test_cases}
        calls = [_result_call(i, r, cases_by_name) for i, r in enumerate(test_results)]
        target_call = calls[test_results.index(target)]
        targets = [
            EvaluationCall(call=target_call, target_keys=frozenset(failed_keys(failed_metrics)))
        ]
        try:
            check_targets_rejudgeable(targets, None)
        except NotRejudgeableError as e:
            _echo(f"[red]{escape(str(e))}[/red]")
            raise SystemExit(1) from None
        loop_id = str(uuid4())
        eval_calls, evaluation = build_evaluation_set(
            loop_id,
            targets,
            [c for c in calls if c is not target_call],
            settings.diagnosis.max_calls,
        )
        store = MemoryFixStore(graph)
        loop = FixLoop(Replayer(exec_svc, cases_by_name.get), diag_svc, store)
        _echo(
            f"[bold]Checking fixes against {len(eval_calls)} call(s), "
            f"up to {max_iterations} attempt(s)...[/bold]"
        )
        try:
            outcome = await loop.run(
                LoopInput(
                    loop_id=loop_id,
                    base_graph=graph,
                    base_version_id=None,
                    diagnosis=diagnosis_result.diagnosis,
                    suggestion=diagnosis_result.fix,
                    failed_metrics=failed_metrics,
                    calls=eval_calls,
                    evaluation_set=evaluation,
                    params=FixLoopParams(
                        max_iterations=max_iterations,
                        score_tolerance=settings.diagnosis.score_tolerance,
                        max_calls=settings.diagnosis.max_calls,
                        save_on_fixed=True,
                    ),
                    replay=ReplayParams(options=options),
                    judge_model=judge_model,
                    dynamic_variables=dynamic_variables,
                    apply_variables=target_variables,
                )
            )
        except RuntimeError as e:
            _echo(f"[red]{escape(str(e))}[/red]")
            raise SystemExit(1) from None
        for attempt in outcome.results:
            _echo(f"Attempt {attempt.iteration}: {cast(AttemptVerdict, attempt.verdict).value}")
        if outcome.verdict:
            _echo(f"Verdict: {outcome.verdict.value}")
        fixed_graph = store.saved_graph

        output["verdict"] = outcome.verdict.value if outcome.verdict else None
        output["stop_reason"] = outcome.stop_reason.value if outcome.stop_reason else None
        output["evaluation_set"] = outcome.evaluation_set.model_dump(mode="json")
        output["fix_attempts"] = [
            {
                **result.model_dump(mode="json"),
                "calls": [c.model_dump(mode="json") for c in record.outcomes],
            }
            for result, record in zip(outcome.results, outcome.attempts, strict=True)
        ]

        if save_path and fixed_graph is not None:
            await agent_svc.export_agent(fixed_graph, format=graph.source_type, output=save_path)
            output["saved"] = str(save_path)
            _echo(f"[green]Saved fixed agent to {save_path}[/green]")

    if json_mode:
        click.echo(json.dumps(output, indent=2))
    else:
        _print_diagnosis(diagnosis_result, graph)

    if not auto_fix or fixed_graph is None:
        raise SystemExit(1)


def _result_call(
    index: int, result: TestResult, cases_by_name: dict[str, TestCase]
) -> dict[str, Any]:
    case = cases_by_name.get(result.test_name)
    return {
        "id": result.test_id or f"result-{index}",
        "test_name": result.test_name,
        "status": result.status,
        "source_kind": result.source_kind,
        "test_case_id": result.test_name if case else None,
        "transcript_json": [m.model_dump(mode="json") for m in result.transcript],
        "metrics_json": [m.model_dump() for m in result.metric_results],
        "dynamic_variables": result.dynamic_variables or (case.dynamic_variables if case else {}),
        "judge_input": result.judge_input,
        "call_ref": result.call_ref,
    }


def _location_label(location: FaultLocation | PromptChange, graph: AgentGraph) -> str:
    return f"[{(complete_anchor(location.anchor, graph) or location.anchor).label}]"


def _print_diagnosis(result: DiagnosisResult, graph: AgentGraph) -> None:
    """Print a diagnosis: root cause, evidence, fault locations, and fix diffs."""
    diag = result.diagnosis
    console.print(f"\n[bold]Root Cause:[/bold] {escape(diag.root_cause)}")
    if diag.transcript_evidence:
        console.print("[bold]Evidence:[/bold]")
        for evidence in diag.transcript_evidence:
            turn = f"[turn {evidence.turn_index}] " if evidence.turn_index is not None else ""
            console.print(f"  {escape(turn)}{escape(evidence.quote)}")

    if diag.fault_locations:
        console.print("\n[bold]Fault Locations:[/bold]")
        for loc in diag.fault_locations:
            console.print(f"  {escape(_location_label(loc, graph))} {escape(loc.explanation)}")

    if result.fix.changes:
        console.print(f"\n[bold]Suggested Fix ({result.fix.confidence:.0%} confidence):[/bold]")
        for change in result.fix.changes:
            console.print(
                f"\n  {escape(_location_label(change, graph))} {escape(change.rationale)}"
            )
            diff = difflib.unified_diff(
                change.original_text.splitlines(),
                change.proposed_text.splitlines(),
                "original",
                "proposed",
                lineterm="",
            )
            for line in diff:
                style = {"+": "green", "-": "red", "@": "cyan"}.get(line[:1], "dim")
                console.print(f"    {escape(line)}", style=style, highlight=False)


# ---------------------------------------------------------------------------
# Decompose command
# ---------------------------------------------------------------------------


@main.command()
@click.option(
    "--agent",
    "-a",
    required=True,
    type=click.Path(exists=True, path_type=Path),
    help="Agent definition file",
)
@click.option(
    "--output",
    "-o",
    required=True,
    type=click.Path(path_type=Path),
    help="Output directory for sub-agent files",
)
@click.option(
    "--num-agents",
    "-n",
    default=0,
    type=int,
    help="Number of sub-agents (0 = LLM decides)",
)
@click.option("--model", "-m", default=None, help="LLM model override")
@click.pass_context
def decompose(ctx: click.Context, agent: Path, output: Path, num_agents: int, model: str | None):
    """Decompose an agent into sub-agents with orchestrator manifest."""
    json_mode = ctx.obj.get("json", False)
    asyncio.run(
        _decompose(
            agent,
            output,
            num_agents,
            model,
            json_mode=json_mode,
        )
    )


async def _decompose(
    agent_path: Path,
    output_dir: Path,
    num_agents: int,
    model_override: str | None,
    *,
    json_mode: bool = False,
) -> None:
    """Async implementation of decompose command."""
    svc = _services()
    settings = svc.settings.get_settings()

    agent_svc = svc.agents
    decompose_svc = svc.decompose

    graph = await agent_svc.import_agent(agent_path)

    judge_model = choose_model(ModelRole.JUDGE, settings, override=model_override).model

    result = await decompose_svc.decompose(graph, judge_model, num_agents)

    # Write output files
    output_dir.mkdir(parents=True, exist_ok=True)

    for sub_agent_id, sub_graph in result.sub_graphs.items():
        sub_path = output_dir / f"{sub_agent_id}.json"
        sub_path.write_text(sub_graph.model_dump_json(indent=2))

    manifest_path = output_dir / "manifest.json"
    manifest_path.write_text(result.manifest.model_dump_json(indent=2))

    if json_mode:
        click.echo(result.model_dump_json(indent=2))
    else:
        console.print(f"[bold]Decomposed into {result.plan.num_sub_agents} sub-agents[/bold]")
        for entry in result.manifest.sub_agents:
            console.print(f"  {entry.name}: {entry.filename}")
        console.print(f"\n[bold]Manifest:[/bold] {manifest_path}")
        console.print(f"[bold]Rationale:[/bold] {result.plan.rationale}")


# ---------------------------------------------------------------------------
# Chat command
# ---------------------------------------------------------------------------


@main.command()
@click.option(
    "--agent",
    "-a",
    required=True,
    type=click.Path(exists=True, path_type=Path),
    help="Agent definition file",
)
@click.option("--model", default=None, help="LLM model for agent responses")
@click.option("--var", "variables", multiple=True, help="Dynamic variable: name=value")
@click.pass_context
def chat(ctx: click.Context, agent: Path, model: str | None, variables: tuple[str, ...]):
    """Interactive text chat with an agent."""
    json_mode = ctx.obj.get("json", False)
    asyncio.run(_chat(agent, model, variables, json_mode=json_mode))


async def _chat(
    agent_path: Path,
    model: str | None,
    variables: tuple[str, ...],
    *,
    json_mode: bool = False,
) -> None:
    """Async implementation of chat command."""
    svc = _services()
    settings = svc.settings.get_settings()

    agent_svc = svc.agents
    graph = await agent_svc.import_agent(agent_path)

    agent_model = choose_model(
        ModelRole.AGENT, settings, own=graph.default_model, override=model
    ).model
    options = RunOptions(agent_model=agent_model)

    dynamic_vars: dict[str, str] = {}
    for var in variables:
        key, _, value = var.partition("=")
        dynamic_vars[key] = value

    engine = ConversationEngine(graph, agent_model, options, dynamic_vars)

    _echo(f"[bold]Chat with agent[/bold] (model: {agent_model})")
    _echo("[dim]Type 'quit' or 'exit' to end. Ctrl-D also works.[/dim]")
    _echo("")

    try:
        while not engine.end_call_invoked:
            try:
                user_input = input("You: ")
            except EOFError:
                break

            if user_input.strip().lower() in ("quit", "exit"):
                break

            await engine.add_user_message(user_input)
            result = await engine.advance()

            if json_mode:
                pass  # Accumulate; dump transcript at end
            else:
                console.print(f"[bold blue]Agent:[/bold blue] {result.response}")
                if result.transitioned_to:
                    console.print(f"  [dim]→ transitioned to: {result.transitioned_to}[/dim]")
                if result.end_call_invoked:
                    console.print("  [dim]→ call ended[/dim]")

    except KeyboardInterrupt:
        pass

    if json_mode:
        transcript = [m.model_dump() for m in engine.transcript]
        click.echo(json.dumps(transcript, indent=2))
    else:
        _echo(f"\n[dim]Session ended. {len(engine.transcript)} messages exchanged.[/dim]")


# ---------------------------------------------------------------------------
# Claude Code plugin commands
# ---------------------------------------------------------------------------


def _get_plugin_source() -> Path:
    """Get the path to the bundled Claude Code plugin files.

    Uses importlib.resources to find the plugin data bundled in the package.
    Falls back to the source tree if running from a development checkout."""
    # Try the bundled package data path (installed via pip/uv)
    pkg = importlib.resources.files("voicetest") / "claude_plugin"
    pkg_path = Path(str(pkg))
    if pkg_path.is_dir():
        return pkg_path

    # Fall back to source tree (development mode)
    source_path = Path(__file__).resolve().parent.parent / "claude-plugin"
    if source_path.is_dir():
        return source_path

    raise FileNotFoundError("Could not find Claude Code plugin files")


@main.command("init-claude")
def init_claude():
    """Set up Claude Code skills and commands for this project.

    Copies voicetest slash commands and skills into the current project's
    .claude/ directory so Claude Code can discover them automatically."""
    source = _get_plugin_source()
    target = Path.cwd() / ".claude"

    target.mkdir(parents=True, exist_ok=True)

    # Copy commands
    src_commands = source / "commands"
    dst_commands = target / "commands"
    if dst_commands.exists():
        console.print("[yellow]Overwriting existing .claude/commands/[/yellow]")
        shutil.rmtree(dst_commands)
    shutil.copytree(src_commands, dst_commands)
    console.print(f"  Created .claude/commands/ ({len(list(dst_commands.glob('*.md')))} commands)")

    # Copy skills
    src_skills = source / "skills"
    dst_skills = target / "skills"
    if dst_skills.exists():
        console.print("[yellow]Overwriting existing .claude/skills/[/yellow]")
        shutil.rmtree(dst_skills)
    shutil.copytree(src_skills, dst_skills)
    console.print(f"  Created .claude/skills/ ({len(list(dst_skills.rglob('*.md')))} files)")

    console.print()
    console.print("[bold]Claude Code integration ready.[/bold]")
    console.print("  Available commands: /voicetest-run, /voicetest-export,")
    console.print("  /voicetest-convert, /voicetest-info")


@main.command("claude-plugin-path")
def claude_plugin_path():
    """Print path to the bundled Claude Code plugin directory.

    Useful for: claude --plugin-dir $(voicetest claude-plugin-path)"""
    source = _get_plugin_source()
    click.echo(str(source))


if __name__ == "__main__":
    main()
