import logging
from unittest.mock import AsyncMock
from unittest.mock import patch

import pytest

from voicetest.exceptions import InvalidTransitionError
from voicetest.exceptions import NotFoundError
from voicetest.exceptions import NothingToDiagnoseError
from voicetest.llm.usage import PHASE_DIAGNOSE
from voicetest.models.anchor import Anchor
from voicetest.models.anchor import AnchorKind
from voicetest.models.diagnosis import Diagnosis
from voicetest.models.diagnosis import DiagnosisResult
from voicetest.models.diagnosis import EvidenceQuote
from voicetest.models.diagnosis import FaultLocation
from voicetest.models.diagnosis import FixSuggestion
from voicetest.models.diagnosis import PromptChange
from voicetest.models.results import Message
from voicetest.models.results import MetricResult
from voicetest.models.results import TestResult
from voicetest.rsi.metrics import llm_key
from voicetest.services.agents import AgentService
from voicetest.services.findings import FindingService
from voicetest.services.findings import finding_anchors
from voicetest.services.runs import RunService
from voicetest.services.versions import AgentVersionService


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

TRANSCRIPT = [
    Message(role="assistant", content="Hi there.", metadata={"node_id": "main"}),
    Message(role="user", content="Can I get a refund?"),
    Message(role="assistant", content="No. Goodbye.", metadata={"node_id": "main"}),
]

FAILED = MetricResult(metric="Offers a refund", passed=False, reasoning="refused")
PASSED = MetricResult(metric="Is polite", passed=True, reasoning="yes")


def _location(anchor: Anchor) -> FaultLocation:
    return FaultLocation(anchor=anchor, relevant_text="Greet the caller.", explanation="why")


def _diagnosis(*locations: FaultLocation, quotes=None) -> DiagnosisResult:
    return DiagnosisResult(
        diagnosis=Diagnosis(
            fault_locations=list(locations)
            or [_location(Anchor(kind=AnchorKind.NODE_PROMPT, node_id="main"))],
            root_cause="Refunds are never mentioned",
            transcript_evidence=quotes
            if quotes is not None
            else [EvidenceQuote(turn_index=2, quote="ASSISTANT: No. Goodbye.")],
        ),
        fix=FixSuggestion(
            changes=[
                PromptChange(
                    anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="main"),
                    original_text="Greet the caller.",
                    proposed_text="Greet the caller and offer refunds.",
                    rationale="r",
                )
            ],
            summary="s",
            confidence=0.8,
        ),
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
def mock_diagnose():
    with patch(
        "voicetest.services.diagnosis.DiagnosisService.diagnose_failure",
        new_callable=AsyncMock,
    ) as mock:
        mock.return_value = _diagnosis()
        yield mock


def _import(services, agent_id, *results: TestResult) -> dict:
    return services.resolve(RunService).import_calls(agent_id, list(results))


def _result(name="call", metrics=(FAILED, PASSED), dynamic_variables=None) -> TestResult:
    return TestResult(
        test_name=name,
        status="fail",
        source_kind="imported",
        transcript=TRANSCRIPT,
        metric_results=list(metrics),
        nodes_visited=["main"],
        dynamic_variables=dynamic_variables or {},
    )


