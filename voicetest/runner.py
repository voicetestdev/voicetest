"""Shared test runner logic for CLI and TUI."""

from collections.abc import AsyncIterator
from datetime import datetime
import json
from pathlib import Path
from typing import cast
import uuid

from voicetest.models.agent import AgentGraph
from voicetest.models.agent import MetricsConfig
from voicetest.models.results import TestResult
from voicetest.models.results import TestRun
from voicetest.models.test_case import RunOptions
from voicetest.models.test_case import TestCase
from voicetest.services import AppServices
from voicetest.util.concurrency import run_bounded
from voicetest.util.retry import OnErrorCallback


async def load_agent(
    services: AppServices,
    agent_path: Path,
    source: str | None = None,
) -> AgentGraph:
    """Load an agent from a definition file."""
    return await services.agents.import_agent(agent_path, source=source)


def load_test_cases(tests_path: Path) -> list[TestCase]:
    """Load test cases from a JSON file."""
    data = json.loads(tests_path.read_text())
    return [TestCase.model_validate(tc) for tc in data]


async def run_all_tests(
    services: AppServices,
    graph: AgentGraph,
    test_cases: list[TestCase],
    options: RunOptions | None = None,
    mock_mode: bool = False,
) -> TestRun:
    """Run all test cases and return aggregated results."""
    return await services.test_execution.run_tests(graph, test_cases, options, _mock_mode=mock_mode)


async def run_tests_streaming(
    services: AppServices,
    graph: AgentGraph,
    test_cases: list[TestCase],
    options: RunOptions | None = None,
    mock_mode: bool = False,
    on_error: OnErrorCallback | None = None,
    metrics_config: MetricsConfig | None = None,
) -> AsyncIterator[TestResult]:
    """Run tests and yield results in test order."""

    repeat = options.repeat if options else 1
    repeats = range(1, repeat + 1) if repeat > 1 else [None]
    items = [(repeat_index, test_case) for repeat_index in repeats for test_case in test_cases]

    async def run_one(item: tuple[int | None, TestCase]) -> TestResult:
        repeat_index, test_case = item
        result = await services.test_execution.run_test(
            graph,
            test_case,
            options,
            metrics_config=metrics_config,
            _mock_mode=mock_mode,
            on_error=on_error,
        )
        return result.model_copy(update={"repeat_index": repeat_index})

    concurrency = options.concurrency if options else 1
    async for _, result in run_bounded(items, run_one, concurrency, ordered=True):
        yield result


class TestRunContext:
    """Context for a test run, shared between CLI and TUI."""

    def __init__(
        self,
        services: AppServices,
        agent_path: Path,
        tests_path: Path,
        source: str | None = None,
        options: RunOptions | None = None,
        mock_mode: bool = False,
        metrics_config: MetricsConfig | None = None,
    ):
        self.services = services
        self.agent_path = agent_path
        self.tests_path = tests_path
        self.source = source
        self.options = options or RunOptions()
        self.mock_mode = mock_mode
        self.metrics_config = metrics_config

        self.graph: AgentGraph | None = None
        self.test_cases: list[TestCase] = []
        self.results: list[TestResult] = []

    async def load(self) -> None:
        """Load agent and test cases."""
        self.graph = await load_agent(self.services, self.agent_path, self.source)
        self.test_cases = load_test_cases(self.tests_path)

    def filter_tests(self, test_names: list[str]) -> None:
        """Filter test cases to only include those with matching names."""
        self.test_cases = [tc for tc in self.test_cases if tc.name in test_names]

    async def run_all(self, on_error: OnErrorCallback | None = None) -> TestRun:
        """Run all tests at once."""
        if not self.graph:
            await self.load()

        run_id = str(uuid.uuid4())
        started_at = datetime.now()
        results: list[TestResult] = []

        async for result in self.run_streaming(on_error=on_error):
            results.append(result)

        return TestRun(
            run_id=run_id,
            started_at=started_at,
            completed_at=datetime.now(),
            results=results,
        )

    async def run_streaming(
        self, on_error: OnErrorCallback | None = None
    ) -> AsyncIterator[TestResult]:
        """Run tests with streaming results."""
        if not self.graph:
            await self.load()
        async for result in run_tests_streaming(
            self.services,
            cast(AgentGraph, self.graph),
            self.test_cases,
            self.options,
            self.mock_mode,
            on_error=on_error,
            metrics_config=self.metrics_config,
        ):
            self.results.append(result)
            yield result

    @property
    def total_tests(self) -> int:
        """Total number of tests."""
        return len(self.test_cases)

    @property
    def completed_tests(self) -> int:
        """Number of completed tests."""
        return len(self.results)

    @property
    def passed_count(self) -> int:
        """Number of passed tests."""
        return sum(1 for r in self.results if r.status == "pass")

    @property
    def failed_count(self) -> int:
        """Number of failed tests."""
        return sum(1 for r in self.results if r.status == "fail")
