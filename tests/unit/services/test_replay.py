import json

import pytest

from voicetest.engine.session import ConversationRunner
from voicetest.engine.session import ConversationState
from voicetest.llm.usage import PHASE_JUDGE
from voicetest.llm.usage import PHASE_REPLAY
from voicetest.llm.usage import UsageMeter
from voicetest.models.agent import AgentGraph
from voicetest.models.agent import GlobalMetric
from voicetest.models.agent import MetricsConfig
from voicetest.models.results import Message
from voicetest.models.results import MetricResult
from voicetest.models.results import TestResult
from voicetest.models.test_case import RunOptions
from voicetest.models.test_case import TestCase
from voicetest.rsi.metrics import external_metric
from voicetest.services.agents import AgentService
from voicetest.services.replay import Replayer
from voicetest.services.replay import ReplayParams
from voicetest.services.runs import RunService
from voicetest.services.testing.execution import TestExecutionService
from voicetest.settings import DEFAULT_MODEL
from voicetest.web.coordinator import RunCoordinator


_GRAPH = {
    "source_type": "custom",
    "entry_node_id": "main",
    "nodes": {
        "main": {
            "id": "main",
            "state_prompt": "Help {{name}}.",
            "node_type": "conversation",
            "transitions": [],
        }
    },
    "source_metadata": {},
}


def _call(metrics=None, **overrides):
    call = {
        "id": "src-1",
        "test_name": "call_a",
        "status": "imported",
        "source_kind": "imported",
        "transcript_json": [
            {"role": "assistant", "content": "Hi"},
            {"role": "user", "content": "I need help with my account."},
        ],
        "metrics_json": [m.model_dump() for m in metrics or []],
        "dynamic_variables": {"name": "Dana"},
        "judge_input": "transcript",
    }
    call.update(overrides)
    return call


@pytest.fixture
def replayer(container):
    return container.resolve(Replayer)


@pytest.fixture
def graph():
    return AgentGraph.model_validate(_GRAPH)


@pytest.fixture
def captured_runs(monkeypatch):
    runs = []

    async def fake_run(self, test_case, simulator, **kwargs):
        runs.append(self)
        transcript = []
        while (response := await simulator.generate(transcript)) is not None:
            transcript.append(Message(role="user", content=response.message))
            transcript.append(Message(role="assistant", content="Happy to help with your account."))
        state = ConversationState()
        state.transcript = transcript
        state.turn_count = len(transcript) // 2
        state.end_reason = "ended"
        return state

    monkeypatch.setattr(ConversationRunner, "run", fake_run)
    return runs


def _failing(name="Agent offers a refund"):
    return external_metric({"metric": name, "passed": False, "score": 0.1, "threshold": 0.7})


