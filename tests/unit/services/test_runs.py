"""Tests for voicetest.services.runs module."""

import asyncio

import pytest

from voicetest.engine.session import ConversationState
from voicetest.models.events import JUDGE_INPUT_EVENTS
from voicetest.models.results import Message
from voicetest.models.results import MetricResult
from voicetest.models.test_case import RunOptions
from voicetest.models.test_case import TestCase
from voicetest.services.agents import AgentService
from voicetest.services.replay import _recorded_start_speaker
from voicetest.services.runs import RunService
from voicetest.services.settings import SettingsService
from voicetest.services.testing.cases import TestCaseService


_AGENT_CONFIG = {
    "source_type": "custom",
    "entry_node_id": "main",
    "nodes": {
        "main": {
            "id": "main",
            "state_prompt": "Hello.",
            "node_type": "conversation",
            "transitions": [],
        }
    },
    "source_metadata": {},
}


@pytest.fixture
def svc(tmp_path, monkeypatch, container):
    """RunService backed by an isolated temp database."""
    monkeypatch.setenv("VOICETEST_LINKED_AGENTS", "")
    monkeypatch.chdir(tmp_path)
    return container.resolve(RunService)


@pytest.fixture
def agent_id(tmp_path, monkeypatch, container):
    """Create a temp agent and return its ID."""
    monkeypatch.setenv("VOICETEST_LINKED_AGENTS", "")
    monkeypatch.chdir(tmp_path)

    agent_svc = container.resolve(AgentService)
    created = agent_svc.create_agent(name="Run Agent", config=_AGENT_CONFIG)
    return created["id"]


class TestCreateRun:
    def test_creates_run(self, agent_id, svc):
        run = svc.create_run(agent_id)
        assert "id" in run
        assert run["agent_id"] == agent_id

    def test_run_has_started_at(self, agent_id, svc):
        run = svc.create_run(agent_id)
        assert run["started_at"] is not None
        assert run["completed_at"] is None


class TestListRuns:
    def test_empty(self, agent_id, svc):
        assert svc.list_runs(agent_id) == []

    def test_lists_after_create(self, agent_id, svc):
        svc.create_run(agent_id)
        runs = svc.list_runs(agent_id)
        assert len(runs) == 1

    def test_pages_newest_first_without_overlap(self, agent_id, svc):
        created = [svc.create_run(agent_id)["id"] for _ in range(5)]

        first = svc.list_runs(agent_id, limit=2)
        second = svc.list_runs(agent_id, limit=2, offset=2)
        rest = svc.list_runs(agent_id, limit=2, offset=4)

        paged = [r["id"] for r in first + second + rest]
        assert paged == [r["id"] for r in svc.list_runs(agent_id, limit=10)]
        assert sorted(paged) == sorted(created)


class TestCountRuns:
    def test_counts_beyond_page_size(self, agent_id, svc):
        for _ in range(55):
            svc.create_run(agent_id)

        assert len(svc.list_runs(agent_id)) == 50
        assert svc.count_runs(agent_id) == 55

    def test_counts_only_this_agent(self, agent_id, svc, container):
        other = container.resolve(AgentService).create_agent(name="Other", config=_AGENT_CONFIG)
        svc.create_run(agent_id)
        svc.create_run(other["id"])

        assert svc.count_runs(agent_id) == 1


class TestFixRunsHidden:
    @pytest.fixture
    def run_ids(self, agent_id, svc):
        return {
            purpose: svc.create_run(agent_id, purpose=purpose)["id"]
            for purpose in (None, "test", "import", "fix_baseline", "fix_attempt")
        }

    def test_list_and_count_leave_out_fix_runs_by_default(self, agent_id, svc, run_ids):
        listed = {r["id"] for r in svc.list_runs(agent_id)}

        assert listed == {run_ids[None], run_ids["test"], run_ids["import"]}
        assert svc.count_runs(agent_id) == 3

    def test_include_fix_runs_lists_every_run(self, agent_id, svc, run_ids):
        listed = {r["id"] for r in svc.list_runs(agent_id, include_fix_runs=True)}

        assert listed == set(run_ids.values())
        assert svc.count_runs(agent_id, include_fix_runs=True) == 5