class TestDiagnoseStoredResult:
    async def test_stores_an_open_finding_with_anchors_and_verified_evidence(
        self, services, findings, agent_id, mock_diagnose
    ):
        run = _import(services, agent_id, _result())
        result_id = run["results"][0]["id"]

        outcome = await findings.diagnose(agent_id, result_id=result_id, judge_model="j/m")

        finding = outcome.finding
        assert finding["status"] == "open"
        assert finding["root_cause"] == "Refunds are never mentioned"
        assert finding["judge_model"] == "j/m"
        _agent, _graph, version = services.resolve(AgentVersionService).load(agent_id)
        assert finding["agent_version_id"] == version["id"]
        assert [(a["kind"], a["node_id"]) for a in finding["anchors"]] == [("node_prompt", "main")]
        (evidence,) = finding["evidence"]
        assert evidence["result_id"] == result_id
        assert evidence["metric_key"] == llm_key("Offers a refund")
        assert evidence["quotes"] == [{"turn_index": 2, "quote": "No. Goodbye."}]
        assert outcome.result_id == result_id
        assert outcome.run_id == run["id"]
        assert outcome.fix.changes[0].proposed_text.endswith("offer refunds.")
        assert PHASE_DIAGNOSE in outcome.usage.phases

    async def test_only_failed_metrics_are_diagnosed(
        self, services, findings, agent_id, mock_diagnose
    ):
        run = _import(services, agent_id, _result())

        await findings.diagnose(agent_id, result_id=run["results"][0]["id"])

        kwargs = mock_diagnose.call_args.kwargs
        assert [m.metric for m in kwargs["failed_metrics"]] == ["Offers a refund"]
        assert kwargs["nodes_visited"] == ["main"]
        assert kwargs["test_scenario"] == ""
        assert kwargs["judge_model"] is None

    async def test_rejects_result_without_failed_metrics(
        self, services, findings, agent_id, mock_diagnose
    ):
        run = _import(services, agent_id, _result(metrics=[PASSED]))

        with pytest.raises(NothingToDiagnoseError):
            await findings.diagnose(agent_id, result_id=run["results"][0]["id"])
        mock_diagnose.assert_not_called()

    async def test_rejects_result_of_another_agent(
        self, services, findings, agent_id, mock_diagnose
    ):
        other = services.resolve(AgentService).create_agent(name="Other", config=_CONFIG)["id"]
        run = _import(services, other, _result())

        with pytest.raises(NotFoundError):
            await findings.diagnose(agent_id, result_id=run["results"][0]["id"])

    async def test_passes_dynamic_variables_classified_across_the_run(
        self, services, findings, agent_id, mock_diagnose
    ):
        run = _import(
            services,
            agent_id,
            _result("a", dynamic_variables={"company": "Acme", "plan": "gold"}),
            _result("b", dynamic_variables={"company": "Acme", "plan": "basic"}),
        )

        await findings.diagnose(agent_id, result_id=run["results"][0]["id"])

        context = mock_diagnose.call_args.kwargs["dynamic_variables"]
        assert context.values == {"company": "Acme", "plan": "gold"}
        assert context.origins == {"company": "static", "plan": "generated"}

    async def test_unverified_quotes_are_dropped_and_logged(
        self, services, findings, agent_id, mock_diagnose, caplog
    ):
        mock_diagnose.return_value = _diagnosis(
            quotes=[
                EvidenceQuote(turn_index=1, quote="Can I get a refund?"),
                EvidenceQuote(turn_index=2, quote="We do not do refunds."),
            ]
        )
        run = _import(services, agent_id, _result())

        with caplog.at_level(logging.WARNING, logger="voicetest.services.findings"):
            outcome = await findings.diagnose(agent_id, result_id=run["results"][0]["id"])

        assert outcome.finding["evidence"][0]["quotes"] == [
            {"turn_index": 1, "quote": "Can I get a refund?"}
        ]
        assert "We do not do refunds." in caplog.text

    async def test_anchors_are_completed_and_unknown_ones_dropped(
        self, services, findings, agent_id, mock_diagnose
    ):
        mock_diagnose.return_value = _diagnosis(
            _location(Anchor(kind=AnchorKind.EDGE_CONDITION, node_id="main", target_node_id="end")),
            _location(Anchor(kind=AnchorKind.NODE_PROMPT, node_id="nowhere")),
            _location(Anchor(kind=AnchorKind.NODE_PROMPT)),
            _location(Anchor(kind=AnchorKind.EDGE_CONDITION, node_id="main", edge_id="to_end")),
            _location(Anchor(kind=AnchorKind.DYNAMIC_VARIABLE, variable_name="plan")),
        )
        run = _import(services, agent_id, _result(dynamic_variables={"plan": "gold"}))

        outcome = await findings.diagnose(agent_id, result_id=run["results"][0]["id"])

        anchors = finding_anchors(outcome.finding)
        assert anchors == [
            Anchor(
                kind=AnchorKind.EDGE_CONDITION,
                node_id="main",
                edge_id="to_end",
                target_node_id="end",
            ),
            Anchor(kind=AnchorKind.EDGE_CONDITION, node_id="main", edge_id="to_end"),
            Anchor(
                kind=AnchorKind.DYNAMIC_VARIABLE, variable_name="plan", variable_origin="static"
            ),
        ]


class TestDiagnoseInlineTranscript:
    async def test_stores_transcript_as_imported_result_first(
        self, services, findings, agent_id, mock_diagnose
    ):
        outcome = await findings.diagnose(
            agent_id,
            transcript=TRANSCRIPT,
            metric_results=[FAILED, PASSED],
            nodes_visited=["main"],
            scenario="Wants a refund",
            dynamic_variables={"plan": "gold"},
        )

        run = services.resolve(RunService).get_run(outcome.run_id)
        assert run["purpose"] == "import"
        assert run["completed_at"] is not None
        (stored,) = run["results"]
        assert stored["id"] == outcome.result_id
        assert stored["status"] == "fail"
        assert stored["source_kind"] == "imported"
        assert stored["dynamic_variables"] == {"plan": "gold"}
        assert [m["key"] for m in stored["metrics_json"]] == [
            llm_key("Offers a refund"),
            llm_key("Is polite"),
        ]
        assert outcome.finding["evidence"][0]["result_id"] == stored["id"]
        assert mock_diagnose.call_args.kwargs["test_scenario"] == "Wants a refund"

    async def test_rejects_metrics_without_failures_before_storing(
        self, services, findings, agent_id, mock_diagnose
    ):
        with pytest.raises(NothingToDiagnoseError):
            await findings.diagnose(agent_id, transcript=TRANSCRIPT, metric_results=[PASSED])

        assert services.resolve(RunService).list_runs(agent_id) == []