class TestReplayer:
    async def test_dynamic_variables_reach_the_engine(self, replayer, graph, captured_runs):
        await replayer.replay_call(graph, _call(), ReplayParams(options=RunOptions()))

        assert captured_runs[0]._dynamic_variables == {"name": "Dana"}

    async def test_agent_default_model_drives_the_replayed_agent(
        self, replayer, graph, captured_runs
    ):
        graph.default_model = "openai/agent-own"

        await replayer.replay_call(graph, _call(), ReplayParams(options=RunOptions()))

        assert captured_runs[0]._engine.model == "openai/agent-own"

    async def test_global_agent_model_wins_only_with_global_precedence(
        self, replayer, graph, captured_runs
    ):
        graph.default_model = "openai/agent-own"

        await replayer.replay_call(
            graph, _call(), ReplayParams(options=RunOptions(agent_model="openai/global"))
        )
        await replayer.replay_call(
            graph,
            _call(),
            ReplayParams(
                options=RunOptions(agent_model="openai/global", global_model_precedence=True)
            ),
        )

        assert [run._engine.model for run in captured_runs] == [
            "openai/agent-own",
            "openai/global",
        ]

    async def test_replay_without_any_model_uses_the_default(self, replayer, graph, captured_runs):
        await replayer.replay_call(graph, _call(), ReplayParams(options=RunOptions()))

        assert captured_runs[0]._engine.model == DEFAULT_MODEL

    async def test_unjudged_import_stays_imported(self, replayer, graph, captured_runs):
        outcome = await replayer.replay_call(graph, _call(), ReplayParams(options=RunOptions()))

        assert outcome.judged is False
        assert outcome.result.status == "imported"
        assert outcome.result.source_kind == "replay"
        assert outcome.result.source_result_id == "src-1"

    async def test_rule_metrics_are_not_rejudged(self, replayer, graph, captured_runs):
        rule = MetricResult(metric="includes: refund", passed=False, reasoning="")

        outcome = await replayer.replay_call(
            graph,
            _call([rule], status="fail", source_kind="live"),
            ReplayParams(options=RunOptions()),
        )

        assert outcome.judged is False
        assert outcome.result.status == "pass"

    async def test_judged_with_source_metrics(
        self, replayer, graph, captured_runs, scripted_lm, judge_prompts
    ):
        outcome = await replayer.replay_call(
            graph, _call([_failing()]), ReplayParams(options=RunOptions())
        )

        assert outcome.judged is True
        assert outcome.result.status == "pass"
        [metric] = outcome.result.metric_results
        assert (metric.kind, metric.key, metric.metric) == (
            "external",
            "Agent offers a refund",
            "Agent offers a refund",
        )
        assert metric.threshold == 0.7
        assert "Agent offers a refund" in judge_prompts()[0]
        assert "Happy to help with your account." in judge_prompts()[0]

    async def test_global_metric_criterion_comes_from_snapshot(
        self, replayer, graph, captured_runs, scripted_lm, judge_prompts
    ):
        stale = MetricResult(
            metric="[politeness]",
            passed=False,
            reasoning="",
            kind="global",
            key="global:politeness",
            criterion="Old wording",
        )
        snapshot = MetricsConfig(
            threshold=0.5,
            global_metrics=[
                GlobalMetric(name="politeness", criteria="Agent is polite", threshold=0.9)
            ],
        )

        outcome = await replayer.replay_call(
            graph, _call([stale]), ReplayParams(options=RunOptions(), metrics_snapshot=snapshot)
        )

        [metric] = outcome.result.metric_results
        assert metric.criterion == "Agent is polite"
        assert metric.threshold == 0.9
        assert "Agent is polite" in judge_prompts()[0]

    async def test_failed_replay_is_an_error_outcome(self, replayer, graph, monkeypatch):
        async def crash(self, test_case, simulator, **kwargs):
            raise RuntimeError("engine down")

        monkeypatch.setattr(ConversationRunner, "run", crash)

        outcome = await replayer.replay_call(graph, _call(), ReplayParams(options=RunOptions()))

        assert outcome.error == "engine down"
        assert outcome.result.status == "error"

    async def test_recorded_tool_call_marks_divergence(self, replayer, graph, captured_runs):
        call = _call(
            transcript_json=[
                {"role": "assistant", "content": "Hi"},
                {"role": "user", "content": "Look me up."},
                {"role": "assistant", "content": "One moment."},
                {"role": "tool", "content": "lookup", "metadata": {"tool_name": "lookup"}},
            ]
        )

        outcome = await replayer.replay_call(graph, call, ReplayParams(options=RunOptions()))

        assert outcome.tool_call.turn == 2

    async def test_simulated_result_is_rerun_from_its_test_case(
        self, graph, container, monkeypatch
    ):
        test_case = TestCase(name="Refund", user_prompt="Ask for a refund", metrics=["Refunds"])
        reran = []

        async def run_test(self, graph, case, options=None, metrics_config=None, **kwargs):
            reran.append((case, options))
            return TestResult(test_name=case.name, status="fail", metric_results=[_failing()])

        monkeypatch.setattr(TestExecutionService, "run_test", run_test)
        replayer = Replayer(container.resolve(TestExecutionService), lambda _id: test_case)

        outcome = await replayer.replay_call(
            graph,
            _call(source_kind="simulated", test_case_id="tc-1"),
            ReplayParams(options=RunOptions(audio_eval=True), start_speaker="user"),
        )

        assert reran[0][0] is test_case
        assert reran[0][1].audio_eval is False
        assert reran[0][1].start_speaker == "user"
        assert outcome.result.status == "fail"
        assert outcome.result.source_kind == "replay"
        assert outcome.result.source_result_id == "src-1"

    async def test_meter_counts_replay_and_judge_phases(
        self, replayer, graph, captured_runs, scripted_lm
    ):
        meter = UsageMeter()

        await replayer.replay_call(
            graph, _call([_failing()]), ReplayParams(options=RunOptions(), meter=meter)
        )

        phases = meter.report().phases
        assert phases[PHASE_JUDGE].calls == 1
        assert phases[PHASE_REPLAY].calls == 0


