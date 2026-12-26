"""Tests for voicetest REST API."""

import json
from types import SimpleNamespace
from typing import Any
from typing import cast
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from voicetest.importers.retell import RetellImporter
from voicetest.models.agent import AgentGraph
from voicetest.models.results import MetricResult
from voicetest.services.runs import RunService
from voicetest.services.testing.cases import TestCaseService
from voicetest.services.versions import AgentVersionService
from voicetest.storage.models import Call
from voicetest.storage.repositories import CallRepository
from voicetest.web.calls import CallManager
from voicetest.web.rest import StartCallRequest
from voicetest.web.rest import app
from voicetest.web.rest import start_call


_CALL_GRAPH = AgentGraph.model_validate(
    {
        "source_type": "custom",
        "entry_node_id": "main",
        "nodes": {
            "main": {
                "id": "main",
                "state_prompt": "Help the caller.",
                "node_type": "conversation",
                "transitions": [],
            }
        },
    }
)


@pytest.fixture
def client():
    """Create a test client."""
    return TestClient(app)


class TestStartCallDeferredSave:
    """The simulated-call save callback resolves services fresh at save time.

    A simulated call ends minutes after the request that started it, so the save
    must not reuse the request's Session (Postgres registers Session as transient
    precisely so sessions are never shared or reused across requests)."""

    class _Container:
        def __init__(self):
            self.counts = {}
            self._instances = {}

        def register(self, cls, instance):
            self._instances[cls] = instance

        def resolve(self, cls):
            self.counts[cls] = self.counts.get(cls, 0) + 1
            return self._instances[cls]

    def _http_request(self, container):
        state = SimpleNamespace(container=container)
        return SimpleNamespace(app=SimpleNamespace(state=state))

    @pytest.mark.asyncio
    async def test_save_run_resolves_services_at_call_time(self):
        version_service = MagicMock()
        version_service.load.return_value = (MagicMock(), MagicMock(), {"id": "v1"})

        test_case = MagicMock(user_prompt="## Goal\ndrive the call")
        test_service = MagicMock()
        test_service.get_test.return_value = {"id": "t1"}
        test_service.to_model.return_value = test_case

        call_repo = MagicMock()
        call_repo.get.return_value = {"id": "call-1"}
        run_service = MagicMock()
        run_service.save_call_as_run = AsyncMock(return_value="run-9")

        captured = {}

        async def fake_start(*args, **kwargs):
            captured["on_caller_done"] = kwargs["on_caller_done"]
            return {"call_id": "call-1", "room_name": "r", "livekit_url": "u", "token": None}

        call_manager = MagicMock()
        call_manager.start_call = fake_start

        container = self._Container()
        container.register(AgentVersionService, version_service)
        container.register(TestCaseService, test_service)
        container.register(CallRepository, call_repo)
        container.register(CallManager, call_manager)
        container.register(RunService, run_service)

        http_request = self._http_request(container)
        request = StartCallRequest(test_id="t1")

        await start_call("agent1", cast(Any, http_request), request)

        assert container.counts.get(RunService, 0) == 0

        run_id = await captured["on_caller_done"]("call-1")

        assert run_id == "run-9"
        assert container.counts[RunService] == 1
        run_service.save_call_as_run.assert_awaited_once_with({"id": "call-1"}, test_case=test_case)


class TestGetCallEndpoint:
    def test_returns_status_and_transcript(self, db_client, make_agent, resolved):
        agent = make_agent(graph=_CALL_GRAPH)
        calls = resolved(CallRepository)
        call = calls.create(agent["id"], room_name="room-1")
        calls.update_transcript(call["id"], [{"role": "user", "content": "Hi"}])

        response = db_client.get(f"/api/calls/{call['id']}")

        assert response.status_code == 200
        body = response.json()
        assert body["transcript"] == [{"role": "user", "content": "Hi"}]
        assert body["started_at"] == call["started_at"]

    def test_missing_stored_transcript_returns_an_empty_one(self, db_client, make_agent, resolved):
        agent = make_agent(graph=_CALL_GRAPH)
        calls = resolved(CallRepository)
        call = calls.create(agent["id"], room_name="room-1")
        record = calls.session.get(Call, call["id"])
        assert record is not None
        record.transcript_json = None
        calls.session.commit()

        response = db_client.get(f"/api/calls/{call['id']}")

        assert response.status_code == 200
        assert response.json()["transcript"] == []


