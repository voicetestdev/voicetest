"""Tests for the call-transcript import REST endpoint."""

import json

import pytest

from voicetest.services import RunService


class TestImportCallEndpoint:
    def test_import_single_call(self, db_client, make_agent, sample_retell_config, retell_call):
        agent_id = make_agent(config=sample_retell_config)["id"]
        payload = json.dumps(retell_call("call_001"))

        response = db_client.post(
            f"/api/agents/{agent_id}/import-call",
            files={"file": ("call.json", payload, "application/json")},
        )

        assert response.status_code == 200
        run = response.json()
        assert run["agent_id"] == agent_id
        assert run["completed_at"] is not None
        assert len(run["results"]) == 1
        result = run["results"][0]
        assert result["status"] == "imported"
        assert result["test_name"] == "call_001"
        assert result["test_case_id"] is None
        assert result["call_id"] is None
        assert len(result["transcript_json"]) == 2

    def test_import_array_of_calls(self, db_client, make_agent, sample_retell_config, retell_call):
        agent_id = make_agent(config=sample_retell_config)["id"]
        payload = json.dumps([retell_call("call_a"), retell_call("call_b")])

        response = db_client.post(
            f"/api/agents/{agent_id}/import-call",
            files={"file": ("calls.json", payload, "application/json")},
        )

        assert response.status_code == 200
        run = response.json()
        assert len(run["results"]) == 2
        assert {r["test_name"] for r in run["results"]} == {"call_a", "call_b"}

    def test_import_webhook_envelope(
        self, db_client, make_agent, sample_retell_config, retell_call
    ):
        """Retell webhook payloads wrap the call object — adapter should handle it."""
        agent_id = make_agent(config=sample_retell_config)["id"]
        payload = json.dumps({"event": "call_ended", "call": retell_call("call_wh")})

        response = db_client.post(
            f"/api/agents/{agent_id}/import-call",
            files={"file": ("webhook.json", payload, "application/json")},
        )

        assert response.status_code == 200
        run = response.json()
        assert len(run["results"]) == 1
        assert run["results"][0]["test_name"] == "call_wh"

    def test_unknown_agent_returns_404(self, db_client, retell_call):
        payload = json.dumps(retell_call())
        response = db_client.post(
            "/api/agents/nonexistent/import-call",
            files={"file": ("call.json", payload, "application/json")},
        )

        assert response.status_code == 404
        assert "Agent not found" in response.json()["detail"]

    def test_unsupported_format_returns_400(
        self, db_client, make_agent, sample_retell_config, retell_call
    ):
        agent_id = make_agent(config=sample_retell_config)["id"]
        payload = json.dumps(retell_call())

        response = db_client.post(
            f"/api/agents/{agent_id}/import-call?format=vapi",
            files={"file": ("call.json", payload, "application/json")},
        )

        assert response.status_code == 400
        assert "Unsupported format" in response.json()["detail"]

    def test_invalid_json_returns_400(self, db_client, make_agent, sample_retell_config):
        agent_id = make_agent(config=sample_retell_config)["id"]

        response = db_client.post(
            f"/api/agents/{agent_id}/import-call",
            files={"file": ("garbage.json", "not json", "application/json")},
        )

        assert response.status_code == 400
        assert "Not valid JSON" in response.json()["detail"]

    def test_payload_with_no_calls_returns_400(self, db_client, make_agent, sample_retell_config):
        agent_id = make_agent(config=sample_retell_config)["id"]
        payload = json.dumps({"unrelated": "payload"})

        response = db_client.post(
            f"/api/agents/{agent_id}/import-call",
            files={"file": ("empty.json", payload, "application/json")},
        )

        assert response.status_code == 400
        assert "No Retell call objects" in response.json()["detail"]


class TestReplayEndpoint:
    def test_replay_unknown_source_returns_404(self, db_client):
        response = db_client.post("/api/runs/nonexistent/replay")
        assert response.status_code == 404
        assert "Source run not found" in response.json()["detail"]

    def test_replay_source_with_no_results_returns_400(
        self, db_client, make_agent, resolved, sample_retell_config
    ):
        """An empty source run can't be replayed — service should reject."""
        agent_id = make_agent(config=sample_retell_config)["id"]
        empty_run = resolved(RunService).create_run(agent_id)

        response = db_client.post(f"/api/runs/{empty_run['id']}/replay")
        assert response.status_code == 400
        assert "no results to replay" in response.json()["detail"]

    def test_replay_drives_runner_against_current_graph(
        self,
        db_client,
        make_agent,
        sample_retell_config,
        retell_call,
        stub_conversation_runner,
    ):
        """End-to-end: import a call, replay it, verify a new Run is produced
        whose Results were driven by ConversationRunner against the agent's
        current graph. The stub_conversation_runner fixture replaces the real
        runner so we don't need LLMs."""
        agent_id = make_agent(config=sample_retell_config)["id"]
        import_response = db_client.post(
            f"/api/agents/{agent_id}/import-call",
            files={"file": ("call.json", json.dumps(retell_call()), "application/json")},
        )
        source_run_id = import_response.json()["id"]

        response = db_client.post(f"/api/runs/{source_run_id}/replay")

        assert response.status_code == 200, response.text
        started = response.json()
        assert started["agent_id"] == agent_id
        assert started["test_count"] == 1
        replay = db_client.get(f"/api/runs/{started['id']}").json()
        assert replay["completed_at"] is not None
        assert len(replay["results"]) == 1
        result = replay["results"][0]
        assert result["test_name"].startswith("Replay of ")
        assert result["status"] == "imported"
        assert result["error_message"] is None
        assert len(result["transcript_json"]) > 0
        assert len(stub_conversation_runner) == 1


