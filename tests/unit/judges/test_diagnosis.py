"""Tests for voicetest.judges.diagnosis module."""

import json
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock
from unittest.mock import patch

import pytest

from voicetest.judges.diagnosis import DiagnosisJudge
from voicetest.judges.diagnosis import ProposeGuidelineSignature
from voicetest.judges.diagnosis import ReviseFixSignature
from voicetest.models.agent import AgentGraph
from voicetest.models.agent import AgentNode
from voicetest.models.agent import NodeType
from voicetest.models.agent import Transition
from voicetest.models.agent import TransitionCondition
from voicetest.models.anchor import Anchor
from voicetest.models.anchor import AnchorKind
from voicetest.models.diagnosis import AttemptVerdict
from voicetest.models.diagnosis import Diagnosis
from voicetest.models.diagnosis import EvidenceQuote
from voicetest.models.diagnosis import FailureGroup
from voicetest.models.diagnosis import FaultLocation
from voicetest.models.diagnosis import FixAttemptResult
from voicetest.models.diagnosis import FixSuggestion
from voicetest.models.diagnosis import GroupedFailure
from voicetest.models.diagnosis import GroupedFinding
from voicetest.models.diagnosis import MetricOutcome
from voicetest.models.diagnosis import MetricOutcomeKind
from voicetest.models.diagnosis import PromptChange
from voicetest.models.diagnosis import ProposedGuideline
from voicetest.models.diagnosis import SkippedChange
from voicetest.models.results import Message
from voicetest.models.results import MetricResult
from voicetest.rsi.formatting import DynamicVariableContext


@pytest.fixture
def judge():
    return DiagnosisJudge("openai/gpt-4o-mini")


@pytest.fixture
def sample_graph():
    return AgentGraph(
        nodes={
            "greeting": AgentNode(
                id="greeting",
                state_prompt="Greet the user warmly and ask how you can help.",
                transitions=[
                    Transition(
                        target_node_id="billing",
                        condition=TransitionCondition(
                            type="llm_prompt", value="User has billing question"
                        ),
                    ),
                    Transition(
                        target_node_id="support",
                        condition=TransitionCondition(
                            type="llm_prompt", value="User needs technical support"
                        ),
                    ),
                ],
                node_type=NodeType.CONVERSATION,
            ),
            "billing": AgentNode(
                id="billing",
                state_prompt="Help the customer with billing inquiries.",
                transitions=[
                    Transition(
                        target_node_id="end",
                        condition=TransitionCondition(type="llm_prompt", value="Billing resolved"),
                    )
                ],
                node_type=NodeType.CONVERSATION,
            ),
            "support": AgentNode(
                id="support",
                state_prompt="Provide technical support.",
                transitions=[
                    Transition(
                        target_node_id="end",
                        condition=TransitionCondition(type="llm_prompt", value="Support complete"),
                    )
                ],
                node_type=NodeType.CONVERSATION,
            ),
            "end": AgentNode(
                id="end",
                state_prompt="Thank the customer and end the call politely.",
                transitions=[],
                node_type=NodeType.CONVERSATION,
            ),
        },
        entry_node_id="greeting",
        source_type="custom",
        source_metadata={"general_prompt": "You are a professional customer service agent."},
    )


@pytest.fixture
def sample_transcript():
    return [
        Message(
            role="assistant", content="Hello! How can I help?", metadata={"node_id": "greeting"}
        ),
        Message(role="user", content="I want a refund on my last charge"),
        Message(
            role="assistant",
            content="I can help with that. Let me look into it.",
            metadata={"node_id": "billing"},
        ),
        Message(role="user", content="It was charged twice"),
        Message(
            role="assistant",
            content="I understand. Unfortunately I cannot process refunds.",
            metadata={"node_id": "billing"},
        ),
    ]


@pytest.fixture
def failed_metrics():
    return [
        MetricResult(
            metric="Agent resolves billing issue satisfactorily",
            score=0.3,
            passed=False,
            reasoning="Agent said it cannot process refunds instead of helping",
            threshold=0.7,
            confidence=0.9,
        ),
    ]


