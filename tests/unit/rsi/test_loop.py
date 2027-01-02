from dataclasses import replace

import pytest

from voicetest.exceptions import NotRejudgeableError
from voicetest.exceptions import ReadOnlyAgentError
from voicetest.llm.usage import PHASE_REVISE
from voicetest.models.agent import AgentGraph
from voicetest.models.anchor import Anchor
from voicetest.models.anchor import AnchorKind
from voicetest.models.diagnosis import AttemptVerdict
from voicetest.models.diagnosis import Diagnosis
from voicetest.models.diagnosis import FixSuggestion
from voicetest.models.diagnosis import MetricOutcomeKind
from voicetest.models.diagnosis import PromptChange
from voicetest.models.fix_loop import FixLoopParams
from voicetest.models.fix_loop import FixLoopStatus
from voicetest.models.fix_loop import LoopVerdict
from voicetest.models.fix_loop import StopReason
from voicetest.models.results import Message
from voicetest.models.results import MetricResult
from voicetest.models.results import TestResult
from voicetest.models.test_case import RunOptions
from voicetest.rsi.loop import EvaluationCall
from voicetest.rsi.loop import FixLoop
from voicetest.rsi.loop import LoopInput
from voicetest.rsi.loop import MemoryFixStore
from voicetest.rsi.loop import build_evaluation_set
from voicetest.rsi.loop import check_targets_rejudgeable
from voicetest.rsi.loop import reply_turn
from voicetest.rsi.metrics import llm_key
from voicetest.services.replay import ReplayOutcome
from voicetest.services.replay import ReplayParams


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
        "source_metadata": {},
    }
)

REFUND = "Offers a refund"
POLITE = "Is polite"
WARM = "Greet the caller warmly."
REFUNDS = "Greet the caller and offer refunds."


def _metric(name: str, passed: bool, score: float | None = None) -> MetricResult:
    return MetricResult(metric=name, passed=passed, reasoning="r", score=score, threshold=0.7)


def _call(result_id: str, *metrics: MetricResult) -> dict:
    return {
        "id": result_id,
        "test_name": result_id,
        "status": "fail" if any(not m.passed for m in metrics) else "pass",
        "source_kind": "imported",
        "transcript_json": [
            {"role": "assistant", "content": "Hi."},
            {"role": "user", "content": "Can I get a refund?"},
            {"role": "assistant", "content": "No."},
        ],
        "metrics_json": [m.model_dump() for m in metrics],
    }


def _change(proposed: str, original: str = "Greet the caller.") -> PromptChange:
    return PromptChange(
        anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="main"),
        original_text=original,
        proposed_text=proposed,
        rationale="r",
    )


def _fix(proposed: str, original: str = "Greet the caller.") -> FixSuggestion:
    return FixSuggestion(changes=[_change(proposed, original)], summary=proposed, confidence=0.5)


def _prompt(graph: AgentGraph) -> str:
    return graph.nodes["main"].state_prompt


def _transcript(*replies: str) -> list[Message]:
    messages = []
    for reply in replies:
        messages.append(Message(role="assistant", content=reply, metadata={"node_id": "main"}))
        messages.append(Message(role="user", content="ok"))
    return messages


class FakeReplayer:
    def __init__(self, behaviour, on_replay=None):
        self.behaviour = behaviour
        self.on_replay = on_replay
        self.counts: dict[tuple[str, str], int] = {}
        self.batches: list[tuple[str, list[str]]] = []

    async def replay(self, graph, calls, params, on_outcome=None):
        prompt = _prompt(graph)
        self.batches.append((prompt, [c["id"] for c in calls]))
        outcomes = []
        for index, call in enumerate(calls):
            count = self.counts.get((prompt, call["id"]), 0)
            self.counts[(prompt, call["id"])] = count + 1
            try:
                metrics, transcript = self.behaviour(prompt, call["id"], count)
                result = TestResult(
                    test_name=call["id"],
                    status="pass" if all(m.passed for m in metrics) else "fail",
                    source_kind="replay",
                    transcript=transcript,
                    metric_results=metrics,
                    source_result_id=call["id"],
                )
                outcome = ReplayOutcome(source_result_id=call["id"], result=result, judged=True)
            except RuntimeError as e:
                result = TestResult(
                    test_name=call["id"], status="error", source_kind="replay", error_message=str(e)
                )
                outcome = ReplayOutcome(
                    source_result_id=call["id"], result=result, judged=False, error=str(e)
                )
            if on_outcome is not None:
                await on_outcome(index, outcome)
            outcomes.append(outcome)
        if self.on_replay is not None:
            self.on_replay(prompt)
        return outcomes


