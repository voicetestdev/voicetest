import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import dspy
from dspy.adapters.baml_adapter import BAMLAdapter
from dspy.utils.dummies import DummyLM
import pytest

from voicetest.llm.base import call_llm
from voicetest.llm.usage import PHASE_JUDGE
from voicetest.llm.usage import PHASE_REPLAY
from voicetest.llm.usage import UsageMeter
from voicetest.llm.usage import history_mark
from voicetest.llm.usage import record_lm_call


class UsageLM:
    """A stand-in LM whose calls append history entries with usage, like dspy.LM."""

    def __init__(self):
        self.history = []

    def call(self, usage, cache_hit=False):
        self.history.append(
            {
                "uuid": f"u{len(self.history)}",
                "usage": usage,
                "response": SimpleNamespace(cache_hit=cache_hit),
            }
        )


def _metered_call(lm, *calls):
    mark = history_mark(lm)
    for usage, cache_hit in calls:
        lm.call(usage, cache_hit)
    record_lm_call(lm, mark)


class TestUsageMeter:
    def test_counts_tokens_and_cache_hits_by_phase(self):
        meter = UsageMeter()
        lm = UsageLM()

        with meter.phase(PHASE_REPLAY):
            _metered_call(lm, ({"prompt_tokens": 10, "completion_tokens": 5}, False))
            _metered_call(lm, ({"prompt_tokens": 10, "completion_tokens": 5}, True))
        with meter.phase(PHASE_JUDGE):
            _metered_call(
                lm, ({"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 11}, False)
            )

        report = meter.report()
        replay = report.phases[PHASE_REPLAY]
        assert (replay.calls, replay.cached_calls, replay.total_tokens) == (2, 1, 15)
        assert report.phases[PHASE_JUDGE].total_tokens == 11
        assert report.total.calls == 3
        assert report.total.prompt_tokens == 17

    def test_lm_without_history_counts_as_unknown(self):
        meter = UsageMeter()
        lm = SimpleNamespace(history=[])

        with meter.phase(PHASE_REPLAY):
            record_lm_call(lm, history_mark(lm))

        replay = meter.report().phases[PHASE_REPLAY]
        assert (replay.calls, replay.unknown_calls, replay.total_tokens) == (1, 1, 0)

    def test_calls_outside_a_phase_are_not_counted(self):
        meter = UsageMeter()
        lm = UsageLM()

        _metered_call(lm, ({"prompt_tokens": 10}, False))

        assert meter.report().total.calls == 0

    def test_phase_is_shared_with_tasks_started_inside_it(self):
        meter = UsageMeter()
        lm = UsageLM()

        async def run():
            async def one():
                _metered_call(lm, ({"prompt_tokens": 1, "completion_tokens": 1}, False))

            await asyncio.gather(one(), one())

        with meter.phase(PHASE_REPLAY):
            asyncio.run(run())

        assert meter.report().phases[PHASE_REPLAY].total_tokens == 4


class EchoSignature(dspy.Signature):
    prompt: str = dspy.InputField()
    message: str = dspy.OutputField()


class TestCallLlmMetering:
    @pytest.mark.asyncio
    async def test_call_llm_is_counted_in_the_active_phase(self):
        lm = DummyLM([{"message": "one"}, {"message": "two"}], adapter=BAMLAdapter())
        meter = UsageMeter()

        with patch("voicetest.llm.base._create_lm", return_value=lm), meter.phase(PHASE_JUDGE):
            await call_llm(
                "openai/gpt-4o-mini", EchoSignature, predictor_class=dspy.Predict, prompt="a"
            )
            await call_llm(
                "openai/gpt-4o-mini", EchoSignature, predictor_class=dspy.Predict, prompt="b"
            )

        judge = meter.report().phases[PHASE_JUDGE]
        assert judge.calls == 2
        assert judge.unknown_calls == 0
