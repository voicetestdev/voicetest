from typing import Any
from typing import cast

import pytest

from voicetest.models.agent import AgentGraph
from voicetest.models.agent import AgentNode
from voicetest.models.agent import GlobalNodeSetting
from voicetest.models.agent import GoBackCondition
from voicetest.models.agent import NodeType
from voicetest.models.agent import Transition
from voicetest.models.agent import TransitionCondition
from voicetest.models.anchor import Anchor
from voicetest.models.anchor import AnchorKind
from voicetest.models.diagnosis import PromptChange
from voicetest.rsi.apply import apply_changes
from voicetest.rsi.apply import matches_rendered_text


@pytest.fixture
def graph() -> AgentGraph:
    return AgentGraph(
        nodes={
            "greeting": AgentNode(
                id="greeting",
                state_prompt=(
                    "Greet {{caller_name}} by name.\nAsk how you can help.\nBe brief.\n{%sign_off%}"
                ),
                node_type=NodeType.CONVERSATION,
                transitions=[
                    Transition(
                        target_node_id="billing",
                        condition=TransitionCondition(type="llm_prompt", value="Bill question"),
                    ),
                    Transition(
                        target_node_id="billing",
                        condition=TransitionCondition(type="llm_prompt", value="Refund question"),
                    ),
                ],
            ),
            "billing": AgentNode(
                id="billing",
                state_prompt="Help with billing. Be brief. Be brief.",
                node_type=NodeType.CONVERSATION,
            ),
            "operator": AgentNode(
                id="operator",
                state_prompt="Transfer.",
                node_type=NodeType.CONVERSATION,
                global_node_setting=GlobalNodeSetting(
                    condition="Caller asks for a human",
                    go_back_conditions=[
                        GoBackCondition(
                            id="gb-1",
                            condition=TransitionCondition(type="llm_prompt", value="Changed mind"),
                        )
                    ],
                ),
            ),
        },
        entry_node_id="greeting",
        source_type="custom",
        source_metadata={"general_prompt": "You are a phone agent. Never give refunds."},
        snippets={"sign_off": "Thanks for calling Acme."},
    )


def _change(
    original: str, proposed: str = "NEW", kind: str = AnchorKind.NODE_PROMPT, **fields
) -> PromptChange:
    return PromptChange(
        anchor=Anchor(kind=cast(Any, kind), **fields),
        original_text=original,
        proposed_text=proposed,
        rationale="r",
    )