_AGENT = {**_GRAPH}


@pytest.fixture
def agent_id(tmp_path, monkeypatch, container):
    monkeypatch.setenv("VOICETEST_LINKED_AGENTS", "")
    monkeypatch.chdir(tmp_path)
    return container.resolve(AgentService).create_agent(name="Replay", config=_AGENT)["id"]


def _source_run(runs, agent_id, metrics=None):
    result = TestResult(
        test_name="call_a",
        status="imported",
        source_kind="imported",
        transcript=[
            Message(role="assistant", content="Hi"),
            Message(role="user", content="I need help with my account."),
        ],
        dynamic_variables={"name": "Dana"},
        call_ref="call_a",
    )
    return runs.import_calls(agent_id, [result], {"call_a": metrics} if metrics else None)


class TestReplayJob:
    async def test_run_is_active_until_executed_and_broadcasts_progress(
        self, container, agent_id, captured_runs, monkeypatch
    ):
        runs = container.resolve(RunService)
        coordinator = container.resolve(RunCoordinator)
        events = []

        async def record(run_id, event):
            events.append(event["type"])

        monkeypatch.setattr(coordinator, "broadcast", record)
        source = _source_run(runs, agent_id)

        job = runs.start_replay(source["id"])
        pending = runs.get_run(job.run_id)

        assert coordinator.is_active(job.run_id)
        assert pending["completed_at"] is None
        assert [r["status"] for r in pending["results"]] == ["running"]

        await runs.execute_replay(job)

        replay = runs.get_run(job.run_id)
        assert not coordinator.is_active(job.run_id)
        assert replay["completed_at"] is not None
        assert replay["results"][0]["status"] == "imported"
        assert events[0] == "test_started"
        assert events[-2:] == ["test_completed", "run_completed"]

    async def test_judged_replay_of_imported_failure(
        self, container, agent_id, captured_runs, scripted_lm
    ):
        runs = container.resolve(RunService)
        source = _source_run(runs, agent_id, [_failing()])

        replay = await runs.replay_run(source["id"])

        [result] = replay["results"]
        assert result["status"] == "pass"
        assert result["metrics_json"][0]["kind"] == "external"
        assert result["source_result_id"] == source["results"][0]["id"]
        assert result["call_ref"] == "call_a"
        assert result["dynamic_variables"] == {"name": "Dana"}

    async def test_cancelled_run_marks_results_cancelled(self, container, agent_id, captured_runs):
        runs = container.resolve(RunService)
        coordinator = container.resolve(RunCoordinator)
        source = _source_run(runs, agent_id)
        job = runs.start_replay(source["id"])
        coordinator.cancel_run(job.run_id)

        await runs.execute_replay(job)

        assert runs.get_run(job.run_id)["results"][0]["status"] == "cancelled"
        assert captured_runs == []


class TestReplayEndpoint:
    def test_in_flight_replay_is_not_orphaned(self, db_client, monkeypatch):
        container = db_client.app.state.container
        agent_id = container.resolve(AgentService).create_agent(name="R", config=_AGENT)["id"]
        runs = container.resolve(RunService)
        source = _source_run(runs, agent_id)
        job = runs.start_replay(source["id"])

        run = db_client.get(f"/api/runs/{job.run_id}").json()

        assert run["completed_at"] is None
        assert run["results"][0]["status"] == "running"
        container.resolve(RunCoordinator).end(job.run_id)

    def test_replay_returns_new_run_id_and_completes_in_background(self, db_client, captured_runs):
        container = db_client.app.state.container
        agent_id = container.resolve(AgentService).create_agent(name="R", config=_AGENT)["id"]
        source = _source_run(container.resolve(RunService), agent_id)

        response = db_client.post(f"/api/runs/{source['id']}/replay", json={})

        assert response.status_code == 200, response.text
        body = response.json()
        assert set(body) == {"id", "agent_id", "started_at", "test_count", "concurrency"}
        replay = db_client.get(f"/api/runs/{body['id']}").json()
        assert replay["purpose"] == "replay"
        assert replay["completed_at"] is not None
        assert json.dumps(replay["results"][0]["dynamic_variables"]) == '{"name": "Dana"}'