class TestReadAndTriage:
    @pytest.fixture
    async def finding(self, services, findings, agent_id, mock_diagnose):
        run = _import(services, agent_id, _result())
        outcome = await findings.diagnose(agent_id, result_id=run["results"][0]["id"])
        return outcome.finding

    def test_get_resolves_anchors_against_current_version(self, findings, finding):
        stored = findings.get(finding["id"])

        (anchor,) = stored["anchors"]
        assert anchor["resolution"]["status"] == "resolved"
        assert anchor["resolution"]["text"] == "Greet the caller."
        assert anchor["resolution"]["version_id"] == finding["agent_version_id"]

    def test_anchor_goes_stale_on_a_version_without_its_node(
        self, services, findings, finding, agent_id
    ):
        versions = services.resolve(AgentVersionService)

        def drop_main(graph):
            graph.nodes.pop("main")
            graph.entry_node_id = "end"
            return graph

        _graph, new_version = versions.commit(agent_id, None, drop_main)

        current = findings.get(finding["id"])
        original = findings.get(finding["id"], finding["agent_version_id"])
        assert current["anchors"][0]["resolution"]["status"] == "stale"
        assert current["anchors"][0]["resolution"]["version_id"] == new_version["id"]
        assert original["anchors"][0]["resolution"]["status"] == "resolved"

    def test_get_missing_and_foreign_version(self, services, findings, finding):
        with pytest.raises(NotFoundError):
            findings.get("missing")
        with pytest.raises(NotFoundError):
            findings.get(finding["id"], "missing-version")

    def test_list_for_agent_filters(self, findings, finding, agent_id):
        assert [f["id"] for f in findings.list_for_agent(agent_id)] == [finding["id"]]
        assert findings.list_for_agent(agent_id, statuses=["wont_fix"]) == []
        assert [f["id"] for f in findings.list_for_agent(agent_id, node_id="main")] == [
            finding["id"]
        ]
        assert findings.list_for_agent(agent_id, source_kind="simulated") == []
        assert findings.list_for_agent(agent_id, anchor_kind="snippet") == []

    async def test_person_sets_status_on_several_findings(
        self, services, findings, finding, agent_id, mock_diagnose
    ):
        run = _import(services, agent_id, _result())
        other = (await findings.diagnose(agent_id, result_id=run["results"][0]["id"])).finding

        updated = findings.set_status([finding["id"], other["id"]], "wont_fix", agent_id)

        assert [f["status"] for f in updated] == ["wont_fix", "wont_fix"]

    def test_set_status_rejects_fix_loop_statuses_and_unknown_ids(
        self, findings, finding, agent_id
    ):
        with pytest.raises(InvalidTransitionError):
            findings.set_status([finding["id"]], "fixed")
        with pytest.raises(NotFoundError):
            findings.set_status([finding["id"], "missing"], "wont_fix")
        with pytest.raises(NotFoundError):
            findings.set_status([finding["id"]], "wont_fix", agent_id="another-agent")
        assert findings.get(finding["id"])["status"] == "open"

    def test_fix_loop_lifecycle_and_reopen(self, findings, finding):
        assert findings.advance(finding["id"], "fix_proposed")["status"] == "fix_proposed"
        fixed = findings.advance(finding["id"], "fixed", fixed_by_version_id="v2")
        assert (fixed["status"], fixed["fixed_by_version_id"]) == ("fixed", "v2")
        with pytest.raises(InvalidTransitionError):
            findings.advance(finding["id"], "not_reproduced")

        (reopened,) = findings.set_status([finding["id"]], "open")
        assert (reopened["status"], reopened["fixed_by_version_id"]) == ("open", None)
        assert findings.advance(finding["id"], "not_reproduced")["status"] == "not_reproduced"

    def test_fix_loop_does_not_override_a_person(self, findings, finding):
        findings.set_status([finding["id"]], "false_positive")

        with pytest.raises(InvalidTransitionError):
            findings.advance(finding["id"], "fix_proposed")