class TestDiagnosisJudgeInit:
    def test_create_judge(self, judge):
        assert judge.model == "openai/gpt-4o-mini"

    def test_create_with_different_model(self):
        judge = DiagnosisJudge("anthropic/claude-3-haiku")
        assert judge.model == "anthropic/claude-3-haiku"


class TestFormatGraphFull:
    def test_includes_general_prompt(self, judge, sample_graph):
        formatted = sample_graph.format_graph()
        assert "You are a professional customer service agent." in formatted

    def test_includes_complete_node_prompts(self, judge, sample_graph):
        formatted = sample_graph.format_graph()
        assert "Greet the user warmly and ask how you can help." in formatted
        assert "Help the customer with billing inquiries." in formatted
        assert "Provide technical support." in formatted
        assert "Thank the customer and end the call politely." in formatted

    def test_includes_transitions(self, judge, sample_graph):
        formatted = sample_graph.format_graph()
        assert "User has billing question" in formatted
        assert "User needs technical support" in formatted
        assert "billing" in formatted
        assert "support" in formatted

    def test_no_general_prompt(self, judge):
        graph = AgentGraph(
            nodes={
                "main": AgentNode(
                    id="main", state_prompt="Hello", transitions=[], node_type=NodeType.CONVERSATION
                ),
            },
            entry_node_id="main",
            source_type="custom",
        )
        formatted = graph.format_graph()
        assert "Hello" in formatted

    def test_logic_node_annotated(self, judge, logic_split_graph):
        """Logic split nodes should be annotated as deterministic routing."""
        formatted = logic_split_graph.format_graph()
        assert "LOGIC SPLIT" in formatted or "Logic Split" in formatted

    def test_logic_node_equation_details(self, judge, logic_split_graph):
        """Equation clauses should be formatted with variable details."""
        formatted = logic_split_graph.format_graph()
        assert "account_type" in formatted
        assert "==" in formatted
        assert "premium" in formatted

    def test_logic_node_else_annotated(self, judge, logic_split_graph):
        """Always/else transitions should be clearly labeled."""
        formatted = logic_split_graph.format_graph()
        # The else/fallback transition should be clearly identified
        assert "else" in formatted.lower() or "fallback" in formatted.lower()


class TestFormatTranscriptWithNodes:
    def test_includes_node_ids(self, judge, sample_transcript):
        formatted = judge._format_transcript_with_nodes(sample_transcript)
        assert "[greeting]" in formatted
        assert "[billing]" in formatted

    def test_includes_roles_and_content(self, judge, sample_transcript):
        formatted = judge._format_transcript_with_nodes(sample_transcript)
        assert "ASSISTANT:" in formatted
        assert "USER:" in formatted
        assert "Hello! How can I help?" in formatted
        assert "I want a refund on my last charge" in formatted

    def test_empty_transcript(self, judge):
        formatted = judge._format_transcript_with_nodes([])
        assert formatted == ""


class TestFormatFailedMetrics:
    def test_includes_only_failed(self, judge):
        metrics = [
            MetricResult(
                metric="greeting",
                score=0.9,
                passed=True,
                reasoning="Good greeting",
                threshold=0.7,
            ),
            MetricResult(
                metric="resolution",
                score=0.3,
                passed=False,
                reasoning="Did not resolve",
                threshold=0.7,
            ),
        ]
        formatted = judge._format_failed_metrics(metrics)
        assert "resolution" in formatted
        assert "greeting" not in formatted

    def test_includes_score_threshold_reasoning(self, judge, failed_metrics):
        formatted = judge._format_failed_metrics(failed_metrics)
        assert "0.3" in formatted
        assert "0.7" in formatted
        assert "cannot process refunds" in formatted

    def test_all_passed_returns_empty(self, judge):
        metrics = [
            MetricResult(metric="test", score=0.9, passed=True, reasoning="ok", threshold=0.7),
        ]
        formatted = judge._format_failed_metrics(metrics)
        assert formatted == ""


