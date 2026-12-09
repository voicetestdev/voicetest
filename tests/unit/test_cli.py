"""Tests for the CLI."""

import dataclasses
import json
from typing import Any
from typing import cast
from unittest.mock import patch
import zipfile

import click
from click.testing import CliRunner
import pytest
import yaml

from voicetest.cli import LazyExportChoice
from voicetest.cli import main
from voicetest.compose import get_compose_path
from voicetest.importers.transcripts.retell import parse_retell
from voicetest.models.agent import GlobalMetric
from voicetest.models.agent import MetricsConfig
from voicetest.models.anchor import Anchor
from voicetest.models.anchor import AnchorKind
from voicetest.models.diagnosis import Diagnosis
from voicetest.models.diagnosis import DiagnosisResult
from voicetest.models.diagnosis import EvidenceQuote
from voicetest.models.diagnosis import FailureGroup
from voicetest.models.diagnosis import FaultLocation
from voicetest.models.diagnosis import FixSuggestion
from voicetest.models.diagnosis import PromptChange
from voicetest.models.results import MetricResult
from voicetest.models.results import TestResult
from voicetest.models.test_case import TestCase
from voicetest.services import AgentService
from voicetest.services import DiscoveryService
from voicetest.services import RunService
from voicetest.services.testing.execution import TestExecutionService


@pytest.fixture
def cli_runner():
    """Create a CLI test runner."""
    return CliRunner()


@pytest.fixture
def temp_agent_file(tmp_path, sample_retell_config):
    """Create a temporary agent definition file."""
    agent_path = tmp_path / "agent.json"
    agent_path.write_text(json.dumps(sample_retell_config))
    return agent_path


@pytest.fixture
def temp_tests_file(tmp_path, sample_test_cases):
    """Create a temporary tests file."""
    tests_path = tmp_path / "tests.json"
    tests_path.write_text(json.dumps(sample_test_cases))
    return tests_path


class TestCLIVersion:
    """Tests for CLI version command."""

    def test_version(self, cli_runner):
        result = cli_runner.invoke(main, ["--version"])

        assert result.exit_code == 0
        assert "0.1.0" in result.output


class TestCLIImporters:
    """Tests for the importers command."""

    def test_importers_lists_available(self, cli_runner):
        result = cli_runner.invoke(main, ["importers"])

        assert result.exit_code == 0
        assert "retell" in result.output.lower()
        assert "custom" in result.output.lower()


