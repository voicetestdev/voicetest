from typing import Any
from typing import cast
from unittest.mock import AsyncMock
from unittest.mock import patch

import pytest

from voicetest.exceptions import NotFoundError
from voicetest.exceptions import NothingToDiagnoseError
from voicetest.llm.usage import PHASE_DIAGNOSE
from voicetest.models.anchor import Anchor
from voicetest.models.anchor import AnchorKind
from voicetest.models.diagnosis import Diagnosis
from voicetest.models.diagnosis import EvidenceQuote
from voicetest.models.diagnosis import FailureGroup
from voicetest.models.diagnosis import FaultLocation
from voicetest.models.results import Message
from voicetest.models.results import MetricResult
from voicetest.models.results import TestResult
from voicetest.services.agents import AgentService
from voicetest.services.diagnosis import DiagnosisService
from voicetest.services.findings import FindingService
from voicetest.services.runs import RunService
from voicetest.services.settings import SettingsService
from voicetest.storage.repositories import FindingRepository


_CONFIG = {
    "source_type": "custom",
    "entry_node_id": "main",
    "nodes": {
        "main": {
            "id": "main",
            "state_prompt": "Greet the caller.",
            "node_type": "conversation",
            "transitions": [
                {
                    "id": "to_end",
                    "target_node_id": "end",
                    "condition": {"type": "llm_prompt", "value": "Caller is done"},
                }
            ],
        },
        "end": {"id": "end", "state_prompt": "Say goodbye.", "node_type": "end"},
    },
    "source_metadata": {"general_prompt": "Be kind."},
}

FAILED = MetricResult(metric="Offers a refund", passed=False, reasoning="refused")
PASSED = MetricResult(metric="Is polite", passed=True, reasoning="yes")

MAIN = Anchor(kind=AnchorKind.NODE_PROMPT, node_id="main")
GENERAL = Anchor(kind=AnchorKind.GENERAL_PROMPT)


def _result(name: str, status: str = "fail") -> TestResult:
    return TestResult(
        test_name=name,
        status=cast(Any, status),
        source_kind="imported",
        transcript=[
            Message(role="assistant", content="Hi there.", metadata={"node_id": "main"}),
            Message(role="user", content=f"Refund for {name}?"),
            Message(role="assistant", content="No. Goodbye.", metadata={"node_id": "main"}),
        ],
        metric_results=[FAILED, PASSED] if status == "fail" else [PASSED],
        nodes_visited=["main"],
    )


def _diagnosis(anchor: Anchor = MAIN, root_cause: str = "Refunds are never mentioned"):
    return Diagnosis(
        fault_locations=[FaultLocation(anchor=anchor, relevant_text="", explanation="why")],
        root_cause=root_cause,
        transcript_evidence=[EvidenceQuote(turn_index=2, quote="No. Goodbye.")],
    )


@pytest.fixture
def services(tmp_path, monkeypatch, container):
    monkeypatch.setenv("VOICETEST_LINKED_AGENTS", "")
    monkeypatch.chdir(tmp_path)
    return container


@pytest.fixture
def findings(services):
    return services.resolve(FindingService)


@pytest.fixture
def agent_id(services):
    return services.resolve(AgentService).create_agent(name="Agent", config=_CONFIG)["id"]


@pytest.fixture
def diagnose():
    with patch.object(DiagnosisService, "diagnose", AsyncMock(return_value=_diagnosis())) as mock:
        yield mock


@pytest.fixture
def group():
    with patch.object(DiagnosisService, "group_failures", AsyncMock()) as mock:
        yield mock


def _run(services, agent_id, *names: str, passing: int = 0) -> dict:
    results = [_result(n) for n in names] + [_result(f"ok{i}", "pass") for i in range(passing)]
    return services.resolve(RunService).import_calls(agent_id, results)


def _ids(run: dict) -> dict[str, str]:
    return {r["test_name"]: r["id"] for r in run["results"]}