class FakeFixer:
    def __init__(self, revisions: list[FixSuggestion] | None = None, suggestion=None):
        self.revisions = list(revisions or [])
        self.suggestion = suggestion
        self.revise_calls: list[list] = []

    async def suggest_fix(self, graph, diagnosis, failed_metrics, **kwargs):
        return self.suggestion

    async def revise_fix(self, graph, diagnosis, attempts, **kwargs):
        self.revise_calls.append(list(attempts))
        return self.revisions.pop(0)


def _input(calls, *, suggestion=None, loop_id="loop-1", **params) -> LoopInput:
    targets = [c for c in calls if c.target_keys]
    others = [c.call for c in calls if not c.target_keys]
    eval_calls, evaluation = build_evaluation_set(loop_id, targets, others, 50)
    return LoopInput(
        loop_id=loop_id,
        base_graph=GRAPH,
        base_version_id="v1",
        diagnosis=Diagnosis(fault_locations=[], root_cause="Refunds are never offered"),
        suggestion=suggestion,
        failed_metrics=[_metric(REFUND, False)],
        calls=eval_calls,
        evaluation_set=evaluation,
        params=FixLoopParams(**params),
        replay=ReplayParams(options=RunOptions()),
    )


def _target(result_id="t1", **kwargs) -> EvaluationCall:
    return EvaluationCall(
        call=_call(result_id, _metric(REFUND, False), _metric(POLITE, True)),
        target_keys=frozenset({llm_key(REFUND)}),
        **kwargs,
    )


def _other(result_id="o1") -> EvaluationCall:
    return EvaluationCall(call=_call(result_id, _metric(POLITE, True)))


def _refund_fixed(prompt: str) -> bool:
    return "refunds" in prompt


async def _run(replayer, fixer, inp, store=None, **loop_kwargs):
    store = store or MemoryFixStore(GRAPH)
    outcome = await FixLoop(replayer, fixer, store, **loop_kwargs).run(inp)
    return outcome, store


