from typing import Any
from unittest.mock import AsyncMock
from unittest.mock import patch

import pytest

from voicetest.models.anchor import Anchor
from voicetest.models.anchor import AnchorKind
from voicetest.models.diagnosis import Diagnosis
from voicetest.models.diagnosis import DiagnosisResult
from voicetest.models.diagnosis import EvidenceQuote
from voicetest.models.diagnosis import FaultLocation
from voicetest.models.diagnosis import FixSuggestion
from voicetest.models.results import TestResult
from voicetest.storage.repositories import RunRepository


TRANSCRIPT: list[Any] = [
    {"role": "assistant", "content": "Hello!", "metadata": {"node_id": "greeting"}},
    {"role": "user", "content": "I want a refund"},
    {"role": "assistant", "content": "Cannot help.", "metadata": {"node_id": "greeting"}},
]
FAILED: Any = {"metric": "Resolves billing", "passed": False, "reasoning": "refused", "score": 0.2}
PASSED = {"metric": "Is polite", "passed": True, "reasoning": "yes"}

DIAGNOSIS = DiagnosisResult(
    diagnosis=Diagnosis(
        fault_locations=[
            FaultLocation(
                anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="greeting"),
                relevant_text="Greet",
                explanation="No billing guidance",
            )
        ],
        root_cause="Missing billing guidance",
        transcript_evidence=[
            EvidenceQuote(turn_index=2, quote="ASSISTANT: Cannot help."),
            EvidenceQuote(turn_index=2, quote="Invented quote"),
        ],
    ),
    fix=FixSuggestion(changes=[], summary="s", confidence=0.5),
)


@pytest.fixture
def mock_diagnose():
    with patch(
        "voicetest.services.diagnosis.DiagnosisService.diagnose_failure",
        new_callable=AsyncMock,
    ) as mock:
        mock.return_value = DIAGNOSIS
        yield mock


@pytest.fixture
def agent_id(make_agent, sample_retell_config):
    return make_agent("Findings Agent", config=sample_retell_config)["id"]


def _diagnose_inline(db_client, agent_id, **overrides):
    body = {"transcript": TRANSCRIPT, "metric_results": [FAILED, PASSED], **overrides}
    return db_client.post(f"/api/agents/{agent_id}/diagnose", json=body)


class TestAgentDiagnose:
    def test_inline_transcript_is_imported_and_diagnosed(self, db_client, agent_id, mock_diagnose):
        response = _diagnose_inline(
            db_client,
            agent_id,
            nodes_visited=["greeting"],
            scenario="Wants a refund",
            dynamic_variables={"plan": "gold"},
            model="judge/x",
        )

        assert response.status_code == 200, response.text
        data = response.json()
        assert data["finding_id"] == data["finding"]["id"]
        assert data["finding"]["status"] == "open"
        assert data["finding"]["judge_model"] == "judge/x"
        assert data["diagnosis"]["root_cause"] == "Missing billing guidance"
        assert data["fix"]["summary"] == "s"
        assert "diagnose" in data["usage"]["phases"]
        (evidence,) = data["finding"]["evidence"]
        assert evidence["result_id"] == data["result_id"]
        assert evidence["source_kind"] == "imported"
        assert evidence["quotes"] == [{"turn_index": 2, "quote": "Cannot help."}]
        run = db_client.get(f"/api/runs/{data['run_id']}").json()
        assert run["purpose"] == "import"
        assert run["results"][0]["dynamic_variables"] == {"plan": "gold"}
        kwargs = mock_diagnose.call_args.kwargs
        assert [m.metric for m in kwargs["failed_metrics"]] == ["Resolves billing"]
        assert kwargs["nodes_visited"] == ["greeting"]
        assert kwargs["test_scenario"] == "Wants a refund"
        assert kwargs["judge_model"] == "judge/x"

    def test_stored_result(self, db_client, agent_id, mock_diagnose, resolved):
        runs = resolved(RunRepository)
        run = runs.create(agent_id, purpose="import")
        result_id = runs.add_result(
            run["id"],
            TestResult(
                test_name="call",
                status="fail",
                source_kind="imported",
                transcript=TRANSCRIPT,
                metric_results=[FAILED],
            ),
        )

        response = db_client.post(f"/api/agents/{agent_id}/diagnose", json={"result_id": result_id})

        assert response.status_code == 200, response.text
        assert response.json()["result_id"] == result_id
        assert response.json()["run_id"] == run["id"]

    def test_rejects_request_without_failed_metrics(self, db_client, agent_id, mock_diagnose):
        response = _diagnose_inline(db_client, agent_id, metric_results=[PASSED])

        assert response.status_code == 400
        assert "No failed metrics" in response.json()["detail"]
        assert db_client.get(f"/api/agents/{agent_id}/runs").json() == []
        mock_diagnose.assert_not_called()

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"result_id": "r", "transcript": TRANSCRIPT, "metric_results": [FAILED]},
            {"transcript": TRANSCRIPT},
        ],
    )
    def test_rejects_invalid_sources(self, db_client, agent_id, body, mock_diagnose):
        response = db_client.post(f"/api/agents/{agent_id}/diagnose", json=body)

        assert response.status_code == 422

    def test_unknown_result_or_agent_is_404(self, db_client, agent_id, mock_diagnose):
        assert (
            db_client.post(
                f"/api/agents/{agent_id}/diagnose", json={"result_id": "missing"}
            ).status_code
            == 404
        )
        assert _diagnose_inline(db_client, "missing-agent").status_code == 404