class TestApplyChanges:
    def test_fragment_replaced_within_text(self, graph):
        modified, applied, skipped = apply_changes(
            graph,
            [_change("Never give refunds.", "Give refunds under $50.", kind="general_prompt")],
        )
        assert modified.source_metadata["general_prompt"] == (
            "You are a phone agent. Give refunds under $50."
        )
        assert [a.normalised for a in applied] == [False]
        assert skipped == []

    def test_input_graph_unchanged(self, graph):
        apply_changes(graph, [_change("Be brief.", node_id="greeting")])
        assert "Be brief." in graph.nodes["greeting"].state_prompt

    def test_empty_original_skipped(self, graph):
        _modified, applied, skipped = apply_changes(graph, [_change("  ", node_id="greeting")])
        assert applied == []
        assert [s.reason for s in skipped] == ["empty"]

    def test_ambiguous_match_skipped(self, graph):
        modified, applied, skipped = apply_changes(graph, [_change("Be brief.", node_id="billing")])
        assert applied == []
        assert [s.reason for s in skipped] == ["ambiguous"]
        assert modified.nodes["billing"].state_prompt == graph.nodes["billing"].state_prompt

    def test_not_found_skipped_and_text_unchanged(self, graph):
        modified, applied, skipped = apply_changes(
            graph, [_change("Say goodbye.", node_id="greeting")]
        )
        assert applied == []
        assert [s.reason for s in skipped] == ["not_found"]
        assert modified.nodes["greeting"].state_prompt == graph.nodes["greeting"].state_prompt

    def test_whitespace_normalised_match_applied_and_marked(self, graph):
        modified, applied, _skipped = apply_changes(
            graph,
            [
                _change(
                    "Ask how  you can help.   Be brief.", "Ask what they need.", node_id="greeting"
                )
            ],
        )
        assert modified.nodes["greeting"].state_prompt == (
            "Greet {{caller_name}} by name.\nAsk what they need.\n{%sign_off%}"
        )
        assert [a.normalised for a in applied] == [True]

    def test_text_inside_referenced_snippet_skipped(self, graph):
        _modified, _applied, skipped = apply_changes(
            graph, [_change("Thanks for calling Acme.", node_id="greeting")]
        )
        assert [(s.reason, s.detail) for s in skipped] == [("inside_snippet", "sign_off")]

    def test_rendered_text_skipped(self, graph):
        _modified, _applied, skipped = apply_changes(
            graph, [_change("Greet Alice by name.", node_id="greeting")]
        )
        assert [s.reason for s in skipped] == ["rendered_text"]

    def test_missing_edge_skipped(self, graph):
        _modified, _applied, skipped = apply_changes(
            graph, [_change("x", kind="missing_edge", node_id="billing")]
        )
        assert [s.reason for s in skipped] == ["missing_edge"]

    def test_stale_anchor_skipped(self, graph):
        _modified, _applied, skipped = apply_changes(graph, [_change("Help", node_id="removed")])
        assert [s.reason for s in skipped] == ["stale"]

    def test_unknown_target_skipped(self, graph):
        _modified, _applied, skipped = apply_changes(graph, [_change("Help", kind="node_prompt")])
        assert [(s.reason, s.detail) for s in skipped] == [("unknown_target", "node_prompt")]

    def test_dynamic_variable_change_always_skipped_as_external(self, graph):
        modified, applied, skipped = apply_changes(
            graph,
            [_change("Gold", kind="dynamic_variable", variable_name="tier")],
            {"tier": "Gold"},
        )
        assert applied == []
        assert [(s.reason, s.detail) for s in skipped] == [("external", "tier")]
        assert modified == graph

    def test_text_only_inside_dynamic_variable_value_skipped(self, graph):
        _modified, applied, skipped = apply_changes(
            graph,
            [_change("Platinum members get refunds", node_id="greeting")],
            {"caller_name": "Alice", "policy": "Platinum members get refunds always."},
        )
        assert applied == []
        assert [(s.reason, s.detail) for s in skipped] == [("inside_dynamic_variable", "policy")]

    def test_text_in_anchor_applies_even_if_also_in_a_variable(self, graph):
        _modified, applied, skipped = apply_changes(
            graph, [_change("Be brief.", node_id="greeting")], {"style": "Be brief."}
        )
        assert len(applied) == 1
        assert skipped == []

    def test_changes_to_same_anchor_apply_in_order(self, graph):
        modified, applied, _skipped = apply_changes(
            graph,
            [
                _change("Help with billing.", "Help with invoices.", node_id="billing"),
                _change(
                    "Help with invoices.", "Help with invoices and refunds.", node_id="billing"
                ),
            ],
        )
        assert len(applied) == 2
        assert modified.nodes["billing"].state_prompt.startswith("Help with invoices and refunds.")

    def test_edge_by_id_among_duplicate_targets(self, graph):
        modified, applied, _skipped = apply_changes(
            graph,
            [
                _change(
                    "Refund question",
                    "Refund or credit question",
                    kind="edge_condition",
                    edge_id="greeting__billing__1",
                )
            ],
        )
        values = [t.condition.value for t in modified.nodes["greeting"].transitions]
        assert values == ["Bill question", "Refund or credit question"]
        assert len(applied) == 1

    def test_global_entry_go_back_and_snippet_are_fixable(self, graph):
        modified, applied, skipped = apply_changes(
            graph,
            [
                _change(
                    "asks for a human",
                    "asks for a person",
                    kind="global_entry",
                    node_id="operator",
                ),
                _change("Changed mind", "Changes their mind", kind="go_back", go_back_id="gb-1"),
                _change("Acme.", "Acme Corp.", kind="snippet", snippet_name="sign_off"),
            ],
        )
        assert skipped == []
        assert len(applied) == 3
        operator = modified.nodes["operator"].global_node_setting
        assert operator is not None
        assert operator.condition == "Caller asks for a person"
        assert operator.go_back_conditions[0].condition.value == "Changes their mind"
        assert modified.snippets["sign_off"] == "Thanks for calling Acme Corp."


class TestMatchesRenderedText:
    def test_needs_literal_text_around_a_placeholder(self):
        assert matches_rendered_text("Hello {{name}}, welcome.", "Hello Bob, welcome")
        assert not matches_rendered_text("Hello {{name}}, welcome.", "Bob")
        assert not matches_rendered_text("Hello there.", "Hello there")
