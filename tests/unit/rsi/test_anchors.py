import pytest

from voicetest.exporters.retell_cf import export_retell_cf
from voicetest.importers.retell import RetellImporter
from voicetest.importers.vapi import VapiImporter
from voicetest.models.agent import AgentGraph
from voicetest.models.agent import AgentNode
from voicetest.models.agent import GlobalNodeSetting
from voicetest.models.agent import GoBackCondition
from voicetest.models.agent import NodeType
from voicetest.models.agent import Transition
from voicetest.models.agent import TransitionCondition
from voicetest.models.anchor import Anchor
from voicetest.models.anchor import AnchorKind
from voicetest.models.diagnosis import FaultLocation
from voicetest.models.diagnosis import PromptChange
from voicetest.rsi.anchors import complete_anchor
from voicetest.rsi.anchors import parse_label
from voicetest.rsi.anchors import resolve
from voicetest.rsi.anchors import set_text


def _edge(target: str, value: str, edge_id: str | None = None) -> Transition:
    return Transition(
        id=edge_id,
        target_node_id=target,
        condition=TransitionCondition(type="llm_prompt", value=value),
    )


def _edge_ids(graph: AgentGraph) -> dict[str, list[str | None]]:
    return {node_id: [t.id for t in node.transitions] for node_id, node in graph.nodes.items()}


@pytest.fixture
def graph() -> AgentGraph:
    return AgentGraph(
        nodes={
            "greeting": AgentNode(
                id="greeting",
                state_prompt="Greet the caller.",
                node_type=NodeType.CONVERSATION,
                transitions=[
                    _edge("billing", "Caller asks about a bill"),
                    _edge("billing", "Caller asks about a refund"),
                    _edge("support", "Caller needs help"),
                ],
            ),
            "billing": AgentNode(
                id="billing", state_prompt="Help with billing.", node_type=NodeType.CONVERSATION
            ),
            "support": AgentNode(
                id="support", state_prompt="Help with support.", node_type=NodeType.CONVERSATION
            ),
            "operator": AgentNode(
                id="operator",
                state_prompt="Transfer to an operator.",
                node_type=NodeType.CONVERSATION,
                global_node_setting=GlobalNodeSetting(
                    condition="Caller asks for a human",
                    go_back_conditions=[
                        GoBackCondition(
                            id="gb-1",
                            condition=TransitionCondition(
                                type="llm_prompt", value="Caller changes their mind"
                            ),
                        )
                    ],
                ),
            ),
        },
        entry_node_id="greeting",
        source_type="custom",
        source_metadata={"general_prompt": "You are a phone agent."},
        snippets={"sign_off": "Thanks for calling."},
    )


class TestEdgeIds:
    def test_generated_ids_number_edges_per_target(self, graph):
        ids = [t.id for t in graph.nodes["greeting"].transitions]
        assert ids == ["greeting__billing__0", "greeting__billing__1", "greeting__support__0"]

    def test_explicit_ids_are_kept(self):
        node = AgentNode(
            id="a",
            state_prompt="",
            node_type=NodeType.CONVERSATION,
            transitions=[_edge("b", "x", "edge-1")],
        )
        graph = AgentGraph(nodes={"a": node}, entry_node_id="a", source_type="custom")
        assert graph.nodes["a"].transitions[0].id == "edge-1"

    def test_generated_id_skips_one_in_use(self):
        node = AgentNode(
            id="a",
            state_prompt="",
            node_type=NodeType.CONVERSATION,
            transitions=[_edge("b", "x"), _edge("b", "y", "a__b__0")],
        )
        graph = AgentGraph(nodes={"a": node}, entry_node_id="a", source_type="custom")
        assert [t.id for t in graph.nodes["a"].transitions] == ["a__b__1", "a__b__0"]

    def test_generated_ids_stable_across_imports(self, fixtures_dir):
        path = fixtures_dir / "vapi" / "sample_squad.json"
        first = _edge_ids(VapiImporter().import_agent(path))
        second = _edge_ids(VapiImporter().import_agent(path))
        assert first == second
        assert all(edge_id for ids in first.values() for edge_id in ids)

    def test_retell_edge_ids_round_trip(self, sample_retell_config):
        graph = RetellImporter().import_agent(sample_retell_config)
        exported = export_retell_cf(graph)

        def edge_ids(config: dict) -> set[str]:
            ids = set()
            for node in config["nodes"]:
                ids.update(e["id"] for e in node.get("edges", []))
                for key in ("else_edge", "always_edge"):
                    if node.get(key):
                        ids.add(node[key]["id"])
            return ids

        assert edge_ids(sample_retell_config)
        assert edge_ids(sample_retell_config) <= edge_ids(exported)


