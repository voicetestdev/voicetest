"""Tests for voicetest.judges.metric module."""

from typing import Any
from typing import cast
from typing import get_args

from dspy.adapters.baml_adapter import BAMLAdapter
import pytest

from voicetest.judges.metric import MetricJudge
from voicetest.judges.metric import MetricJudgeEventsSignature
from voicetest.judges.metric import MetricJudgeSignature
from voicetest.judges.metric import build_judge_call
from voicetest.models.events import EventKind
from voicetest.models.events import JudgeEvent
from voicetest.models.results import Message
from voicetest.models.results import MetricResult
from voicetest.rsi.metrics import llm_key


class TestMetricJudge:
    """Tests for MetricJudge."""

    def test_create_judge(self):
        judge = MetricJudge("openai/gpt-4o-mini")

        assert judge is not None

    def test_create_judge_with_custom_model(self):
        judge = MetricJudge(model="openai/gpt-4o")

        assert judge.model == "openai/gpt-4o"

    @pytest.mark.asyncio
    async def test_evaluate_returns_metric_result(self):
        judge = MetricJudge("openai/gpt-4o-mini")

        transcript = [
            Message(role="assistant", content="Hello! How can I help you today?"),
            Message(role="user", content="I need help with my order"),
            Message(role="assistant", content="I'd be happy to help with your order."),
        ]

        # Use mock mode for testing
        judge._mock_mode = True
        judge._mock_results = [
            MetricResult(
                metric="Agent greeted the customer",
                passed=True,
                reasoning="Agent said 'Hello! How can I help you today?'",
                confidence=0.95,
            )
        ]

        result = await judge.evaluate(transcript, "Agent greeted the customer")

        assert isinstance(result, MetricResult)
        assert result.metric == "Agent greeted the customer"
        assert isinstance(result.passed, bool)
        assert isinstance(result.reasoning, str)

    @pytest.mark.asyncio
    async def test_evaluate_all_returns_list(self):
        judge = MetricJudge("openai/gpt-4o-mini")

        transcript = [
            Message(role="assistant", content="Hello!"),
            Message(role="user", content="Hi"),
        ]

        metrics = [
            "Agent greeted the customer",
            "Agent was professional",
            "Agent resolved the issue",
        ]

        judge._mock_mode = True
        judge._mock_results = [
            MetricResult(metric=m, passed=True, reasoning="Test") for m in metrics
        ]

        results = await judge.evaluate_all(transcript, metrics)

        assert len(results) == 3
        assert all(isinstance(r, MetricResult) for r in results)

    def test_format_transcript(self):
        judge = MetricJudge("openai/gpt-4o-mini")

        transcript = [
            Message(role="user", content="Hello"),
            Message(role="assistant", content="Hi there!"),
        ]

        formatted = judge._format_transcript(transcript)

        assert "USER: Hello" in formatted
        assert "ASSISTANT: Hi there!" in formatted

    def test_format_transcript_filters_tool_messages(self):
        """Tool messages (transitions, extractions) are filtered out to keep
        the judge focused on the actual user/assistant conversation."""

        judge = MetricJudge("openai/gpt-4o-mini")

        transcript = [
            Message(role="user", content="My DOB is Jan 1990"),
            Message(
                role="tool",
                content="Extracted: dob_month=January, dob_year=1990",
                metadata={"tool_name": "extract_variables"},
            ),
            Message(
                role="tool",
                content="Transitioned to verified",
                metadata={"tool_name": "route_to_verified"},
            ),
            Message(role="assistant", content="Thank you, verified."),
        ]

        formatted = judge._format_transcript(transcript)

        assert "TOOL:" not in formatted
        assert "USER: My DOB is Jan 1990" in formatted
        assert "ASSISTANT: Thank you, verified." in formatted

    @pytest.mark.asyncio
    async def test_evaluate_with_score_and_threshold(self):
        judge = MetricJudge("openai/gpt-4o-mini")
        judge._mock_mode = True
        judge._mock_results = [
            MetricResult(
                metric="Test metric",
                score=0.85,
                passed=True,
                reasoning="High score",
                threshold=0.7,
                confidence=0.9,
            )
        ]

        transcript = [Message(role="user", content="Hello")]
        result = await judge.evaluate(transcript, "Test metric", threshold=0.7)

        assert result.score == 0.85
        assert result.threshold == 0.7
        assert result.passed is True

    @pytest.mark.asyncio
    async def test_evaluate_score_below_threshold_fails(self):
        judge = MetricJudge("openai/gpt-4o-mini")
        judge._mock_mode = True
        judge._mock_results = [
            MetricResult(
                metric="Test metric",
                score=0.5,
                passed=False,
                reasoning="Below threshold",
                threshold=0.7,
                confidence=0.9,
            )
        ]

        transcript = [Message(role="user", content="Hello")]
        result = await judge.evaluate(transcript, "Test metric", threshold=0.7)

        assert result.score == 0.5
        assert result.threshold == 0.7
        assert result.passed is False

    @pytest.mark.asyncio
    async def test_evaluate_all_with_threshold(self):
        judge = MetricJudge("openai/gpt-4o-mini")
        judge._mock_mode = True
        judge._mock_results = [
            MetricResult(metric="m1", score=0.9, passed=True, reasoning="Good", threshold=0.8),
            MetricResult(metric="m2", score=0.6, passed=False, reasoning="Bad", threshold=0.8),
        ]

        transcript = [Message(role="user", content="Hello")]
        results = await judge.evaluate_all(transcript, ["m1", "m2"], threshold=0.8)

        assert len(results) == 2
        assert results[0].passed is True
        assert results[1].passed is False
        assert all(r.threshold == 0.8 for r in results)