class TestGetRun:
    def test_get_existing(self, agent_id, svc):
        created = svc.create_run(agent_id)
        run = svc.get_run(created["id"])
        assert run is not None
        assert run["id"] == created["id"]

    def test_get_nonexistent(self, svc):
        assert svc.get_run("nonexistent") is None


class TestDeleteRun:
    def test_delete(self, agent_id, svc):
        created = svc.create_run(agent_id)
        svc.delete_run(created["id"])
        assert svc.get_run(created["id"]) is None


class TestCompleteRun:
    def test_complete(self, agent_id, svc):
        created = svc.create_run(agent_id)
        svc.complete(created["id"])
        run = svc.get_run(created["id"])
        assert run["completed_at"] is not None


_FOUR_TURN_TRANSCRIPT = [
    Message(role="assistant", content="Hi, how can I help?"),
    Message(role="user", content="I need to cancel."),
    Message(role="assistant", content="What's the order id?"),
    Message(role="user", content="ORD-99"),
]


class TestImportCalls:
    def test_imports_one_call(self, agent_id, imported_test_result, svc):
        run = svc.import_calls(agent_id, [imported_test_result("call_001")])

        assert run is not None
        assert run["agent_id"] == agent_id
        assert run["completed_at"] is not None  # marked complete immediately
        assert len(run["results"]) == 1
        assert run["results"][0]["status"] == "imported"
        assert run["results"][0]["test_name"] == "call_001"
        assert run["results"][0]["test_case_id"] is None
        assert run["results"][0]["call_id"] is None

    def test_imports_multiple_calls_into_one_run(self, agent_id, imported_test_result, svc):
        run = svc.import_calls(
            agent_id,
            [
                imported_test_result("call_a"),
                imported_test_result("call_b"),
                imported_test_result("call_c"),
            ],
        )

        assert len(run["results"]) == 3
        assert {r["test_name"] for r in run["results"]} == {"call_a", "call_b", "call_c"}
        assert all(r["status"] == "imported" for r in run["results"])

    def test_empty_results_creates_empty_run(self, agent_id, svc):
        """Edge case: importing zero conversations still creates a (complete) Run.

        Worth keeping rather than raising, because the adapter might be the
        place that rejects empty payloads — the service shouldn't second-guess.
        """
        run = svc.import_calls(agent_id, [])

        assert run is not None
        assert run["completed_at"] is not None
        assert run["results"] == []