class TestParseFaultLocations:
    def test_parses_json_list(self, judge):
        raw = json.dumps(
            [
                {
                    "anchor": {"kind": "node_prompt", "node_id": "billing"},
                    "relevant_text": "Help with billing",
                    "explanation": "Too vague",
                }
            ]
        )
        locations = judge._parse_fault_locations(raw)
        assert len(locations) == 1
        assert locations[0].anchor == Anchor(kind=AnchorKind.NODE_PROMPT, node_id="billing")

    def test_parses_multiple(self, judge):
        raw = json.dumps(
            [
                {
                    "location_type": "general_prompt",
                    "relevant_text": "Be helpful",
                    "explanation": "Missing refund instructions",
                },
                {
                    "location_type": "transition",
                    "node_id": "greeting",
                    "transition_target_id": "billing",
                    "relevant_text": "billing question",
                    "explanation": "Too narrow",
                },
            ]
        )
        locations = judge._parse_fault_locations(raw)
        assert len(locations) == 2

    def test_handles_invalid_json(self, judge):
        locations = judge._parse_fault_locations("not json at all")
        assert locations == []

    def test_parses_python_literal_with_legacy_fields(self, judge):
        raw = (
            "[{'location_type': 'transition', 'node_id': 'greeting', "
            "'transition_target_id': None, 'relevant_text': 'check the time', "
            "'explanation': 'Skips verification'}]"
        )
        locations = judge._parse_fault_locations(raw)
        assert len(locations) == 1
        assert locations[0].anchor == Anchor(kind=AnchorKind.EDGE_CONDITION, node_id="greeting")

    def test_parses_fenced_json(self, judge):
        raw = (
            '```json\n[{"anchor": {"kind": "general_prompt"}, '
            '"relevant_text": "Be warm", "explanation": "Dropped verification"}]\n```'
        )
        locations = judge._parse_fault_locations(raw)
        assert len(locations) == 1
        assert locations[0].anchor.kind == AnchorKind.GENERAL_PROMPT

    def test_skips_invalid_entries(self, judge):
        raw = json.dumps(
            [
                {"anchor": {"kind": "node_prompt"}},
                {
                    "anchor": {"kind": "node_prompt", "node_id": "billing"},
                    "relevant_text": "Help with billing",
                    "explanation": "Too vague",
                },
            ]
        )
        locations = judge._parse_fault_locations(raw)
        assert [loc.anchor.node_id for loc in locations] == ["billing"]


class TestParseChanges:
    def test_parses_json_list(self, judge):
        raw = json.dumps(
            [
                {
                    "anchor": {"kind": "node_prompt", "node_id": "billing"},
                    "original_text": "Help with billing",
                    "proposed_text": "Help with billing including refunds",
                    "rationale": "Add refund capability",
                }
            ]
        )
        changes = judge._parse_changes(raw)
        assert len(changes) == 1
        assert changes[0].anchor.kind == AnchorKind.NODE_PROMPT
        assert changes[0].proposed_text == "Help with billing including refunds"

    def test_handles_invalid_json(self, judge):
        changes = judge._parse_changes("broken json")
        assert changes == []

    def test_parses_python_literal(self, judge):
        raw = (
            "{'location_type': 'node_prompt', 'node_id': 'billing', "
            "'original_text': 'Help', 'proposed_text': 'Help with refunds', "
            "'rationale': 'Add refunds'}"
        )
        changes = judge._parse_changes(raw)
        assert len(changes) == 1
        assert changes[0].proposed_text == "Help with refunds"