class TestFixLoop:
    async def test_not_reproduced_when_the_baseline_passes(self):
        replayer = FakeReplayer(
            lambda prompt, call_id, n: ([_metric(REFUND, True), _metric(POLITE, True)], [])
        )
        finding: list[tuple[str, str | None]] = []
        outcome, store = await _run(
            replayer,
            FakeFixer(),
            _input([_target()], suggestion=_fix(REFUNDS)),
            on_finding=lambda status, version_id: finding.append((status, version_id)),
        )

        assert outcome.verdict == LoopVerdict.NOT_REPRODUCED
        assert outcome.stop_reason == StopReason.NOT_REPRODUCED
        assert outcome.attempts == []
        assert finding == [("not_reproduced", None)]
        assert len(replayer.batches) == 1
        assert store.loop["status"] == FixLoopStatus.COMPLETED

    async def test_fixed_on_the_second_iteration_after_revising(self):
        def behaviour(prompt, call_id, n):
            return [_metric(REFUND, _refund_fixed(prompt)), _metric(POLITE, True)], []

        fixer = FakeFixer(revisions=[_fix(REFUNDS)])
        inp = _input([_target()], suggestion=_fix(WARM), save_on_fixed=True)
        finding: list[tuple[str, str | None]] = []
        outcome, store = await _run(
            FakeReplayer(behaviour),
            fixer,
            inp,
            on_finding=lambda status, version_id: finding.append((status, version_id)),
        )

        assert [a.verdict for a in outcome.attempts] == [
            AttemptVerdict.NO_CHANGE,
            AttemptVerdict.FIXED,
        ]
        assert outcome.verdict == LoopVerdict.FIXED
        assert outcome.stop_reason == StopReason.FIXED
        (history,) = fixer.revise_calls
        assert [a.iteration for a in history] == [1]
        assert store.saved_graph is not None
        assert _prompt(store.saved_graph) == REFUNDS
        assert outcome.attempts[1].saved_version_id == outcome.saved_version_id
        assert finding == [("fix_proposed", None), ("fixed", outcome.saved_version_id)]
        usage = outcome.attempts[1].usage
        assert usage is not None
        assert PHASE_REVISE in usage.phases
        assert all(a.base_version_id == "v1" for a in outcome.attempts)
        assert outcome.results[1].test_passed is True

    async def test_save_failure_keeps_the_fixed_verdict(self):
        class ReadOnlyStore(MemoryFixStore):
            def promote(self, base_version_id, changes, attempt_id):
                raise ReadOnlyAgentError("agent file can't be written")

        def behaviour(prompt, call_id, n):
            return [_metric(REFUND, _refund_fixed(prompt)), _metric(POLITE, True)], []

        inp = _input([_target()], suggestion=_fix(REFUNDS), save_on_fixed=True)
        store = ReadOnlyStore(GRAPH)
        outcome, _ = await _run(FakeReplayer(behaviour), FakeFixer(), inp, store)

        assert outcome.verdict == LoopVerdict.FIXED
        assert outcome.saved_version_id is None
        assert store.loop["status"] == FixLoopStatus.COMPLETED
        assert store.loop["verdict"] == LoopVerdict.FIXED

    async def test_regression_on_a_call_that_did_not_diverge_rejects_the_attempt(self):
        def behaviour(prompt, call_id, n):
            fixed = _refund_fixed(prompt)
            if call_id == "t1":
                return [_metric(REFUND, fixed), _metric(POLITE, True)], _transcript("Hi.")
            return [_metric(POLITE, not fixed)], _transcript("Hi.")

        inp = _input([_target(), _other()], suggestion=_fix(REFUNDS), max_iterations=1)
        outcome, _ = await _run(FakeReplayer(behaviour), FakeFixer(), inp)

        (attempt,) = outcome.attempts
        assert attempt.verdict == AttemptVerdict.REGRESSED
        other = attempt.outcomes[1]
        assert other.metrics[0].outcome == MetricOutcomeKind.REGRESSED
        assert other.metrics[0].diverged is False

    async def test_outcomes_name_every_call_by_its_test(self):
        def behaviour(prompt, call_id, n):
            return [_metric(REFUND, _refund_fixed(prompt)), _metric(POLITE, True)], []

        inp = _input([_target(), _other()], suggestion=_fix(REFUNDS), max_iterations=1)
        outcome, _ = await _run(FakeReplayer(behaviour), FakeFixer(), inp)

        assert [c.test_name for c in outcome.attempts[0].outcomes] == ["t1", "o1"]

    async def test_regression_after_node_path_divergence_is_reported_but_not_decisive(self):
        def behaviour(prompt, call_id, n):
            fixed = _refund_fixed(prompt)
            if call_id == "t1":
                return [_metric(REFUND, fixed), _metric(POLITE, True)], _transcript("Hi.")
            transcript = _transcript("Hi.", "Bye.")
            if fixed:
                transcript[0].metadata["node_id"] = "refunds"
            return [_metric(POLITE, not fixed)], transcript

        inp = _input([_target(), _other()], suggestion=_fix(REFUNDS), max_iterations=1)
        outcome, _ = await _run(FakeReplayer(behaviour), FakeFixer(), inp)

        (attempt,) = outcome.attempts
        assert attempt.verdict == AttemptVerdict.FIXED
        other = attempt.outcomes[1]
        assert other.divergence is not None
        assert other.divergence.node_path is not None
        assert other.divergence.node_path.turn == 0
        assert other.metrics[0].outcome == MetricOutcomeKind.REGRESSED
        assert other.metrics[0].diverged is True

    async def test_reworded_reply_does_not_excuse_a_regression(self):
        def behaviour(prompt, call_id, n):
            fixed = _refund_fixed(prompt)
            if call_id == "t1":
                return [_metric(REFUND, fixed), _metric(POLITE, True)], _transcript("Hi.")
            first = "Hello, refunds are available." if fixed else "Hi."
            return [_metric(POLITE, not fixed)], _transcript(first, "Bye.")

        inp = _input([_target(), _other()], suggestion=_fix(REFUNDS), max_iterations=1)
        outcome, _ = await _run(FakeReplayer(behaviour), FakeFixer(), inp)

        (attempt,) = outcome.attempts
        assert attempt.verdict == AttemptVerdict.REGRESSED
        other = attempt.outcomes[1]
        assert other.divergence is not None
        assert other.divergence.text is not None
        assert other.divergence.text.turn == 0
        assert other.metrics[0].diverged is False

    async def test_target_judged_before_the_divergence_is_not_diverged(self):
        def behaviour(prompt, call_id, n):
            fixed = _refund_fixed(prompt)
            second = "Refund approved." if fixed else "No."
            return [_metric(REFUND, fixed), _metric(POLITE, not fixed)], _transcript("Hi.", second)

        target = _target(judged_turns={llm_key(REFUND): 1, llm_key(POLITE): 1})
        inp = _input([target], suggestion=_fix(REFUNDS), max_iterations=1)
        outcome, _ = await _run(FakeReplayer(behaviour), FakeFixer(), inp)

        (attempt,) = outcome.attempts
        assert attempt.verdict == AttemptVerdict.REGRESSED

    async def test_patched_error_is_retried_once_then_reported_as_error(self):
        def behaviour(prompt, call_id, n):
            fixed = _refund_fixed(prompt)
            if call_id == "o1" and fixed:
                raise RuntimeError("agent model unavailable")
            if call_id == "t1":
                return [_metric(REFUND, fixed), _metric(POLITE, True)], []
            return [_metric(POLITE, True)], []

        replayer = FakeReplayer(behaviour)
        inp = _input([_target(), _other()], suggestion=_fix(REFUNDS), max_iterations=1)
        outcome, _ = await _run(replayer, FakeFixer(), inp)

        (attempt,) = outcome.attempts
        other = attempt.outcomes[1]
        assert other.retried is True
        assert other.error == "agent model unavailable"
        assert [m.outcome for m in other.metrics] == [MetricOutcomeKind.ERROR]
        assert replayer.counts[(REFUNDS, "o1")] == 2
        assert attempt.verdict == AttemptVerdict.FIXED

    async def test_patched_error_that_recovers_on_retry_is_compared(self):
        def behaviour(prompt, call_id, n):
            fixed = _refund_fixed(prompt)
            if call_id == "t1" and fixed and n == 0:
                raise RuntimeError("timeout")
            return [_metric(REFUND, fixed), _metric(POLITE, True)], []

        inp = _input([_target()], suggestion=_fix(REFUNDS), max_iterations=1)
        outcome, _ = await _run(FakeReplayer(behaviour), FakeFixer(), inp)

        (attempt,) = outcome.attempts
        assert attempt.outcomes[0].retried is True
        assert attempt.outcomes[0].error is None
        assert attempt.verdict == AttemptVerdict.FIXED

    async def test_calls_whose_baseline_errors_are_left_out(self):
        def behaviour(prompt, call_id, n):
            if call_id == "o1":
                raise RuntimeError("boom")
            return [_metric(REFUND, _refund_fixed(prompt)), _metric(POLITE, True)], []

        replayer = FakeReplayer(behaviour)
        inp = _input([_target(), _other()], suggestion=_fix(REFUNDS), max_iterations=1)
        outcome, _ = await _run(replayer, FakeFixer(), inp)

        assert outcome.evaluation_set.baseline_error_result_ids == ["o1"]
        assert [c.source_result_id for c in outcome.attempts[0].outcomes] == ["t1"]
        assert replayer.batches[1] == (REFUNDS, ["t1"])

    async def test_duplicate_candidate_is_reprompted_once(self):
        def behaviour(prompt, call_id, n):
            return [_metric(REFUND, _refund_fixed(prompt)), _metric(POLITE, True)], []

        fixer = FakeFixer(revisions=[_fix(REFUNDS)])
        inp = _input([_target()], suggestion=_fix(WARM, original="Not in the prompt."))
        outcome, _ = await _run(FakeReplayer(behaviour), fixer, inp)

        (attempt,) = outcome.attempts
        assert attempt.iteration == 1
        assert attempt.verdict == AttemptVerdict.FIXED
        (history,) = fixer.revise_calls
        assert history[0].changes_skipped[0].reason == "duplicate"

    async def test_repeated_duplicate_candidate_stops_the_loop(self):
        def behaviour(prompt, call_id, n):
            return [_metric(REFUND, _refund_fixed(prompt)), _metric(POLITE, True)], []

        fixer = FakeFixer(revisions=[_fix(WARM), _fix(WARM)])
        inp = _input([_target()], suggestion=_fix(WARM))
        outcome, _ = await _run(FakeReplayer(behaviour), fixer, inp)

        assert [a.verdict for a in outcome.attempts] == [AttemptVerdict.NO_CHANGE]
        assert outcome.stop_reason == StopReason.DUPLICATE_CANDIDATE
        assert outcome.verdict == LoopVerdict.NO_CHANGE
        assert len(fixer.revise_calls) == 2

    async def test_cancel_stops_before_the_next_replay(self):
        store = MemoryFixStore(GRAPH)

        def behaviour(prompt, call_id, n):
            return [_metric(REFUND, False), _metric(POLITE, True)], []

        replayer = FakeReplayer(behaviour, on_replay=lambda prompt: store.cancel())
        fixer = FakeFixer(revisions=[_fix(REFUNDS)] * 3)
        outcome, _ = await _run(replayer, fixer, _input([_target()], suggestion=_fix(WARM)), store)

        assert outcome.status == FixLoopStatus.CANCELLED
        assert outcome.stop_reason == StopReason.CANCELLED
        assert outcome.attempts == []
        assert len(replayer.batches) == 1
        assert store.loop["status"] == FixLoopStatus.CANCELLED

    async def test_stops_after_max_iterations(self):
        def behaviour(prompt, call_id, n):
            return [_metric(REFUND, False), _metric(POLITE, True)], []

        fixer = FakeFixer(revisions=[_fix("Greet the caller kindly.")])
        inp = _input([_target()], suggestion=_fix(WARM), max_iterations=2)
        outcome, store = await _run(FakeReplayer(behaviour), fixer, inp)

        assert len(outcome.attempts) == 2
        assert outcome.stop_reason == StopReason.MAX_ITERATIONS
        assert store.saved_graph is None
        assert store.heartbeats == 3