class TestHealthEndpoint:
    """Tests for health check endpoint."""

    def test_health_returns_ok(self, client):
        response = client.get("/api/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}


class TestImportersEndpoint:
    """Tests for importers endpoint."""

    def test_list_importers(self, client):
        response = client.get("/api/importers")
        assert response.status_code == 200

        importers = response.json()
        assert isinstance(importers, list)
        assert len(importers) >= 2  # retell and custom

        source_types = [imp["source_type"] for imp in importers]
        assert "retell" in source_types
        assert "custom" in source_types

    def test_importer_has_required_fields(self, client):
        response = client.get("/api/importers")
        importers = response.json()

        for imp in importers:
            assert "source_type" in imp
            assert "description" in imp
            assert "file_patterns" in imp


class TestExportersEndpoint:
    """Tests for exporters endpoint."""

    def test_list_exporters(self, client):
        response = client.get("/api/exporters")
        assert response.status_code == 200

        exporters = response.json()
        assert isinstance(exporters, list)
        assert len(exporters) >= 4

        format_ids = [exp["id"] for exp in exporters]
        assert "mermaid" in format_ids
        assert "livekit" in format_ids
        assert "retell-llm" in format_ids
        assert "retell-cf" in format_ids

    def test_exporter_has_required_fields(self, client):
        response = client.get("/api/exporters")
        exporters = response.json()

        for exp in exporters:
            assert "id" in exp
            assert "name" in exp
            assert "description" in exp
            assert "ext" in exp
            assert exp["ext"] != "undefined"


class TestImportEndpoint:
    """Tests for agent import endpoint."""

    def test_import_retell_config(self, client, sample_retell_config):
        response = client.post("/api/agents/import", json={"config": sample_retell_config})
        assert response.status_code == 200

        graph = response.json()
        assert graph["source_type"] == "retell"
        assert graph["entry_node_id"] == "greeting"
        assert len(graph["nodes"]) == 4

    def test_import_with_explicit_source(self, client, sample_retell_config):
        response = client.post(
            "/api/agents/import", json={"config": sample_retell_config, "source": "retell"}
        )
        assert response.status_code == 200
        assert response.json()["source_type"] == "retell"

    def test_import_unknown_source_returns_400(self, client):
        response = client.post("/api/agents/import", json={"config": {}, "source": "nonexistent"})
        assert response.status_code == 400

    def test_import_undetectable_config_returns_400(self, client):
        response = client.post("/api/agents/import", json={"config": {"random": "data"}})
        assert response.status_code == 400


class TestExportEndpoint:
    """Tests for agent export endpoint."""

    def test_export_mermaid(self, client, sample_retell_config):
        import_response = client.post("/api/agents/import", json={"config": sample_retell_config})
        graph = import_response.json()

        response = client.post("/api/agents/export", json={"graph": graph, "format": "mermaid"})
        assert response.status_code == 200

        result = response.json()
        assert result["format"] == "mermaid"
        assert "flowchart" in result["content"].lower()
        assert "greeting" in result["content"]

    def test_export_livekit(self, client, sample_retell_config):
        import_response = client.post("/api/agents/import", json={"config": sample_retell_config})
        graph = import_response.json()

        response = client.post("/api/agents/export", json={"graph": graph, "format": "livekit"})
        assert response.status_code == 200

        result = response.json()
        assert "class Agent_greeting" in result["content"]

    def test_export_unknown_format_returns_400(self, client, sample_retell_config):
        import_response = client.post("/api/agents/import", json={"config": sample_retell_config})
        graph = import_response.json()

        response = client.post("/api/agents/export", json={"graph": graph, "format": "unknown"})
        assert response.status_code == 400

    def test_export_retell_llm(self, client, sample_retell_llm_config):
        import_response = client.post(
            "/api/agents/import", json={"config": sample_retell_llm_config}
        )
        graph = import_response.json()

        response = client.post("/api/agents/export", json={"graph": graph, "format": "retell-llm"})
        assert response.status_code == 200

        result = response.json()
        assert result["format"] == "retell-llm"

        content = json.loads(result["content"])
        assert "states" not in content
        assert content["general_prompt"] == sample_retell_llm_config["general_prompt"]

    def test_export_multi_node_agent_to_retell_llm_is_rejected(self, client, sample_retell_config):
        import_response = client.post("/api/agents/import", json={"config": sample_retell_config})
        graph = import_response.json()

        response = client.post("/api/agents/export", json={"graph": graph, "format": "retell-llm"})

        assert response.status_code == 400
        assert "single-prompt" in response.json()["detail"]

    def test_export_retell_cf(self, client, sample_retell_config):
        import_response = client.post("/api/agents/import", json={"config": sample_retell_config})
        graph = import_response.json()

        response = client.post("/api/agents/export", json={"graph": graph, "format": "retell-cf"})
        assert response.status_code == 200

        result = response.json()
        assert result["format"] == "retell-cf"

        content = json.loads(result["content"])
        assert content["response_engine"]["type"] == "conversation-flow"
        cf = content["conversationFlow"]
        assert "nodes" in cf
        assert "start_node_id" in cf


class TestRunEndpoints:
    """Tests for test run endpoints."""

    def test_run_single_test(self, client, sample_retell_config):
        import_response = client.post("/api/agents/import", json={"config": sample_retell_config})
        graph = import_response.json()

        test_case = {
            "name": "API test",
            "user_prompt": "When asked, say Test. Say hello.",
            "metrics": ["Agent responded."],
        }

        response = client.post("/api/runs/single", json={"graph": graph, "test_case": test_case})

        assert response.status_code == 200
        result = response.json()
        assert result["test_id"] == "API test"
        assert result["status"] in ("pass", "fail", "error")

    def test_run_multiple_tests(self, client, sample_retell_config):
        import_response = client.post("/api/agents/import", json={"config": sample_retell_config})
        graph = import_response.json()

        test_cases = [
            {
                "name": "Test 1",
                "user_prompt": "When asked, say A. Say hello.",
                "metrics": [],
            },
            {
                "name": "Test 2",
                "user_prompt": "When asked, say B. Say bye.",
                "metrics": [],
            },
        ]

        response = client.post("/api/runs", json={"graph": graph, "test_cases": test_cases})
        assert response.status_code == 200

        run = response.json()
        assert "run_id" in run
        assert len(run["results"]) == 2


class TestEvaluateEndpoint:
    """Tests for transcript evaluation endpoint."""

    def test_evaluate_transcript(self, client):
        async def mock_evaluate_with_llm(
            self, transcript, criterion, threshold, on_error=None, use_heard=False
        ):
            return MetricResult(
                metric=criterion,
                score=0.9,
                passed=True,
                reasoning=f"Mock evaluation for: {criterion}",
                threshold=threshold,
            )

        transcript = [
            {"role": "assistant", "content": "Hello! How can I help you?"},
            {"role": "user", "content": "I need help with billing"},
            {"role": "assistant", "content": "I can help with that."},
        ]

        with patch(
            "voicetest.judges.metric.MetricJudge._evaluate_with_llm",
            mock_evaluate_with_llm,
        ):
            response = client.post(
                "/api/evaluate",
                json={
                    "transcript": transcript,
                    "metrics": ["Agent greeted user", "Agent offered help"],
                },
            )

        assert response.status_code == 200
        results = response.json()
        assert len(results) == 2
        assert results[0]["passed"] is True
        assert results[1]["passed"] is True

    def test_evaluate_events(self, client, judge_prompts):
        events = [
            {"kind": "speech", "speaker": "assistant", "content": "Press 1 for billing"},
            {"kind": "keypad_input", "speaker": "user", "payload": {"digits": "1"}},
        ]

        response = client.post(
            "/api/evaluate", json={"events": events, "metrics": ["Caller pressed 1"]}
        )

        assert response.status_code == 200
        assert response.json()[0]["reasoning"] == "Scripted judgment"
        prompt = judge_prompts()[0]
        assert '"kind": "keypad_input", "speaker": "user", "payload": {"digits": "1"}' in prompt

    def test_evaluate_rejects_transcript_and_events_together(self, client):
        response = client.post(
            "/api/evaluate",
            json={
                "transcript": [{"role": "user", "content": "hi"}],
                "events": [{"kind": "speech", "speaker": "user", "content": "hi"}],
                "metrics": ["m"],
            },
        )

        assert response.status_code == 422

    def test_evaluate_requires_transcript_or_events(self, client):
        response = client.post("/api/evaluate", json={"metrics": ["m"]})

        assert response.status_code == 422

    def test_evaluate_rejects_unknown_event_kind(self, client):
        response = client.post(
            "/api/evaluate",
            json={"events": [{"kind": "other", "content": "hi"}], "metrics": ["m"]},
        )

        assert response.status_code == 422


class TestSettingsEndpoint:
    """Tests for settings endpoints."""

    def test_get_settings(self, client, tmp_path, monkeypatch):
        # Use temp directory with .voicetest/ so we use project mode (not global fallback)
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".voicetest").mkdir()

        response = client.get("/api/settings")

        assert response.status_code == 200
        settings = response.json()
        assert "models" in settings
        assert "run" in settings
        assert settings["models"]["agent"] is None

    def test_update_settings(self, client, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".voicetest").mkdir()

        new_settings = {
            "models": {
                "agent": "anthropic/claude-3-haiku",
                "simulator": "openai/gpt-4o-mini",
                "judge": "openai/gpt-4o-mini",
            },
            "run": {
                "max_turns": 10,
                "verbose": True,
            },
        }

        response = client.put("/api/settings", json=new_settings)

        assert response.status_code == 200
        result = response.json()
        assert result["models"]["agent"] == "anthropic/claude-3-haiku"
        assert result["run"]["max_turns"] == 10

        get_response = client.get("/api/settings")
        assert get_response.json()["models"]["agent"] == "anthropic/claude-3-haiku"


