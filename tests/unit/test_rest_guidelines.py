import io
from typing import Any
from unittest.mock import AsyncMock
from unittest.mock import patch
import zipfile

import pytest

from voicetest.models.anchor import Anchor
from voicetest.models.anchor import AnchorKind
from voicetest.models.diagnosis import Diagnosis
from voicetest.models.diagnosis import EvidenceQuote
from voicetest.models.diagnosis import FailureGroup
from voicetest.models.diagnosis import FaultLocation
from voicetest.models.results import TestResult
from voicetest.services.diagnosis import DiagnosisService
from voicetest.storage.repositories import FindingRepository
from voicetest.storage.repositories import RunRepository


TRANSCRIPT: list[Any] = [
    {"role": "assistant", "content": "Hello!", "metadata": {"node_id": "greeting"}},
    {"role": "user", "content": "I want a refund"},
    {"role": "assistant", "content": "Cannot help.", "metadata": {"node_id": "greeting"}},
]
FAILED: Any = {"metric": "Resolves billing", "passed": False, "reasoning": "refused", "score": 0.2}

GREETING = Anchor(kind=AnchorKind.NODE_PROMPT, node_id="greeting")

DIAGNOSIS = Diagnosis(
    fault_locations=[FaultLocation(anchor=GREETING, relevant_text="", explanation="why")],
    root_cause="Missing billing guidance",
    transcript_evidence=[EvidenceQuote(turn_index=2, quote="Cannot help.")],
)


@pytest.fixture
def agent_id(make_agent, sample_retell_config):
    return make_agent("Guided Agent", config=sample_retell_config)["id"]


@pytest.fixture
def run(agent_id, resolved):
    runs = resolved(RunRepository)
    run = runs.create(agent_id, purpose="import")
    for name in ("a", "b"):
        runs.add_result(
            run["id"],
            TestResult(
                test_name=name,
                status="fail",
                source_kind="imported",
                transcript=TRANSCRIPT,
                metric_results=[FAILED],
                nodes_visited=["greeting"],
            ),
        )
    return runs.get_with_results(run["id"])


@pytest.fixture
def finding(agent_id, run, resolved):
    return resolved(FindingRepository).create(
        agent_id,
        status="open",
        root_cause="Missing billing guidance",
        anchors=[GREETING.model_dump()],
        evidence=[{"result_id": r["id"], "metric_key": "k", "quotes": []} for r in run["results"]],
    )


@pytest.fixture(autouse=True)
def group_failures():
    with patch.object(
        DiagnosisService,
        "group_failures",
        AsyncMock(return_value=[FailureGroup(failures=[0], root_cause="Shared")]),
    ) as mock:
        yield mock


class TestRunDiagnose:
    def test_diagnoses_failing_results_into_merged_findings(self, db_client, run, group_failures):
        group_failures.return_value = [FailureGroup(failures=[0, 1], root_cause="Shared")]
        with patch.object(DiagnosisService, "diagnose", AsyncMock(return_value=DIAGNOSIS)):
            response = db_client.post(f"/api/runs/{run['id']}/diagnose", json={"max_calls": 5})

        assert response.status_code == 200, response.text
        data = response.json()
        assert data["run_id"] == run["id"]
        assert len(data["diagnosed_result_ids"]) == 2
        (merge,) = data["merges"]
        assert merge["created"] is True
        (finding,) = data["findings"]
        assert finding["root_cause"] == "Shared"
        assert len(finding["evidence"]) == 2
        assert "diagnose" in data["usage"]["phases"]

    def test_without_a_body_and_for_unknown_runs(self, db_client, run):
        with patch.object(DiagnosisService, "diagnose", AsyncMock(return_value=DIAGNOSIS)):
            response = db_client.post(f"/api/runs/{run['id']}/diagnose", json={"max_calls": 1})
            default = db_client.post(f"/api/runs/{run['id']}/diagnose")
        missing = db_client.post("/api/runs/missing/diagnose")

        assert response.status_code == 200, response.text
        assert len(response.json()["skipped_result_ids"]) == 1
        assert default.status_code == 200, default.text
        assert missing.status_code == 404


class TestSplit:
    def test_moves_evidence_to_a_new_finding(self, db_client, finding):
        moved = finding["evidence"][0]["id"]

        response = db_client.post(
            f"/api/findings/{finding['id']}/split",
            json={"evidence_ids": [moved], "root_cause": "Other"},
        )

        assert response.status_code == 200, response.text
        data = response.json()
        assert [e["id"] for e in data["finding"]["evidence"]] == [moved]
        assert data["finding"]["root_cause"] == "Other"
        assert len(data["source"]["evidence"]) == 1

    def test_rejects_splitting_off_everything(self, db_client, finding):
        response = db_client.post(
            f"/api/findings/{finding['id']}/split",
            json={"evidence_ids": [e["id"] for e in finding["evidence"]]},
        )

        assert response.status_code == 400