class TestEvaluationSet:
    def _others(self, n: int) -> list[dict]:
        return [_call(f"o{i:02}", _metric(POLITE, True)) for i in range(n)]

    def test_sampling_is_deterministic_per_loop_and_capped(self):
        others = self._others(20)

        first, evaluation = build_evaluation_set("loop-a", [_target()], others, 6)
        again, _ = build_evaluation_set("loop-a", [_target()], list(reversed(others)), 6)

        assert len(first) == 6
        assert first[0].result_id == "t1"
        assert {c.result_id for c in first} == {c.result_id for c in again}
        assert len(evaluation.sampled_out_result_ids) == 15
        assert set(evaluation.sampled_out_result_ids).isdisjoint(evaluation.included_result_ids)

    def test_different_loops_sample_differently(self):
        others = self._others(20)
        samples = {
            frozenset(c.result_id for c in build_evaluation_set(f"loop-{i}", [], others, 3)[0])
            for i in range(5)
        }
        assert len(samples) > 1

    def test_calls_without_rejudgeable_metrics_are_left_out(self):
        rule_only = _call("rule", MetricResult(metric="includes: hi", passed=True, reasoning=""))

        calls, evaluation = build_evaluation_set("loop", [_target()], [rule_only], 50)

        assert [c.result_id for c in calls] == ["t1"]
        assert evaluation.unjudgeable_result_ids == ["rule"]

    def test_targets_are_kept_over_the_cap(self):
        calls, evaluation = build_evaluation_set(
            "loop", [_target("t1"), _target("t2")], self._others(3), 1
        )

        assert [c.result_id for c in calls] == ["t1", "t2"]
        assert len(evaluation.sampled_out_result_ids) == 3

    def test_refuses_targets_that_cannot_be_rejudged(self):
        rule = MetricResult(metric="includes: refund", passed=False, reasoning="")
        target = EvaluationCall(call=_call("t1", rule), target_keys=frozenset({"includes: refund"}))

        with pytest.raises(NotRejudgeableError, match="includes: refund"):
            check_targets_rejudgeable([target], None)


def test_reply_turn_counts_agent_replies_before_a_message():
    transcript = _call("t1")["transcript_json"]

    assert reply_turn(transcript, 0) == 0
    assert reply_turn(transcript, 1) == 1
    assert reply_turn(transcript, 2) == 1


class TestGuidelinesAndSkillRevision:
    async def test_fixer_gets_guidelines_and_attempts_record_the_skill_revision(self):
        seen = []

        class RecordingFixer(FakeFixer):
            async def suggest_fix(self, graph, diagnosis, failed_metrics, **kwargs):
                seen.append(kwargs.get("guidelines"))
                return _fix(REFUNDS)

        replayer = FakeReplayer(
            lambda prompt, call_id, n: (
                [_metric(REFUND, _refund_fixed(prompt)), _metric(POLITE, True)],
                [],
            )
        )
        inp = replace(
            _input([_target()]), guidelines="- [agent] When: a Do: b", skill_revision_id="rev-1"
        )

        outcome, _store = await _run(replayer, RecordingFixer(), inp)

        assert seen == ["- [agent] When: a Do: b"]
        assert [a.skill_revision_id for a in outcome.attempts] == ["rev-1"]