class TestLiveKitImportExport:
    """Tests for LiveKit-specific import/export functionality."""

    def test_import_livekit_agent_from_file(self, client, sample_livekit_agent_code):
        """Import LiveKit agent code via dict."""
        response = client.post(
            "/api/agents/import",
            json={"config": {"code": sample_livekit_agent_code}, "source": "livekit"},
        )
        assert response.status_code == 200

        graph = response.json()
        assert graph["source_type"] == "livekit"
        assert graph["entry_node_id"] == "greeting"
        assert "greeting" in graph["nodes"]

    def test_export_to_livekit_format(self, client, sample_retell_config):
        """Export graph to LiveKit Python code."""
        import_response = client.post("/api/agents/import", json={"config": sample_retell_config})
        graph = import_response.json()

        response = client.post("/api/agents/export", json={"graph": graph, "format": "livekit"})
        assert response.status_code == 200

        result = response.json()
        assert "class Agent_greeting" in result["content"]

    def test_livekit_roundtrip_preserves_structure(self, client, sample_livekit_agent_code):
        """Import then export LiveKit agent preserves node structure."""
        import_response = client.post(
            "/api/agents/import",
            json={"config": {"code": sample_livekit_agent_code}, "source": "livekit"},
        )
        assert import_response.status_code == 200
        graph = import_response.json()

        export_response = client.post(
            "/api/agents/export", json={"graph": graph, "format": "livekit"}
        )
        assert export_response.status_code == 200

        result = export_response.json()
        assert "Agent_greeting" in result["content"]
        assert "Agent_billing" in result["content"]

    def test_livekit_listed_in_importers(self, client):
        """LiveKit should be listed in available importers."""
        response = client.get("/api/importers")
        assert response.status_code == 200

        importers = response.json()
        source_types = [imp["source_type"] for imp in importers]
        assert "livekit" in source_types


class TestUpdateMetadataEndpoint:
    """Tests for PUT /agents/{id}/metadata endpoint."""

    def test_update_metadata_merges_updates(self, db_client, make_agent, sample_retell_config):
        graph = RetellImporter().import_agent(sample_retell_config)
        agent_id = make_agent(name="Meta Agent", graph=graph)["id"]

        response = db_client.put(
            f"/api/agents/{agent_id}/metadata",
            json={"updates": {"custom_field": "custom_value", "version": 99}},
        )
        assert response.status_code == 200

        result = response.json()
        assert result["source_metadata"]["custom_field"] == "custom_value"
        assert result["source_metadata"]["version"] == 99
        assert "conversation_flow_id" in result["source_metadata"]

    def test_update_metadata_returns_404_for_missing_agent(self, db_client):
        response = db_client.put(
            "/api/agents/nonexistent/metadata",
            json={"updates": {"key": "value"}},
        )
        assert response.status_code == 404