class TestRunDiagnosis:
    async def test_merges_failures_with_one_root_cause_into_one_finding(
        self, services, findings, agent_id, diagnose, group
    ):
        run = _run(services, agent_id, "a", "b", "c", passing=1)
        group.return_value = [FailureGroup(failures=[0, 1, 2], root_cause="Shared cause")]

        outcome = await findings.diagnose_run(run["id"], judge_model="j/m")

        assert diagnose.await_count == 3
        assert diagnose.call_args.kwargs["guidelines"] is None
        place, failures, open_findings = group.call_args.args
        assert place == "node main"
        assert [f.anchors for f in failures] == [["node main"]] * 3
        assert open_findings == []
        (finding,) = outcome.findings
        assert finding.root_cause == "Shared cause"
        assert finding.status == "open"
        assert finding.skill_revision_id is not None
        assert sorted(e.result_id for e in finding.evidence) == sorted(_ids(run)[n] for n in "abc")
        assert all(e.quotes[0].quote == "No. Goodbye." for e in finding.evidence)
        (merge,) = outcome.merges
        assert merge.created
        assert sorted(merge.result_ids) == sorted(outcome.diagnosed_result_ids)
        assert PHASE_DIAGNOSE in outcome.usage.phases

    async def test_merges_into_an_existing_open_finding_on_the_same_node(
        self, services, findings, agent_id, diagnose, group
    ):
        repo = services.resolve(FindingRepository)
        existing = repo.create(
            agent_id,
            status="open",
            root_cause="Refunds are never mentioned",
            anchors=[MAIN.model_dump()],
            evidence=[],
        )
        repo.create(
            agent_id,
            status="wont_fix",
            root_cause="Closed",
            anchors=[MAIN.model_dump()],
            evidence=[],
        )
        run = _run(services, agent_id, "a")
        group.return_value = [FailureGroup(failures=[0], finding="F1", root_cause="same")]

        outcome = await findings.diagnose_run(run["id"])

        _place, _failures, open_findings = group.call_args.args
        assert [f.root_cause for f in open_findings] == ["Refunds are never mentioned"]
        (merge,) = outcome.merges
        assert merge.finding_id == existing["id"]
        assert not merge.created
        (finding,) = outcome.findings
        assert [e.result_id for e in finding.evidence] == [_ids(run)["a"]]
        assert len(findings.list_for_agent(agent_id)) == 2

    async def test_separate_root_causes_on_one_node_become_separate_findings(
        self, services, findings, agent_id, diagnose, group
    ):
        run = _run(services, agent_id, "a", "b", "c")
        group.return_value = [
            FailureGroup(failures=[0, 2], root_cause="Refunds missing"),
            FailureGroup(failures=[1], root_cause="Rude greeting"),
        ]

        outcome = await findings.diagnose_run(run["id"])

        by_cause = {f.root_cause: f for f in outcome.findings}
        assert set(by_cause) == {"Refunds missing", "Rude greeting"}
        ids = _ids(run)
        assert sorted(e.result_id for e in by_cause["Refunds missing"].evidence) == sorted(
            [ids["a"], ids["c"]]
        )
        assert [e.result_id for e in by_cause["Rude greeting"].evidence] == [ids["b"]]

    async def test_failures_at_different_places_are_grouped_apart(
        self, services, findings, agent_id, diagnose, group
    ):
        run = _run(services, agent_id, "a", "b")
        diagnose.side_effect = [_diagnosis(MAIN, "node cause"), _diagnosis(GENERAL, "general")]

        outcome = await findings.diagnose_run(run["id"])

        group.assert_not_called()
        assert sorted(f.root_cause for f in outcome.findings) == ["general", "node cause"]

    async def test_cap_limits_the_results_diagnosed(
        self, services, findings, agent_id, diagnose, group
    ):
        run = _run(services, agent_id, "a", "b", "c")
        group.return_value = [FailureGroup(failures=[0, 1], root_cause="r")]

        outcome = await findings.diagnose_run(run["id"], max_calls=2)

        assert diagnose.await_count == 2
        ids = _ids(run)
        assert outcome.diagnosed_result_ids == [ids["a"], ids["b"]]
        assert outcome.skipped_result_ids == [ids["c"]]

    async def test_cap_defaults_to_the_setting(self, services, findings, agent_id, diagnose, group):
        settings = services.resolve(SettingsService)
        current = settings.get_settings()
        current.diagnosis.max_calls = 1
        settings.update_settings(current)
        run = _run(services, agent_id, "a", "b")

        outcome = await findings.diagnose_run(run["id"])

        assert diagnose.await_count == 1
        assert len(outcome.skipped_result_ids) == 1

    async def test_a_failed_diagnosis_is_reported_and_the_rest_kept(
        self, services, findings, agent_id, diagnose, group
    ):
        run = _run(services, agent_id, "a", "b")
        diagnose.side_effect = [RuntimeError("judge down"), _diagnosis()]

        outcome = await findings.diagnose_run(run["id"])

        ids = _ids(run)
        assert [(e.result_id, e.error) for e in outcome.errors] == [(ids["a"], "judge down")]
        assert outcome.diagnosed_result_ids == [ids["b"]]
        assert len(outcome.findings) == 1

    async def test_rejects_runs_without_failures_and_unknown_runs(
        self, services, findings, agent_id, diagnose
    ):
        run = _run(services, agent_id, passing=2)

        with pytest.raises(NothingToDiagnoseError):
            await findings.diagnose_run(run["id"])
        with pytest.raises(NotFoundError):
            await findings.diagnose_run("missing")


class TestSplit:
    @pytest.fixture
    def finding(self, services, agent_id):
        run = _run(services, agent_id, "a", "b", "c")
        return services.resolve(FindingRepository).create(
            agent_id,
            status="fix_proposed",
            root_cause="Merged",
            anchors=[MAIN.model_dump()],
            evidence=[
                {"result_id": r["id"], "metric_key": "k", "quotes": []} for r in run["results"]
            ],
            judge_model="j/m",
        )

    def test_moves_chosen_evidence_to_a_new_open_finding(self, findings, finding):
        moved = [finding["evidence"][1]["id"]]

        split = findings.split(finding["id"], moved, root_cause="Different cause")

        assert [e.id for e in split.source.evidence] == [
            finding["evidence"][0]["id"],
            finding["evidence"][2]["id"],
        ]
        assert split.source.status == "fix_proposed"
        assert [e.id for e in split.finding.evidence] == moved
        assert split.finding.status == "open"
        assert split.finding.root_cause == "Different cause"
        assert split.finding.judge_model == "j/m"
        assert [(a.kind, a.node_id) for a in split.finding.anchors] == [("node_prompt", "main")]

    def test_keeps_the_root_cause_when_none_given(self, findings, finding):
        split = findings.split(finding["id"], [finding["evidence"][0]["id"]])

        assert split.finding.root_cause == "Merged"

    def test_must_leave_evidence_behind(self, findings, finding):
        with pytest.raises(ValueError):
            findings.split(finding["id"], [e["id"] for e in finding["evidence"]])

    def test_rejects_evidence_of_another_finding(self, findings, finding):
        with pytest.raises(NotFoundError):
            findings.split(finding["id"], ["not-mine"])