class TestResultDiagnoseStoresFinding:
    def test_response_keeps_diagnosis_and_fix_and_adds_finding(
        self, db_client, agent_id, mock_diagnose, resolved
    ):
        runs = resolved(RunRepository)
        run = runs.create(agent_id, purpose="import")
        result_id = runs.add_result(
            run["id"],
            TestResult(
                test_name="call",
                status="fail",
                source_kind="imported",
                transcript=TRANSCRIPT,
                metric_results=[FAILED],
            ),
        )

        response = db_client.post(f"/api/results/{result_id}/diagnose", json={"model": "j/m"})

        assert response.status_code == 200, response.text
        data = response.json()
        assert data["diagnosis"]["root_cause"] == "Missing billing guidance"
        assert data["fix"]["confidence"] == 0.5
        assert data["finding"]["agent_id"] == agent_id
        stored = db_client.get(f"/api/findings/{data['finding_id']}").json()
        assert stored["evidence"][0]["result_id"] == result_id


class TestFindingEndpoints:
    @pytest.fixture
    def finding(self, db_client, agent_id, mock_diagnose):
        return _diagnose_inline(db_client, agent_id).json()["finding"]

    def test_get_resolves_anchors(self, db_client, finding):
        response = db_client.get(f"/api/findings/{finding['id']}")

        assert response.status_code == 200
        (anchor,) = response.json()["anchors"]
        assert anchor["kind"] == "node_prompt"
        assert anchor["resolution"]["status"] == "resolved"

    def test_get_missing_is_404(self, db_client):
        assert db_client.get("/api/findings/missing").status_code == 404

    def test_list_with_filters(self, db_client, agent_id, finding):
        def ids(query=""):
            response = db_client.get(f"/api/agents/{agent_id}/findings{query}")
            assert response.status_code == 200, response.text
            return [f["id"] for f in response.json()]

        assert ids() == [finding["id"]]
        assert ids("?status=open&status=wont_fix") == [finding["id"]]
        assert ids("?status=wont_fix") == []
        assert ids("?node_id=greeting") == [finding["id"]]
        assert ids("?anchor_kind=snippet") == []
        assert ids("?source_kind=imported") == [finding["id"]]
        run_id = finding["evidence"][0]["run_id"]
        assert ids(f"?run_id={run_id}") == [finding["id"]]

    def test_list_rejects_unknown_status(self, db_client, agent_id):
        assert db_client.get(f"/api/agents/{agent_id}/findings?status=bogus").status_code == 422

    def test_patch_sets_and_reopens_status(self, db_client, finding):
        closed = db_client.patch(f"/api/findings/{finding['id']}", json={"status": "wont_fix"})
        reopened = db_client.patch(f"/api/findings/{finding['id']}", json={"status": "open"})

        assert closed.status_code == 200
        assert closed.json()["status"] == "wont_fix"
        assert reopened.json()["status"] == "open"

    def test_patch_refuses_fix_loop_status(self, db_client, finding):
        response = db_client.patch(f"/api/findings/{finding['id']}", json={"status": "fixed"})

        assert response.status_code == 400

    def test_patch_missing_is_404(self, db_client):
        response = db_client.patch("/api/findings/missing", json={"status": "wont_fix"})

        assert response.status_code == 404

    def test_bulk_patch(self, db_client, agent_id, finding):
        second = _diagnose_inline(db_client, agent_id).json()["finding"]

        response = db_client.patch(
            f"/api/agents/{agent_id}/findings",
            json={"finding_ids": [finding["id"], second["id"]], "status": "false_positive"},
        )

        assert response.status_code == 200, response.text
        assert [f["status"] for f in response.json()] == ["false_positive", "false_positive"]

    def test_bulk_patch_refuses_findings_of_another_agent(
        self, db_client, make_agent, sample_retell_config, finding
    ):
        other = make_agent("Other", config=sample_retell_config)["id"]

        response = db_client.patch(
            f"/api/agents/{other}/findings",
            json={"finding_ids": [finding["id"]], "status": "wont_fix"},
        )

        assert response.status_code == 404
        assert db_client.get(f"/api/findings/{finding['id']}").json()["status"] == "open"