class TestMockMode:
    @pytest.mark.asyncio
    async def test_diagnose_mock(self, judge, sample_graph, sample_transcript, failed_metrics):
        judge._mock_mode = True
        judge._mock_diagnosis = Diagnosis(
            fault_locations=[
                FaultLocation(
                    anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="billing"),
                    relevant_text="Help the customer with billing inquiries.",
                    explanation="Lacks refund handling instructions",
                ),
            ],
            root_cause="Billing node prompt lacks refund guidance",
            transcript_evidence=[EvidenceQuote(quote="ASSISTANT: I cannot process refunds")],
        )

        result = await judge.diagnose(
            sample_graph,
            sample_transcript,
            ["greeting", "billing"],
            failed_metrics,
            "Ask about a refund",
        )
        assert result.root_cause == "Billing node prompt lacks refund guidance"
        assert len(result.fault_locations) == 1

    @pytest.mark.asyncio
    async def test_suggest_fix_mock(self, judge, sample_graph, failed_metrics):
        judge._mock_mode = True
        judge._mock_fix = FixSuggestion(
            changes=[
                PromptChange(
                    anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="billing"),
                    original_text="Help the customer with billing inquiries.",
                    proposed_text="Help the customer with billing inquiries including refunds.",
                    rationale="Add refund handling",
                ),
            ],
            summary="Added refund support to billing node",
            confidence=0.85,
        )

        diagnosis = Diagnosis(
            fault_locations=[],
            root_cause="Missing refund guidance",
            transcript_evidence=[],
        )

        result = await judge.suggest_fix(sample_graph, diagnosis, failed_metrics)
        assert len(result.changes) == 1
        assert result.confidence == 0.85

    @pytest.mark.asyncio
    async def test_revise_fix_mock(self, judge, sample_graph, failed_metrics):
        judge._mock_mode = True
        judge._mock_fix = FixSuggestion(
            changes=[
                PromptChange(
                    anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="billing"),
                    original_text="Help the customer with billing inquiries.",
                    proposed_text="Handle all billing including refunds, disputes, and credits.",
                    rationale="Broader coverage",
                ),
            ],
            summary="Expanded billing scope",
            confidence=0.9,
        )

        diagnosis = Diagnosis(
            fault_locations=[],
            root_cause="Missing refund guidance",
            transcript_evidence=[],
        )
        attempts = [
            FixAttemptResult(
                iteration=1,
                changes_applied=[
                    PromptChange(
                        anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="billing"),
                        original_text="old",
                        proposed_text="new",
                        rationale="first try",
                    )
                ],
                test_passed=False,
                metric_results=[m.model_dump() for m in failed_metrics],
                improved=False,
                original_scores={},
            )
        ]

        result = await judge.revise_fix(sample_graph, diagnosis, attempts)
        assert result.confidence == 0.9


def _llm_result(**fields):
    return SimpleNamespace(**fields)