class TestResolve:
    def test_each_kind_resolves_to_its_text(self, graph):
        cases = [
            (Anchor(kind=AnchorKind.GENERAL_PROMPT), "You are a phone agent."),
            (Anchor(kind=AnchorKind.NODE_PROMPT, node_id="billing"), "Help with billing."),
            (
                Anchor(
                    kind=AnchorKind.EDGE_CONDITION,
                    node_id="greeting",
                    edge_id="greeting__billing__1",
                ),
                "Caller asks about a refund",
            ),
            (Anchor(kind=AnchorKind.GLOBAL_ENTRY, node_id="operator"), "Caller asks for a human"),
            (Anchor(kind=AnchorKind.GO_BACK, go_back_id="gb-1"), "Caller changes their mind"),
            (Anchor(kind=AnchorKind.SNIPPET, snippet_name="sign_off"), "Thanks for calling."),
        ]
        for anchor, text in cases:
            resolution = resolve(anchor, graph)
            assert resolution.status == "resolved", anchor
            assert resolution.text == text

    def test_removed_node_is_stale(self, graph):
        anchor = Anchor(kind=AnchorKind.NODE_PROMPT, node_id="billing")
        del graph.nodes["billing"]
        assert resolve(anchor, graph).status == "stale"

    def test_removed_edge_is_stale(self, graph):
        anchor = Anchor(
            kind=AnchorKind.EDGE_CONDITION,
            node_id="greeting",
            edge_id="greeting__support__0",
            target_node_id="support",
        )
        graph.nodes["greeting"].transitions.pop()
        assert resolve(anchor, graph).status == "stale"

    def test_retargeted_edge_is_stale(self, graph):
        anchor = Anchor(
            kind=AnchorKind.EDGE_CONDITION,
            node_id="greeting",
            edge_id="greeting__support__0",
            target_node_id="support",
        )
        graph.nodes["greeting"].transitions[2].target_node_id = "billing"
        assert resolve(anchor, graph).status == "stale"

    def test_missing_edge_resolves_without_text(self, graph):
        anchor = Anchor(kind=AnchorKind.MISSING_EDGE, node_id="billing", target_node_id="support")
        resolution = resolve(anchor, graph)
        assert resolution.status == "resolved"
        assert resolution.text is None

    def test_dynamic_variable_resolves_to_value_and_is_not_editable(self, graph):
        anchor = Anchor(kind=AnchorKind.DYNAMIC_VARIABLE, variable_name="account")
        resolution = resolve(anchor, graph, {"account": "Gold tier"})
        assert resolution.status == "resolved"
        assert resolution.text == "Gold tier"
        assert resolution.editable is False
        assert anchor.editable is False

    def test_set_text_on_dynamic_variable_raises(self, graph):
        anchor = Anchor(kind=AnchorKind.DYNAMIC_VARIABLE, variable_name="account")
        with pytest.raises(ValueError):
            set_text(graph, anchor, "x")

    def test_set_text_on_stale_anchor_raises(self, graph):
        with pytest.raises(ValueError):
            set_text(graph, Anchor(kind=AnchorKind.NODE_PROMPT, node_id="gone"), "x")


