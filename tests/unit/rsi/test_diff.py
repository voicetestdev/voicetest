import pytest

from voicetest.models.agent import AgentGraph
from voicetest.models.agent import AgentNode
from voicetest.models.agent import GlobalNodeSetting
from voicetest.models.agent import GoBackCondition
from voicetest.models.agent import NodeType
from voicetest.models.agent import Transition
from voicetest.models.agent import TransitionCondition
from voicetest.rsi.diff import graph_diff


@pytest.fixture
def graph() -> AgentGraph:
    return AgentGraph(
        nodes={
            "greeting": AgentNode(
                id="greeting",
                state_prompt="Say hello.",
                node_type=NodeType.CONVERSATION,
                transitions=[
                    Transition(
                        target_node_id="billing",
                        condition=TransitionCondition(type="llm_prompt", value="Bill question"),
                    )
                ],
            ),
            "billing": AgentNode(
                id="billing",
                state_prompt="Help with billing.",
                node_type=NodeType.CONVERSATION,
                global_node_setting=GlobalNodeSetting(
                    condition="Caller mentions a bill",
                    go_back_conditions=[
                        GoBackCondition(
                            id="gb1",
                            condition=TransitionCondition(type="llm_prompt", value="Done"),
                        )
                    ],
                ),
            ),
        },
        entry_node_id="greeting",
        source_type="custom",
        source_metadata={"general_prompt": "Be kind."},
        snippets={"sign_off": "Bye."},
    )


def _kinds(changes) -> list[tuple]:
    return [(c.kind, c.before, c.after) for c in changes]


class TestGraphDiff:
    def test_identical_graphs_have_no_changes(self, graph):
        assert graph_diff(graph, graph.model_copy(deep=True)) == []

    @pytest.mark.parametrize(
        ("edit", "expected"),
        [
            (
                lambda g: g.source_metadata.update(general_prompt="Be very kind."),
                ("general_prompt", "Be kind.", "Be very kind."),
            ),
            (
                lambda g: setattr(g.nodes["greeting"], "state_prompt", "Say hi."),
                ("node_prompt", "Say hello.", "Say hi."),
            ),
            (
                lambda g: setattr(g.nodes["greeting"].transitions[0].condition, "value", "Bill"),
                ("edge_condition", "Bill question", "Bill"),
            ),
            (
                lambda g: setattr(g.nodes["billing"].global_node_setting, "condition", "Bills"),
                ("global_entry", "Caller mentions a bill", "Bills"),
            ),
            (
                lambda g: setattr(
                    g.nodes["billing"].global_node_setting.go_back_conditions[0].condition,
                    "value",
                    "Finished",
                ),
                ("go_back", "Done", "Finished"),
            ),
            (
                lambda g: g.snippets.update(sign_off="Goodbye."),
                ("snippet", "Bye.", "Goodbye."),
            ),
        ],
    )
    def test_reports_each_text_change(self, graph, edit, expected):
        changed = graph.model_copy(deep=True)
        edit(changed)

        assert _kinds(graph_diff(graph, changed)) == [expected]

    def test_reports_added_and_removed_nodes_and_edges(self, graph):
        changed = graph.model_copy(deep=True)
        removed_edge = changed.nodes["greeting"].transitions.pop()
        changed.nodes["farewell"] = AgentNode(
            id="farewell", state_prompt="Bye.", node_type=NodeType.END
        )

        kinds = {(c.kind, c.node_id, c.edge_id) for c in graph_diff(graph, changed)}

        assert ("node_added", "farewell", None) in kinds
        assert ("edge_removed", "greeting", removed_edge.id) in kinds
        assert ("edge_condition", "greeting", removed_edge.id) in kinds