class TestAnchorsAndEvidence:
    def test_transcript_lines_start_with_turn_index(self, judge, sample_transcript):
        lines = judge._format_transcript_with_nodes(sample_transcript).splitlines()
        assert lines[0].startswith("0 [greeting] ")
        assert lines[1].startswith("1 ")

    @pytest.mark.asyncio
    async def test_diagnose_resolves_anchor_labels_and_evidence(
        self, judge, sample_graph, sample_transcript, failed_metrics
    ):
        edge_id = sample_graph.nodes["greeting"].transitions[0].id
        llm = AsyncMock(
            return_value=_llm_result(
                root_cause="Refunds are not routed",
                fault_locations=json.dumps(
                    [
                        {
                            "anchor": f"edge {edge_id}",
                            "relevant_text": "User has billing question",
                            "explanation": "Too narrow",
                        },
                        {
                            "anchor": "missing_edge billing -> support",
                            "relevant_text": "",
                            "explanation": "No route to support",
                        },
                    ]
                ),
                transcript_evidence=json.dumps(
                    [{"turn_index": 1, "quote": "I want a refund on my last charge"}]
                ),
            )
        )
        with patch("voicetest.judges.diagnosis.call_llm", llm):
            diagnosis = await judge.diagnose(
                sample_graph, sample_transcript, ["greeting"], failed_metrics, "refund"
            )

        edge, missing = diagnosis.fault_locations
        assert edge.anchor == Anchor(
            kind=AnchorKind.EDGE_CONDITION,
            node_id="greeting",
            edge_id=edge_id,
            target_node_id="billing",
        )
        assert missing.anchor == Anchor(
            kind=AnchorKind.MISSING_EDGE, node_id="billing", target_node_id="support"
        )
        assert diagnosis.transcript_evidence == [
            EvidenceQuote(turn_index=1, quote="I want a refund on my last charge")
        ]
        assert f"[edge {edge_id}]" in llm.call_args.kwargs["graph_structure"]

    @pytest.mark.asyncio
    async def test_diagnose_shows_dynamic_variables_and_parses_their_anchor(
        self, judge, sample_graph, sample_transcript, failed_metrics
    ):
        llm = AsyncMock(
            return_value=_llm_result(
                root_cause="The injected policy forbids refunds",
                fault_locations=json.dumps(
                    [
                        {
                            "anchor": "dynamic_variable policy",
                            "relevant_text": "No refunds, ever.",
                            "explanation": "Contradicts the billing prompt",
                        }
                    ]
                ),
                transcript_evidence="[]",
            )
        )
        context = DynamicVariableContext.for_call(
            {"policy": "No refunds, ever."},
            [{"policy": "No refunds, ever."}, {"policy": "Refunds within 30 days."}],
        )
        with patch("voicetest.judges.diagnosis.call_llm", llm):
            diagnosis = await judge.diagnose(
                sample_graph,
                sample_transcript,
                ["greeting"],
                failed_metrics,
                "refund",
                dynamic_variables=context,
            )

        assert diagnosis.fault_locations[0].anchor == Anchor(
            kind=AnchorKind.DYNAMIC_VARIABLE, variable_name="policy"
        )
        graph_text = llm.call_args.kwargs["graph_structure"]
        assert "[dynamic_variable policy] (generated)\nNo refunds, ever." in graph_text

    @pytest.mark.asyncio
    async def test_unparseable_evidence_kept_as_one_quote(
        self, judge, sample_graph, sample_transcript, failed_metrics
    ):
        llm = AsyncMock(
            return_value=_llm_result(
                root_cause="x", fault_locations="[]", transcript_evidence="USER: refund please"
            )
        )
        with patch("voicetest.judges.diagnosis.call_llm", llm):
            diagnosis = await judge.diagnose(
                sample_graph, sample_transcript, [], failed_metrics, "refund"
            )
        assert diagnosis.transcript_evidence == [EvidenceQuote(quote="USER: refund please")]


class TestReviseInputs:
    @pytest.mark.asyncio
    async def test_revision_gets_base_graph_fault_locations_and_every_attempt(
        self, judge, sample_graph
    ):
        diagnosis = Diagnosis(
            fault_locations=[
                FaultLocation(
                    anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="billing"),
                    relevant_text="Help the customer with billing inquiries.",
                    explanation="Never mentions refunds",
                )
            ],
            root_cause="Missing refund guidance",
        )
        change = PromptChange(
            anchor=Anchor(kind=AnchorKind.NODE_PROMPT, node_id="billing"),
            original_text="Help the customer with billing inquiries.",
            proposed_text="Help with billing, including refunds.",
            rationale="cover refunds",
        )
        attempts = [
            FixAttemptResult(
                iteration=1,
                changes_applied=[],
                changes_skipped=[SkippedChange(change=change, reason="not_found")],
                test_passed=False,
                metric_results=[],
                verdict=AttemptVerdict.NO_CHANGE,
                improved=False,
                original_scores={},
            ),
            FixAttemptResult(
                iteration=2,
                changes_applied=[change],
                test_passed=False,
                metric_results=[],
                verdict=AttemptVerdict.REGRESSED,
                outcomes=[
                    MetricOutcome(
                        key="k",
                        metric="Stays polite",
                        outcome=MetricOutcomeKind.REGRESSED,
                        baseline_passed=True,
                        baseline_score=0.9,
                        new_passed=False,
                        new_score=0.4,
                        diverged=True,
                    )
                ],
                improved=False,
                original_scores={},
            ),
        ]
        llm = AsyncMock(return_value=_llm_result(changes="[]", summary="revised", confidence=0.5))
        with patch("voicetest.judges.diagnosis.call_llm", llm):
            await judge.revise_fix(sample_graph, diagnosis, attempts)

        inputs = llm.call_args.kwargs
        assert "Help the customer with billing inquiries." in inputs["graph_structure"]
        assert "[node billing] Never mentions refunds" in inputs["fault_locations"]
        previous = inputs["previous_attempts"]
        assert "Attempt 1 (verdict: no_change)" in previous
        assert "skipped: not_found" in previous
        assert "Attempt 2 (verdict: regressed)" in previous
        assert "regressed: Stays polite: pass 0.9 -> fail 0.4" in previous
        assert "diverged" in previous
        assert "relative to this base graph" in cast(str, ReviseFixSignature.__doc__)


