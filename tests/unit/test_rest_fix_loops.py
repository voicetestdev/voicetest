import asyncio
from datetime import UTC
from datetime import datetime
from datetime import timedelta
import json
from typing import Any
from typing import cast

from click.testing import CliRunner
import pytest
from starlette.requests import Request

from voicetest.cli import main
from voicetest.models.agent import AgentGraph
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
from voicetest.services import build_app_services
from voicetest.services.agents import AgentService
from voicetest.services.diagnosis import DiagnosisService
from voicetest.services.findings import FindingService
from voicetest.services.fix_loops import DbFixStore
from voicetest.services.fix_loops import FixLoopService
from voicetest.services.replay import Replayer
from voicetest.services.replay import ReplayOutcome
from voicetest.services.runs import RunService
from voicetest.storage.repositories import FixLoopRepository
from voicetest.web import rest
from voicetest.web.feeds import RunFeed


GRAPH = AgentGraph.model_validate(
    {
        "source_type": "custom",
        "entry_node_id": "main",
        "nodes": {
            "main": {
                "id": "main",
                "state_prompt": "Greet the caller.",
                "node_type": "conversation",
                "transitions": [],
            }
        },
        "source_metadata": {"general_prompt": "Be kind."},
    }
)

REFUND = "Offers a refund"
POLITE = "Is polite"
WARM = "Greet the caller warmly."
REFUNDS = "Greet the caller and offer refunds."

TRANSCRIPT = [
    Message(role="assistant", content="Hi there.", metadata={"node_id": "main"}),
    Message(role="user", content="Can I get a refund?"),
    Message(role="assistant", content="No. Goodbye.", metadata={"node_id": "main"}),
]


def _metric(name: str, passed: bool) -> MetricResult:
    return MetricResult(metric=name, passed=passed, reasoning="r", threshold=0.7)


def _change(proposed: str, original: str = "Greet the caller.") -> PromptChange:
    return PromptChange(
        anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="main"),
        original_text=original,
        proposed_text=proposed,
        rationale="r",
    )


def _fix(proposed: str) -> FixSuggestion:
    return FixSuggestion(changes=[_change(proposed)], summary=proposed, confidence=0.5)


DIAGNOSIS = DiagnosisResult(
    diagnosis=Diagnosis(
        fault_locations=[
            FaultLocation(
                anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="main"),
                relevant_text="Greet the caller.",
                explanation="Never mentions refunds",
            )
        ],
        root_cause="Refunds are never offered",
        transcript_evidence=[EvidenceQuote(turn_index=2, quote="ASSISTANT: No. Goodbye.")],
    ),
    fix=_fix(WARM),
)


def _refund_behaviour(prompt: str, call: dict) -> list[MetricResult]:
    if call.get("test_name") == "other":
        return [_metric(POLITE, True)]
    return [_metric(REFUND, "refunds" in prompt), _metric(POLITE, True)]


@pytest.fixture
def replays(monkeypatch):
    state: dict[str, Any] = {"behaviour": _refund_behaviour, "hook": None, "calls": []}

    async def replay_call(self, graph, call, params, on_turn=None):
        prompt = graph.nodes["main"].state_prompt
        state["calls"].append((prompt, call["id"]))
        if state["hook"] is not None:
            await state["hook"](prompt, call)
        metrics = state["behaviour"](prompt, call)
        result = TestResult(
            test_name=f"Replay of {call.get('test_name')}",
            status="pass" if all(m.passed for m in metrics) else "fail",
            source_kind="replay",
            transcript=TRANSCRIPT,
            metric_results=metrics,
            source_result_id=call["id"],
        )
        return ReplayOutcome(source_result_id=call["id"], result=result, judged=True)

    monkeypatch.setattr(Replayer, "replay_call", replay_call)
    return state


@pytest.fixture
def revisions(monkeypatch):
    queue: list[FixSuggestion] = []

    async def revise_fix(self, graph, diagnosis, attempts, **kwargs):
        return queue.pop(0)

    async def suggest_fix(self, graph, diagnosis, failed_metrics, **kwargs):
        return _fix(WARM)

    async def diagnose_failure(self, *args, **kwargs):
        return DIAGNOSIS

    monkeypatch.setattr(DiagnosisService, "revise_fix", revise_fix)
    monkeypatch.setattr(DiagnosisService, "suggest_fix", suggest_fix)
    monkeypatch.setattr(DiagnosisService, "diagnose_failure", diagnose_failure)
    return queue