class TestLabels:
    def test_label_round_trips_through_parse(self, graph):
        anchors = [
            Anchor(kind=AnchorKind.GENERAL_PROMPT),
            Anchor(kind=AnchorKind.NODE_PROMPT, node_id="billing"),
            Anchor(
                kind=AnchorKind.EDGE_CONDITION,
                node_id="greeting",
                edge_id="greeting__billing__1",
                target_node_id="billing",
            ),
            Anchor(kind=AnchorKind.GLOBAL_ENTRY, node_id="operator"),
            Anchor(kind=AnchorKind.GO_BACK, node_id="operator", go_back_id="gb-1"),
            Anchor(kind=AnchorKind.SNIPPET, snippet_name="sign_off"),
            Anchor(kind=AnchorKind.MISSING_EDGE, node_id="billing", target_node_id="support"),
            Anchor(kind=AnchorKind.DYNAMIC_VARIABLE, variable_name="account"),
        ]
        for anchor in anchors:
            assert parse_label(f"[{anchor.label}]", graph) == anchor

    def test_edge_label_by_source_and_target_finds_first_edge(self, graph):
        anchor = parse_label("edge greeting -> billing", graph)
        assert anchor is not None
        assert anchor.edge_id == "greeting__billing__0"
        incomplete = Anchor(
            kind=AnchorKind.EDGE_CONDITION, node_id="greeting", target_node_id="nowhere"
        )
        assert incomplete.label == "edge greeting -> nowhere"
        assert parse_label(incomplete.label, graph) == incomplete

    def test_unknown_label_is_none(self, graph):
        assert parse_label("somewhere else", graph) is None


class TestCompleteAnchor:
    def test_edge_given_source_and_target_finds_first_edge_to_target(self, graph):
        anchor = Anchor(
            kind=AnchorKind.EDGE_CONDITION, node_id="greeting", target_node_id="billing"
        )
        completed = complete_anchor(anchor, graph)
        assert completed is not None
        assert completed.edge_id == "greeting__billing__0"

    def test_duplicate_same_target_edges_addressable_by_id(self, graph):
        anchor = Anchor(kind=AnchorKind.EDGE_CONDITION, edge_id="greeting__billing__1")
        completed = complete_anchor(anchor, graph)
        assert completed is not None
        assert completed.node_id == "greeting"
        assert resolve(completed, graph).text == "Caller asks about a refund"

    def test_missing_required_field_is_none(self, graph):
        assert complete_anchor(Anchor(kind=AnchorKind.NODE_PROMPT), graph) is None
        assert complete_anchor(Anchor(kind=AnchorKind.DYNAMIC_VARIABLE), graph) is None


class TestLegacyLocationFields:
    def test_legacy_transition_change_becomes_edge_anchor(self, graph):
        change = PromptChange.model_validate(
            {
                "location_type": "transition",
                "node_id": "greeting",
                "transition_target_id": "billing",
                "original_text": "x",
                "proposed_text": "y",
                "rationale": "r",
            }
        )
        assert change.anchor == Anchor(
            kind=AnchorKind.EDGE_CONDITION, node_id="greeting", target_node_id="billing"
        )
        completed = complete_anchor(change.anchor, graph)
        assert completed is not None
        assert completed.edge_id == "greeting__billing__0"

    def test_legacy_missing_transition_location_becomes_missing_edge(self):
        location = FaultLocation.model_validate(
            {
                "location_type": "missing_transition",
                "node_id": "billing",
                "transition_target_id": "support",
                "relevant_text": "",
                "explanation": "e",
            }
        )
        assert location.anchor.kind == AnchorKind.MISSING_EDGE
        assert location.anchor.target_node_id == "support"

    def test_flat_fields_are_never_output(self):
        change = PromptChange.model_validate(
            {
                "location_type": "node_prompt",
                "node_id": "billing",
                "original_text": "x",
                "proposed_text": "y",
                "rationale": "r",
            }
        )
        dumped = change.model_dump()
        assert set(dumped) == {"anchor", "original_text", "proposed_text", "rationale"}
        assert "transition" not in str(dumped)

    def test_unknown_location_type_is_rejected(self):
        with pytest.raises(ValueError):
            PromptChange.model_validate(
                {
                    "location_type": "somewhere",
                    "original_text": "x",
                    "proposed_text": "y",
                    "rationale": "r",
                }
            )