class TestSaveCallAsRun:
    async def test_marks_result_source_kind_live(self, agent_id, svc):
        call = {
            "id": "call-live-1",
            "agent_id": agent_id,
            "transcript_json": [
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": "hello"},
            ],
            "started_at": "2026-01-01T00:00:00+00:00",
            "ended_at": "2026-01-01T00:00:05+00:00",
        }

        run_id = await svc.save_call_as_run(call)

        run = svc.get_run(run_id)
        assert run["results"][0]["source_kind"] == "live"

    async def test_records_transcript_judge_input_by_default(self, agent_id, svc):
        call = {
            "id": "call-judge-default",
            "agent_id": agent_id,
            "transcript_json": [{"role": "user", "content": "hi"}],
        }

        run_id = await svc.save_call_as_run(call)

        result = svc.get_run(run_id)["results"][0]
        assert result["judge_input"] == "transcript"
        assert result["events_json"] is None

    async def test_judges_and_records_events_when_settings_select_events(
        self, agent_id, svc, container, tmp_path, judge_prompts
    ):
        (tmp_path / ".voicetest").mkdir(exist_ok=True)
        settings_svc = container.resolve(SettingsService)
        settings = settings_svc.get_settings()
        settings.run.judge_input = JUDGE_INPUT_EVENTS
        settings_svc.update_settings(settings)
        call = {
            "id": "call-judge-events",
            "agent_id": agent_id,
            "transcript_json": [
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": "hello"},
            ],
        }

        test_case = TestCase(name="Greets", user_prompt="Say hi", metrics=["Agent greeted"])

        run_id = await svc.save_call_as_run(call, test_case=test_case)

        result = svc.get_run(run_id)["results"][0]
        assert result["status"] == "pass"
        assert "[[ ## events ## ]]" in judge_prompts()[0]
        assert result["judge_input"] == "events"
        assert result["events_json"] == [
            {"kind": "speech", "speaker": "user", "content": "hi"},
            {"kind": "speech", "speaker": "assistant", "content": "hello"},
        ]

    async def test_empty_transcript_returns_none(self, agent_id, svc):
        assert await svc.save_call_as_run({"id": "c", "agent_id": agent_id}) is None

    async def test_result_named_after_test_case(self, agent_id, svc, container):
        test_svc = container.resolve(TestCaseService)
        created = test_svc.create_test(
            agent_id,
            TestCase(name="Books a flight", user_prompt="## Goal\nBook a flight"),
        )
        call = {
            "id": "call-1",
            "agent_id": agent_id,
            "test_id": created["id"],
            "transcript_json": [
                {"role": "assistant", "content": "Hi"},
                {"role": "user", "content": "Book a flight"},
            ],
        }

        run_id = await svc.save_call_as_run(call)

        result = svc.get_run(run_id)["results"][0]
        assert result["test_name"] == "Books a flight"
        assert result["source_kind"] == "live"

    async def test_result_defaults_to_live_call_without_test(self, agent_id, svc):
        call = {
            "id": "call-2",
            "agent_id": agent_id,
            "transcript_json": [{"role": "assistant", "content": "Hi"}],
        }

        run_id = await svc.save_call_as_run(call)

        assert svc.get_run(run_id)["results"][0]["test_name"] == "Live Call"

    async def test_passed_test_case_is_judged_without_db_lookup(self, agent_id, svc):
        test_case = TestCase(name="Books a flight", user_prompt="## Goal\nBook a flight")
        call = {
            "id": "call-3",
            "agent_id": agent_id,
            "transcript_json": [
                {"role": "assistant", "content": "Hi"},
                {"role": "user", "content": "Book a flight"},
            ],
        }

        run_id = await svc.save_call_as_run(call, test_case=test_case)

        result = svc.get_run(run_id)["results"][0]
        assert result["test_name"] == "Books a flight"
        assert result["source_kind"] == "live"

    async def test_status_is_error_when_metric_eval_raises(self, agent_id, svc, monkeypatch):
        test_case = TestCase(
            name="Books a flight",
            user_prompt="## Goal\nBook a flight",
            metrics=["The agent books the flight"],
        )
        call = {
            "id": "call-err",
            "agent_id": agent_id,
            "transcript_json": [
                {"role": "assistant", "content": "Hi"},
                {"role": "user", "content": "Book a flight"},
            ],
        }

        async def boom(*args, **kwargs):
            raise RuntimeError("judge unavailable")

        monkeypatch.setattr(svc._test_execution, "evaluate_metrics", boom)

        run_id = await svc.save_call_as_run(call, test_case=test_case)

        assert svc.get_run(run_id)["results"][0]["status"] == "error"

    async def test_status_fails_when_audio_metric_fails(self, agent_id, svc, monkeypatch):
        test_case = TestCase(
            name="Reads the number",
            user_prompt="Ask for the callback number",
            metrics=["Agent read the callback number digit by digit"],
        )
        call = {
            "id": "call-heard",
            "agent_id": agent_id,
            "transcript_json": [
                {"role": "user", "content": "What's the number?"},
                {
                    "role": "assistant",
                    "content": "Call 415-555-0123.",
                    "metadata": {"audio": {"heard": "Call four hundred fifteen."}},
                },
            ],
        }

        async def judge(transcript, metrics, threshold=0.7, use_heard=False, **kwargs):
            return [
                MetricResult(
                    metric=m,
                    passed=not use_heard,
                    reasoning="heard a quantity" if use_heard else "digits given",
                )
                for m in metrics
            ]

        monkeypatch.setattr(svc._test_execution, "evaluate_metrics", judge)

        run_id = await svc.save_call_as_run(call, test_case=test_case)

        result = svc.get_run(run_id)["results"][0]
        assert result["status"] == "fail"

    async def test_second_save_of_same_call_returns_existing_run(self, agent_id, svc):
        call = {
            "id": "call-dup",
            "agent_id": agent_id,
            "transcript_json": [
                {"role": "assistant", "content": "Hi"},
                {"role": "user", "content": "Book a flight"},
            ],
        }

        first = await svc.save_call_as_run(call)
        second = await svc.save_call_as_run(call)

        assert second == first
        assert len(svc.list_runs(agent_id)) == 1