class TestBuildJudgeCall:
    """Tests for build_judge_call input dispatch."""

    def test_messages_use_transcript_signature_unchanged(self):
        transcript = [
            Message(role="assistant", content="Hello"),
            Message(role="tool", content="Transitioned to help"),
            Message(role="user", content="Hi"),
        ]

        signature, inputs = build_judge_call(transcript, "Agent greeted")

        assert signature is MetricJudgeSignature
        assert inputs == {"transcript": "ASSISTANT: Hello\nUSER: Hi", "criterion": "Agent greeted"}

    def test_messages_with_use_heard_use_heard_text(self):
        message = Message(role="assistant", content="intended", metadata={"heard": "heard"})

        _, inputs = build_judge_call([message], "c", use_heard=True)

        assert inputs["transcript"] == "ASSISTANT: heard"

    def test_empty_conversation_uses_transcript_signature(self):
        signature, inputs = build_judge_call([], "c")

        assert signature is MetricJudgeSignature
        assert inputs == {"transcript": "", "criterion": "c"}

    def test_events_use_events_signature_in_order(self):
        late = JudgeEvent(kind="speech", speaker="user", content="late", start_offset_ms=900)
        early = JudgeEvent(
            kind="keypad_input", speaker="user", payload={"digits": "1"}, start_offset_ms=100
        )

        signature, inputs = build_judge_call([late, early], "Caller pressed 1")

        assert signature is MetricJudgeEventsSignature
        assert inputs == {"events": [early, late], "criterion": "Caller pressed 1"}

    def test_mixed_input_is_rejected(self):
        with pytest.raises(TypeError):
            build_judge_call(
                cast(
                    Any,
                    [Message(role="user", content="Hi"), JudgeEvent(kind="speech", content="Hi")],
                ),
                "c",
            )

    def test_events_signature_keeps_output_fields(self):
        assert list(MetricJudgeEventsSignature.output_fields) == list(
            MetricJudgeSignature.output_fields
        )

    def test_events_prompt_explains_event_fields(self):
        signature, inputs = build_judge_call([JudgeEvent(kind="speech", content="hi")], "c")

        system = BAMLAdapter().format(signature, demos=[], inputs=inputs)[0]["content"]

        assert "milliseconds from conversation start" in system
        assert "omitted when unknown" in system
        for kind in get_args(EventKind):
            assert kind in system
        assert "payload" in system

    def test_events_prompt_distinguishes_kinds_and_omits_missing_timing(self):
        events = [
            JudgeEvent(kind="speech", speaker="assistant", content="Press 1 for billing"),
            JudgeEvent(
                kind="keypad_input", speaker="user", start_offset_ms=4200, payload={"digits": "1"}
            ),
            JudgeEvent(kind="tool_call", payload={"name": "lookup_account"}),
            JudgeEvent(kind="tool_result", payload={"name": "lookup_account", "result": "ok"}),
        ]
        signature, inputs = build_judge_call(events, "Caller pressed 1")

        messages = BAMLAdapter().format(signature, demos=[], inputs=inputs)
        prompt = messages[-1]["content"]

        assert '"kind": "keypad_input"' in prompt
        assert '"digits": "1"' in prompt
        assert '"kind": "tool_call"' in prompt
        assert '"kind": "tool_result"' in prompt
        assert '"start_offset_ms": 4200' in prompt
        assert "null" not in prompt
        assert "end_offset_ms" not in prompt
        assert "[[ ## transcript ## ]]" not in prompt


class TestMetricIdentity:
    @pytest.mark.asyncio
    async def test_llm_judgment_records_kind_key_and_criterion(self, scripted_lm):
        judge = MetricJudge("openai/gpt-4o-mini")
        result = await judge.evaluate(
            [Message(role="assistant", content="Hello!")], "Agent greeted the customer"
        )
        assert result.kind == "llm"
        assert result.key == llm_key("Agent greeted the customer")
        assert result.criterion == "Agent greeted the customer"