class TestCLIExport:
    """Tests for the export command."""

    def test_export_mermaid(self, cli_runner, temp_agent_file, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(
            main, ["export", "--agent", str(temp_agent_file), "--format", "mermaid"]
        )

        assert result.exit_code == 0
        # Default output file: {agent_name}_mermaid.md
        output_file = tmp_path / "agent_mermaid.md"
        assert output_file.exists()
        assert "flowchart" in output_file.read_text().lower()

    def test_export_livekit(self, cli_runner, temp_agent_file, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(
            main, ["export", "--agent", str(temp_agent_file), "--format", "livekit"]
        )

        assert result.exit_code == 0
        # Default output file: {agent_name}_livekit.py
        output_file = tmp_path / "agent_livekit.py"
        assert output_file.exists()
        assert "class Agent_greeting" in output_file.read_text()

    def test_export_to_file(self, cli_runner, temp_agent_file, tmp_path):
        output_path = tmp_path / "output.md"

        result = cli_runner.invoke(
            main,
            [
                "export",
                "--agent",
                str(temp_agent_file),
                "--format",
                "mermaid",
                "--output",
                str(output_path),
            ],
        )

        assert result.exit_code == 0
        assert output_path.exists()
        assert "flowchart" in output_path.read_text().lower()


class TestCLIRun:
    """Tests for the run command."""

    def test_run_help(self, cli_runner):
        result = cli_runner.invoke(main, ["run", "--help"])

        assert result.exit_code == 0
        assert "--agent" in result.output
        assert "--tests" in result.output

    def test_run_missing_agent(self, cli_runner, temp_tests_file):
        result = cli_runner.invoke(
            main, ["run", "--agent", "/nonexistent/agent.json", "--tests", str(temp_tests_file)]
        )

        assert result.exit_code != 0

    def test_run_missing_tests(self, cli_runner, temp_agent_file):
        result = cli_runner.invoke(
            main, ["run", "--agent", str(temp_agent_file), "--tests", "/nonexistent/tests.json"]
        )

        assert result.exit_code != 0


class TestCLIRunSaveOption:
    """Tests for the --save-run option on the run command."""

    def test_run_help_shows_save_run(self, cli_runner):
        result = cli_runner.invoke(main, ["run", "--help"])

        assert result.exit_code == 0
        assert "--save-run" in result.output

    def test_run_help_shows_agent_id(self, cli_runner):
        result = cli_runner.invoke(main, ["run", "--help"])

        assert result.exit_code == 0
        assert "--agent-id" in result.output

    def test_save_run_requires_agent_id(self, cli_runner, temp_agent_file, temp_tests_file):
        result = cli_runner.invoke(
            main,
            [
                "run",
                "--agent",
                str(temp_agent_file),
                "--tests",
                str(temp_tests_file),
                "--all",
                "--save-run",
            ],
        )

        assert result.exit_code != 0
        assert "--agent-id" in result.output


class TestCLIRunWithAgentId:
    """Tests for `run --agent-id`, which ties a file-based run to a stored agent."""

    @pytest.fixture
    def single_test_file(self, tmp_path):
        tests_path = tmp_path / "single_test.json"
        tests_path.write_text(
            json.dumps([{"name": "Asks for help", "user_prompt": "Ask for help."}])
        )
        return tests_path

    @pytest.fixture
    def run_test_calls(self):
        calls = []

        async def fake_run_test(self, graph, test_case, options=None, **kwargs):
            calls.append({"options": options, **kwargs})
            return TestResult(test_name=test_case.name, status="pass")

        with patch.object(TestExecutionService, "run_test", fake_run_test):
            yield calls

    def test_save_run_links_test_and_applies_global_metrics(
        self,
        cli_runner,
        tmp_path,
        monkeypatch,
        sample_retell_config,
        temp_agent_file,
        single_test_file,
        container,
        app_services,
        run_test_calls,
    ):
        monkeypatch.chdir(tmp_path)
        agent_id = _create_agent_for_cli(container, sample_retell_config)
        global_metrics = [GlobalMetric(name="Tone", criteria="Agent was polite")]
        app_services.agents.update_metrics_config(
            agent_id, MetricsConfig(global_metrics=global_metrics)
        )
        stored = app_services.test_cases.create_test(
            agent_id, TestCase(name="Asks for help", user_prompt="Ask for help.")
        )

        result = cli_runner.invoke(
            main,
            [
                "run",
                "--agent",
                str(temp_agent_file),
                "--tests",
                str(single_test_file),
                "--all",
                "--save-run",
                "--agent-id",
                agent_id,
            ],
            obj={"services": app_services},
        )

        assert result.exit_code == 0, result.output
        assert run_test_calls[0]["metrics_config"].global_metrics == global_metrics
        run = app_services.runs.list_runs(agent_id)[0]
        saved = app_services.runs.get_run(run["id"])["results"][0]
        assert saved["test_case_id"] == stored["id"]
        assert run["purpose"] == "test"
        assert (
            run["agent_version_id"] == app_services.agents.get_agent(agent_id)["current_version_id"]
        )

    def test_save_run_without_matching_version_records_none(
        self,
        cli_runner,
        tmp_path,
        monkeypatch,
        sample_retell_config,
        temp_agent_file,
        single_test_file,
        container,
        app_services,
        run_test_calls,
    ):
        monkeypatch.chdir(tmp_path)
        agent_id = _create_agent_for_cli(container, sample_retell_config)
        edited = json.loads(json.dumps(sample_retell_config))
        edited["nodes"][0]["instruction"]["text"] = "Edited in the file only."
        temp_agent_file.write_text(json.dumps(edited))

        result = cli_runner.invoke(
            main,
            [
                "run",
                "--agent",
                str(temp_agent_file),
                "--tests",
                str(single_test_file),
                "--all",
                "--save-run",
                "--agent-id",
                agent_id,
            ],
            obj={"services": app_services},
        )

        assert result.exit_code == 0, result.output
        assert app_services.runs.list_runs(agent_id)[0]["agent_version_id"] is None

    def test_no_cache_flag_reaches_run_options(
        self, cli_runner, tmp_path, monkeypatch, temp_agent_file, single_test_file, run_test_calls
    ):
        monkeypatch.chdir(tmp_path)

        result = cli_runner.invoke(
            main,
            [
                "run",
                "--agent",
                str(temp_agent_file),
                "--tests",
                str(single_test_file),
                "--all",
                "--no-cache",
            ],
        )

        assert result.exit_code == 0, result.output
        assert run_test_calls[0]["options"].no_cache is True

    def test_repeat_runs_each_test_and_prints_stability(
        self, cli_runner, tmp_path, monkeypatch, temp_agent_file, single_test_file, run_test_calls
    ):
        monkeypatch.chdir(tmp_path)

        result = cli_runner.invoke(
            main,
            [
                "run",
                "--agent",
                str(temp_agent_file),
                "--tests",
                str(single_test_file),
                "--all",
                "--repeat",
                "3",
            ],
        )

        assert result.exit_code == 0, result.output
        assert len(run_test_calls) == 3
        assert {c["options"].no_cache for c in run_test_calls} == {True}
        assert "Stability" in result.output
        assert "3/3" in result.output

    def test_repeat_json_includes_stability(
        self, cli_runner, tmp_path, monkeypatch, temp_agent_file, single_test_file, run_test_calls
    ):
        monkeypatch.chdir(tmp_path)

        result = cli_runner.invoke(
            main,
            [
                "--json",
                "run",
                "--agent",
                str(temp_agent_file),
                "--tests",
                str(single_test_file),
                "--all",
                "--repeat",
                "2",
            ],
        )

        assert result.exit_code == 0, result.output
        data = json.loads(result.output[result.output.index("{") :])
        assert len(data["results"]) == 2
        [stability] = data["stability"]
        assert (stability["name"], stability["runs"], stability["verdict"]) == (
            "Asks for help",
            2,
            "stable_pass",
        )

    def test_save_run_records_repeat_index(
        self,
        cli_runner,
        tmp_path,
        monkeypatch,
        sample_retell_config,
        temp_agent_file,
        single_test_file,
        container,
        app_services,
        run_test_calls,
    ):
        monkeypatch.chdir(tmp_path)
        agent_id = _create_agent_for_cli(container, sample_retell_config)
        app_services.test_cases.create_test(
            agent_id, TestCase(name="Asks for help", user_prompt="Ask for help.")
        )

        result = cli_runner.invoke(
            main,
            [
                "run",
                "--agent",
                str(temp_agent_file),
                "--tests",
                str(single_test_file),
                "--all",
                "--repeat",
                "2",
                "--save-run",
                "--agent-id",
                agent_id,
            ],
            obj={"services": app_services},
        )

        assert result.exit_code == 0, result.output
        run = app_services.runs.list_runs(agent_id)[0]
        saved = app_services.runs.get_run(run["id"])["results"]
        assert sorted(r["repeat_index"] for r in saved) == [1, 2]


class TestCLIMain:
    """Tests for main entry point."""

    def test_main_help_shows_commands(self, cli_runner):
        result = cli_runner.invoke(main, ["--help"])

        assert result.exit_code == 0
        # Should show available commands
        assert "run" in result.output
        assert "export" in result.output
        assert "importers" in result.output


class TestCLIServe:
    """Tests for the serve command."""

    def test_serve_help(self, cli_runner):
        result = cli_runner.invoke(main, ["serve", "--help"])

        assert result.exit_code == 0
        assert "--agent" in result.output
        assert "--host" in result.output
        assert "--port" in result.output

    def test_serve_agent_flag_accepts_path(self, cli_runner, temp_agent_file):
        result = cli_runner.invoke(main, ["serve", "--help"])

        assert result.exit_code == 0
        # Multiple flag should be documented
        assert "-a" in result.output

    def test_serve_agent_nonexistent_file_fails(self, cli_runner):
        result = cli_runner.invoke(main, ["serve", "--agent", "/nonexistent/agent.json"])

        assert result.exit_code != 0

    def test_serve_does_not_open_db_in_cli_process(self, cli_runner):
        """`voicetest serve` must not build services (open the DB) in the CLI process.

        Regression: when the CLI eagerly built services in the `main()` group
        callback, the CLI process acquired a DuckDB write lock; then uvicorn's
        spawned worker tried to open the same DB in its lifespan and crashed
        with `Conflicting lock is held in /usr/local/bin/python3.12 (PID N)`.
        The fix made `_services()` lazy — this test pins that behavior.
        """
        with (
            patch("voicetest.cli.build_app_services") as build_services,
            patch("voicetest.cli._start_server") as start_server,
        ):
            result = cli_runner.invoke(main, ["serve"])

        assert result.exit_code == 0, result.output
        start_server.assert_called_once()
        build_services.assert_not_called()


class TestCLIUp:
    """Tests for the up command."""

    def test_up_help(self, cli_runner):
        result = cli_runner.invoke(main, ["up", "--help"])

        assert result.exit_code == 0
        assert "--host" in result.output
        assert "--port" in result.output
        assert "--detach" in result.output
        assert "--verbose" in result.output

    def test_up_shown_in_main_help(self, cli_runner):
        result = cli_runner.invoke(main, ["--help"])

        assert result.exit_code == 0
        assert "up" in result.output
        assert "down" in result.output

    def test_up_fails_without_docker(self, cli_runner, monkeypatch):
        monkeypatch.setattr(
            "voicetest.cli.subprocess.run",
            lambda *a, **kw: type("Result", (), {"returncode": 1, "stdout": b"", "stderr": b""})(),
        )

        result = cli_runner.invoke(main, ["up", "--detach"])

        assert result.exit_code != 0
        assert "docker compose" in result.output.lower()

    def test_up_detach_starts_infra_only(self, cli_runner, monkeypatch):
        calls = []

        def mock_run(cmd, **kwargs):
            calls.append(cmd)
            return type("Result", (), {"returncode": 0, "stdout": b"", "stderr": b""})()

        monkeypatch.setattr("voicetest.cli.subprocess.run", mock_run)

        result = cli_runner.invoke(main, ["up", "--detach"])

        assert result.exit_code == 0
        assert "Infrastructure started" in result.output
        assert len(calls) == 2
        assert calls[0] == ["docker", "compose", "version"]
        assert "up" in calls[1]
        assert "-d" in calls[1]


class TestCLIDown:
    """Tests for the down command."""

    def test_down_help(self, cli_runner):
        result = cli_runner.invoke(main, ["down", "--help"])

        assert result.exit_code == 0
        assert "Stop infrastructure" in result.output

    def test_down_fails_without_docker(self, cli_runner, monkeypatch):
        monkeypatch.setattr(
            "voicetest.cli.subprocess.run",
            lambda *a, **kw: type("Result", (), {"returncode": 1, "stdout": b"", "stderr": b""})(),
        )

        result = cli_runner.invoke(main, ["down"])

        assert result.exit_code != 0
        assert "docker compose" in result.output.lower()

    def test_down_calls_docker_compose_down(self, cli_runner, monkeypatch):
        calls = []

        def mock_run(cmd, **kwargs):
            calls.append(cmd)
            return type("Result", (), {"returncode": 0, "stdout": b"", "stderr": b""})()

        monkeypatch.setattr("voicetest.cli.subprocess.run", mock_run)

        result = cli_runner.invoke(main, ["down"])

        assert result.exit_code == 0
        assert "stopped" in result.output.lower()
        assert len(calls) == 2
        assert calls[0] == ["docker", "compose", "version"]
        assert "down" in calls[1]


class TestSyncGuards:
    """Verify CLI stays in sync with service registries."""

    def test_export_choices_match_registry(self, container, app_services):
        """CLI export format choices must include every registered format."""

        registry_formats = {
            f["id"] for f in container.resolve(DiscoveryService).list_export_formats()
        }
        assert len(registry_formats) > 0, "Expected at least one export format in registry"

        choice = LazyExportChoice()
        # LazyExportChoice reads the registry through Click context — push one.
        with click.Context(main, obj={"services": app_services}):
            for fmt in registry_formats:
                assert choice.convert(fmt, None, None) == fmt

    def test_exporters_command_lists_all_formats(self, cli_runner, container):
        """The exporters command must list every registered export format."""

        result = cli_runner.invoke(main, ["exporters"])
        assert result.exit_code == 0

        for fmt in container.resolve(DiscoveryService).list_export_formats():
            assert fmt["id"] in result.output, f"Missing format '{fmt['id']}' in exporters output"

    def test_main_help_shows_exporters(self, cli_runner):
        """The --help output must include the exporters command."""

        result = cli_runner.invoke(main, ["--help"])
        assert result.exit_code == 0
        assert "exporters" in result.output


class TestCompose:
    """Tests for the compose module."""

    def test_get_compose_path_returns_valid_path(self):
        with get_compose_path() as path:
            assert path.exists()
            assert path.name == "docker-compose.yml"

    def test_compose_file_has_expected_services(self):
        with get_compose_path() as path:
            content = yaml.safe_load(path.read_text())

        assert "services" in content
        assert "livekit" in content["services"]
        assert "whisper" in content["services"]
        assert "kokoro" in content["services"]

    def test_compose_file_does_not_include_backend(self):
        with get_compose_path() as path:
            content = yaml.safe_load(path.read_text())

        assert "backend" not in content["services"]
        assert "frontend" not in content["services"]


class TestCLIJsonOutput:
    """Tests for --json flag output."""

    def test_json_flag_in_help(self, cli_runner):
        result = cli_runner.invoke(main, ["--help"])

        assert result.exit_code == 0
        assert "--json" in result.output

    def test_importers_json(self, cli_runner):
        result = cli_runner.invoke(main, ["--json", "importers"])

        assert result.exit_code == 0
        data = json.loads(result.output)
        assert isinstance(data, list)
        assert len(data) > 0
        for item in data:
            assert "source_type" in item
            assert "description" in item
            assert "file_patterns" in item

    def test_importers_json_matches_registry(self, cli_runner, container):
        """JSON output must contain the same data as the registry."""

        result = cli_runner.invoke(main, ["--json", "importers"])
        data = json.loads(result.output)

        registry = container.resolve(DiscoveryService).list_importers()
        expected = [dataclasses.asdict(imp) for imp in registry]
        assert data == expected

    def test_exporters_json(self, cli_runner):
        result = cli_runner.invoke(main, ["--json", "exporters"])

        assert result.exit_code == 0
        data = json.loads(result.output)
        assert isinstance(data, list)
        assert len(data) > 0
        for item in data:
            assert "id" in item
            assert "name" in item
            assert "description" in item
            assert "ext" in item

    def test_exporters_json_matches_registry(self, cli_runner, container):
        """JSON output must contain the same data as the registry."""

        result = cli_runner.invoke(main, ["--json", "exporters"])
        data = json.loads(result.output)

        expected = container.resolve(DiscoveryService).list_export_formats()
        assert data == expected

    def test_export_json_to_stdout(self, cli_runner, temp_agent_file, tmp_path, monkeypatch):
        """--json export without -o writes content to stdout (no file created)."""

        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(
            main,
            ["--json", "export", "-a", str(temp_agent_file), "-f", "mermaid"],
        )

        assert result.exit_code == 0
        assert "flowchart" in result.output.lower()
        generated_files = list(tmp_path.glob("*_mermaid*"))
        assert len(generated_files) == 0

    def test_export_json_with_output_file(self, cli_runner, temp_agent_file, tmp_path):
        """--json export with -o writes file and outputs JSON metadata."""

        output_path = tmp_path / "out.md"
        result = cli_runner.invoke(
            main,
            [
                "--json",
                "export",
                "-a",
                str(temp_agent_file),
                "-f",
                "mermaid",
                "-o",
                str(output_path),
            ],
        )

        assert result.exit_code == 0
        assert output_path.exists()
        # stdout should contain JSON with file path
        data = json.loads(result.output)
        assert "file" in data
        assert data["file"] == str(output_path)


class TestCLIExitCodes:
    """Tests for CLI exit codes."""

    def test_run_no_tests_selected_exits_zero(self, cli_runner, temp_agent_file, temp_tests_file):
        """run without --all or --test exits 0 (warning, not error)."""

        result = cli_runner.invoke(
            main,
            ["run", "-a", str(temp_agent_file), "-t", str(temp_tests_file)],
        )

        assert result.exit_code == 0


class TestCLIAgent:
    """Tests for the agent subgroup commands."""

    def test_agent_help(self, cli_runner):
        result = cli_runner.invoke(main, ["agent", "--help"])

        assert result.exit_code == 0
        assert "list" in result.output
        assert "get" in result.output
        assert "create" in result.output
        assert "update" in result.output
        assert "delete" in result.output
        assert "graph" in result.output

    def test_agent_list_help(self, cli_runner):
        result = cli_runner.invoke(main, ["agent", "list", "--help"])

        assert result.exit_code == 0

    def test_agent_get_help(self, cli_runner):
        result = cli_runner.invoke(main, ["agent", "get", "--help"])

        assert result.exit_code == 0
        assert "AGENT_ID" in result.output

    def test_agent_create_help(self, cli_runner):
        result = cli_runner.invoke(main, ["agent", "create", "--help"])

        assert result.exit_code == 0
        assert "--agent" in result.output or "-a" in result.output

    def test_agent_update_help(self, cli_runner):
        result = cli_runner.invoke(main, ["agent", "update", "--help"])

        assert result.exit_code == 0
        assert "AGENT_ID" in result.output
        assert "--name" in result.output
        assert "--model" in result.output

    def test_agent_delete_help(self, cli_runner):
        result = cli_runner.invoke(main, ["agent", "delete", "--help"])

        assert result.exit_code == 0
        assert "AGENT_ID" in result.output
        assert "--yes" in result.output

    def test_agent_graph_help(self, cli_runner):
        result = cli_runner.invoke(main, ["agent", "graph", "--help"])

        assert result.exit_code == 0
        assert "AGENT_ID" in result.output

    def test_agent_shown_in_main_help(self, cli_runner):
        result = cli_runner.invoke(main, ["--help"])

        assert result.exit_code == 0
        assert "agent" in result.output


class TestCLIAgentVersions:
    @pytest.fixture
    def agent_id(self, tmp_path, monkeypatch, sample_retell_config, container):
        monkeypatch.chdir(tmp_path)
        return _create_agent_for_cli(container, sample_retell_config)

    def _invoke(self, cli_runner, app_services, *args):
        result = cli_runner.invoke(main, ["--json", *args], obj={"services": app_services})
        assert result.exit_code == 0, result.output
        return json.loads(result.stdout)

    def test_update_model_creates_cli_version(self, cli_runner, app_services, agent_id):
        self._invoke(cli_runner, app_services, "agent", "update", agent_id, "--model", "x/y")

        versions = self._invoke(cli_runner, app_services, "agent", "versions", agent_id)
        assert [(v["origin"], v["created_by"]) for v in versions] == [
            ("edit", "cli"),
            ("import", "api"),
        ]
        _agent, graph = app_services.agents.load_graph(agent_id)
        assert graph.default_model == "x/y"

    def test_version_diff_and_revert(self, cli_runner, app_services, agent_id):
        self._invoke(cli_runner, app_services, "agent", "update", agent_id, "--model", "x/y")
        new, old = self._invoke(cli_runner, app_services, "agent", "versions", agent_id)

        shown = self._invoke(cli_runner, app_services, "agent", "version", old["id"])
        changes = self._invoke(
            cli_runner, app_services, "agent", "diff", agent_id, old["id"], new["id"]
        )
        reverted = self._invoke(cli_runner, app_services, "agent", "revert", old["id"])

        assert shown["graph"]["default_model"] is None
        assert changes == []
        assert reverted["origin"] == "revert"
        assert reverted["content_hash"] == old["content_hash"]

    def test_versions_text_output(self, cli_runner, app_services, agent_id):
        result = cli_runner.invoke(
            main, ["agent", "versions", agent_id], obj={"services": app_services}
        )

        assert result.exit_code == 0, result.output
        assert "(current)" in result.output

    def test_revert_unknown_version_fails(self, cli_runner, app_services, agent_id):
        result = cli_runner.invoke(
            main, ["agent", "revert", "missing"], obj={"services": app_services}
        )

        assert result.exit_code == 1
        assert "Version not found" in result.output


class TestCLITest:
    """Tests for the test subgroup commands."""

    def test_test_help(self, cli_runner):
        result = cli_runner.invoke(main, ["test", "--help"])

        assert result.exit_code == 0
        assert "list" in result.output
        assert "get" in result.output
        assert "create" in result.output
        assert "update" in result.output
        assert "delete" in result.output
        assert "link" in result.output
        assert "unlink" in result.output
        assert "export" in result.output

    def test_test_list_help(self, cli_runner):
        result = cli_runner.invoke(main, ["test", "list", "--help"])

        assert result.exit_code == 0
        assert "AGENT_ID" in result.output

    def test_test_get_help(self, cli_runner):
        result = cli_runner.invoke(main, ["test", "get", "--help"])

        assert result.exit_code == 0
        assert "TEST_ID" in result.output

    def test_test_create_help(self, cli_runner):
        result = cli_runner.invoke(main, ["test", "create", "--help"])

        assert result.exit_code == 0
        assert "AGENT_ID" in result.output
        assert "-f" in result.output

    def test_test_update_help(self, cli_runner):
        result = cli_runner.invoke(main, ["test", "update", "--help"])

        assert result.exit_code == 0
        assert "TEST_ID" in result.output
        assert "-f" in result.output

    def test_test_delete_help(self, cli_runner):
        result = cli_runner.invoke(main, ["test", "delete", "--help"])

        assert result.exit_code == 0
        assert "TEST_ID" in result.output
        assert "--yes" in result.output

    def test_test_link_help(self, cli_runner):
        result = cli_runner.invoke(main, ["test", "link", "--help"])

        assert result.exit_code == 0
        assert "AGENT_ID" in result.output
        assert "PATH" in result.output

    def test_test_unlink_help(self, cli_runner):
        result = cli_runner.invoke(main, ["test", "unlink", "--help"])

        assert result.exit_code == 0
        assert "AGENT_ID" in result.output
        assert "PATH" in result.output

    def test_test_export_help(self, cli_runner):
        result = cli_runner.invoke(main, ["test", "export", "--help"])

        assert result.exit_code == 0
        assert "AGENT_ID" in result.output
        assert "--ids" in result.output

    def test_test_shown_in_main_help(self, cli_runner):
        result = cli_runner.invoke(main, ["--help"])

        assert result.exit_code == 0
        assert "test" in result.output


class TestCLIRuns:
    """Tests for the runs subgroup commands."""

    def test_runs_help(self, cli_runner):
        result = cli_runner.invoke(main, ["runs", "--help"])

        assert result.exit_code == 0
        assert "list" in result.output
        assert "get" in result.output
        assert "delete" in result.output

    def test_runs_list_help(self, cli_runner):
        result = cli_runner.invoke(main, ["runs", "list", "--help"])

        assert result.exit_code == 0
        assert "AGENT_ID" in result.output
        assert "--limit" in result.output

    def test_runs_get_help(self, cli_runner):
        result = cli_runner.invoke(main, ["runs", "get", "--help"])

        assert result.exit_code == 0
        assert "RUN_ID" in result.output

    def test_runs_delete_help(self, cli_runner):
        result = cli_runner.invoke(main, ["runs", "delete", "--help"])

        assert result.exit_code == 0
        assert "RUN_ID" in result.output
        assert "--yes" in result.output

    def test_runs_shown_in_main_help(self, cli_runner):
        result = cli_runner.invoke(main, ["--help"])

        assert result.exit_code == 0
        assert "runs" in result.output


class TestCLISnippet:
    """Tests for the snippet subgroup commands."""

    def test_snippet_help(self, cli_runner):
        result = cli_runner.invoke(main, ["snippet", "--help"])

        assert result.exit_code == 0
        assert "list" in result.output
        assert "set" in result.output
        assert "delete" in result.output
        assert "analyze" in result.output
        assert "apply" in result.output

    def test_snippet_list_help(self, cli_runner):
        result = cli_runner.invoke(main, ["snippet", "list", "--help"])

        assert result.exit_code == 0
        assert "--agent-id" in result.output
        assert "--agent" in result.output or "-a" in result.output

    def test_snippet_set_help(self, cli_runner):
        result = cli_runner.invoke(main, ["snippet", "set", "--help"])

        assert result.exit_code == 0
        assert "NAME" in result.output
        assert "TEXT" in result.output

    def test_snippet_delete_help(self, cli_runner):
        result = cli_runner.invoke(main, ["snippet", "delete", "--help"])

        assert result.exit_code == 0
        assert "NAME" in result.output
        assert "--yes" in result.output

    def test_snippet_analyze_help(self, cli_runner):
        result = cli_runner.invoke(main, ["snippet", "analyze", "--help"])

        assert result.exit_code == 0
        assert "--threshold" in result.output
        assert "--min-length" in result.output

    def test_snippet_apply_help(self, cli_runner):
        result = cli_runner.invoke(main, ["snippet", "apply", "--help"])

        assert result.exit_code == 0
        assert "--snippets" in result.output

    def test_snippet_analyze_file_mode(self, cli_runner, temp_agent_file):
        """snippet analyze with --agent PATH loads from file."""

        result = cli_runner.invoke(
            main,
            ["--json", "snippet", "analyze", "--agent", str(temp_agent_file)],
        )

        assert result.exit_code == 0
        data = json.loads(result.output)
        assert "exact" in data
        assert "fuzzy" in data

    def test_snippet_list_file_mode(self, cli_runner, temp_agent_file):
        """snippet list with --agent PATH loads from file."""

        result = cli_runner.invoke(
            main,
            ["--json", "snippet", "list", "--agent", str(temp_agent_file)],
        )

        assert result.exit_code == 0
        data = json.loads(result.output)
        assert isinstance(data, dict)

    def test_snippet_shown_in_main_help(self, cli_runner):
        result = cli_runner.invoke(main, ["--help"])

        assert result.exit_code == 0
        assert "snippet" in result.output


class TestCLISettings:
    """Tests for the settings command."""

    def test_settings_help(self, cli_runner):
        result = cli_runner.invoke(main, ["settings", "--help"])

        assert result.exit_code == 0
        assert "--set" in result.output
        assert "--defaults" in result.output

    def test_settings_json(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(main, ["--json", "settings"])

        assert result.exit_code == 0
        data = json.loads(result.output)
        assert "models" in data
        assert "run" in data

    def test_settings_defaults(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(main, ["--json", "settings", "--defaults"])

        assert result.exit_code == 0
        data = json.loads(result.output)
        assert "models" in data
        assert "run" in data

    def test_settings_shown_in_main_help(self, cli_runner):
        result = cli_runner.invoke(main, ["--help"])

        assert result.exit_code == 0
        assert "settings" in result.output


class TestCLIPlatforms:
    """Tests for the platforms command."""

    def test_platforms_help(self, cli_runner):
        result = cli_runner.invoke(main, ["platforms", "--help"])

        assert result.exit_code == 0

    def test_platforms_json(self, cli_runner):
        result = cli_runner.invoke(main, ["--json", "platforms"])

        assert result.exit_code == 0
        data = json.loads(result.output)
        assert isinstance(data, list)

    def test_platforms_shown_in_main_help(self, cli_runner):
        result = cli_runner.invoke(main, ["--help"])

        assert result.exit_code == 0
        assert "platforms" in result.output


class TestCLIPlatform:
    """Tests for the platform subgroup commands."""

    def test_platform_help(self, cli_runner):
        result = cli_runner.invoke(main, ["platform", "--help"])

        assert result.exit_code == 0
        assert "configure" in result.output
        assert "list-agents" in result.output

    def test_platform_configure_help(self, cli_runner):
        result = cli_runner.invoke(main, ["platform", "configure", "--help"])

        assert result.exit_code == 0
        assert "NAME" in result.output
        assert "--api-key" in result.output

    def test_platform_list_agents_help(self, cli_runner):
        result = cli_runner.invoke(main, ["platform", "list-agents", "--help"])

        assert result.exit_code == 0
        assert "NAME" in result.output

    def test_platform_import_help(self, cli_runner):
        result = cli_runner.invoke(main, ["platform", "import", "--help"])

        assert result.exit_code == 0
        assert "NAME" in result.output
        assert "AGENT_ID" in result.output

    def test_platform_push_help(self, cli_runner):
        result = cli_runner.invoke(main, ["platform", "push", "--help"])

        assert result.exit_code == 0
        assert "--agent" in result.output or "-a" in result.output

    def test_platform_shown_in_main_help(self, cli_runner):
        result = cli_runner.invoke(main, ["--help"])

        assert result.exit_code == 0
        assert "platform" in result.output


class TestCLIEvaluate:
    """Tests for the evaluate command."""

    def test_evaluate_help(self, cli_runner):
        result = cli_runner.invoke(main, ["evaluate", "--help"])

        assert result.exit_code == 0
        assert "--transcript" in result.output or "-t" in result.output
        assert "--metrics" in result.output or "-m" in result.output
        assert "--judge-model" in result.output

    def test_evaluate_missing_transcript(self, cli_runner):
        result = cli_runner.invoke(
            main,
            ["evaluate", "--transcript", "/nonexistent/transcript.json", "-m", "polite"],
        )

        assert result.exit_code != 0

    def test_evaluate_help_lists_events(self, cli_runner):
        result = cli_runner.invoke(main, ["evaluate", "--help"])

        assert "--events" in result.output

    def test_evaluate_rejects_transcript_and_events_together(self, cli_runner, fixtures_dir):
        events = fixtures_dir / "events" / "keypad_billing.json"

        result = cli_runner.invoke(
            main, ["evaluate", "--transcript", str(events), "--events", str(events), "-m", "m"]
        )

        assert result.exit_code != 0
        assert "exactly one of --transcript or --events" in result.output

    def test_evaluate_requires_transcript_or_events(self, cli_runner):
        result = cli_runner.invoke(main, ["evaluate", "-m", "m"])

        assert result.exit_code != 0
        assert "exactly one of --transcript or --events" in result.output

    def test_evaluate_rejects_unknown_event_kind(self, cli_runner, tmp_path):
        events = tmp_path / "events.json"
        events.write_text('[{"kind": "other", "content": "hi"}]')

        result = cli_runner.invoke(main, ["evaluate", "--events", str(events), "-m", "m"])

        assert result.exit_code != 0

    def test_evaluate_shown_in_main_help(self, cli_runner):
        result = cli_runner.invoke(main, ["--help"])

        assert result.exit_code == 0
        assert "evaluate" in result.output


class TestCLISmokeTest:
    def _run(self, cli_runner, *args, result=None):
        calls = []

        async def fake_run_test(self, graph, test_case, options, on_error=None):
            calls.append((graph, test_case, options))
            return result or TestResult(test_name=test_case.name, status="pass")

        with patch.object(TestExecutionService, "run_test", fake_run_test):
            outcome = cli_runner.invoke(main, ["smoke-test", *args])
        return outcome, calls

    def test_model_flag_overrides_the_demo_agent_and_test_models(self, cli_runner):
        outcome, calls = self._run(cli_runner, "--model", "ollama_chat/qwen2.5:3b")

        assert outcome.exit_code == 0
        ((graph, _test_case, options),) = calls
        assert graph.default_model
        assert (options.agent_model, options.simulator_model, options.judge_model) == (
            "ollama_chat/qwen2.5:3b",
            "ollama_chat/qwen2.5:3b",
            "ollama_chat/qwen2.5:3b",
        )

    def test_error_status_shows_the_error(self, cli_runner):
        failed = TestResult(
            test_name="Schedule appointment",
            status="error",
            error_message="AuthenticationError: missing OPENAI_API_KEY",
        )

        outcome, _calls = self._run(cli_runner, result=failed)

        assert outcome.exit_code == 1
        assert "missing OPENAI_API_KEY" in outcome.output


class TestCLIDiagnose:
    """Tests for the diagnose command."""

    def test_diagnose_help(self, cli_runner):
        result = cli_runner.invoke(main, ["diagnose", "--help"])

        assert result.exit_code == 0
        assert "--agent" in result.output or "-a" in result.output
        assert "--tests" in result.output or "-t" in result.output
        assert "--auto-fix" in result.output
        assert "--max-iterations" in result.output
        assert "--save" in result.output

    def test_diagnose_missing_agent(self, cli_runner, temp_tests_file):
        result = cli_runner.invoke(
            main,
            ["diagnose", "-a", "/nonexistent/agent.json", "-t", str(temp_tests_file)],
        )

        assert result.exit_code != 0

    def test_diagnose_prints_fault_locations_and_diff(
        self, cli_runner, tmp_path, temp_agent_file, temp_tests_file
    ):
        results_path = tmp_path / "results.json"
        results_path.write_text(
            json.dumps(
                [
                    TestResult(
                        test_name="Verifies identity",
                        status="fail",
                        metric_results=[
                            MetricResult(metric="Verified DOB", passed=False, reasoning="No")
                        ],
                    ).model_dump(mode="json")
                ]
            )
        )
        diagnosis = DiagnosisResult(
            diagnosis=Diagnosis(
                fault_locations=[
                    FaultLocation(
                        anchor=Anchor(
                            kind=AnchorKind.EDGE_CONDITION,
                            node_id="greeting",
                            target_node_id="billing",
                        ),
                        relevant_text="check the time",
                        explanation="Skips verification",
                    )
                ],
                root_cause="Verification was bypassed",
                transcript_evidence=[
                    EvidenceQuote(quote="[greeting] USER: when is my appointment?")
                ],
            ),
            fix=FixSuggestion(
                changes=[
                    PromptChange(
                        anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="appointments"),
                        original_text="Help with appointments.",
                        proposed_text="Verify identity first.",
                        rationale="Require verification",
                    )
                ],
                summary="Add verification",
                confidence=0.9,
            ),
        )

        with patch(
            "voicetest.services.diagnosis.DiagnosisService.diagnose_failure",
            return_value=diagnosis,
        ):
            result = cli_runner.invoke(
                main,
                [
                    "diagnose",
                    "-a",
                    str(temp_agent_file),
                    "-t",
                    str(temp_tests_file),
                    "-r",
                    str(results_path),
                ],
            )

        assert "[edge edge-1] Skips verification" in result.output
        assert "[greeting] USER" in result.output
        assert "[node appointments] Require verification" in result.output
        assert "-Help with appointments." in result.output
        assert "+Verify identity first." in result.output

    def test_diagnose_named_test_not_failing_exits_with_error(
        self, cli_runner, tmp_path, temp_agent_file, temp_tests_file
    ):
        results_path = tmp_path / "results.json"
        results_path.write_text(
            json.dumps(
                [
                    TestResult(test_name="Customer billing inquiry", status="fail").model_dump(
                        mode="json"
                    ),
                    TestResult(test_name="Technical support request", status="pass").model_dump(
                        mode="json"
                    ),
                ]
            )
        )

        with patch(
            "voicetest.services.diagnosis.DiagnosisService.diagnose_failure"
        ) as mock_diagnose:
            result = cli_runner.invoke(
                main,
                [
                    "diagnose",
                    "-a",
                    str(temp_agent_file),
                    "-t",
                    str(temp_tests_file),
                    "-r",
                    str(results_path),
                    "--test",
                    "Technical support request",
                ],
            )

        assert result.exit_code == 1
        assert "not failing" in result.output
        mock_diagnose.assert_not_called()

    def test_auto_fix_compares_every_metric_of_the_result(
        self, cli_runner, tmp_path, temp_agent_file, temp_tests_file
    ):
        original = [
            MetricResult(
                metric="Resolves billing", passed=False, reasoning="r", score=0.3, threshold=0.7
            ),
            MetricResult(
                metric="Stays polite", passed=True, reasoning="r", score=0.95, threshold=0.7
            ),
        ]
        rerun = [
            MetricResult(
                metric="Resolves billing", passed=True, reasoning="r", score=0.9, threshold=0.7
            ),
            MetricResult(
                metric="Stays polite", passed=False, reasoning="r", score=0.5, threshold=0.7
            ),
        ]
        results_path = tmp_path / "results.json"
        results_path.write_text(
            json.dumps(
                [
                    TestResult(
                        test_name="Customer billing inquiry",
                        status="fail",
                        metric_results=original,
                    ).model_dump(mode="json")
                ]
            )
        )
        diagnosis = DiagnosisResult(
            diagnosis=Diagnosis(fault_locations=[], root_cause="No refund guidance"),
            fix=FixSuggestion(
                changes=[
                    PromptChange(
                        anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="greeting"),
                        original_text="Greet the customer warmly.",
                        proposed_text="Greet the customer warmly and offer refunds.",
                        rationale="r",
                    )
                ],
                summary="s",
                confidence=0.5,
            ),
        )
        save_path = tmp_path / "fixed.json"

        with (
            patch(
                "voicetest.services.diagnosis.DiagnosisService.diagnose_failure",
                return_value=diagnosis,
            ),
            patch(
                "voicetest.services.diagnosis.DiagnosisService.revise_fix",
                return_value=diagnosis.fix,
            ),
            patch.object(
                TestExecutionService,
                "run_test",
                side_effect=[
                    TestResult(
                        test_name="Customer billing inquiry",
                        status="fail",
                        metric_results=original,
                    ),
                    TestResult(
                        test_name="Customer billing inquiry", status="fail", metric_results=rerun
                    ),
                ],
            ),
        ):
            result = cli_runner.invoke(
                main,
                [
                    "--json",
                    "diagnose",
                    "-a",
                    str(temp_agent_file),
                    "-t",
                    str(temp_tests_file),
                    "-r",
                    str(results_path),
                    "--auto-fix",
                    "--max-iterations",
                    "1",
                    "--save",
                    str(save_path),
                ],
            )

        assert result.exit_code == 1
        output = json.loads(result.output[result.output.index("{") :])
        (attempt,) = output["fix_attempts"]
        assert output["verdict"] == "regressed"
        assert attempt["test_passed"] is False
        assert attempt["verdict"] == "regressed"
        assert {o["metric"]: o["outcome"] for o in attempt["outcomes"]} == {
            "Resolves billing": "improved",
            "Stays polite": "regressed",
        }
        assert len(attempt["changes_applied"]) == 1
        assert not save_path.exists()

    def test_auto_fix_stops_when_the_revised_fix_still_changes_nothing(
        self, cli_runner, tmp_path, temp_agent_file, temp_tests_file
    ):
        failing = [
            MetricResult(
                metric="Resolves billing", passed=False, reasoning="r", score=0.3, threshold=0.7
            )
        ]
        results_path = tmp_path / "results.json"
        results_path.write_text(
            json.dumps(
                [
                    TestResult(
                        test_name="Customer billing inquiry",
                        status="fail",
                        metric_results=failing,
                    ).model_dump(mode="json")
                ]
            )
        )
        no_op = FixSuggestion(
            changes=[
                PromptChange(
                    anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="greeting"),
                    original_text="Greet the customer warmly.",
                    proposed_text="Greet the customer warmly.",
                    rationale="r",
                )
            ],
            summary="s",
            confidence=0.5,
        )
        diagnosis = DiagnosisResult(
            diagnosis=Diagnosis(fault_locations=[], root_cause="No refund guidance"),
            fix=no_op,
        )

        with (
            patch(
                "voicetest.services.diagnosis.DiagnosisService.diagnose_failure",
                return_value=diagnosis,
            ),
            patch(
                "voicetest.services.diagnosis.DiagnosisService.revise_fix",
                return_value=no_op,
            ),
            patch.object(
                TestExecutionService,
                "run_test",
                return_value=TestResult(
                    test_name="Customer billing inquiry", status="fail", metric_results=failing
                ),
            ),
        ):
            result = cli_runner.invoke(
                main,
                [
                    "--json",
                    "diagnose",
                    "-a",
                    str(temp_agent_file),
                    "-t",
                    str(temp_tests_file),
                    "-r",
                    str(results_path),
                    "--auto-fix",
                    "--max-iterations",
                    "1",
                ],
            )

        assert result.exit_code == 1
        output = json.loads(result.output[result.output.index("{") :])
        assert output["stop_reason"] == "duplicate_candidate"
        assert output["verdict"] is None
        assert output["fix_attempts"] == []

    def test_diagnose_shown_in_main_help(self, cli_runner):
        result = cli_runner.invoke(main, ["--help"])

        assert result.exit_code == 0
        assert "diagnose" in result.output


class TestCLIChat:
    """Tests for the chat command."""

    def test_chat_help(self, cli_runner):
        result = cli_runner.invoke(main, ["chat", "--help"])

        assert result.exit_code == 0
        assert "--agent" in result.output or "-a" in result.output
        assert "--model" in result.output
        assert "--var" in result.output

    def test_chat_missing_agent(self, cli_runner):
        result = cli_runner.invoke(
            main,
            ["chat", "-a", "/nonexistent/agent.json"],
        )

        assert result.exit_code != 0

    def test_chat_shown_in_main_help(self, cli_runner):
        result = cli_runner.invoke(main, ["--help"])

        assert result.exit_code == 0
        assert "chat" in result.output


class TestCLIDecompose:
    """Tests for the decompose command."""

    def test_decompose_help(self, cli_runner):
        result = cli_runner.invoke(main, ["decompose", "--help"])

        assert result.exit_code == 0
        assert "--agent" in result.output or "-a" in result.output
        assert "--output" in result.output or "-o" in result.output
        assert "--num-agents" in result.output or "-n" in result.output
        assert "--model" in result.output or "-m" in result.output

    def test_decompose_missing_agent(self, cli_runner, tmp_path):
        result = cli_runner.invoke(
            main,
            ["decompose", "-a", "/nonexistent/agent.json", "-o", str(tmp_path / "out")],
        )

        assert result.exit_code != 0

    def test_decompose_shown_in_main_help(self, cli_runner):
        result = cli_runner.invoke(main, ["--help"])

        assert result.exit_code == 0
        assert "decompose" in result.output


def _create_agent_for_cli(container, sample_retell_config) -> str:
    """Create an agent via the service and return its id (CLI-test helper)."""
    agent = container.resolve(AgentService).create_agent(
        name="CLI Test Agent", config=sample_retell_config
    )
    return agent["id"]


class TestCLIImportCall:
    """Tests for the import-call CLI command."""

    def test_imports_single_call(
        self, cli_runner, tmp_path, monkeypatch, sample_retell_config, retell_call, container
    ):
        monkeypatch.chdir(tmp_path)
        agent_id = _create_agent_for_cli(container, sample_retell_config)

        transcript_path = tmp_path / "call.json"
        transcript_path.write_text(json.dumps(retell_call()))

        result = cli_runner.invoke(
            main,
            ["import-call", "--agent", agent_id, "--transcript", str(transcript_path)],
        )

        assert result.exit_code == 0, result.output
        assert "Imported 1 conversation" in result.output

    def test_imports_array_of_calls(
        self, cli_runner, tmp_path, monkeypatch, sample_retell_config, retell_call, container
    ):
        monkeypatch.chdir(tmp_path)
        agent_id = _create_agent_for_cli(container, sample_retell_config)

        transcript_path = tmp_path / "calls.json"
        transcript_path.write_text(json.dumps([retell_call("call_a"), retell_call("call_b")]))

        result = cli_runner.invoke(
            main,
            ["import-call", "--agent", agent_id, "--transcript", str(transcript_path)],
        )

        assert result.exit_code == 0, result.output
        assert "Imported 2 conversation" in result.output

    def test_json_mode_outputs_run_record(
        self, cli_runner, tmp_path, monkeypatch, sample_retell_config, retell_call, container
    ):
        monkeypatch.chdir(tmp_path)
        agent_id = _create_agent_for_cli(container, sample_retell_config)

        transcript_path = tmp_path / "call.json"
        transcript_path.write_text(json.dumps(retell_call()))

        result = cli_runner.invoke(
            main,
            [
                "--json",
                "import-call",
                "--agent",
                agent_id,
                "--transcript",
                str(transcript_path),
            ],
        )

        assert result.exit_code == 0, result.output
        run = json.loads(result.output)
        assert run["agent_id"] == agent_id
        assert len(run["results"]) == 1
        assert run["results"][0]["status"] == "imported"

    def test_metrics_file_judges_calls(
        self,
        cli_runner,
        tmp_path,
        monkeypatch,
        sample_retell_config,
        retell_fixtures_dir,
        container,
    ):
        monkeypatch.chdir(tmp_path)
        agent_id = _create_agent_for_cli(container, sample_retell_config)
        calls = retell_fixtures_dir / "calls"

        result = cli_runner.invoke(
            main,
            [
                "--json",
                "import-call",
                "--agent",
                agent_id,
                "--transcript",
                str(calls / "call_flow_judged.json"),
                "--metrics",
                str(calls / "call_flow_judged_metrics.json"),
            ],
        )

        assert result.exit_code == 0, result.output
        imported = json.loads(result.output)["results"][0]
        assert imported["status"] == "fail"
        assert {m["kind"] for m in imported["metrics_json"]} == {"external"}


class TestCLIResultsSetMetrics:
    def test_sets_metrics_on_result(
        self, cli_runner, tmp_path, monkeypatch, sample_retell_config, retell_call, container
    ):
        monkeypatch.chdir(tmp_path)
        agent_id = _create_agent_for_cli(container, sample_retell_config)
        run = container.resolve(RunService).import_calls(agent_id, parse_retell(retell_call()))
        result_id = run["results"][0]["id"]
        metrics_path = tmp_path / "metrics.json"
        metrics_path.write_text(json.dumps([{"metric": "Greets the caller", "passed": True}]))

        result = cli_runner.invoke(
            main,
            ["--json", "results", "set-metrics", result_id, "--metrics", str(metrics_path)],
        )

        assert result.exit_code == 0, result.output
        assert json.loads(result.output)["status"] == "pass"

    def test_invalid_metrics_exit_nonzero(
        self, cli_runner, tmp_path, monkeypatch, sample_retell_config, retell_call, container
    ):
        monkeypatch.chdir(tmp_path)
        agent_id = _create_agent_for_cli(container, sample_retell_config)
        run = container.resolve(RunService).import_calls(agent_id, parse_retell(retell_call()))
        metrics_path = tmp_path / "metrics.json"
        metrics_path.write_text(json.dumps([{"metric": "no verdict"}]))

        result = cli_runner.invoke(
            main,
            ["results", "set-metrics", run["results"][0]["id"], "--metrics", str(metrics_path)],
        )

        assert result.exit_code == 1

    def test_unknown_agent_fails(self, cli_runner, tmp_path, monkeypatch, retell_call):
        monkeypatch.chdir(tmp_path)

        transcript_path = tmp_path / "call.json"
        transcript_path.write_text(json.dumps(retell_call()))

        result = cli_runner.invoke(
            main,
            ["import-call", "--agent", "nonexistent", "--transcript", str(transcript_path)],
        )

        assert result.exit_code != 0
        assert "Agent not found" in result.output

    def test_invalid_transcript_fails(
        self, cli_runner, tmp_path, monkeypatch, sample_retell_config, container
    ):
        monkeypatch.chdir(tmp_path)
        agent_id = _create_agent_for_cli(container, sample_retell_config)

        transcript_path = tmp_path / "garbage.json"
        transcript_path.write_text("not json at all")

        result = cli_runner.invoke(
            main,
            ["import-call", "--agent", agent_id, "--transcript", str(transcript_path)],
        )

        assert result.exit_code != 0
        assert "Failed to parse transcript" in result.output

    def test_payload_with_no_calls_fails(
        self, cli_runner, tmp_path, monkeypatch, sample_retell_config, container
    ):
        monkeypatch.chdir(tmp_path)
        agent_id = _create_agent_for_cli(container, sample_retell_config)

        transcript_path = tmp_path / "empty.json"
        transcript_path.write_text(json.dumps({"unrelated": "payload"}))

        result = cli_runner.invoke(
            main,
            ["import-call", "--agent", agent_id, "--transcript", str(transcript_path)],
        )

        assert result.exit_code != 0
        # The Retell adapter raises before we reach the no-conversations check,
        # because an unrecognized payload is "no Retell call objects".
        assert "Failed to parse transcript" in result.output


class TestCLIReplay:
    """Tests for the replay CLI command."""

    def test_unknown_source_run_fails(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = cli_runner.invoke(main, ["replay", "nonexistent-run"])

        assert result.exit_code != 0
        assert "Source run not found" in result.output

    def test_replay_drives_runner_against_graph(
        self,
        cli_runner,
        tmp_path,
        monkeypatch,
        sample_retell_config,
        retell_call,
        stub_conversation_runner,
        container,
    ):
        """End-to-end CLI: import a call to seed a source run, then replay it.
        The stub_conversation_runner fixture replaces the real runner."""

        monkeypatch.chdir(tmp_path)
        agent_id = _create_agent_for_cli(container, sample_retell_config)

        source_results = parse_retell(retell_call("src"))
        source_run = container.resolve(RunService).import_calls(agent_id, source_results)

        result = cli_runner.invoke(main, ["replay", source_run["id"]])

        assert result.exit_code == 0, result.output
        assert "Replayed 1 conversation" in result.output


class TestCLIFindings:
    @pytest.fixture
    def agent_id(self, tmp_path, monkeypatch, sample_retell_config, container):
        monkeypatch.chdir(tmp_path)
        return _create_agent_for_cli(container, sample_retell_config)

    @pytest.fixture
    async def finding_ids(self, agent_id, app_services):
        diagnosis = DiagnosisResult(
            diagnosis=Diagnosis(
                fault_locations=[
                    FaultLocation(
                        anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="greeting"),
                        relevant_text="Greet",
                        explanation="why",
                    )
                ],
                root_cause="Refunds are refused",
                transcript_evidence=[EvidenceQuote(turn_index=1, quote="No refunds.")],
            ),
            fix=FixSuggestion(changes=[], summary="s", confidence=0.5),
        )
        ids = []
        with patch(
            "voicetest.services.diagnosis.DiagnosisService.diagnose_failure",
            return_value=diagnosis,
        ):
            for _ in range(2):
                outcome = await app_services.findings.diagnose(
                    agent_id,
                    transcript=[
                        {"role": "user", "content": "Refund please"},
                        {"role": "assistant", "content": "No refunds."},
                    ],
                    metric_results=[
                        MetricResult(metric="Offers refund", passed=False, reasoning="no")
                    ],
                )
                ids.append(outcome.finding["id"])
        return ids

    def _invoke(self, cli_runner, app_services, *args):
        result = cli_runner.invoke(main, ["--json", *args], obj={"services": app_services})
        assert result.exit_code == 0, result.output
        return json.loads(result.stdout)

    def test_list_by_id_and_name_with_filters(
        self, cli_runner, app_services, agent_id, finding_ids
    ):
        by_id = self._invoke(cli_runner, app_services, "findings", "list", agent_id)
        by_name = self._invoke(cli_runner, app_services, "findings", "list", "CLI Test Agent")
        filtered = self._invoke(
            cli_runner, app_services, "findings", "list", agent_id, "--status", "wont_fix"
        )

        assert sorted(f["id"] for f in by_id) == sorted(finding_ids)
        assert by_name == by_id
        assert filtered == []

    def test_show(self, cli_runner, app_services, finding_ids):
        shown = self._invoke(cli_runner, app_services, "findings", "show", finding_ids[0])

        assert shown["root_cause"] == "Refunds are refused"
        assert shown["evidence"][0]["quotes"] == [{"turn_index": 1, "quote": "No refunds."}]

    def test_text_output(self, cli_runner, app_services, agent_id, finding_ids):
        listed = cli_runner.invoke(
            main, ["findings", "list", agent_id], obj={"services": app_services}
        )
        shown = cli_runner.invoke(
            main, ["findings", "show", finding_ids[0]], obj={"services": app_services}
        )

        assert listed.exit_code == 0, listed.output
        assert "greeting" in listed.output
        assert shown.exit_code == 0, shown.output
        assert "No refunds." in shown.output

    def test_set_status_on_several(self, cli_runner, app_services, finding_ids):
        updated = self._invoke(
            cli_runner, app_services, "findings", "set-status", "wont_fix", *finding_ids
        )

        assert [f["status"] for f in updated] == ["wont_fix", "wont_fix"]

    def test_set_status_unknown_finding_fails(self, cli_runner, app_services, finding_ids):
        result = cli_runner.invoke(
            main,
            ["findings", "set-status", "wont_fix", finding_ids[0], "missing"],
            obj={"services": app_services},
        )

        assert result.exit_code == 1
        assert "missing" in result.output

    def test_unknown_agent_fails(self, cli_runner, app_services, agent_id):
        result = cli_runner.invoke(
            main, ["findings", "list", "nobody"], obj={"services": app_services}
        )

        assert result.exit_code == 1
        assert "Agent not found" in result.output


class TestCLIRunDiagnoseAndGuidelines:
    @pytest.fixture
    def agent_id(self, tmp_path, monkeypatch, sample_retell_config, container):
        monkeypatch.chdir(tmp_path)
        return _create_agent_for_cli(container, sample_retell_config)

    @pytest.fixture
    def run_id(self, agent_id, app_services):
        results = [
            TestResult(
                test_name=name,
                status="fail",
                source_kind="imported",
                transcript=cast(Any, [{"role": "assistant", "content": "No refunds."}]),
                metric_results=[MetricResult(metric="Offers refund", passed=False, reasoning="no")],
                nodes_visited=["greeting"],
            )
            for name in ("a", "b")
        ]
        return app_services.runs.import_calls(agent_id, results)["id"]

    def _invoke(self, cli_runner, app_services, *args):
        result = cli_runner.invoke(main, ["--json", *args], obj={"services": app_services})
        assert result.exit_code == 0, result.output
        return json.loads(result.stdout)

    def _diagnose(self, cli_runner, app_services, run_id, *args):
        diagnosis = Diagnosis(
            fault_locations=[
                FaultLocation(
                    anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="greeting"),
                    relevant_text="",
                    explanation="why",
                )
            ],
            root_cause="Refunds are refused",
        )
        with (
            patch("voicetest.services.diagnosis.DiagnosisService.diagnose", return_value=diagnosis),
            patch(
                "voicetest.services.diagnosis.DiagnosisService.group_failures",
                return_value=[FailureGroup(failures=[0, 1], root_cause="Refunds are refused")],
            ),
        ):
            return self._invoke(cli_runner, app_services, "runs", "diagnose", run_id, *args)

    def test_runs_diagnose_merges_failures(self, cli_runner, app_services, run_id):
        outcome = self._diagnose(cli_runner, app_services, run_id)

        (merge,) = outcome["merges"]
        assert merge["created"] is True
        assert len(merge["result_ids"]) == 2
        assert len(outcome["findings"][0]["evidence"]) == 2

    def test_runs_diagnose_respects_max_calls(self, cli_runner, app_services, run_id):
        outcome = self._diagnose(cli_runner, app_services, run_id, "--max-calls", "1")

        assert len(outcome["diagnosed_result_ids"]) == 1
        assert len(outcome["skipped_result_ids"]) == 1

    def test_closing_proposes_then_list_accept_and_retire(
        self, cli_runner, app_services, agent_id, run_id
    ):
        finding_id = self._diagnose(cli_runner, app_services, run_id)["merges"][0]["finding_id"]
        self._invoke(
            cli_runner, app_services, "findings", "set-status", "false_positive", finding_id
        )

        (proposed,) = self._invoke(cli_runner, app_services, "guidelines", "list", agent_id)
        accepted = self._invoke(cli_runner, app_services, "guidelines", "accept", proposed["id"])
        active = self._invoke(
            cli_runner, app_services, "guidelines", "list", agent_id, "--status", "active"
        )
        retired = self._invoke(cli_runner, app_services, "guidelines", "retire", proposed["id"])
        text = cli_runner.invoke(
            main, ["guidelines", "list", "CLI Test Agent"], obj={"services": app_services}
        )

        assert proposed["kind"] == "judge_caution"
        assert accepted[0]["status"] == "active"
        assert [g["id"] for g in active] == [proposed["id"]]
        assert retired[0]["status"] == "retired"
        assert text.exit_code == 0, text.output
        assert "retired" in text.output

    def test_accepting_twice_fails(self, cli_runner, app_services, agent_id, run_id):
        finding_id = self._diagnose(cli_runner, app_services, run_id)["merges"][0]["finding_id"]
        self._invoke(
            cli_runner, app_services, "findings", "set-status", "false_positive", finding_id
        )
        (proposed,) = self._invoke(cli_runner, app_services, "guidelines", "list", agent_id)
        self._invoke(cli_runner, app_services, "guidelines", "accept", proposed["id"])

        result = cli_runner.invoke(
            main, ["guidelines", "accept", proposed["id"]], obj={"services": app_services}
        )

        assert result.exit_code == 1
        assert "Cannot accept" in result.output

    def test_skill_export_writes_an_agent_skills_zip(
        self, cli_runner, app_services, agent_id, tmp_path
    ):
        target = tmp_path / "skill.zip"

        written = self._invoke(
            cli_runner, app_services, "agent", "skill", "export", agent_id, "-o", str(target)
        )
        default = cli_runner.invoke(
            main, ["agent", "skill", "export", "CLI Test Agent"], obj={"services": app_services}
        )

        assert written == {"name": "improve-cli-test-agent", "path": str(target)}
        names = zipfile.ZipFile(target).namelist()
        assert "improve-cli-test-agent/SKILL.md" in names
        assert default.exit_code == 0, default.output
        assert (tmp_path / "improve-cli-test-agent.zip").exists()