class TestGuidelines:
    def test_closing_a_finding_proposes_and_people_accept_edit_and_retire(
        self, db_client, agent_id, finding, stub_guideline_writer
    ):
        closed = db_client.patch(
            f"/api/findings/{finding['id']}", json={"status": "false_positive"}
        )
        assert closed.status_code == 200, closed.text
        assert stub_guideline_writer.await_count == 1

        (proposed,) = db_client.get(f"/api/agents/{agent_id}/guidelines").json()
        assert proposed["status"] == "proposed"
        assert proposed["kind"] == "judge_caution"
        assert proposed["stats"]["used"]["attempts"] == 0

        accepted = db_client.patch(
            f"/api/agents/{agent_id}/guidelines",
            json={"guideline_ids": [proposed["id"]], "decision": "accept"},
        )
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()[0]["status"] == "active"

        edited = db_client.patch(
            f"/api/guidelines/{proposed['id']}", json={"action": "Reread the call first."}
        )
        assert edited.json()["action"] == "Reread the call first."
        skill = db_client.get(f"/api/agents/{agent_id}/skill").json()
        assert "Reread the call first." in skill["files"]["references/guidelines.md"]

        retired = db_client.patch(
            f"/api/agents/{agent_id}/guidelines",
            json={"guideline_ids": [proposed["id"]], "decision": "retire"},
        )
        assert retired.json()[0]["status"] == "retired"
        active = db_client.get(f"/api/agents/{agent_id}/guidelines?status=active").json()
        assert active == []

    def test_invalid_decisions(self, db_client, agent_id, finding):
        db_client.patch(f"/api/findings/{finding['id']}", json={"status": "false_positive"})
        (proposed,) = db_client.get(f"/api/agents/{agent_id}/guidelines").json()
        db_client.patch(
            f"/api/agents/{agent_id}/guidelines",
            json={"guideline_ids": [proposed["id"]], "decision": "reject"},
        )

        again = db_client.patch(
            f"/api/agents/{agent_id}/guidelines",
            json={"guideline_ids": [proposed["id"]], "decision": "accept"},
        )
        missing = db_client.patch(
            f"/api/agents/{agent_id}/guidelines",
            json={"guideline_ids": ["missing"], "decision": "accept"},
        )

        assert again.status_code == 400
        assert missing.status_code == 404

    def test_propose_from_a_closed_finding(self, db_client, agent_id, finding, resolved):
        open_response = db_client.post(
            f"/api/agents/{agent_id}/guidelines", json={"finding_id": finding["id"]}
        )
        resolved(FindingRepository).set_status([finding["id"]], "not_reproduced")
        closed_response = db_client.post(
            f"/api/agents/{agent_id}/guidelines", json={"finding_id": finding["id"]}
        )
        missing = db_client.post(f"/api/agents/{agent_id}/guidelines", json={"finding_id": "x"})

        assert open_response.json() == []
        assert [g["kind"] for g in closed_response.json()] == ["replay_gap"]
        assert missing.status_code == 404


class TestSkill:
    def test_get_notes_and_export(self, db_client, agent_id):
        skill = db_client.get(f"/api/agents/{agent_id}/skill").json()
        assert skill["name"] == "improve-guided-agent"
        assert skill["revision"]["number"] == 1
        assert set(skill["files"]) == {
            "SKILL.md",
            "references/guidelines.md",
            "references/notes.md",
        }

        noted = db_client.put(
            f"/api/agents/{agent_id}/skill/notes", json={"notes": "Billing is owned by Sam."}
        ).json()
        assert noted["revision"]["number"] == 2
        assert noted["notes"] == "Billing is owned by Sam."

        exported = db_client.get(f"/api/agents/{agent_id}/skill/export")
        assert exported.status_code == 200
        assert exported.headers["content-type"] == "application/zip"
        assert 'filename="improve-guided-agent.zip"' in exported.headers["content-disposition"]
        archive = zipfile.ZipFile(io.BytesIO(exported.content))
        assert sorted(archive.namelist()) == [
            "improve-guided-agent/SKILL.md",
            "improve-guided-agent/references/guidelines.md",
            "improve-guided-agent/references/notes.md",
        ]
        skill_md = archive.read("improve-guided-agent/SKILL.md").decode()
        assert skill_md.startswith("---\nname: improve-guided-agent\ndescription: ")
        assert (
            "Billing is owned by Sam."
            in archive.read("improve-guided-agent/references/notes.md").decode()
        )

    def test_unknown_agent(self, db_client):
        assert db_client.get("/api/agents/missing/skill").status_code == 404
        assert db_client.get("/api/agents/missing/guidelines").status_code == 404