class TestImportJudgedRetellCalls:
    def _import(self, db_client, agent_id, retell_fixtures_dir, metrics=None):
        files = {
            "file": (
                "call.json",
                (retell_fixtures_dir / "calls" / "call_flow_judged.json").read_text(),
                "application/json",
            )
        }
        if metrics is not None:
            files["metrics"] = ("metrics.json", metrics, "application/json")
        return db_client.post(f"/api/agents/{agent_id}/import-call", files=files)

    def test_stores_nodes_variables_and_call_ref(
        self, db_client, make_agent, sample_retell_config, retell_fixtures_dir
    ):
        agent_id = make_agent(config=sample_retell_config)["id"]

        response = self._import(db_client, agent_id, retell_fixtures_dir)

        assert response.status_code == 200, response.text
        result = response.json()["results"][0]
        assert result["status"] == "imported"
        assert result["call_ref"] == "call_flow_judged_001"
        assert result["nodes_visited"][0] == "greeting"
        assert result["dynamic_variables"]["customer_name"] == "Dana"
        assert result["source_metadata"]["agent_version"] == 3
        assert result["transcript_json"][0]["metadata"]["node_id"] == "greeting"

    def test_metrics_keyed_by_call_id_make_results_judged(
        self, db_client, make_agent, sample_retell_config, retell_fixtures_dir
    ):
        agent_id = make_agent(config=sample_retell_config)["id"]
        metrics = (retell_fixtures_dir / "calls" / "call_flow_judged_metrics.json").read_text()

        response = self._import(db_client, agent_id, retell_fixtures_dir, metrics)

        assert response.status_code == 200, response.text
        result = response.json()["results"][0]
        assert result["status"] == "fail"
        failed = next(m for m in result["metrics_json"] if not m["passed"])
        assert failed["kind"] == "external"
        assert failed["criterion"] == "Agent tells the caller when the refund will arrive"
        assert failed["key"] == failed["metric"]

    def test_metrics_for_unknown_call_is_400(
        self, db_client, make_agent, sample_retell_config, retell_fixtures_dir
    ):
        agent_id = make_agent(config=sample_retell_config)["id"]
        metrics = json.dumps({"no_such_call": [{"metric": "x", "passed": True}]})

        response = self._import(db_client, agent_id, retell_fixtures_dir, metrics)

        assert response.status_code == 400
        assert "no_such_call" in response.json()["detail"]


class TestSetResultMetrics:
    def _imported_result_id(self, db_client, agent_id, retell_call):
        response = db_client.post(
            f"/api/agents/{agent_id}/import-call",
            files={"file": ("call.json", json.dumps(retell_call()), "application/json")},
        )
        return response.json()["results"][0]["id"]

    def test_stores_external_metrics_and_status(
        self, db_client, make_agent, sample_retell_config, retell_call
    ):
        agent_id = make_agent(config=sample_retell_config)["id"]
        result_id = self._imported_result_id(db_client, agent_id, retell_call)

        response = db_client.post(
            f"/api/results/{result_id}/metrics",
            json={
                "metrics": [
                    {"metric": "Greets the caller", "passed": True},
                    {
                        "metric": "Confirms the cancellation",
                        "score": 0.3,
                        "threshold": 0.7,
                        "criterion": "Agent confirms the appointment is cancelled",
                    },
                ]
            },
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "fail"
        assert [m["kind"] for m in body["metrics_json"]] == ["external", "external"]
        assert body["metrics_json"][1]["passed"] is False
        assert body["metrics_json"][1]["criterion"] == "Agent confirms the appointment is cancelled"

    def test_clearing_metrics_returns_import_to_imported(
        self, db_client, make_agent, sample_retell_config, retell_call
    ):
        agent_id = make_agent(config=sample_retell_config)["id"]
        result_id = self._imported_result_id(db_client, agent_id, retell_call)
        db_client.post(
            f"/api/results/{result_id}/metrics", json={"metrics": [{"metric": "x", "passed": True}]}
        )

        response = db_client.post(f"/api/results/{result_id}/metrics", json={"metrics": []})

        assert response.json()["status"] == "imported"
        assert response.json()["metrics_json"] is None

    def test_invalid_metric_is_400(self, db_client, make_agent, sample_retell_config, retell_call):
        agent_id = make_agent(config=sample_retell_config)["id"]
        result_id = self._imported_result_id(db_client, agent_id, retell_call)

        response = db_client.post(
            f"/api/results/{result_id}/metrics", json={"metrics": [{"metric": "no verdict"}]}
        )

        assert response.status_code == 400

    @pytest.mark.parametrize(
        "metric",
        [
            {"metric": "m", "score": "0.8", "threshold": 0.7},
            {"metric": "m", "score": 0.8, "threshold": None, "passed": "yes"},
            {"metric": "m", "score": True, "threshold": 0.7},
        ],
    )
    def test_non_numeric_score_is_400(
        self, db_client, make_agent, sample_retell_config, retell_call, metric
    ):
        agent_id = make_agent(config=sample_retell_config)["id"]
        result_id = self._imported_result_id(db_client, agent_id, retell_call)

        response = db_client.post(f"/api/results/{result_id}/metrics", json={"metrics": [metric]})

        assert response.status_code == 400

    def test_unknown_result_is_404(self, db_client):
        response = db_client.post(
            "/api/results/missing/metrics", json={"metrics": [{"metric": "x", "passed": True}]}
        )

        assert response.status_code == 404