class TestGuidelinesInput:
    @pytest.mark.asyncio
    async def test_diagnose_suggest_and_revise_pass_guidelines(
        self, judge, sample_graph, sample_transcript, failed_metrics
    ):
        diagnosis = Diagnosis(fault_locations=[], root_cause="r", transcript_evidence=[])
        llm = AsyncMock(
            return_value=_llm_result(
                root_cause="r",
                fault_locations="[]",
                transcript_evidence="[]",
                changes="[]",
                summary="s",
                confidence=0.5,
            )
        )
        with patch("voicetest.judges.diagnosis.call_llm", llm):
            await judge.diagnose(
                sample_graph,
                sample_transcript,
                [],
                failed_metrics,
                "",
                guidelines="- [agent] When: a Do: b",
            )
            await judge.suggest_fix(sample_graph, diagnosis, failed_metrics)
            await judge.revise_fix(sample_graph, diagnosis, [], guidelines="- g")

        given = [c.kwargs["guidelines"] for c in llm.call_args_list]
        assert given == ["- [agent] When: a Do: b", "None.", "- g"]


class TestGroupFailures:
    @pytest.mark.asyncio
    async def test_parses_groups_and_matches_known_findings(self, judge):
        failures = [GroupedFailure(root_cause=f"cause {i}") for i in range(4)]
        findings = [GroupedFinding(label="F1", root_cause="old", anchors=["node main"])]
        llm = AsyncMock(
            return_value=_llm_result(
                groups=json.dumps(
                    [
                        {"failures": [1, 3], "finding": "F1", "root_cause": "shared"},
                        {"failures": [2, 3, 9], "finding": "F7", "root_cause": ""},
                    ]
                )
            )
        )
        with patch("voicetest.judges.diagnosis.call_llm", llm):
            groups = await judge.group_failures("node main", failures, findings)

        assert groups == [
            FailureGroup(failures=[0, 2], finding="F1", root_cause="shared"),
            FailureGroup(failures=[1], root_cause="cause 1"),
            FailureGroup(failures=[3], root_cause="cause 3"),
        ]
        inputs = llm.call_args.kwargs
        assert "1. Root cause: cause 0" in inputs["failures"]
        assert inputs["open_findings"].startswith("F1: old")

    @pytest.mark.asyncio
    async def test_unparseable_output_keeps_each_failure_apart(self, judge):
        failures = [GroupedFailure(root_cause="a"), GroupedFailure(root_cause="b")]
        llm = AsyncMock(return_value=_llm_result(groups="not json"))
        with patch("voicetest.judges.diagnosis.call_llm", llm):
            groups = await judge.group_failures("node main", failures, [])

        assert [g.failures for g in groups] == [[0], [1]]
        assert llm.call_args.kwargs["open_findings"] == "None"


class TestProposeGuideline:
    @pytest.mark.asyncio
    async def test_returns_wording(self, judge):
        llm = AsyncMock(
            return_value=_llm_result(cue=" When X ", action="Check Y", metric_wording="")
        )
        with patch("voicetest.judges.diagnosis.call_llm", llm):
            wording = await judge.propose_guideline(
                "fix_pattern: ...", "Status", ["node a"], "", ""
            )

        assert wording == ProposedGuideline(cue="When X", action="Check Y")
        assert llm.call_args.kwargs["anchors"] == "node a"
        assert "Never describe how the agent should behave" in cast(
            str, ProposeGuidelineSignature.__doc__
        )
