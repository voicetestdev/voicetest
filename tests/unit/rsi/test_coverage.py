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
from voicetest.rsi.coverage import Placement
from voicetest.rsi.coverage import Visit
from voicetest.rsi.coverage import place
from voicetest.rsi.coverage import traversed_edges
from voicetest.rsi.coverage import visit_coverage


def _edge(edge_id: str, target: str) -> Transition:
    return Transition(
        id=edge_id,
        target_node_id=target,
        condition=TransitionCondition(type="llm_prompt", value=f"go {target}"),
    )


@pytest.fixture
def graph() -> AgentGraph:
    return AgentGraph(
        nodes={
            "a": AgentNode(
                id="a",
                state_prompt="A",
                transitions=[_edge("a-b", "b"), _edge("a-c1", "c"), _edge("a-c2", "c")],
                node_type=NodeType.CONVERSATION,
            ),
            "b": AgentNode(
                id="b", state_prompt="B", transitions=[], node_type=NodeType.CONVERSATION
            ),
            "c": AgentNode(id="c", state_prompt="C", node_type=NodeType.CONVERSATION),
            "g": AgentNode(
                id="g",
                state_prompt="G",
                node_type=NodeType.CONVERSATION,
                global_node_setting=GlobalNodeSetting(
                    condition="cancel",
                    go_back_conditions=[
                        GoBackCondition(
                            id="gb",
                            condition=TransitionCondition(type="llm_prompt", value="back"),
                        )
                    ],
                ),
            ),
        },
        entry_node_id="a",
        source_type="custom",
    )


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (["a", "b"], ["a-b"]),
        (["a", "c"], []),
        (["b", "g", "b"], ["gb"]),
        (["a", "missing", "b"], []),
        (["a"], []),
    ],
)
def test_traversed_edges(graph, path, expected):
    assert traversed_edges(graph, path) == expected


def test_traversed_edges_skips_a_transition_without_an_id(graph):
    graph.nodes["b"].transitions = [
        Transition(
            target_node_id="c",
            condition=TransitionCondition(type="llm_prompt", value="go c"),
        )
    ]

    assert traversed_edges(graph, ["a", "b", "c"]) == ["a-b"]


def test_visit_coverage_counts_each_result_once(graph):
    nodes, edges = visit_coverage(
        graph,
        [
            Visit(nodes_visited=["a", "b", "g", "b"], is_test=True),
            Visit(nodes_visited=["a", "b"], is_test=False),
            Visit(nodes_visited=["ghost"], is_test=False),
        ],
    )

    assert (nodes["b"].results, nodes["b"].tests, nodes["b"].calls) == (2, 1, 1)
    assert nodes["g"].results == 1
    assert "ghost" not in nodes
    assert edges["a-b"].results == 2
    assert edges["gb"].tests == 1


@pytest.mark.parametrize(
    ("anchor", "expected"),
    [
        (Anchor(kind=AnchorKind.NODE_PROMPT, node_id="a"), Placement(node_id="a")),
        (
            Anchor(kind=AnchorKind.EDGE_CONDITION, node_id="a", edge_id="a-b"),
            Placement(edge_id="a-b"),
        ),
        (
            Anchor(kind=AnchorKind.EDGE_CONDITION, node_id="a", edge_id="gone"),
            Placement(node_id="a", stale=True),
        ),
        (Anchor(kind=AnchorKind.GO_BACK, node_id="g", go_back_id="gb"), Placement(edge_id="gb")),
        (Anchor(kind=AnchorKind.GLOBAL_ENTRY, node_id="g"), Placement(node_id="g")),
        (Anchor(kind=AnchorKind.MISSING_EDGE, node_id="b"), Placement(node_id="b")),
        (Anchor(kind=AnchorKind.NODE_PROMPT, node_id="gone"), Placement(stale=True)),
        (Anchor(kind=AnchorKind.GENERAL_PROMPT), Placement()),
    ],
)
def test_place(graph, anchor, expected):
    assert place(anchor, graph) == expected