class TestReplayRun:
    @pytest.mark.asyncio
    async def test_raises_when_source_not_found(self, agent_id, svc):
        with pytest.raises(ValueError, match="Source run not found"):
            await svc.replay_run("nonexistent", RunOptions())

    @pytest.mark.asyncio
    async def test_raises_when_source_has_no_results(self, agent_id, svc):
        # Empty source run
        empty_source = svc.create_run(agent_id)
        svc.complete(empty_source["id"])

        with pytest.raises(ValueError, match="no results to replay"):
            await svc.replay_run(empty_source["id"], RunOptions())

    @pytest.mark.asyncio
    async def test_replay_drives_scripted_simulator(
        self, agent_id, imported_test_result, stub_conversation_runner, svc
    ):
        """Replay creates a new Run linked to the source's agent, with one
        replay Result per source Result. The runner is invoked with a
        ScriptedUserSimulator carrying the source's recorded user turns."""

        source = svc.import_calls(
            agent_id,
            [
                imported_test_result("call_a", transcript=list(_FOUR_TURN_TRANSCRIPT)),
                imported_test_result("call_b", transcript=list(_FOUR_TURN_TRANSCRIPT)),
            ],
        )
        assert len(source["results"]) == 2

        replay = await svc.replay_run(source["id"], RunOptions())

        # Two source Results → two replay Results
        assert len(replay["results"]) == 2
        assert replay["agent_id"] == agent_id
        assert replay["completed_at"] is not None
        # Each replay result is named after its source
        names = {r["test_name"] for r in replay["results"]}
        assert names == {"Replay of call_a", "Replay of call_b"}
        # Both replays got a ScriptedUserSimulator with the source's user turns
        assert len(stub_conversation_runner) == 2
        for sim in stub_conversation_runner:
            assert sim._user_turns == ["I need to cancel.", "ORD-99"]
            assert sim._index == 2

    async def test_replay_runs_concurrently_and_keeps_source_order(
        self, agent_id, imported_test_result, svc, monkeypatch
    ):
        source = svc.import_calls(
            agent_id,
            [
                imported_test_result("call_a", transcript=list(_FOUR_TURN_TRANSCRIPT)),
                imported_test_result("call_b", transcript=list(_FOUR_TURN_TRANSCRIPT)),
            ],
        )
        delays = {"Replay of call_a": 0.05, "Replay of call_b": 0.0}
        in_flight = 0
        peak = 0

        async def fake_run(self, test_case, simulator, **kwargs):
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(delays[test_case.name])
            in_flight -= 1
            return ConversationState()

        monkeypatch.setattr("voicetest.engine.session.ConversationRunner.run", fake_run)

        replay = await svc.replay_run(source["id"], RunOptions(concurrency=2))

        assert peak == 2
        assert [r["test_name"] for r in replay["results"]] == [
            "Replay of call_a",
            "Replay of call_b",
        ]


class TestRecordedStartSpeaker:
    @pytest.mark.parametrize(
        ("roles", "expected"),
        [
            (["tool", "user", "assistant"], "user"),
            (["assistant", "user"], "agent"),
            (["tool"], None),
            ([], None),
        ],
    )
    def test_first_speaker_from_transcript(self, roles, expected):
        messages = [Message(role=role, content="x") for role in roles]

        assert _recorded_start_speaker(messages) == expected