@pytest.fixture
def agent_id(make_agent):
    return make_agent(graph=GRAPH)["id"]


@pytest.fixture
def imported(resolved, agent_id):
    run = resolved(RunService).import_calls(
        agent_id,
        [
            TestResult(
                test_name="call",
                status="fail",
                source_kind="imported",
                transcript=TRANSCRIPT,
                metric_results=[_metric(REFUND, False), _metric(POLITE, True)],
            ),
            TestResult(
                test_name="other",
                status="pass",
                source_kind="imported",
                transcript=TRANSCRIPT,
                metric_results=[_metric(POLITE, True)],
            ),
        ],
    )
    return run


@pytest.fixture
def finding(resolved, agent_id, imported, revisions):
    target = next(r for r in imported["results"] if r["test_name"] == "call")
    outcome = asyncio.run(resolved(FindingService).diagnose(agent_id, result_id=target["id"]))
    return outcome.finding


def _start(db_client, agent_id, **body):
    response = db_client.post(f"/api/agents/{agent_id}/fix-loops", json=body)
    assert response.status_code == 200, response.text
    return response.json()


def _loop(db_client, loop_id):
    response = db_client.get(f"/api/fix-loops/{loop_id}")
    assert response.status_code == 200, response.text
    return response.json()


class TestStartFixLoop:
    def test_runs_in_the_background_and_records_runs_and_attempts(
        self, db_client, agent_id, finding, replays, revisions, resolved
    ):
        revisions.append(_fix(REFUNDS))

        started = _start(db_client, agent_id, finding_id=finding["id"])
        loop = _loop(db_client, started["id"])

        assert started["status"] == "queued"
        assert loop["status"] == "completed"
        assert loop["verdict"] == "fixed"
        assert loop["stop_reason"] == "fixed"
        assert loop["cache_enabled"] is True
        assert loop["finding"]["id"] == finding["id"]
        assert loop["finding"]["status"] == "fix_proposed"
        assert [a["verdict"] for a in loop["attempts"]] == ["no_change", "fixed"]
        assert len(loop["evaluation_set"]["included_result_ids"]) == 2

        baseline = db_client.get(f"/api/runs/{loop['baseline_run_id']}").json()
        assert baseline["purpose"] == "fix_baseline"
        assert baseline["agent_version_id"] == loop["base_version_id"]
        assert baseline["completed_at"] is not None
        attempt = loop["attempts"][1]
        patched = db_client.get(f"/api/runs/{attempt['run_id']}").json()
        assert patched["purpose"] == "fix_attempt"
        assert patched["agent_version_id"] == attempt["candidate_version_id"]
        assert {r["source_result_id"] for r in patched["results"]} == {
            c["source_result_id"] for c in attempt["outcomes"]
        }
        version = db_client.get(f"/api/agent-versions/{attempt['candidate_version_id']}").json()
        assert version["kind"] == "candidate"
        assert set(attempt["usage"]["phases"]) >= {"revise"}

    def test_save_on_fixed_makes_the_fix_current_and_marks_the_finding_fixed(
        self, db_client, agent_id, finding, replays, revisions, resolved
    ):
        revisions.append(_fix(REFUNDS))

        started = _start(db_client, agent_id, finding_id=finding["id"], save_on_fixed=True)
        loop = _loop(db_client, started["id"])

        saved = loop["attempts"][-1]["saved_version_id"]
        assert saved is not None
        assert loop["finding"]["status"] == "fixed"
        assert loop["finding"]["fixed_by_version_id"] == saved
        _agent, graph = resolved(AgentService).load_graph(agent_id)
        assert graph.nodes["main"].state_prompt == REFUNDS

    def test_not_reproduced_when_the_baseline_replay_passes(
        self, db_client, agent_id, finding, replays
    ):
        replays["behaviour"] = lambda prompt, call: [_metric(REFUND, True), _metric(POLITE, True)]

        loop = _loop(db_client, _start(db_client, agent_id, finding_id=finding["id"])["id"])

        assert loop["verdict"] == "not_reproduced"
        assert loop["attempts"] == []
        assert loop["finding"]["status"] == "not_reproduced"

    def test_from_a_diagnose_request_uses_the_diagnosis_suggestion(
        self, db_client, agent_id, imported, replays, revisions, monkeypatch
    ):
        async def no_suggest(*args, **kwargs):
            raise AssertionError("suggest_fix should not be called")

        monkeypatch.setattr(DiagnosisService, "suggest_fix", no_suggest)
        revisions.append(_fix(REFUNDS))
        target = next(r for r in imported["results"] if r["test_name"] == "call")

        started = _start(db_client, agent_id, diagnose={"result_id": target["id"]})
        loop = _loop(db_client, started["id"])

        assert loop["attempts"][0]["summary"] == WARM
        assert loop["verdict"] == "fixed"
        assert loop["usage"]["phases"]["diagnose"]["calls"] >= 0

    def test_dry_run_estimates_without_running(
        self, db_client, agent_id, finding, replays, resolved
    ):
        response = db_client.post(
            f"/api/agents/{agent_id}/fix-loops",
            json={"finding_id": finding["id"], "dry_run": True, "max_iterations": 2},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["dry_run"] is True
        assert body["calls"] == 2
        per_replay = (2 + 2) + (2 + 1)
        assert body["estimated_llm_calls"] == per_replay + 2 * (per_replay + 1)
        assert replays["calls"] == []
        assert db_client.get(f"/api/agents/{agent_id}/fix-loops").json() == []

    def test_dry_run_narrowed_to_the_targets(self, db_client, agent_id, finding):
        body = db_client.post(
            f"/api/agents/{agent_id}/fix-loops",
            json={"finding_id": finding["id"], "dry_run": True, "include_other_calls": False},
        ).json()

        assert body["evaluation_set"]["included_result_ids"] == [
            finding["evidence"][0]["result_id"]
        ]

    def test_dry_run_samples_other_calls_down_to_max_calls(self, db_client, agent_id, finding):
        body = db_client.post(
            f"/api/agents/{agent_id}/fix-loops",
            json={"finding_id": finding["id"], "dry_run": True, "max_calls": 1},
        ).json()

        evaluation = body["evaluation_set"]
        assert body["calls"] == 1
        assert evaluation["included_result_ids"] == evaluation["target_result_ids"]
        assert len(evaluation["sampled_out_result_ids"]) == 1

    def test_refuses_targets_that_cannot_be_rejudged(
        self, db_client, agent_id, resolved, revisions
    ):
        run = resolved(RunService).import_calls(
            agent_id,
            [
                TestResult(
                    test_name="call",
                    status="fail",
                    source_kind="imported",
                    transcript=TRANSCRIPT,
                    metric_results=[
                        MetricResult(metric="includes: refund", passed=False, reasoning="")
                    ],
                )
            ],
        )
        outcome = asyncio.run(
            resolved(FindingService).diagnose(agent_id, result_id=run["results"][0]["id"])
        )

        response = db_client.post(
            f"/api/agents/{agent_id}/fix-loops", json={"finding_id": outcome.finding["id"]}
        )

        assert response.status_code == 400
        assert "includes: refund" in response.json()["detail"]

    def test_needs_exactly_one_source(self, db_client, agent_id):
        response = db_client.post(f"/api/agents/{agent_id}/fix-loops", json={})

        assert response.status_code == 422

    def test_unknown_finding_is_404(self, db_client, agent_id):
        response = db_client.post(
            f"/api/agents/{agent_id}/fix-loops", json={"finding_id": "missing"}
        )

        assert response.status_code == 404

    def test_publishes_fix_loop_updated_on_the_runs_feed(
        self, db_client, agent_id, finding, replays, revisions, monkeypatch
    ):
        events = []
        monkeypatch.setattr(RunFeed, "publish", lambda self, agent, data: events.append(data))
        revisions.append(_fix(REFUNDS))

        loop_id = _start(db_client, agent_id, finding_id=finding["id"])["id"]

        updates = [e for e in events if e["type"] == "fix_loop_updated"]
        assert {e["fix_loop_id"] for e in updates} == {loop_id}
        assert [e["status"] for e in updates][0] == "queued"
        assert updates[-1] == {
            "type": "fix_loop_updated",
            "fix_loop_id": loop_id,
            "finding_id": finding["id"],
            "status": "completed",
            "verdict": "fixed",
            "attempts": 2,
            "max_iterations": 3,
        }


class TestFixLoopLifecycle:
    def test_list_filters_by_status(self, db_client, agent_id, finding, replays, revisions):
        revisions.append(_fix(REFUNDS))
        loop_id = _start(db_client, agent_id, finding_id=finding["id"])["id"]

        completed = db_client.get(f"/api/agents/{agent_id}/fix-loops?status=completed").json()
        running = db_client.get(f"/api/agents/{agent_id}/fix-loops?status=running").json()

        assert [loop["id"] for loop in completed] == [loop_id]
        assert completed[0]["attempts"] == []
        assert running == []

    def test_cancel_mid_loop_stops_before_the_next_replay(
        self, db_client, agent_id, finding, replays, revisions, resolved
    ):
        revisions.extend([_fix(REFUNDS)])

        async def cancel_on_first_replay(prompt, call):
            service = resolved(FixLoopService)
            for loop in service.list_for_agent(agent_id, ["running"]):
                service.cancel(loop.id)

        replays["hook"] = cancel_on_first_replay

        loop = _loop(db_client, _start(db_client, agent_id, finding_id=finding["id"])["id"])

        assert loop["status"] == "cancelled"
        assert loop["stop_reason"] == "cancelled"
        assert loop["attempts"] == []
        assert {prompt for prompt, _ in replays["calls"]} == {"Greet the caller."}

    def test_cancel_a_finished_loop_leaves_it_unchanged(
        self, db_client, agent_id, finding, replays, revisions
    ):
        revisions.append(_fix(REFUNDS))
        loop_id = _start(db_client, agent_id, finding_id=finding["id"])["id"]

        response = db_client.delete(f"/api/fix-loops/{loop_id}")

        assert response.status_code == 200
        assert response.json()["status"] == "completed"

    def test_cancelling_is_stored_so_other_processes_see_it(
        self, db_client, agent_id, finding, resolved
    ):
        repo = resolved(FixLoopRepository)
        repo.create("elsewhere", agent_id, finding["id"], status="running")
        repo.update("elsewhere", heartbeat_at=datetime.now(UTC))

        response = db_client.delete("/api/fix-loops/elsewhere")

        assert response.json()["status"] == "cancelling"
        assert repo.get_status("elsewhere") == "cancelling"

    def test_stale_loop_is_marked_orphaned_on_get(self, db_client, agent_id, finding, resolved):
        repo = resolved(FixLoopRepository)
        repo.create("stale", agent_id, finding["id"], status="running")
        repo.update("stale", heartbeat_at=datetime.now(UTC) - timedelta(hours=1))

        loop = _loop(db_client, "stale")

        assert loop["status"] == "error"
        assert "orphaned" in loop["error"]
        assert loop["completed_at"] is not None

    def test_fresh_loop_in_another_process_is_not_orphaned(
        self, db_client, agent_id, finding, resolved
    ):
        repo = resolved(FixLoopRepository)
        repo.create("fresh", agent_id, finding["id"], status="running")
        repo.update("fresh", heartbeat_at=datetime.now(UTC))

        assert _loop(db_client, "fresh")["status"] == "running"

    def test_source_run_cannot_be_deleted_while_a_loop_uses_it(
        self, db_client, agent_id, imported, finding, resolved
    ):
        repo = resolved(FixLoopRepository)
        repo.create("busy", agent_id, finding["id"], status="running")
        repo.update("busy", heartbeat_at=datetime.now(UTC))

        blocked = db_client.delete(f"/api/runs/{imported['id']}")
        repo.update("busy", status="completed")
        allowed = db_client.delete(f"/api/runs/{imported['id']}")

        assert blocked.status_code == 400
        assert "fix loop" in blocked.json()["detail"]
        assert allowed.status_code == 200

    def test_unknown_loop_is_404(self, db_client):
        fetched = db_client.get("/api/fix-loops/missing")
        cancelled = db_client.delete("/api/fix-loops/missing")

        assert fetched.status_code == 404
        assert cancelled.status_code == 404

    def test_fix_runs_are_not_orphaned_while_the_loop_fills_them(
        self, db_client, agent_id, finding, replays, revisions, monkeypatch
    ):
        revisions.append(_fix(REFUNDS))
        run_ids: list[str] = []
        seen: list[dict] = []
        real_start_run = DbFixStore.start_run

        def start_run(self, purpose, version_id, calls):
            run_id = real_start_run(self, purpose, version_id, calls)
            run_ids.append(cast(str, run_id))
            return run_id

        async def open_run(prompt, call):
            request = Request({"type": "http", "app": db_client.app, "headers": []})
            seen.append(await rest.get_run(run_ids[-1], request))

        monkeypatch.setattr(DbFixStore, "start_run", start_run)
        replays["hook"] = open_run

        _start(db_client, agent_id, finding_id=finding["id"])

        assert seen
        for run in seen:
            assert run["completed_at"] is None
            assert all(r["status"] != "error" for r in run["results"])


class TestSaveAttempt:
    def _fixed_attempt(self, db_client, agent_id, finding_id, revisions) -> dict:
        revisions.append(_fix(REFUNDS))
        loop = _loop(db_client, _start(db_client, agent_id, finding_id=finding_id)["id"])
        return loop["attempts"][-1]

    def test_saves_without_rebase(self, db_client, agent_id, finding, replays, revisions, resolved):
        attempt = self._fixed_attempt(db_client, agent_id, finding["id"], revisions)

        response = db_client.post(f"/api/fix-attempts/{attempt['id']}/save")

        assert response.status_code == 200
        body = response.json()
        assert body["rebased"] is False
        assert body["attempt"]["needs_recheck"] is False
        assert body["attempt"]["saved_version_id"] == body["version"]["id"]
        assert body["version"]["origin"] == "fix"
        assert body["version"]["fix_attempt_id"] == attempt["id"]
        _agent, graph = resolved(AgentService).load_graph(agent_id)
        assert graph.nodes["main"].state_prompt == REFUNDS
        assert db_client.get(f"/api/findings/{finding['id']}").json()["status"] == "fixed"
        listed = db_client.get(f"/api/agents/{agent_id}/versions").json()
        assert listed[0]["id"] == body["version"]["id"]
        assert listed[0]["finding_id"] == finding["id"]
        assert listed[-1]["finding_id"] is None

    def test_rebases_onto_a_newer_version_and_marks_a_recheck(
        self, db_client, agent_id, finding, replays, revisions, resolved
    ):
        attempt = self._fixed_attempt(db_client, agent_id, finding["id"], revisions)
        resolved(AgentService).update_metadata(agent_id, {"general_prompt": "Be very kind."})

        body = db_client.post(f"/api/fix-attempts/{attempt['id']}/save").json()

        assert body["rebased"] is True
        assert body["attempt"]["needs_recheck"] is True
        _agent, graph = resolved(AgentService).load_graph(agent_id)
        assert graph.nodes["main"].state_prompt == REFUNDS
        assert graph.source_metadata["general_prompt"] == "Be very kind."

    def test_conflict_lists_the_changes_that_no_longer_apply(
        self, db_client, agent_id, finding, replays, revisions, resolved
    ):
        attempt = self._fixed_attempt(db_client, agent_id, finding["id"], revisions)
        resolved(AgentService).update_prompt(
            agent_id, "Say hello.", Anchor(kind=AnchorKind.NODE_PROMPT, node_id="main")
        )

        response = db_client.post(f"/api/fix-attempts/{attempt['id']}/save")

        assert response.status_code == 409
        (skipped,) = response.json()["skipped"]
        assert skipped["change"]["proposed_text"] == REFUNDS
        assert resolved(AgentService).load_graph(agent_id)[1].nodes["main"].state_prompt == (
            "Say hello."
        )

    def test_unknown_attempt_is_404(self, db_client):
        assert db_client.post("/api/fix-attempts/missing/save").status_code == 404


def test_cli_and_server_give_the_same_verdicts(
    db_client, agent_id, imported, replays, revisions, tmp_path
):
    def behaviour(prompt, call):
        name = call.get("test_name") or ""
        if "other" in name:
            return [_metric(POLITE, "refunds" not in prompt)]
        return [_metric(REFUND, "refunds" in prompt), _metric(POLITE, True)]

    replays["behaviour"] = behaviour
    revisions.extend([_fix(REFUNDS), _fix(REFUNDS)])
    target = next(r for r in imported["results"] if r["test_name"] == "call")
    loop = _loop(
        db_client,
        _start(db_client, agent_id, diagnose={"result_id": target["id"]}, max_iterations=2)["id"],
    )

    agent_path = tmp_path / "agent.json"
    agent_path.write_text(GRAPH.model_dump_json())
    tests_path = tmp_path / "tests.json"
    tests_path.write_text("[]")
    results_path = tmp_path / "results.json"
    results_path.write_text(
        json.dumps(
            [
                TestResult(
                    test_name=r["test_name"],
                    status=r["status"],
                    source_kind="imported",
                    transcript=[Message.model_validate(m) for m in r["transcript_json"]],
                    metric_results=[MetricResult.model_validate(m) for m in r["metrics_json"]],
                ).model_dump(mode="json")
                for r in imported["results"]
            ]
        )
    )
    revisions.extend([_fix(REFUNDS), _fix(REFUNDS)])
    cli = CliRunner().invoke(
        main,
        [
            "--json",
            "diagnose",
            "-a",
            str(agent_path),
            "-t",
            str(tests_path),
            "-r",
            str(results_path),
            "--auto-fix",
            "--max-iterations",
            "2",
        ],
    )
    output = json.loads(cli.output[cli.output.index("{") :])

    def outcomes(calls):
        return [(m["metric"], m["outcome"], m["target"]) for c in calls for m in c["metrics"]]

    assert output["verdict"] == loop["verdict"]
    assert [a["verdict"] for a in output["fix_attempts"]] == [
        a["verdict"] for a in loop["attempts"]
    ]
    assert [a["verdict"] for a in loop["attempts"]] == ["no_change", "regressed"]
    for cli_attempt, server_attempt in zip(output["fix_attempts"], loop["attempts"], strict=True):
        assert outcomes(cli_attempt["calls"]) == outcomes(server_attempt["outcomes"])
    assert llm_key(REFUND) in {o["key"] for o in output["fix_attempts"][0]["outcomes"]}
    assert cli.exit_code == 1


def test_real_replay_with_scripted_lm_reports_not_reproduced(
    db_client, agent_id, finding, scripted_lm
):
    loop = _loop(db_client, _start(db_client, agent_id, finding_id=finding["id"])["id"])

    assert loop["status"] == "completed", loop["error"]
    assert loop["verdict"] == "not_reproduced"
    baseline = db_client.get(f"/api/runs/{loop['baseline_run_id']}").json()
    assert {r["status"] for r in baseline["results"]} == {"pass"}
    assert loop["usage"]["phases"]["judge"]["calls"] >= 2


class TestCliFixLoop:
    def test_runs_in_the_foreground_and_saves_a_fixed_attempt(
        self, db_client, agent_id, finding, replays, revisions, resolved
    ):
        revisions.append(_fix(REFUNDS))

        result = CliRunner().invoke(
            main,
            ["--json", "fix-loop", agent_id, "--finding", finding["id"], "--save"],
            obj={"services": build_app_services(db_client.app.state.container)},
        )

        assert result.exit_code == 0, result.output
        loop = json.loads(result.output[result.output.index("{") :])
        assert loop["verdict"] == "fixed"
        assert loop["finding"]["status"] == "fixed"
        _agent, graph = resolved(AgentService).load_graph(agent_id)
        assert graph.nodes["main"].state_prompt == REFUNDS

    def test_exits_with_an_error_when_not_fixed(
        self, db_client, agent_id, finding, replays, revisions
    ):
        revisions.append(_fix(WARM.replace("warmly", "kindly")))

        result = CliRunner().invoke(
            main,
            ["fix-loop", agent_id, "--finding", finding["id"], "--max-iterations", "2"],
            obj={"services": build_app_services(db_client.app.state.container)},
        )

        assert result.exit_code == 1
        assert "Verdict: no_change" in result.output

    def test_help_warns_about_the_server_holding_the_database(self):
        result = CliRunner().invoke(main, ["fix-loop", "--help"])

        assert result.exit_code == 0
        assert "voicetest serve" in result.output
